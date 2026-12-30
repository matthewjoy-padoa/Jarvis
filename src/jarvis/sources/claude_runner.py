"""Lance Claude Code en headless (`claude -p`) sur une demande, dans un worktree dédié de l'orchestrator.

Chaque agent a son worktree, créé depuis origin/main sous JARVIS_WORKTREES_DIR : le checkout de travail de
l'orchestrator (celui qu'utilise l'Airflow local) n'est jamais touché. Le brief part sur l'entrée standard,
la sortie stream-json va dans data/agents/<id>.jsonl, l'historique dans data/agents/agents.json.
Sans --bare, l'agent charge comme une session normale ~/.claude/CLAUDE.md, ses hooks et le CLAUDE.md du dépôt.

Une discussion (page Claude, launch_free) fait exception : c'est Claude Code tel qu'on l'ouvre dans un terminal ou un
éditeur, lancé dans le clone de travail lui-même, sans worktree ni branche. Ce que tu écris est son message, à chaque
tour (--resume). Ce qu'il veut modifier ou lancer et qui n'est pas déjà permis, il te le demande dans la discussion :
le hook permission_hook.py dépose sa demande dans <id>.asks/, la page la montre, ta réponse lui revient.
"""

import inspect
import json
import logging
import os
import re
import signal
import getpass
import shlex
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from statistics import median
from datetime import datetime, timedelta
from pathlib import Path

from jarvis.bau import KEY as BAU_KEY, LABEL as BAU_LABEL, Demande
from jarvis.safe_write import aside, write_json
from jarvis.config import ORCHESTRATOR_REPO, child_environment, git_origin, git_repos
from jarvis.models import DONE, IN_PROGRESS, KO, TODO, Deployment, RetourRecette, status_group
from jarvis import code_diff, permission_hook, sql_proposals, who_asks
from jarvis.sources import ActionResult


@dataclass
class AgentRun:
    id: int
    slug: str
    client: str
    subject: str
    branch: str
    prompt: str
    started_at: datetime
    status: str
    simulated: bool = False
    ended_at: datetime | None = None
    worktree: str = ""
    pr_url: str = ""
    pr_checked: bool = False  # pr_url établie par find_pr depuis 0.17.0 ; sinon relue une fois au chargement
    cost_usd: float | None = None
    summary: str = ""  # dernier message de l'agent (son compte rendu) ou cause de l'échec
    num_turns: int | None = None
    category: str = ""  # type de ticket (type de données du retour, ou ressource) : sert au bilan par type
    # tokens annoncés par Claude Code à la fin de l'agent (None : pas annoncés, agent arrêté ou lancé avant leur relevé)
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    # remplissage du contexte au dernier tour (ce que l'agent relit à chaque tour) et taille de la fenêtre du modèle
    context_tokens: int | None = None
    context_window: int | None = None
    session_id: str = ""  # session Claude Code de l'agent : reprise par « Répondre et relancer »
    reply_to: int | None = None  # agent dont celui-ci reprend le travail après une réponse à ses questions
    resume: str = ""  # session reprise (--resume) ; vide : nouvelle session
    relaunch_of: int | None = None  # agent en erreur que celui-ci relance avec le même brief
    # Une réponse aux questions ou une relance reprend la même fiche : chaque reprise range ici le passage qu'elle clôt
    # (début, fin, état, compte rendu, coût et tokens de ce passage, ce qui l'a suivi). Les champs de la fiche gardent les
    # totaux (coût, tours, tokens) et le dernier passage (état, compte rendu, contexte).
    passages: list[dict] = field(default_factory=list)
    passage_started_at: datetime | None = None  # début du passage en cours (None : le premier, started_at)
    stdin: str = ""  # ce que reçoit le passage en cours (réponse, ou brief complété) ; vide : le brief (prompt)
    log_offset: int = 0  # taille du journal au début du passage en cours : son résultat se lit après
    archived_at: datetime | None = None  # rangé dans les archives (agents-archive.json) : hors de la page Agents
    rank: int | None = None  # place choisie à la main dans sa colonne du schéma (glisser-déposer) ; None : la plus récente d'abord
    log_removed: bool = False  # journal effacé par le rangement automatique : la fiche garde compte rendu, coût et PR
    title: str = ""  # nom donné à la main ; vide : le sujet (« retour 1B7052 »), qui reste la clé du retour
    pinned: bool = False  # épinglé : en tête de sa colonne, jamais archivé par le rangement automatique
    request: str = ""  # ancienne session libre lancée sur une branche : ce que tu as écrit, tel quel (son brief, prompt, l'encadre)
    # Discussion : ce que tu as accordé « pour la suite » en répondant à une demande d'autorisation, repris à chaque tour.
    workdir: str = ""  # discussion : dossier de travail choisi (un clone git de la machine) ; vide : le clone de l'orchestrator
    unread: bool = False  # discussion : sa dernière réponse n'a pas encore été ouverte (pastille du bouton Claude, à la place d'une notification)
    folder: str = ""  # dossier où tu as rangé la session dans le volet de la page Claude ; vide : rangée par date
    permission_mode: str = ""  # mode de Claude Code (« acceptEdits » : il modifie les fichiers sans redemander) ; vide : il demande
    grants: list[str] = field(default_factory=list)  # règles autorisées en plus, ex. « Bash(git commit *) »
    denied: list[str] = field(default_factory=list)  # règles interdites à cette discussion, quoi qu'on lui autorise (--disallowedTools)
    about: str = ""  # discussion ouverte par Jarvis au sujet d'un client (son slug) : rapport des DAGs, création d'un DAG ; vide : aucune
    # Process du passage en cours, noté pour l'arrêter au chargement si Jarvis est mort sans pouvoir le faire (_end_orphan).
    pid: int | None = None  # aussi son groupe de process ; None : aucun
    pid_at: datetime | None = None  # son lancement : un numéro de process repris par un autre programme n'a pas la même heure
    jarvis_pid: int | None = None  # le Jarvis qui l'a lancé

    @property
    def granted(self) -> list[str]:
        """Ce que Claude fait sans redemander dans cette discussion, en clair."""
        return granted_labels(bool(self.permission_mode), self.grants)

    @property
    def chat(self) -> bool:
        """Discussion de la page Claude : dans le clone de travail tel qu'il est, sans worktree ni branche."""
        return self.slug == FREE_KEY and not self.branch

    @property
    def remembers(self) -> bool:
        """Discussion ouverte par Jarvis pour une tâche précise (rapport des DAGs, création d'un DAG) : ce que tu y autorises
        vaut pour toute la suite de la discussion, sans avoir à choisir « Toujours autoriser », et pour les discussions
        suivantes de la même sorte (ClaudeRunner.kept) ; la même chose ne se redemande pas."""
        return bool(self.about)

    @property
    def name(self) -> str:
        return self.title or self.subject

    @property
    def report(self) -> str:
        """Compte rendu affiché, sans le bloc de questions en JSON."""
        return report_of(self.summary)

    @property
    def context_pct(self) -> int | None:
        if not self.context_tokens or not self.context_window:
            return None
        return min(round(100 * self.context_tokens / self.context_window), 100)

    @property
    def token_parts(self) -> list[tuple[str, int]]:
        """(nature, nombre) des tokens relevés, dans l'ordre de TOKEN_KINDS."""
        return [(label, getattr(self, name)) for name, label, _ in TOKEN_KINDS if getattr(self, name) is not None]

    @property
    def tokens(self) -> int | None:
        parts = self.token_parts
        return sum(n for _, n in parts) if parts else None

    @property
    def last_at(self) -> datetime:
        """Dernière fois que tu lui as écrit (début du passage en cours ou du dernier)."""
        return self.passage_started_at or self.started_at

    @property
    def duration(self) -> timedelta:
        """Temps de travail : passages précédents et passage en cours, sans l'attente d'une réponse entre deux."""
        done = sum((p["ended_at"] - p["started_at"] for p in self.passages if p.get("ended_at")), timedelta())
        return done + (self.ended_at or datetime.now()) - (self.passage_started_at or self.started_at)

    @property
    def group(self) -> str:
        """Groupe d'affichage (badges g-*) : en cours, terminé ou KO."""
        return status_group(self.status, AGENT_STATUSES)

    @property
    def running(self) -> bool:
        return self.group == IN_PROGRESS


# (champ d'AgentRun, libellé, clé dans « usage » de l'évènement « result » de Claude Code)
TOKEN_KINDS = (("input_tokens", "Entrée", "input_tokens"), ("output_tokens", "Sortie", "output_tokens"),
               ("cache_read_tokens", "Cache relu", "cache_read_input_tokens"),
               ("cache_write_tokens", "Cache écrit", "cache_creation_input_tokens"))


def tokens_text(n: int | None) -> str:
    """« 950 », « 412 k », « 3,6 M »."""
    if n is None:
        return ""
    if n < 1000:
        return str(n)
    if n < 999_500:
        return f"{n / 1000:.0f} k"
    return f"{n / 1_000_000:.1f} M".replace(".", ",")


CONTEXT_WINDOW = 200_000  # fenêtre supposée tant que Claude Code n'a pas annoncé celle du modèle (à la fin de l'agent)


def read_context(run: "AgentRun", text: str) -> None:
    """Remplissage du contexte, lu dans le journal : ce que le dernier tour de l'agent a envoyé au modèle (entrée et cache).
    Marche aussi pendant que l'agent tourne. Les tours des sous-agents ne comptent pas : ils ont leur propre contexte."""
    spent, window = None, None
    for e in _events(text):
        if e.get("type") == "assistant" and not e.get("parent_tool_use_id"):
            found = message_of(e).get("usage")
            spent = found if isinstance(found, dict) else spent
        elif e.get("type") == "result":
            sizes = [m.get("contextWindow") for m in (e.get("modelUsage") or {}).values() if isinstance(m, dict)]
            window = max((s for s in sizes if isinstance(s, int)), default=None)
    if spent:
        keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        run.context_tokens = sum(spent.get(k) or 0 for k in keys)
        run.context_window = window or run.context_window or CONTEXT_WINDOW


def read_tokens(run: "AgentRun", result: dict) -> None:
    """Relève les tokens de l'évènement « result » ; rien à lire : les champs restent à None."""
    spent = result.get("usage")
    for name, _, key in TOKEN_KINDS:
        value = spent.get(key) if isinstance(spent, dict) else None
        setattr(run, name, value if isinstance(value, int) and not isinstance(value, bool) else None)


COUNTED = ("cost_usd", "num_turns") + tuple(name for name, _, _ in TOKEN_KINDS)  # additionnés d'un passage à l'autre
REPLY, RELAUNCH, FOLLOW = "réponse", "relance", "message"  # ce qui ouvre un nouveau passage
# Ce que tu as écrit avant un passage : (balise quand l'agent repart avec le brief, libellé affiché)
PASSAGES = {REPLY: ("reponse", "ta réponse"), FOLLOW: ("suite", "ton message")}
FREE_KEY, FREE_LABEL = "_libre", "Libre"  # agent lancé sur un texte libre : son « client », comme BAU pour une demande
SUBJECT_MAX = 80
ARCHIVE_DAYS, LOG_DAYS = 30, 90  # rangement automatique : archivage des agents finis, puis effacement de leur journal
TIDY_EVERY = timedelta(days=1)
TITLE_MAX = 120
WAITING, ANSWERED = "question en attente", "répondu"
AGENT_STATUSES = {"préparation": IN_PROGRESS, "en cours": IN_PROGRESS, "terminé": DONE, WAITING: TODO, ANSWERED: DONE,
                  "échec": KO, "arrêté": KO, "délai dépassé": KO, "interrompu": KO}
PR_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
INSTRUCTION = "Le brief de ta mission est sur l'entrée standard : lis-le en entier et suis-le."
RESUME_INSTRUCTION = ("La suite est sur l'entrée standard (la réponse à tes questions, ou un nouveau message) : lis-la, "
                      "puis reprends ta mission là où tu t'es arrêté.")
QUESTIONS_HEADING = re.compile(r"^\W*questions?\b.*:\s*$", re.IGNORECASE)  # « Questions : », « **Questions ouvertes :** »


NUMBERED = re.compile(r"^\s*(?:\*\*)?\d+[.)](?:\*\*)?\s+(.*)$")  # « 1. … », « **2)** … »
BULLET = re.compile(r"^[-*•]\s+(.*)$")  # puce en début de ligne ; une puce en retrait est un détail de la question


HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")  # titre Markdown : « ## 3. Blocage n°2 : quel niveau de correctif ? »


def _clean(text: str) -> str:
    return text.strip().strip("*_ ").strip()


def _title(line: str) -> str:
    """Intitulé d'une question, sans ce qui l'habille dans le compte rendu : « ## », puce, numéro (« 3. »), gras. L'app
    numérote elle-même les questions et affiche l'intitulé sur une ligne : un « ## » y resterait tel quel."""
    text = line.strip()
    for wrapping in (HEADING, BULLET, NUMBERED):
        if found := wrapping.match(text):
            text = found.group(1).strip()
    return _clean(text)


def split_questions(summary: str) -> tuple[str, list[str]]:
    """(contexte, questions) du compte rendu. Contexte : ce que l'agent écrit avant ses questions (ce qu'il a compris, vérifié).
    Question : première ligne = la question, lignes suivantes = ses détails (contexte, options, recommandation), en Markdown.
    Après une ligne « Questions : » (consigne du brief), chaque élément numéroté ou à puce est une question ; sans cette ligne,
    chaque ligne qui finit par « ? », le reste du texte faisant le contexte. Une question posée en titre (« ## … ? ») emporte
    sa section, jusqu'au titre suivant, comme détail."""
    lines = (summary or "").splitlines()
    start = next((i for i, line in enumerate(lines) if QUESTIONS_HEADING.match(_clean(line))), None)
    items: list[tuple[str, list[str]]] = []  # (question, lignes de détail telles quelles)
    for line in lines[start + 1:] if start is not None else []:
        if item := NUMBERED.match(line) or BULLET.match(line):
            items.append((_clean(item.group(1)), []))
        elif items:
            items[-1][1].append(line)
        elif line.strip():
            items.append((_title(line), []))
    intro = lines[:start] if items else []
    if not items:  # sans « Questions : » : chaque ligne en « ? », le reste fait le contexte
        used: set[int] = set()  # lignes des questions et de leur section : hors du contexte
        for i in (i for i, line in enumerate(lines) if _clean(line).endswith("?")):
            if i in used:
                continue  # un « ? » dans la section d'une question en titre : c'est son détail
            end = i + 1
            if HEADING.match(lines[i]):
                end = next((j for j in range(i + 1, len(lines)) if HEADING.match(lines[j])), len(lines))
            items.append((_title(lines[i]), lines[i + 1:end]))
            used.update(range(i, end))
        intro = [line for i, line in enumerate(lines) if i not in used]
    # détails sans leur retrait commun : les sous-listes restent des sous-listes
    return "\n".join(intro).strip(), [
        q + (f"\n{d}" if (d := textwrap.dedent("\n".join(detail)).strip()) else "") for q, detail in items]


def answer_text(questions: "list[Question | str]", answers: list[str], extra: str = "") -> str:
    """Réponse envoyée à l'agent : chaque question suivie de sa réponse, puis la précision libre. Vide si rien n'est rempli."""
    answers, extra = [a.strip() for a in answers], extra.strip()
    if not any(answers):  # aucune réponse aux questions : la précision seule (vide : la relance est refusée)
        return f"Précision : {extra}" if extra and questions else extra
    parts = [f"Question {i} : {q}\nRéponse : {a or '(pas de réponse)'}" for i, (q, a) in enumerate(zip(questions, answers), 1)]
    return "\n\n".join(parts + ([f"Précision : {extra}"] if extra else []))


QUESTIONS_BLOCK = re.compile(r"<questions>\s*(.*?)\s*</questions>", re.S)  # questions en JSON, à la fin du compte rendu


@dataclass
class Question:
    """Question d'un agent. Donnée en JSON (bloc <questions>) : options à cocher et recommandation ; en texte : détail Markdown."""
    text: str
    detail: str = ""  # contexte, en Markdown
    options: list[tuple[str, str]] = field(default_factory=list)  # (libellé, conséquence)
    recommended: int = 0  # numéro (1…) de l'option recommandée ; 0 : aucune
    why: str = ""

    def __str__(self) -> str:  # la question telle qu'elle repart à l'agent, avec la réponse
        return self.text + (f"\n{self.detail}" if self.detail else "")


def report_of(summary: str | None) -> str:
    """Compte rendu à afficher : le texte de l'agent, sans le bloc <questions> (données lues à part)."""
    return QUESTIONS_BLOCK.sub("", summary or "").strip()


def _structured_questions(summary: str) -> list[Question]:
    """Questions du dernier bloc <questions> : {"questions": [{question, contexte, options: [{libelle, consequence}],
    recommandation (libellé ou numéro), pourquoi}]}. JSON absent, invalide ou sans question : liste vide."""
    blocks = QUESTIONS_BLOCK.findall(summary or "")
    try:
        data = json.loads(re.sub(r"^```(?:json)?|```$", "", blocks[-1].strip()).strip()) if blocks else {}
    except ValueError:
        return []
    items = data.get("questions") if isinstance(data, dict) else None

    def text(value) -> str:
        return value.strip() if isinstance(value, str) else ""

    questions = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not text(item.get("question")):
            continue
        options = [(text(o.get("libelle")), text(o.get("consequence"))) for o in item.get("options") or []
                   if isinstance(o, dict) and text(o.get("libelle"))]
        reco, labels = item.get("recommandation"), [label for label, _ in options]
        recommended = (labels.index(text(reco)) + 1 if text(reco) in labels
                       else reco if type(reco) is int and 0 < reco <= len(options) else 0)
        questions.append(Question(_title(item["question"]), text(item.get("contexte")), options, recommended, text(item.get("pourquoi"))))
    return questions


def agent_questions(summary: str | None) -> tuple[str, list[Question]]:
    """(contexte, questions) d'un agent en attente : le bloc <questions> s'il est valide (options à cocher), sinon le texte
    (split_questions). Le contexte est ce que l'agent a écrit hors de ses questions."""
    report = report_of(summary)
    if structured := _structured_questions(summary or ""):
        return report, structured
    intro, questions = split_questions(report)
    return intro, [Question(text, detail) for text, _, detail in (q.partition("\n") for q in questions)]


def chosen_answer(question: Question, choice: str, text: str) -> str:
    """Réponse à une question : l'option cochée (son libellé), puis la précision libre."""
    n = int(choice) if choice.isdigit() else 0
    picked = [f"option « {question.options[n - 1][0]} »"] if 0 < n <= len(question.options) else []
    return " · ".join(picked + ([text.strip()] if text.strip() else []))


def final_status(run: "AgentRun") -> str:
    """« terminé » sans PR, sur des questions : l'agent attend une réponse, ce n'est pas un succès. Une discussion, elle,
    a simplement fini son tour : une question de Claude y est un message comme un autre."""
    return WAITING if not run.chat and not run.pr_url and agent_questions(run.summary)[1] else "terminé"
# Outils accordés à l'agent (JARVIS_AGENT_ALLOWED_TOOLS, séparés par « ; ») : lire, modifier, tester, committer, pousser
# sa branche, ouvrir la PR. Le reste est refusé (pas de question en mode -p). guard.sh bloque push sur main et push forcé.
# Pas de Read/Edit/Write : sans chemin ils vaudraient partout. acceptEdits autorise déjà les modifications dans le worktree
# et les --add-dir, et la lecture y est libre ; le clone de travail de l'orchestrator reste ainsi hors d'atteinte.
DEFAULT_TOOLS = ("Bash(uv run *)", "Bash(uv sync *)", "Bash(ls *)", "Bash(cat *)",
                 "Bash(grep *)", "Bash(rg *)", "Bash(find *)", "Bash(head *)", "Bash(tail *)", "Bash(wc *)",
                 "Bash(git status *)", "Bash(git diff *)", "Bash(git log *)", "Bash(git show *)", "Bash(git ls-files *)",
                 "Bash(git grep *)", "Bash(git blame *)", "Bash(git add *)", "Bash(git commit *)", "Bash(git push *)",
                 "Bash(gh pr create *)", "Bash(gh pr view *)")
# Discussion : rien n'est permis d'avance par Jarvis. Claude Code laisse passer seul ce qu'il sait être de la lecture (ses
# outils de lecture, les commandes sans effet) ; le reste passe par une demande d'autorisation dans la discussion, sauf ce
# que tu as accordé pour la suite (AgentRun.permission_mode, AgentRun.grants). Pas de règle comme « Bash(find *) » ici : elle laisserait
# passer « find -delete » dans le clone de travail.
CHAT_MODE = "default"  # mode de permission de Claude Code où ce qui n'est pas permis d'avance se demande
FOLDERS_TTL = 600  # secondes : la liste des dossiers de travail (clones git de la machine) est recherchée au plus toutes les 10 minutes


def chat_frame(place: Path) -> str:
    """Cadre d'une discussion, passé en consigne système : où elle tourne, ce qu'elle ne fait pas sans qu'on le demande."""
    return CHAT_FRAME.format(name=place.name, path=place)


CHAT_FRAME = (
    "Tu es ouvert depuis Jarvis, l'outil de l'équipe intégration de Padoa, pour une discussion : la personne t'écrit, tu réponds, "
    "elle peut te réécrire ensuite. Tu es dans son dossier de travail {name} ({path}), sur la branche qui s'y trouve, "
    "avec son travail en cours. Ne crée ni branche, ni worktree, ni commit, ni PR, et ne modifie un fichier que si elle le "
    "demande. Ce que tu veux modifier ou lancer et qui n'est pas déjà permis lui est proposé dans la discussion : elle "
    "l'accepte ou le refuse ; après un refus, ne retente pas l'action, dis ce que tu voulais faire. Une question se pose en "
    "clair dans ta réponse, pas avec un outil. Ne lis pas les logs des "
    "DAGs Airflow ; ne pousse jamais sur main et ne force aucun push ; aucune donnée client (matricule, nom, exemple) dans le "
    "code, un commit ou une PR. Réponds en français, court, en citant les fichiers (fichier:ligne).")
ASK_TIMEOUT = permission_hook.WAIT + 300  # secondes laissées par Claude Code au hook d'autorisation, qui attend ta réponse un peu moins
PERMISSION_HOOK = Path(permission_hook.__file__).resolve()
# Aucun agent ne lit les logs des DAGs Airflow : le cadre des discussions (CHAT_FRAME) le demande, ces règles l'imposent à tous (log_rules).
LOGS_DENIED = ("Read(logs/**)", "Read(**/logs/**)")
# Interdit à tout agent qui travaille sur un client, même si on le lui autorise : joindre sa base, ou Jarvis qui l'interroge pour la
# personne. Une requête, il la propose ; elle se lance d'un clic, et son résultat ne lui revient pas (sql_proposals).
BASE_DENIED = tuple(f"Bash({program} *)" for program in sql_proposals.PROGRAMS)
SESSION_GONE = "No conversation found"  # réponse de Claude Code à --resume quand il n'a plus la session (il efface les anciennes)
SESSION_LOST = ("Claude Code n'a plus la session de cet agent : ton message n'est pas arrivé. Relance-le, ou écris-lui de nouveau : "
                "il repartira de la demande de départ, avec son dernier compte rendu.")
STOP_WAIT, CLOSE_WAIT = 30, 5  # secondes laissées à claude pour finir proprement : « Arrêter », puis Jarvis qui s'arrête ou redémarre
SAME_START = timedelta(seconds=3)  # écart admis entre l'heure de lancement notée et celle que donne ps (à la seconde)
GONE = "Cette demande d'autorisation n'attend plus de réponse."
DENIED = "Refusé par la personne dans Jarvis. Ne retente pas cette action : dis ce que tu voulais faire et attends son prochain message."
ASK_TITLES = {"Bash": "lancer une commande", "Edit": "modifier un fichier", "MultiEdit": "modifier un fichier", "Write": "écrire un fichier",
              "NotebookEdit": "modifier un notebook", "WebFetch": "lire une page web", "WebSearch": "chercher sur le web"}
ASK_LINES = 40  # lignes montrées d'une modification ou d'un fichier à écrire


def session_grants(suggestions) -> list[dict]:
    """Ce que Claude Code propose d'accorder « pour la suite » avec une demande d'autorisation, réduit à ce que Jarvis accepte :
    ne plus demander pour les modifications de fichiers, ou autoriser une règle. Toujours pour la session seulement : rien
    n'est écrit dans les réglages du clone (Claude Code propose parfois « localSettings »)."""
    kept = []
    for s in suggestions if isinstance(suggestions, list) else []:
        if not isinstance(s, dict):
            continue
        if s.get("type") == "setMode" and s.get("mode") == "acceptEdits":
            kept.append({"type": "setMode", "mode": "acceptEdits", "destination": "session"})
        elif s.get("type") == "addRules" and s.get("behavior") == "allow":
            rules = [{k: r[k] for k in ("toolName", "ruleContent") if isinstance(r.get(k), str) and r[k]}
                     for r in s.get("rules") or [] if isinstance(r, dict) and isinstance(r.get("toolName"), str) and r["toolName"]]
            if rules:
                kept.append({"type": "addRules", "rules": rules, "behavior": "allow", "destination": "session"})
    return kept


def granted_labels(edits: bool, rules: list[str]) -> list[str]:
    return (["modifications de fichiers"] if edits else []) + rules


def grant_rules(grants: list[dict]) -> list[str]:
    """Règles d'une liste session_grants, écrites comme pour --allowedTools : « Bash(git commit *) », « WebFetch »."""
    return [f"{r['toolName']}({r['ruleContent']})" if r.get("ruleContent") else r["toolName"]
            for g in grants if g["type"] == "addRules" for r in g["rules"]]


def signal_group(pid: int, sig: int) -> None:
    """Envoie sig à tout le groupe de process d'un agent (_work lui en donne un à lui) ; plus personne dedans : rien."""
    try:
        os.killpg(pid, sig)
    except OSError:
        pass


def gone(pid: int) -> bool:
    """Ce process n'existe plus. Le nôtre (Jarvis relancé sur place garde ses enfants) est aussi relevé, sinon il resterait listé."""
    try:
        os.waitpid(pid, os.WNOHANG)
    except OSError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return False


def process_of(pid: int) -> tuple[int, int, datetime, str] | None:
    """(parent, groupe, heure de lancement, commande) d'un process, d'après ps (Mac et Linux) ; None : introuvable ou illisible."""
    try:
        out = subprocess.run(["ps", "-o", "ppid=,pgid=,lstart=,command=", "-p", str(pid)], capture_output=True, text=True, errors="replace",
                             timeout=5, env={**os.environ, "LC_ALL": "C"}).stdout.split(None, 7)
        return int(out[0]), int(out[1]), datetime.strptime(" ".join(out[2:7]), "%a %b %d %H:%M:%S %Y"), out[7].strip()
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


@dataclass
class Ask:
    """Autorisation que Claude attend dans une discussion (déposée par permission_hook.py)."""
    id: str
    tool: str
    input: dict = field(default_factory=dict)
    grants: list[dict] = field(default_factory=list)  # ce que « Toujours autoriser » accorderait (session_grants)

    @property
    def title(self) -> str:
        return ASK_TITLES.get(self.tool, f"utiliser l'outil {self.tool}")

    @property
    def target(self) -> str:
        """Ce sur quoi porte la demande, en une ligne : le fichier, l'adresse, ou la raison donnée par Claude pour une commande."""
        return str(self.input.get(self._target_key) or "")

    @property
    def _target_key(self) -> str:
        return next((k for k in ("file_path", "notebook_path", "url", "description") if self.input.get(k)), "")

    @property
    def detail(self) -> str:
        """Ce qui serait fait : la commande, ou ce qui part vers un connecteur ; vide pour une modification de fichier (diff)."""
        args = self.input
        if self.diff:
            return ""
        if self.tool == "Bash":
            return str(args.get("command") or "")
        # outil d'un connecteur : tout ce qui part (destinataire, canal…), sauf ce que montre déjà target
        lines = json.dumps({k: v for k, v in args.items() if k != self._target_key}, ensure_ascii=False, indent=1).splitlines()
        lines = [] if lines == ["{}"] else lines
        more = len(lines) - ASK_LINES
        return "\n".join(lines[:ASK_LINES] + ([f"… {more} ligne{'s' if more > 1 else ''} de plus"] if more > 0 else []))

    @property
    def diff(self) -> list[code_diff.FileDiff]:
        """La même, pour une modification de fichier : le code retiré et ajouté, comme sur GitHub ; vide pour le reste."""
        args = self.input
        if "old_string" in args or "new_string" in args:
            found = code_diff.between(self.target, str(args.get("old_string") or ""), str(args.get("new_string") or ""), "toutes les occurrences" if args.get("replace_all") else "")
        elif self.tool == "Write" and "content" in args:
            found = code_diff.between(self.target, "", str(args["content"]), "fichier entier")
        else:
            return []
        return [found] if found.rows else []

    @property
    def edits(self) -> bool:
        """« Toujours autoriser » passerait la discussion en modifications acceptées."""
        return any(g["type"] == "setMode" for g in self.grants)

    @property
    def lasting(self) -> str:
        """Ce qui ne serait plus redemandé, tel quel (« Bash(git commit *) ») : souvent plus large que la demande elle-même."""
        return ", ".join(granted_labels(self.edits, grant_rules(self.grants))).replace("modifications", "toutes les modifications", 1)

    @property
    def always(self) -> str:
        """Libellé du bouton « pour la suite » ; vide : Claude Code n'a rien proposé que Jarvis accepte d'accorder."""
        return f"Toujours autoriser {self.lasting}" if self.lasting else ""


def duration_text(d: timedelta | None) -> str:
    """« 45 s », « 12 min », « 1 h 05 »."""
    if d is None:
        return ""
    seconds = max(int(d.total_seconds()), 0)
    if seconds < 60:
        return f"{seconds} s"
    return f"{seconds // 60} min" if seconds < 3600 else f"{seconds // 3600} h {seconds % 3600 // 60:02d}"


UNSORTED = "non précisé"


def usage(runs: list[AgentRun]) -> dict | None:
    """Bilan des agents réels terminés (ni simulés ni en cours) : total, et une ligne par type de ticket, le plus gourmand en tokens d'abord."""
    ended = [r for r in runs if not r.simulated and not r.running and r.ended_at]
    if not ended:
        return None

    def line(label: str, group: list[AgentRun]) -> dict:
        costs = [r.cost_usd for r in group if r.cost_usd is not None]
        spent = [r.tokens for r in group if r.tokens is not None]
        filled = [r.context_pct for r in group if r.context_pct is not None]
        kinds = [(label, sum(getattr(r, name) or 0 for r in group)) for name, label, _ in TOKEN_KINDS] if spent else []
        return {"label": label, "count": len(group), "prs": sum(bool(r.pr_url) for r in group),
                "time": sum((r.duration for r in group), timedelta()), "median": median(r.duration for r in group),
                "cost": sum(costs) if costs else None, "mean_cost": sum(costs) / len(costs) if costs else None,
                "tokens": sum(spent) if spent else None, "mean_tokens": round(sum(spent) / len(spent)) if spent else None,
                "token_kinds": kinds, "context_pct": round(sum(filled) / len(filled)) if filled else None,
                "context_max": max(filled) if filled else None}

    groups: dict[str, list[AgentRun]] = {}
    for r in ended:
        groups.setdefault(r.category or UNSORTED, []).append(r)
    rows = sorted((line(label, group) for label, group in groups.items()), key=lambda row: (-(row["tokens"] or 0), -row["count"], row["label"]))
    return {"total": line("Tous", ended), "rows": rows}


def agent_branch(*parts: str) -> str:
    """Nom de branche (et de dossier du worktree) sûr : ASCII minuscule, chiffres, tirets et « _ » (noms de ressources)."""
    text = unicodedata.normalize("NFKD", "-".join(parts)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9_]+", "-", text).strip("-_")[:100]


BRANCH_MAX = 60  # caractères : un nom de branche qu'on lit d'un coup d'œil
BRANCH_WORDS = 6  # premiers mots de la ligne du cahier de recette gardés dans le nom


def _topic_branch(prefix: tuple[str, ...], text: str) -> str:
    """prefix, puis les premiers mots de text sans leurs chiffres (ni matricule ni identifiant dans un nom poussé sur
    GitHub), le tout coupé à BRANCH_MAX sur un tiret."""
    branch = agent_branch(*prefix, *re.sub(r"\d+", " ", text).split()[:BRANCH_WORDS])
    return branch[:BRANCH_MAX].rsplit("-", 1)[0] if len(branch) > BRANCH_MAX else branch


def clean_title(title: str | None) -> str:
    """Nom donné à un agent : espaces resserrés, TITLE_MAX caractères au plus."""
    return " ".join((title or "").split())[:TITLE_MAX]


def retour_branch(d: Deployment, r: RetourRecette, runs: list[AgentRun] = ()) -> str:
    """Branche d'un agent sur un retour : celle du dernier agent lancé sur ce retour (reprise, relance), sinon un nom qui
    dit le sujet, fix-<client>-<ressource ou type de données>-<premiers mots de la ligne>, sans numéro : les chiffres de
    la ligne sont retirés (ni matricule ni identifiant dans un nom poussé sur GitHub). Le numéro du retour ne s'ajoute
    que si le nom ne dit rien (ligne et type vides) ou qu'une autre branche d'agent le porte déjà."""
    subject = f"retour {r.id}"
    if (previous := next((run for run in runs if run.slug == d.slug and run.subject == subject), None)):
        return previous.branch
    branch = _topic_branch(("fix", d.slug, r.resource or r.data_type or ""), r.ligne or "")
    taken = {run.branch for run in runs if (run.slug, run.subject) != (d.slug, subject)}
    if branch == agent_branch("fix", d.slug) or branch in taken:
        branch = agent_branch(branch, r.id)
    return branch


TO_FILL = "À COMPLÉTER"  # marqueur laissé dans le brief quand une info manque ; le lancement est refusé tant qu'il reste


def _tag(name: str, text: str) -> str:
    return f"<{name}>\n{text.strip()}\n</{name}>"


# Fin du compte rendu d'un agent qui s'arrête sur des questions : le bloc que lit « Répondre et relancer » (agent_questions).
QUESTIONS_FORMAT = ("Termine par un bloc <questions>…</questions> "
                    "qui ne contient que du JSON valide : {\"questions\": [{\"question\": \"en une phrase\", \"contexte\": "
                    "\"ce que tu as constaté et où, en Markdown\", \"options\": [{\"libelle\": \"court\", \"consequence\": "
                    "\"ce que ce choix implique\"}], \"recommandation\": \"le libellé de l'option que tu recommandes\", "
                    "\"pourquoi\": \"en une phrase\"}]}. La personne verra chaque question avec ses options à cocher et ta "
                    "recommandation pré-cochée ; tu reprendras ensuite là où tu t'es arrêté, avec ses réponses.")


def retour_prompt(d: Deployment, r: RetourRecette, description: str = "", branch: str = "") -> str:
    """Brief pré-rempli de l'agent sur un retour de recette, pensé pour Claude Code dans integration-orchestrator.

    Contexte et contenu du retour balisés, démarche tirée de kb/anatomie-orchestrator et des patterns
    correctif-au-niveau-logiciel / requete-client-doublon-logiciel, contrat en cinq lignes, compte rendu attendu.
    La personne qui lance l'agent n'a qu'à relire, et à compléter <precisions> si besoin.
    """
    software = r.software or d.software
    branch = branch or retour_branch(d, r)
    context = [
        f"Client : {d.client} (slug Jarvis : {d.slug}) · logiciel du retour : {software} · logiciel(s) du client : {d.software}",
        f"Retour de recette : {r.id} · statut Notion : {r.status} · type de données : {r.data_type or 'non précisé'}"
        + (f" · type de retour : {r.type_retour}" if r.type_retour else ""),
        f"Ressource orchestrator : {r.resource}" if r.resource
        else f"Ressource orchestrator : à identifier à partir du type de données « {r.data_type or '?'} »",
    ]
    if r.due:
        context.append(f"Deadline : {r.due.strftime('%d/%m/%Y')}" + (f" · déploiement le {d.go_live.strftime('%d/%m/%Y')}" if d.go_live else ""))
    if r.notion_url:
        context.append(f"Page Notion du retour : {r.notion_url}")

    tags = {"Ligne du cahier de recette": "ligne_cahier", "Type de retour": None, "Commentaire client": "commentaire_client",
            "Exemple salarié / adhérent": "exemple", "Analyse padoa": "analyse_padoa", "Solutions possibles": "solutions_possibles",
            "Discussion INTE/OPS": "discussion_inte_ops", "Échanges / suivi": "echanges_suivi"}
    content = [_tag(tags[label], text) for label, text in r.content if tags.get(label)]
    if not content:
        content = [_tag("description", f"{TO_FILL} : ce retour n'a pas de contenu dans Notion. Décris l'écart constaté, "
                                       "l'attendu et un exemple (identifiant ou cas), puis retire cette consigne.")]

    parts = [
        "Tu corriges un retour de recette d'une reprise de données Padoa, dans le dépôt integration-orchestrator. "
        "Le client a constaté un écart entre ses données d'origine et ce qui a été injecté dans Padoa. "
        "Lis tout le brief avant d'agir.",
        _tag("contexte", "\n".join(context)),
        _tag("retour", "\n".join(content)),
        _tag("precisions", description.strip() or "(rien à ajouter)"),
        _tag("demarche", "\n".join([
            "1. Reformule en deux lignes l'écart : ce qui est attendu, ce qui est constaté. Si le retour ne permet pas de le dire, "
            "arrête-toi et pose tes questions au lieu de deviner (voir <compte_rendu>).",
            "2. Trouve les fichiers qui interviennent pour ce client et cette ressource à chaque étape (extract SQL, mapping, settings, "
            "composant, transform, tests). Le code existe à deux niveaux : logiciel (`src/extract/softwares/<logiciel>/`, "
            "`src/mappings/software/<logiciel>/`, `src/lib/steps/transform/software/<logiciel>/`) et client en surcharge "
            "(`src/extract/customers/<client>/`, `src/lib/components/<logiciel ou version>/<client>/`). La clé du client et de sa "
            "version de logiciel sont dans `src/shared/constants/customers.py`.",
            "3. Avant de modifier une requête logiciel, vérifie qu'aucun client n'en a une copie : "
            "`git ls-files 'src/extract/customers/*/queries/<chemin relatif>.sql'`. Toutes les copies sont à traiter ensemble.",
            "4. Choisis le niveau du correctif : client si le problème est propre à ce client, logiciel s'il vient du logiciel "
            "(liste alors les autres clients concernés). Ne modifie `clean`, `compare` ou `load` que si c'est indispensable : "
            "ces étapes sont communes à tous les clients.",
            "5. Corrige au plus petit endroit, puis ajoute ou adapte un test qui échoue avant le correctif et passe après, "
            "avec des valeurs fictives.",
        ])),
        _tag("contrat", "\n".join([
            "- Entrée : ce brief, le code du client et de son logiciel dans integration-orchestrator, à jour de main.",
            f"- Sortie : un correctif sur la branche `{branch}` et une PR intitulée `[FIX]({d.slug}) <résumé>` "
            "(scope = le logiciel si le correctif est au niveau logiciel).",
            "- Validation : `uv run pytest tests/src/lib/steps/extract tests/src/lib/components/<logiciel>` vert, "
            "plus les tests que tu as ajoutés ; cite la commande et son résultat.",
            "- Limites : ne lis pas les logs des DAGs Airflow ; ne pousse pas sur main et ne force pas de push ; aucune donnée client "
            "(matricule, nom, exemple du retour) dans le code, les tests, les commits ou la PR ; pas de modification hors du périmètre du retour.",
            "- Résultat : la PR ouverte, ou un rapport qui dit précisément ce qui manque pour corriger.",
        ])),
        _tag("compte_rendu", "Termine par : la cause (fichier:ligne), le correctif et son niveau (client ou logiciel), les tests "
                             "(commande et résultat), le lien de la PR, et ce qu'il faudra vérifier en recette. "
                             "Si tu t'arrêtes sur des questions (retour trop flou, choix métier), ne modifie rien, n'ouvre pas de PR et "
                             "écris d'abord en Markdown ce que tu as compris de l'écart et ce que tu as vérifié (fichiers, requêtes, "
                             "fichier:ligne, sans donnée client), sans lister tes questions. " + QUESTIONS_FORMAT),
    ]
    return "\n\n".join(parts)


def demande_branch(x: Demande, runs: list[AgentRun] = ()) -> str:
    """Branche d'un agent sur une demande BAU, sur le modèle de retour_branch : celle du dernier agent lancé sur cette
    demande, sinon bau-<client lié s'il n'y en a qu'un>-<premiers mots de l'intitulé>, chiffres retirés ; la référence de
    la demande ne s'ajoute que si le nom ne dit rien ou qu'une autre branche d'agent le porte déjà."""
    subject = f"demande {x.ref}"
    if (previous := next((run for run in runs if run.slug == BAU_KEY and run.subject == subject), None)):
        return previous.branch
    client = x.clients[0].split(".")[0] if len(x.clients) == 1 else ""
    branch = _topic_branch(("bau", client), x.title)
    taken = {run.branch for run in runs if (run.slug, run.subject) != (BAU_KEY, subject)}
    if branch == agent_branch("bau", client) or branch in taken:
        branch = agent_branch(branch, x.ref)
    return branch


def demande_prompt(x: Demande, description: str = "", branch: str = "") -> str:
    """Brief pré-rempli de l'agent sur une demande BAU, sur le modèle de retour_prompt. La synchro ne lit pas le corps de
    la page Notion : sans descriptif, le brief garde TO_FILL et la personne y colle le détail de la demande."""
    branch = branch or demande_branch(x)
    context = [
        f"Demande BAU : {x.title}",
        f"Référence Jarvis : {x.ref} · statut Notion : {x.status}" + (f" · priorité : {x.priority}" if x.priority else ""),
        f"Client(s) lié(s) : {', '.join(x.clients)}" if x.clients else "Client lié : aucun dans Notion (à identifier d'après la demande, ou demande transverse)",
        f"Ressource(s) orchestrator : {', '.join(x.resources)}" if x.resources else "Ressource orchestrator : à identifier d'après la demande",
    ]
    if x.due:
        context.append(f"Échéance : {x.due.strftime('%d/%m/%Y')}")
    if x.notion_url:
        context.append(f"Page Notion de la demande (tu n'y as pas accès : sa description est recopiée ci-dessous) : {x.notion_url}")
    detail = description.strip() or (f"{TO_FILL} : la page Notion de cette demande n'a pas de description, ou Jarvis ne l'a pas encore "
                                     "lue. Colle ici le détail de la demande (ce qui est demandé, l'attendu, un exemple ou un cas), "
                                     "puis retire cette consigne.")
    parts = [
        "Tu traites une demande BAU de l'équipe intégration de Padoa (correctif ou évolution sur la reprise de données d'un client), "
        "dans le dépôt integration-orchestrator. Lis tout le brief avant d'agir.",
        _tag("contexte", "\n".join(context)),
        _tag("demande", detail),
        _tag("demarche", "\n".join([
            "1. Reformule en deux lignes ce qui est demandé et ce qui existe aujourd'hui. Si la demande ne permet pas de le dire, "
            "arrête-toi et pose tes questions au lieu de deviner (voir <compte_rendu>).",
            "2. Trouve les fichiers qui interviennent pour le client et la ressource concernés à chaque étape (extract SQL, mapping, "
            "settings, composant, transform, tests). Le code existe à deux niveaux : logiciel (`src/extract/softwares/<logiciel>/`, "
            "`src/mappings/software/<logiciel>/`, `src/lib/steps/transform/software/<logiciel>/`) et client en surcharge "
            "(`src/extract/customers/<client>/`, `src/lib/components/<logiciel ou version>/<client>/`). La clé du client et de sa "
            "version de logiciel sont dans `src/shared/constants/customers.py`.",
            "3. Avant de modifier une requête logiciel, vérifie qu'aucun client n'en a une copie : "
            "`git ls-files 'src/extract/customers/*/queries/<chemin relatif>.sql'`. Toutes les copies sont à traiter ensemble.",
            "4. Choisis le niveau du changement : client s'il est propre à un client, logiciel s'il vient du logiciel "
            "(liste alors les autres clients concernés). Ne modifie `clean`, `compare` ou `load` que si c'est indispensable : "
            "ces étapes sont communes à tous les clients.",
            "5. Fais le plus petit changement qui répond à la demande, puis ajoute ou adapte un test qui échoue avant et passe après, "
            "avec des valeurs fictives.",
        ])),
        _tag("contrat", "\n".join([
            "- Entrée : ce brief, le code du client et de son logiciel dans integration-orchestrator, à jour de main.",
            f"- Sortie : un changement sur la branche `{branch}` et une PR intitulée `[FIX](<scope>) <résumé>` pour un correctif ou "
            "`[FEAT](<scope>) <résumé>` pour une évolution (scope = le client concerné, ou le logiciel si le changement est au niveau logiciel).",
            "- Validation : `uv run pytest tests/src/lib/steps/extract tests/src/lib/components/<logiciel>` vert, "
            "plus les tests que tu as ajoutés ; cite la commande et son résultat.",
            "- Limites : ne lis pas les logs des DAGs Airflow ; ne pousse pas sur main et ne force pas de push ; aucune donnée client "
            "(matricule, nom, exemple de la demande) dans le code, les tests, les commits ou la PR ; pas de modification hors du périmètre de la demande.",
            "- Résultat : la PR ouverte, ou un rapport qui dit précisément ce qui manque pour traiter la demande.",
        ])),
        _tag("compte_rendu", "Termine par : ce qui a été changé et où (fichier:ligne), son niveau (client ou logiciel), les tests "
                             "(commande et résultat), le lien de la PR, et ce qu'il faudra vérifier ensuite. "
                             "Si tu t'arrêtes sur des questions (demande trop floue, choix métier), ne modifie rien, n'ouvre pas de PR et "
                             "écris d'abord en Markdown ce que tu as compris de la demande et ce que tu as vérifié (fichiers, requêtes, "
                             "fichier:ligne, sans donnée client), sans lister tes questions. " + QUESTIONS_FORMAT),
    ]
    return "\n\n".join(parts)


def free_subject(text: str) -> str:
    """Sujet d'un agent lancé sur un texte libre : sa première ligne, raccourcie."""
    line = " ".join(next((line for line in text.splitlines() if line.strip()), "").split())
    return line if len(line) <= SUBJECT_MAX else line[:SUBJECT_MAX - 1].rstrip() + "…"


class ClaudeRunner:
    """Agents Claude, lancés pour de vrai (claude -p). L'historique survit aux redémarrages de Jarvis."""

    def __init__(self, orchestrator_dir: Path, state_dir: Path, notifications=None,
                 worktrees_dir: Path | None = None, claude_bin: str = "claude", add_dirs: tuple[Path, ...] = (),
                 allowed_tools: tuple[str, ...] = DEFAULT_TOOLS, permission_mode: str = "acceptEdits",
                 timeout_min: int = 90, max_running: int = 2, model: str = "", fallback_model: str = "", effort: str = "",
                 max_turns: int = 0, max_budget_usd: int = 0, archive_days: int = ARCHIVE_DAYS, log_days: int = LOG_DAYS):
        self.orchestrator_dir = orchestrator_dir
        self.notifications = notifications  # NotificationStore : « agent terminé »
        self.on_launch = None  # appelé avec l'agent qui vient d'être lancé (booster InteCG : sources/intecg.py)
        self.state_dir = state_dir
        self.state_file = state_dir / "agents.json"
        self.archive_file = state_dir / "agents-archive.json"  # lu seulement à la demande (page des archives, bilan)
        self.kept_file = state_dir / "autorisations.json"  # ce qui reste permis aux discussions ouvertes par Jarvis, par sorte (kept)
        self.archive_days, self.log_days = archive_days, log_days
        self._tidied: datetime | None = None
        self.worktrees_dir = worktrees_dir or orchestrator_dir / ".claude" / "worktrees" / "jarvis"  # ignoré par git
        self.claude_bin = claude_bin
        self.add_dirs = add_dirs
        self.allowed_tools = allowed_tools
        self.permission_mode = permission_mode
        self.timeout = timeout_min * 60
        self.max_running = max_running
        self.model = model
        self.fallback_model = fallback_model
        self.effort = effort
        self.max_turns = max_turns
        self.max_budget_usd = max_budget_usd
        self._lock = threading.RLock()  # runs et agents.json : threads des agents et requêtes
        self.search_home: Path | None = None  # où chercher les dossiers de travail des discussions ; None : le dossier personnel
        self._folders: tuple[float, list[Path]] | None = None
        self._procs: dict[int, subprocess.Popen] = {}
        self._threads: dict[int, threading.Thread] = {}
        self._stopped: set[int] = set()  # arrêt demandé par « Arrêter » pendant le passage en cours
        self._closing: set[int] | None = None  # Jarvis s'arrête : les agents qu'il coupe (shutdown) ; None : il tourne
        self.on_end = None  # appelé avec l'agent à la fin de chacun de ses passages (réparation d'un DAG : main._agent_ended)
        self.on_resume = None  # appelé avec l'agent juste avant qu'il reparte sur la même fiche (main._agent_resumed)
        self.runs: list[AgentRun] = self._load()

    @staticmethod
    def _env_options() -> dict:
        """Réglages JARVIS_AGENT_*, CLAUDE_BIN, JARVIS_WORKTREES_DIR : seules les variables renseignées remplacent
        les valeurs par défaut de __init__."""
        env = os.environ.get
        kw = {
            "worktrees_dir": env("JARVIS_WORKTREES_DIR") and Path(env("JARVIS_WORKTREES_DIR")).expanduser(),
            "claude_bin": env("CLAUDE_BIN"),
            "add_dirs": tuple(Path(p).expanduser() for p in env("JARVIS_AGENT_ADD_DIRS", "").split(":") if p.strip()),
            "allowed_tools": tuple(t.strip() for t in env("JARVIS_AGENT_ALLOWED_TOOLS", "").split(";") if t.strip()),
            "permission_mode": env("JARVIS_AGENT_PERMISSION_MODE"),
            "timeout_min": env("JARVIS_AGENT_TIMEOUT_MIN") and int(env("JARVIS_AGENT_TIMEOUT_MIN")),
            "max_running": env("JARVIS_AGENT_MAX") and int(env("JARVIS_AGENT_MAX")),
            "model": env("JARVIS_AGENT_MODEL"),
            "fallback_model": env("JARVIS_AGENT_FALLBACK_MODEL"),
            "effort": env("JARVIS_AGENT_EFFORT"),
            "max_turns": env("JARVIS_AGENT_MAX_TURNS") and int(env("JARVIS_AGENT_MAX_TURNS")),
            "max_budget_usd": env("JARVIS_AGENT_MAX_BUDGET_USD") and int(env("JARVIS_AGENT_MAX_BUDGET_USD")),
            "archive_days": env("JARVIS_AGENT_ARCHIVE_DAYS") and int(env("JARVIS_AGENT_ARCHIVE_DAYS")),
            "log_days": env("JARVIS_AGENT_LOG_DAYS") and int(env("JARVIS_AGENT_LOG_DAYS")),
        }
        return {k: v for k, v in kw.items() if v}

    @classmethod
    def from_env(cls, orchestrator_dir: Path, notifications, state_dir: Path) -> "ClaudeRunner":
        return cls(orchestrator_dir, state_dir, notifications, **cls._env_options())

    def reconfigure(self) -> None:
        """Réglages relus (page Réglages) : appliqués aux prochains agents ; historique et agents en cours gardés.
        Une variable vidée reprend la valeur par défaut de __init__."""
        defaults = {k: v.default for k, v in inspect.signature(ClaudeRunner.__init__).parameters.items()}
        options = {**{k: defaults[k] for k in ("claude_bin", "add_dirs", "allowed_tools", "permission_mode", "timeout_min",
                                               "max_running", "model", "fallback_model", "effort", "max_turns", "max_budget_usd",
                                               "archive_days", "log_days")}, **self._env_options()}
        with self._lock:
            self.worktrees_dir = options.get("worktrees_dir") or self.orchestrator_dir / ".claude" / "worktrees" / "jarvis"
            self.timeout = options.pop("timeout_min") * 60
            options.pop("worktrees_dir", None)
            for key, value in options.items():
                setattr(self, key, value)

    # --- historique -------------------------------------------------------------------------------------------
    def _load(self, path: Path | None = None) -> list[AgentRun]:
        path = path or self.state_file
        if not path.is_file():
            return []
        try:
            items = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            items = None
        if not isinstance(items, list):  # abîmé, ou du JSON qui n'est pas l'historique : mis de côté, Jarvis démarre quand même
            path.replace(aside(path))
            return []
        runs, corrected, unreadable = [], False, False
        for item in items:
            try:
                run = self._read_run(item)
            except (AttributeError, KeyError, TypeError, ValueError):  # une fiche abîmée ne fait pas perdre les autres
                unreadable = True
                continue
            if run.status == "terminé":  # agents finis avant l'état « question en attente »
                run.status = final_status(run)
            if run.running:  # le process est parti avec l'ancienne exécution de Jarvis
                left = self._end_orphan(run)
                run.status, run.ended_at = "interrompu", run.ended_at or self._last_sign(run)
                self._drop_asks(run)  # une autorisation qu'il attendait encore : refusée (permission_hook.py)
                run.summary = " ".join(filter(None, (run.summary or "Jarvis a redémarré pendant que l'agent travaillait.", left)))
            if run.pr_url and not run.pr_checked and self.log_path(run).is_file():  # notée avant 0.17.0 : un lien seulement lu passait pour sa PR
                run.pr_url, run.pr_checked = find_pr(self.log_path(run).read_text(encoding="utf-8", errors="replace")), True
                corrected = True
            runs.append(run)
        if unreadable:  # l'original est gardé à côté, puis le fichier réécrit sans elles : une seule copie, pas une par lecture
            shutil.copy2(path, aside(path))
            corrected = True
        if corrected:  # une fois pour toutes : les journaux ne sont pas relus à chaque chargement
            write_json(path, [asdict(r) for r in runs], default=datetime.isoformat)
        return runs

    @staticmethod
    def _read_run(item: dict) -> AgentRun:
        """Une fiche telle que _save l'a écrite ; une erreur (champ absent, date illisible) si elle est abîmée."""
        for key in ("started_at", "ended_at", "passage_started_at", "archived_at", "pid_at"):  # écrites en ISO par _save
            item[key] = datetime.fromisoformat(item[key]) if item.get(key) else None
        for passage in item.get("passages") or []:
            for key in ("started_at", "ended_at"):
                passage[key] = datetime.fromisoformat(passage[key]) if passage.get(key) else None
        run = AgentRun(**{k: v for k, v in item.items() if k in AgentRun.__dataclass_fields__})
        if not isinstance(run.id, int) or not run.started_at:
            raise ValueError("fiche sans numéro ni date")
        return run

    def _last_sign(self, run: AgentRun) -> datetime:
        """Fin d'un agent coupé avec Jarvis : la dernière écriture de son journal, pas l'heure du redémarrage (le lendemain,
        parfois : sa durée et le bilan compteraient la nuit)."""
        begun, log = run.passage_started_at or run.started_at, self.log_path(run)
        return max(begun, datetime.fromtimestamp(log.stat().st_mtime)) if log.is_file() else begun

    def _end_orphan(self, run: AgentRun) -> str:
        """Arrête le claude d'un agent que Jarvis n'a pas pu couper en s'arrêtant (tué net, planté) : sinon une relance en
        mettrait un second dans le même dossier. Un numéro de process peut avoir été repris par un autre programme : on
        n'arrête que s'il est chef du groupe créé par _work, lancé à l'heure notée, sous le nom de claude, et sans Jarvis
        vivant derrière lui. Renvoie ce qu'il faut dire sur la fiche ("" : rien)."""
        pid, run.pid = run.pid, None
        if not pid or gone(pid):
            return ""
        doubt = (f"Un process {pid} tourne peut-être encore pour lui ; Jarvis n'en est pas sûr et ne l'a pas arrêté. "
                 f"Regarde-le avant de relancer : ps -fp {pid}")
        if not (found := process_of(pid)):
            return "" if gone(pid) else doubt
        parent, group, started, command = found
        if parent == run.jarvis_pid != os.getpid():
            return f"Un autre Jarvis encore ouvert (process {parent}) le fait travailler : Jarvis ne l'a pas arrêté."
        same_time = bool(run.pid_at) and abs(started - run.pid_at) <= SAME_START
        named = "claude" in command.lower() or Path(self.claude_bin).name in command
        if not (same_time and named and group == pid):
            return doubt if same_time or named else ""  # ni l'heure ni le nom : un autre programme a repris le numéro
        try:
            os.kill(pid, signal.SIGINT)
        except OSError:  # parti entre-temps
            return ""
        end = time.monotonic() + CLOSE_WAIT
        while not gone(pid) and time.monotonic() < end:
            time.sleep(0.05)
        signal_group(pid, signal.SIGKILL)  # lui s'il n'a pas obéi, et ce qu'il a laissé
        return "Son process, resté seul, a été arrêté."

    def _save(self) -> None:
        with self._lock:
            write_json(self.state_file, [asdict(r) for r in self.runs], default=datetime.isoformat)

    def get(self, run_id: int) -> AgentRun | None:
        return next((r for r in self.runs if r.id == run_id), None)

    # --- archives et rangement --------------------------------------------------------------------------------
    def archived(self) -> list[AgentRun]:
        """Agents archivés, le plus récemment archivé d'abord : relus du fichier à chaque appel, jamais gardés en mémoire."""
        with self._lock:
            return self._load(self.archive_file)

    def _save_archive(self, runs: list[AgentRun]) -> None:
        write_json(self.archive_file, [asdict(r) for r in runs], default=datetime.isoformat)

    def find(self, run_id: int) -> AgentRun | None:
        """Agent suivi ou archivé (page d'un agent, lien ancien)."""
        return self.get(run_id) or next((r for r in self.archived() if r.id == run_id), None)

    @staticmethod
    def archivable(run: AgentRun) -> bool:
        """Un agent qui travaille ou attend ta réponse reste sous les yeux."""
        return not run.archived_at and not run.running and run.status != WAITING

    def archive(self, run_id: int, now: datetime | None = None) -> ActionResult:
        """Range un agent fini dans les archives et retire son worktree s'il est propre (la branche, elle, reste)."""
        with self._lock:
            run = self.get(run_id)
            if not run:
                return ActionResult(False, f"Agent #{run_id} inconnu ou déjà archivé.", False)
            if not self.archivable(run):
                return ActionResult(False, f"L'agent #{run_id} travaille ou attend ta réponse : arrête-le ou réponds d'abord.", False)
            run.archived_at, run.rank = now or datetime.now(), None
            self.runs.remove(run)
            self._save_archive([run, *self.archived()])
            self._save()
        kept = self._drop_worktree(run)
        return ActionResult(True, f"Agent #{run_id} archivé." + (f" Worktree gardé : {kept}" if kept else ""), False, str(run_id))

    def unarchive(self, run_id: int) -> ActionResult:
        with self._lock:
            archive = self.archived()
            run = next((r for r in archive if r.id == run_id), None)
            if not run:
                return ActionResult(False, f"L'agent #{run_id} n'est pas dans les archives.", False)
            if self.get(run_id):  # un numéro archivé a pu resservir (il ne le peut plus, _launch) : deux fiches suivies seraient confondues
                return ActionResult(False, f"Un autre agent suivi porte déjà le numéro {run_id} : archive-le d'abord.", False)
            archive.remove(run)
            run.archived_at = None
            self.runs.append(run)
            self.runs.sort(key=lambda r: r.id, reverse=True)  # même ordre qu'au lancement : le plus récent d'abord
            self._save_archive(archive)
            self._save()
        return ActionResult(True, f"Agent #{run_id} ressorti des archives.", False, str(run_id))

    def _edit(self, run_id: int, change) -> AgentRun | None:
        """Change une fiche, suivie ou archivée, et l'enregistre là où elle est."""
        with self._lock:
            if (run := self.get(run_id)):
                change(run)
                self._save()
                return run
            archive = self.archived()
            if (run := next((r for r in archive if r.id == run_id), None)):
                change(run)
                self._save_archive(archive)
            return run

    def rename(self, run_id: int, title: str) -> AgentRun | None:
        """Nom choisi pour l'agent ; vide : il reprend son sujet."""
        title = clean_title(title)
        return self._edit(run_id, lambda run: setattr(run, "title", title))

    def file(self, run_id: int, folder: str) -> AgentRun | None:
        """Range une session dans un dossier du volet de la page Claude (créé en le nommant) ; vide : elle en sort."""
        folder = clean_title(folder)[:FOLDER_MAX]
        return self._edit(run_id, lambda run: setattr(run, "folder", folder))

    def toggle_pin(self, run_id: int) -> AgentRun | None:
        return self._edit(run_id, lambda run: setattr(run, "pinned", not run.pinned))

    def reorder(self, ids: list[int]) -> None:
        """Ordre choisi dans une colonne du schéma : chaque agent cité prend sa place."""
        with self._lock:
            for rank, run_id in enumerate(ids):
                if (run := self.get(run_id)):
                    run.rank = rank
            self._save()

    def _drop_worktree(self, run: AgentRun) -> str:
        """Retire le worktree d'un agent archivé, sauf si un agent suivi travaille sur la même branche ou s'il reste des
        modifications non commitées (git refuse sans --force : on garde). Renvoie la raison quand il est gardé."""
        path = Path(run.worktree) if run.worktree else None
        if run.chat or not path or not path.is_dir() or any(r.branch == run.branch for r in self.runs):  # discussion : c'est le clone
            return ""
        done = self._git("worktree", "remove", str(path), check=False)
        return "" if done.returncode == 0 else (done.stderr or done.stdout).strip()[:200]

    def tidy(self, now: datetime | None = None, force: bool = False) -> None:
        """Rangement, une fois par jour au plus : agents finis depuis plus de archive_days jours archivés (worktree retiré),
        journaux de plus de log_days jours effacés (la fiche garde compte rendu, coût, tokens et PR)."""
        now = now or datetime.now()
        if not force and self._tidied and now - self._tidied < TIDY_EVERY:
            return
        self._tidied = now
        for run in [r for r in self.runs if self.archivable(r) and not r.pinned and r.ended_at
                    and now - r.ended_at > timedelta(days=self.archive_days)]:  # un agent épinglé reste
            self.archive(run.id, now)
        with self._lock:
            archive = self.archived()
            changed = False
            old = lambda r: not r.running and r.ended_at and now - r.ended_at > timedelta(days=self.log_days)  # noqa: E731
            kept = {r.id for r in [*self.runs, *archive] if not old(r)}  # deux fiches au même numéro ont le même journal : gardé pour la récente
            for run in [*self.runs, *archive]:
                if run.log_removed or not old(run) or run.id in kept:
                    continue
                self.log_path(run).unlink(missing_ok=True)
                run.log_removed = changed = True
            if changed:
                self._save_archive(archive)
                self._save()

    def log_path(self, run: AgentRun) -> Path:
        return self.state_dir / f"{run.id}.jsonl"

    def refresh_context(self, run: AgentRun) -> None:
        """Agent en cours : relit dans son journal où en est son contexte (à la fin, _work l'enregistre)."""
        log = self.log_path(run)
        if run.running and not run.simulated and log.is_file():
            read_context(run, log.read_text(encoding="utf-8", errors="replace"))

    def log(self, run: AgentRun) -> list[tuple[str, str]]:
        return read_log(self.log_path(run))

    # --- lancement --------------------------------------------------------------------------------------------
    def build_command(self, resume: str = "", chat: AgentRun | None = None) -> list[str]:
        """Le brief n'est pas dans la commande (trop long) : il part sur l'entrée standard. resume : session reprise,
        l'entrée standard porte alors la réponse aux questions de l'agent. chat : discussion ; ton message, seul, est
        l'entrée standard, le cadre passe en consigne système, et ce qui demande une autorisation t'est proposé dans la
        discussion par le hook permission_hook.py (réglage passé à ce lancement seulement, rien n'est écrit dans le clone)."""
        instruction, mode, tools = ([], chat.permission_mode or CHAT_MODE, chat.grants) if chat else (
            [RESUME_INSTRUCTION if resume else INSTRUCTION], self.permission_mode, self.allowed_tools)
        cmd = [self.claude_bin, "-p", *instruction, "--output-format", "stream-json", "--verbose", "--permission-mode", mode]
        if chat:
            hook = {"type": "command", "command": f"{shlex.quote(sys.executable)} {shlex.quote(str(PERMISSION_HOOK))}", "timeout": ASK_TIMEOUT}
            cmd += ["--append-system-prompt", chat_frame(self.workplace(chat)), "--settings", json.dumps({"hooks": {"PermissionRequest": [{"matcher": "", "hooks": [hook]}]}})]
        if resume:
            cmd += ["--resume", resume]
        if self.model:
            cmd += ["--model", self.model]
        for option, value in (("--fallback-model", self.fallback_model), ("--effort", self.effort), ("--max-turns", self.max_turns),
                              ("--max-budget-usd", self.max_budget_usd)):
            if value:
                cmd += [option, str(value)]
        for d in self.add_dirs:
            cmd += ["--add-dir", str(d)]
        denied = [*self.log_rules(self.workplace(chat)), *chat.denied, *(BASE_DENIED if chat.about else ())] if chat else [*self.log_rules(self.worktrees_dir), *BASE_DENIED]
        cmd += ["--disallowedTools", *dict.fromkeys(denied)]
        return cmd + ["--allowedTools", *tools] if tools else cmd  # en dernier : l'option prend tous les arguments qui suivent

    def log_rules(self, place: Path) -> tuple[str, ...]:
        """Lectures interdites à un agent qui travaille dans place : les logs d'Airflow, que le clone de l'orchestrator garde
        dans logs/. Ailleurs, un sous-dossier « logs » est du code comme un autre : seuls logs/ et celui de l'orchestrator le sont."""
        home = self.orchestrator_dir.resolve()
        return LOGS_DENIED if place.resolve() == home else (LOGS_DENIED[0], f"Read(/{home}/logs/**)")

    def problem(self) -> str | None:
        """Ce qui empêche de lancer un agent (None : rien) : dit quoi régler, au lieu de faire semblant."""
        if not shutil.which(self.claude_bin):
            return f"Claude Code en ligne de commande introuvable ({self.claude_bin}) : installe-le ou renseigne CLAUDE_BIN dans Réglages."
        if not (self.orchestrator_dir / ".git").exists():
            return f"Clone de integration-orchestrator introuvable ({self.orchestrator_dir}) : renseigne ORCHESTRATOR_DIR dans Réglages."
        origin = git_origin(self.orchestrator_dir)
        if ORCHESTRATOR_REPO not in origin:  # un autre dépôt (Jarvis lui-même, vu sur la VM)
            return (f"{self.orchestrator_dir.resolve()} n'est pas un clone de integration-orchestrator (origin : {origin or 'aucun'}) : "
                    "renseigne ORCHESTRATOR_DIR dans Réglages, ex. /home/padoa/Dev/integration-orchestrator.")
        # Les worktrees vont dans <orchestrator>/.claude/worktrees/jarvis : un .claude à root (sudo, conteneur) les bloque.
        existing = next(p for p in (self.worktrees_dir, *self.worktrees_dir.parents) if p.exists())
        if not os.access(existing, os.W_OK):
            owned = self.orchestrator_dir / ".claude" if self.orchestrator_dir / ".claude" in (existing, *existing.parents) else existing
            user = getpass.getuser()
            return f"Jarvis ne peut pas écrire dans {existing} (worktrees des agents) : sudo chown -R {user}:{user} {owned}"
        return None

    def _launch(self, slug: str, client: str, subject: str, branch: str, prompt: str, category: str = "", **extra) -> ActionResult:
        if (problem := self.problem()):
            return ActionResult(False, problem, False)
        with self._lock:
            # archives comprises : le journal et les réparations se retrouvent par ce numéro, un ancien ne ressert jamais
            run = AgentRun(max((r.id for r in [*self.runs, *self.archived()]), default=0) + 1, slug, client, subject, branch, prompt,
                           datetime.now(), "préparation", category=category, **extra)
            if (blocked := self._blocked(run)):
                return ActionResult(False, blocked, False)
            self.runs.insert(0, run)
        self._save()
        self._start(run)
        if self.on_launch:
            try:
                self.on_launch(run)
            except Exception:  # noqa: BLE001 : l'agent est parti, la suite ne doit pas faire croire à un échec
                logging.getLogger("uvicorn.error").exception("Suite du lancement d'un agent en échec")
        where = f"lancé sur {subject}, branche {branch}. Suivi dans Agents." if branch else "ouvert en discussion."
        return ActionResult(True, f"Agent #{run.id} {where}", False, str(run.id))

    def _full(self) -> bool:
        """Limite d'agents en cours atteinte. Les discussions n'y comptent pas : elles avancent à ton rythme, et une
        discussion qui attend ton autorisation ne doit pas empêcher de lancer un agent."""
        return sum(r.running and not r.chat for r in self.runs) >= self.max_running

    def _blocked(self, run: AgentRun) -> str:
        """Ce qui empêche ce passage de partir ("" : rien) : un autre agent sur sa branche, ou la limite d'agents. Une
        discussion n'a ni branche à se réserver ni limite."""
        if run.chat:
            return ""
        if any(r.running and r.branch == run.branch for r in self.runs if r is not run):
            return f"Un agent travaille déjà sur la branche {run.branch} : attends sa fin ou arrête-le (Agents)."
        return f"Déjà {self.max_running} agent(s) en cours : attends qu'un se termine." if self._full() else ""

    def workplace(self, run: AgentRun) -> Path:
        """Dossier où tourne le process : pour une discussion, le dossier choisi (le clone de l'orchestrator par défaut),
        sinon le worktree de la branche."""
        if run.chat:
            return Path(run.workdir) if run.workdir else self.orchestrator_dir
        return self.worktree_of(run.branch)

    def folders(self) -> list[Path]:
        """Dossiers où une discussion peut tourner : le clone de l'orchestrator d'abord, puis les autres clones git trouvés
        sous le dossier personnel (git_repos), par nom. Recherchés au plus toutes les FOLDERS_TTL secondes."""
        now = time.monotonic()
        if not self._folders or now - self._folders[0] > FOLDERS_TTL:
            home = self.orchestrator_dir.resolve()
            others = sorted((f for f in git_repos(self.search_home) if f.resolve() != home), key=lambda f: (f.name.casefold(), str(f)))
            self._folders = (now, [self.orchestrator_dir, *others])
        return self._folders[1]

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(self.orchestrator_dir), *args], capture_output=True, text=True, timeout=300, check=check)

    def worktree_of(self, branch: str) -> Path:
        return self.worktrees_dir / branch

    def prepare_worktree(self, branch: str) -> Path:
        """Worktree de l'agent depuis origin/main ; relancé sur la même branche, il reprend le worktree existant."""
        path = self.worktree_of(branch)
        if path.is_dir():
            if not (path / ".git").exists():
                raise RuntimeError(f"{path} existe mais n'est pas un worktree git : supprime-le, puis relance.")
            return path
        self.worktrees_dir.mkdir(parents=True, exist_ok=True)
        self._git("worktree", "remove", "--force", str(path), check=False)  # dossier supprimé à la main : git le croit encore là et refuserait
        self._git("fetch", "origin", "main")
        if self._git("show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
            self._git("worktree", "add", str(path), branch)
        else:
            self._git("worktree", "add", "-b", branch, str(path), "origin/main")
        return path

    def _start(self, run: AgentRun) -> None:
        self._threads = {n: t for n, t in self._threads.items() if t.is_alive()}
        self._threads[run.id] = threading.Thread(target=self._work, args=(run,), name=f"agent-{run.id}", daemon=True)
        self._threads[run.id].start()

    def _env(self) -> dict[str, str]:
        """Environnement du service, sans les secrets ni les réglages venus du .env de Jarvis."""
        return child_environment()

    def _work(self, run: AgentRun) -> None:
        self._drop_asks(run)  # demande d'un tour mort (Jarvis coupé) : jamais montrée dans celui-ci
        try:
            if not run.chat:  # une discussion tourne dans le clone tel qu'il est : rien à préparer
                self.prepare_worktree(run.branch)
            run.worktree = str(self.workplace(run))
        except Exception as e:  # noqa: BLE001 : tout échec doit finir en notification, pas en thread mort
            cause = (e.stderr or e.stdout or "").strip()[-400:] if isinstance(e, subprocess.CalledProcessError) else str(e)
            run.summary = f"Worktree impossible : {cause}"
            return self.finished(run, "arrêté" if run.id in self._stopped else "échec")
        run.status = "en cours"
        self._save()
        log = self.log_path(run)
        timed_out = early = False
        try:
            with log.open("a" if run.passages else "w", encoding="utf-8") as out:
                env = {**self._env(), who_asks.MARK: str(run.id), **({permission_hook.FOLDER_ENV: str(self.asks_dir(run))} if run.chat else {})}
                with self._lock:  # « Arrêter » ou l'arrêt de Jarvis pendant la préparation : vu ici, ou il trouve le process
                    if self._closing is not None:
                        return  # reste « en cours » dans le fichier : le Jarvis suivant le dit interrompu
                    early = run.id in self._stopped
                    if not early:  # son propre groupe de process : l'arrêter emporte ce qu'il a lancé (tests, serveurs…)
                        proc = subprocess.Popen(self.build_command(run.resume, run if run.chat else None), cwd=run.worktree, stdin=subprocess.PIPE,
                                                stdout=out, stderr=subprocess.STDOUT, text=True, env=env, start_new_session=True)
                        self._procs[run.id] = proc
                        run.pid, run.pid_at, run.jarvis_pid = proc.pid, datetime.now(), os.getpid()
                if early:
                    run.summary = "Arrêté avant d'avoir commencé."
                    return self.finished(run, "arrêté")
                self._save()
                try:
                    proc.stdin.write(run.stdin or run.prompt)
                    proc.stdin.close()
                except BrokenPipeError:  # claude est déjà sorti (non connecté, option refusée) : son message est au journal
                    pass
                code, timed_out = self._wait(run, proc)
        except Exception as e:  # noqa: BLE001
            if (proc := self._procs.get(run.id)) and proc.poll() is None:  # parti, mais plus suivi : jamais laissé seul
                self._interrupt(proc)
            run.summary = f"Lancement impossible : {e}"
            return self.finished(run, "échec")
        finally:
            self._procs.pop(run.id, None)
            self._drop_asks(run)  # demande restée sans réponse : son hook s'arrête en la voyant partir
        if self._closing and run.id in self._closing:
            return  # coupé par l'arrêt de Jarvis : reste « en cours » dans le fichier, le Jarvis suivant le dit interrompu
        try:
            status = self._read_end(run, log, code, timed_out)
        except Exception as e:  # noqa: BLE001 : une fin illisible doit finir en échec, pas en agent « en cours » pour toujours
            logging.getLogger("uvicorn.error").exception("Fin de l'agent #%s illisible", run.id)
            run.summary, status = f"Fin de l'agent illisible ({e}) : voir le journal.", "échec"
        self.finished(run, status)

    def _read_end(self, run: AgentRun, log: Path, code: int, timed_out: bool) -> str:
        """Relève dans le journal ce que le passage fini a donné (compte rendu, PR, coût, tokens, session) ; renvoie son état."""
        raw = log.read_bytes()  # lu une fois : résultat final et lien de la PR
        whole = raw.decode("utf-8", errors="replace")
        text = raw[run.log_offset:].decode("utf-8", errors="replace")  # ce passage seulement (log_offset compte des octets)
        events = list(_events(text))
        result = next((e for e in reversed(events) if e.get("type") == "result"), {})
        run.cost_usd = result.get("total_cost_usd")
        run.num_turns = result.get("num_turns")
        read_tokens(run, result)
        for name in COUNTED:  # totaux de la fiche : ce passage plus les précédents
            before = [p[name] for p in run.passages if p.get(name) is not None]
            if before:
                setattr(run, name, sum(before) + (getattr(run, name) or 0))
        read_context(run, text)
        run.summary = (result.get("result") or "").strip()
        run.pr_url, run.pr_checked = find_pr(whole), True  # une PR ouverte à un passage précédent reste celle de la fiche
        run.session_id = result.get("session_id") or run.session_id
        if run.chat and not run.session_id:  # tour arrêté avant sa fin : la session annoncée au démarrage se reprend au message suivant
            run.session_id = next((e["session_id"] for e in events if e.get("type") == "system" and e.get("session_id")), run.session_id)
        if run.id in self._stopped:
            return "arrêté"
        if timed_out:
            return "délai dépassé"
        if code == 0 and result.get("subtype", "success") == "success":
            return final_status(run)
        if run.resume and SESSION_GONE in text and not any(e.get("type") == "assistant" for e in events):
            run.session_id, run.summary = "", SESSION_LOST  # la redemander échouerait à chaque message
        run.summary = run.summary or f"Code de sortie {code} : voir le journal."
        return "échec"

    def _wait(self, run: AgentRun, proc: subprocess.Popen) -> tuple[int, bool]:
        """Attend la fin du process : (code de sortie, délai dépassé). Une discussion est regardée chaque seconde, pour
        notifier une autorisation que Claude vient de demander (tu n'es peut-être pas sur sa page)."""
        deadline, told = time.monotonic() + self.timeout, set()  # told : pas de relecture du fichier des notifications chaque seconde
        while True:
            try:
                return proc.wait(timeout=1 if run.chat else self.timeout), False
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    return self._interrupt(proc), True
            for ask in self.pending(run):
                if ask.id not in told and self.notifications:
                    self.notifications.add(f"agent:{run.id}:autorisation:{ask.id}", "agent", "warning", f"Claude demande une autorisation · {run.name}",
                                           f"Il veut {ask.title} : {(ask.target or ask.detail)[:200]}",
                                           # discussion ouverte par Jarvis au sujet d'un client : la réponse se donne sur son écran
                                           f"/deploiements/{run.about}?autorisation={run.id}" if run.about else f"/claude/{run.id}", run.client)
                told.add(ask.id)

    def asks_dir(self, run: AgentRun) -> Path:
        return self.state_dir / f"{run.id}.asks"

    def _drop_asks(self, run: AgentRun) -> None:
        """Retire les demandes d'autorisation de la discussion : un hook qui attend encore voit la sienne partir et refuse."""
        shutil.rmtree(self.asks_dir(run), ignore_errors=True)

    def pending(self, run: AgentRun) -> list[Ask]:
        """Autorisations que Claude attend dans cette discussion, la plus ancienne d'abord : les demandes déposées par
        permission_hook.py auxquelles tu n'as pas encore répondu."""
        if not run.chat or run.status != "en cours":  # en préparation : le dossier n'est pas encore vidé du tour d'avant (_work)
            return []
        found = []
        for path in self.asks_dir(run).glob(f"*{permission_hook.ASK}"):
            try:
                if path.with_suffix(permission_hook.ANSWER).exists():
                    continue
                item, at = json.loads(path.read_text(encoding="utf-8")), path.stat().st_mtime
            except (OSError, ValueError):  # demande partie entre-temps (réponse lue par le hook, discussion arrêtée)
                continue
            args = item.get("input")
            found.append((at, Ask(path.stem, str(item.get("tool") or "?"), args if isinstance(args, dict) else {}, session_grants(item.get("suggestions")))))
        return [ask for _, ask in sorted(found, key=lambda pair: pair[0])]

    def answer(self, run_id: int, ask_id: str, choice: str) -> ActionResult:
        """Ta réponse à une autorisation demandée : « oui », « toujours » (oui, et ne plus demander pour la suite de la
        discussion : accordé au process en cours, et noté sur la fiche pour les tours suivants) ou refus. Dans une discussion
        ouverte par Jarvis (AgentRun.remembers), « oui » vaut « toujours »."""
        run = self.get(run_id)
        ask = run and next((a for a in self.pending(run) if a.id == ask_id), None)  # l'identifiant vient donc d'une demande déposée
        if not ask:
            return ActionResult(False, GONE, False)
        grants = ask.grants if choice == "toujours" or (choice == "oui" and run.remembers) else []
        if choice in ("oui", "toujours"):
            decision = {"behavior": "allow", **({"updatedPermissions": grants} if grants else {})}
        else:
            decision = {"behavior": "deny", "message": DENIED}
        if grants:
            def keep(run: AgentRun) -> None:
                run.permission_mode = "acceptEdits" if ask.edits else run.permission_mode
                run.grants += [rule for rule in grant_rules(grants) if rule not in run.grants]
            self._edit(run.id, keep)
            if run.remembers:  # retenu aussi pour les prochaines discussions de cette sorte
                self._keep_for(run.category, bool(ask.edits), grant_rules(grants))
        answer = self.asks_dir(run) / f"{ask.id}{permission_hook.ANSWER}"
        write_json(answer, decision)
        if not answer.with_suffix(permission_hook.ASK).is_file() and answer.is_file():
            # demande partie avant la réponse (délai du hook, tour fini) : personne ne la lira, rien ne reste (les autres demandes, si)
            answer.unlink(missing_ok=True)
            try:
                answer.parent.rmdir()
            except OSError:
                pass
            return ActionResult(False, GONE, False)
        return ActionResult(True, "Refusé." if decision["behavior"] == "deny" else "Autorisé.", False, str(run.id))

    @staticmethod
    def _interrupt(proc: subprocess.Popen, wait: float = STOP_WAIT) -> int:
        """SIGINT, à claude seul, termine proprement le tour en cours ; sinon arrêt forcé de tout son groupe. Fini
        proprement, ce qu'il a laissé derrière lui est arrêté aussi."""
        proc.send_signal(signal.SIGINT)
        try:
            code = proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            signal_group(proc.pid, signal.SIGKILL)
            return proc.wait()
        signal_group(proc.pid, signal.SIGTERM)
        return code

    def stop(self, run_id: int) -> bool:
        """Arrête un agent ; encore en préparation (worktree, git fetch), il s'arrête avant de lancer claude (_work)."""
        with self._lock:
            proc, run = self._procs.get(run_id), self.get(run_id)
            if not proc and not (run and run.status == "préparation"):
                return False
            self._stopped.add(run_id)
        if proc:
            threading.Thread(target=self._interrupt, args=(proc,), daemon=True).start()
        return True

    def shutdown(self) -> None:
        """Arrêt de Jarvis : arrête les agents en cours, qui ont leur propre groupe de process et lui survivraient. Leur état ne
        change pas ici : le Jarvis suivant les dit interrompus et reprend ce qui en dépend, comme après une coupure. Un agent
        qui vient de finir seul a le temps d'enregistrer sa fin."""
        with self._lock:
            cut = {run_id: proc for run_id, proc in self._procs.items() if proc.poll() is None}
            self._closing = set(cut)
        ends = [threading.Thread(target=self._interrupt, args=(proc, CLOSE_WAIT), daemon=True) for proc in cut.values()]
        for t in ends:
            t.start()
        until = time.monotonic() + CLOSE_WAIT + 2
        for t in [*ends, *self._threads.values()]:
            t.join(max(0, until - time.monotonic()))

    def finished(self, run: AgentRun, status: str) -> None:
        """Fin d'un agent (summary et pr_url déjà remplis) : met à jour son état, l'enregistre et notifie. Une discussion ne
        notifie pas : sa réponse est marquée non lue (pastille du bouton Claude) ; seule une autorisation demandée notifie (_wait)."""
        run.status = status
        run.ended_at, run.pid = datetime.now(), None
        run.unread = run.chat or run.unread
        parent = self.get(run.reply_to) if run.reply_to else None
        if parent and parent.status == WAITING and run.group != KO:  # la réponse a servi : l'agent d'origine n'attend plus
            parent.status = ANSWERED
        self._save()
        if self.notifications and not run.chat:
            ok = run.group == DONE
            report = "" if ok else run.report
            body = run.pr_url or run.subject + (f" · branche {run.branch}" if run.branch else "") + (f" · {report[:200]}" if report else "")
            title = f"Agent #{run.id} {status}{' (simulé)' if run.simulated else ''} · {run.client}"
            self.notifications.add(f"agent:{run.id}:{(run.passage_started_at or run.started_at).isoformat()}", "agent", "info" if ok else "warning",
                                   title, body, f"/agents/{run.id}", run.client)
        if self.on_end:
            try:
                self.on_end(run)
            except Exception:  # noqa: BLE001 : la fin de l'agent est déjà enregistrée, la suite ne doit pas tuer son fil
                logging.getLogger(__name__).exception("suite de la fin de l'agent #%s en échec", run.id)

    def mark_read(self, run: AgentRun) -> None:
        """Réponse d'une discussion ouverte : la pastille s'en va."""
        if run.unread and not run.running:
            self._edit(run.id, lambda r: setattr(r, "unread", False))

    def launch(self, d: Deployment, resource: str) -> ActionResult:
        prompt = f"Ressource {resource} du client {d.client} (logiciel {d.software}) : lis la fiche de déploiement, code, teste, ouvre la PR."
        return self._launch(d.slug, d.client, resource, agent_branch(d.slug, resource), prompt, resource)

    def launch_retour(self, d: Deployment, r: RetourRecette, description: str = "", prompt: str = "") -> ActionResult:
        """prompt : le brief relu (et éventuellement modifié) par la personne qui lance l'agent ; sinon il est construit ici."""
        branch = self.retour_branch(d, r)
        return self._launch(d.slug, d.client, f"retour {r.id}", branch,
                            prompt.strip() or retour_prompt(d, r, description, branch), r.data_type or r.resource or "")

    def launch_demande(self, x: Demande, description: str = "", prompt: str = "") -> ActionResult:
        """Agent sur une demande BAU : même parcours qu'un retour (worktree, suivi, questions) ; son « client » est BAU."""
        branch = self.demande_branch(x)
        return self._launch(BAU_KEY, BAU_LABEL, f"demande {x.ref}", branch,
                            prompt.strip() or demande_prompt(x, description, branch), x.resources[0] if x.resources else BAU_LABEL)

    def launch_free(self, text: str, title: str = "", folder: str = "") -> ActionResult:
        """Discussion ouverte depuis Claude : ce que tu écris part tel quel à Claude Code, lancé dans le dossier choisi tel
        qu'il est, comme dans un terminal ou un éditeur. Ni worktree, ni branche (branch vide), ni PR d'office.
        title : nom donné à la discussion ; vide : les premiers mots du texte. folder : un des dossiers de folders() ;
        vide : le clone de l'orchestrator."""
        text, title = (text or "").strip(), clean_title(title)
        if not text:
            return ActionResult(False, "Écris ton message.", False)
        place = next((f for f in self.folders() if str(f) == folder), None) if folder else self.orchestrator_dir
        if place is None:  # seul un dossier de la liste : jamais un chemin quelconque reçu du formulaire
            return ActionResult(False, f"Dossier inconnu : {folder}. Choisis-en un dans la liste.", False)
        return self._launch(FREE_KEY, FREE_LABEL, free_subject(text), "", text, "discussion", title=title,
                            workdir="" if place == self.orchestrator_dir else str(place))

    def launch_about(self, text: str, title: str, about: str, category: str, tools: tuple[str, ...] = (), edits: bool = False,
                     denied: tuple[str, ...] = (), forbid: tuple[str, ...] = ()) -> ActionResult:
        """Discussion ouverte par Jarvis au sujet d'un client (about : son slug) : comme launch_free, dans le clone de
        l'orchestrator tel qu'il est, sur sa branche. tools : outils permis d'avance (ceux, en lecture, d'un connecteur) ; tout
        le reste, modifier un fichier compris, se demande dans la discussion. edits : modifier les fichiers du clone est
        permis d'avance (réparation automatique d'un DAG). denied : règles interdites, même si on les lui autorise ensuite.
        forbid : mots qui écartent une autorisation retenue d'une discussion d'avant (un « toujours » donné une fois à
        une commande risquée ne doit pas valoir pour toutes les réparations). Son compte rendu se lit sur la fiche du client."""
        kept = self.kept(category, forbid)  # ce que tu as déjà autorisé dans une discussion de cette sorte : permis d'avance
        return self._launch(FREE_KEY, FREE_LABEL, free_subject(text), "", text, category, title=clean_title(title), about=about,
                            grants=list(dict.fromkeys([*tools, *kept["rules"]])), denied=list(denied),
                            permission_mode="acceptEdits" if edits or kept["edits"] else "")

    # --- autorisations retenues d'une discussion à l'autre (discussions ouvertes par Jarvis) -------------------------
    def _all_kept(self) -> dict:
        try:
            found = json.loads(self.kept_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def kept(self, category: str, forbid: tuple[str, ...] = ()) -> dict:
        """Ce que tu as autorisé dans les discussions de cette sorte (« rapport DAG », « création DAG ») et qui reste permis
        aux suivantes : {"edits": modifier des fichiers sans redemander, "rules": règles comme pour --allowedTools}. forbid : mots
        qui écartent une règle (launch_about)."""
        found = self._all_kept().get(category)
        found = found if isinstance(found, dict) else {}
        return {"edits": bool(found.get("edits")), "rules": [r for r in found.get("rules") or [] if isinstance(r, str) and not any(word in r for word in forbid)]}

    def kept_labels(self, category: str, forbid: tuple[str, ...] = ()) -> list[str]:
        """Les mêmes, en clair, pour la carte qui ouvre ces discussions. forbid : comme au lancement."""
        kept = self.kept(category, forbid)
        return granted_labels(kept["edits"], kept["rules"])

    def _keep_for(self, category: str, edits: bool, rules: list[str]) -> None:
        with self._lock:
            everything, kept = self._all_kept(), self.kept(category)
            everything[category] = {"edits": kept["edits"] or edits, "rules": list(dict.fromkeys([*kept["rules"], *rules]))}
            write_json(self.kept_file, everything)

    def forget(self, category: str) -> None:
        """Oublie ce qui était retenu pour cette sorte de discussion : la prochaine redemande tout."""
        with self._lock:
            everything = self._all_kept()
            if everything.pop(category, None) is not None:
                write_json(self.kept_file, everything)

    def demande_branch(self, x: Demande) -> str:
        with self._lock:  # archives comprises : la branche d'un agent archivé reste, avec ses commits et sa PR
            return demande_branch(x, [*self.runs, *self.archived()])

    def retour_branch(self, d: Deployment, r: RetourRecette) -> str:
        with self._lock:
            return retour_branch(d, r, [*self.runs, *self.archived()])

    def _child(self, run_id: int, link: str) -> AgentRun | None:
        """Agent le plus récent qui pointe vers run_id par le champ link (reply_to ou relaunch_of)."""
        return next((r for r in self.runs if getattr(r, link) == run_id), None)

    def latest_on(self, branch: str) -> AgentRun | None:
        """Dernier agent lancé sur cette branche (donc sur ce retour), quel que soit son état."""
        return next((r for r in self.runs if r.branch == branch), None)

    def follow_up(self, run_id: int) -> AgentRun | None:
        """Agent relancé avec la réponse aux questions de run_id."""
        return self._child(run_id, "reply_to")

    @staticmethod
    def can_reply(run: AgentRun, follow_up: AgentRun | None) -> bool:
        """En attente de réponse, et aucune suite en cours (une suite en échec laisse répondre à nouveau)."""
        return run.status == WAITING and not (follow_up and follow_up.running)

    def relaunched(self, run_id: int) -> AgentRun | None:
        """Agent qui relance run_id après son erreur."""
        return self._child(run_id, "relaunch_of")

    def relaunch(self, run_id: int) -> ActionResult:
        """Relance d'un agent fini en erreur (échec, arrêté, délai dépassé, interrompu) : même fiche, même branche, même brief,
        nouvelle session. Le worktree existant est repris, avec ce que l'agent y avait déjà fait ; si le passage en erreur
        suivait une réponse, elle repart avec le brief."""
        run = self.get(run_id)
        if not run or run.group != KO:
            return ActionResult(False, f"L'agent #{run_id} n'est pas en erreur : rien à relancer.", False)
        if run.resume and run.reply_to:  # ancienne fiche, lancée pour reprendre la session d'un autre agent : nouvel agent
            prompt = "\n\n".join([self._brief(run), _tag("reponse", run.prompt)])
            return self._launch(run.slug, run.client, run.subject, run.branch, prompt, run.category, relaunch_of=run.id)
        last = run.passages[-1] if run.passages else {}
        answer = last.get("answer", "") if last.get("next") in PASSAGES else ""  # ta réponse, ou ton message de suite
        if run.chat and run.session_id:  # discussion : tout l'échange est dans sa session, qui reprend avec ce qu'elle venait de recevoir
            return self._resume(run, RELAUNCH, "", run.stdin or run.prompt, resume=run.session_id)
        parts = [_tag(PASSAGES[last["next"]][0], answer)] if answer else []
        if run.summary == SESSION_LOST:  # nouvelle session : elle ne sait de l'échange que ce qu'on lui en dit, et ton message perdu (stdin)
            parts = [_tag("echange_precedent", f"Ton dernier compte rendu :\n{self._last_report(run)}")] + ([_tag(PASSAGES[FOLLOW][0], run.stdin)] if run.stdin else [])
        return self._resume(run, RELAUNCH, "", "\n\n".join([run.prompt, *parts]) if parts else "", resume="")

    @staticmethod
    def _last_report(run: AgentRun) -> str:
        """Dernier compte rendu écrit par l'agent lui-même, pas par Jarvis à sa place."""
        told = (text for text in (run.summary, *(p.get("summary") for p in reversed(run.passages))) if text and text != SESSION_LOST)
        return next(told, "(aucun : tu t’es arrêté avant de l’écrire)")

    def _brief(self, run: AgentRun) -> str:
        """Brief d'origine : un ancien agent qui reprenait une session n'avait reçu que la réponse, on remonte à celui qui l'a lancée."""
        while run.resume and run.reply_to and (parent := self.get(run.reply_to)):
            run = parent
        return run.prompt

    def reply(self, run_id: int, answer: str) -> ActionResult:
        """Réponse aux questions d'un agent : la même fiche repart, sur la même branche. Si le worktree n'a pas bougé, elle reprend
        sa session Claude (--resume) et garde ce qu'elle avait lu ; sinon elle repart du brief, avec son compte rendu et la réponse."""
        run, answer = self.get(run_id), (answer or "").strip()
        previous = run and self.follow_up(run.id)  # ancienne suite (fiche à part), donc en échec : on ne reprend plus sa session
        if not run or not self.can_reply(run, previous):
            return ActionResult(False, f"L'agent #{run_id} n'attend pas de réponse.", False)
        if not answer:
            return ActionResult(False, "Écris ta réponse avant de relancer l'agent.", False)
        return self._carry_on(run, REPLY, answer, "Tu as commencé ce travail et tu t'es arrêté sur des questions. Ton compte rendu :",
                              "Reprends la mission en tenant compte de cette réponse.", fresh=bool(previous))

    @staticmethod
    def can_say(run: AgentRun) -> bool:
        """Un agent fini, quel que soit son état, reçoit un message de suite. Celui qui attend des réponses se reprend par
        ses questions (reply) ; un agent archivé se ressort d'abord."""
        return not run.running and not run.simulated and not run.archived_at and run.status != WAITING

    def say(self, run_id: int, message: str) -> ActionResult:
        """Suite donnée à un agent fini, comme dans une conversation : la même fiche repart avec ce message, sur la même
        branche. Comme pour une réponse, il reprend sa session s'il retrouve son worktree, sinon il repart du brief."""
        run, message = self.get(run_id), (message or "").strip()
        if not run or not self.can_say(run):
            why = ("attend tes réponses : réponds à ses questions sur sa page" if run and run.status == WAITING
                   else "travaille encore, ou n'est plus suivi (archivé : ressors-le d'abord)")
            return ActionResult(False, f"L'agent #{run_id} {why}.", False)
        if not message:
            return ActionResult(False, "Écris ton message avant de l'envoyer.", False)
        return self._carry_on(run, FOLLOW, message, "Tu as déjà travaillé sur cette demande. Ton dernier compte rendu :",
                              "Poursuis en tenant compte de ce message.")

    def _carry_on(self, run: AgentRun, why: str, text: str, recap: str, closing: str, fresh: bool = False) -> ActionResult:
        """Nouveau passage avec ce que tu as écrit (réponse ou message). Worktree retrouvé et session connue : la session
        Claude reprend (--resume) et ne reçoit que ton texte ; sinon (ou fresh) l'agent repart du brief, avec son compte rendu."""
        here = self.workplace(run)
        same_place = not fresh and bool(run.session_id) and run.worktree == str(here) and (here / ".git").exists()
        stdin = text if same_place else "\n\n".join([
            self._brief(run),
            _tag("echange_precedent", f"{recap}\n{self._last_report(run)}"),
            _tag(PASSAGES[why][0], text),
            closing])
        return self._resume(run, why, text, stdin, resume=run.session_id if same_place else "")

    def _resume(self, run: AgentRun, why: str, answer: str, stdin: str, resume: str) -> ActionResult:
        """Nouveau passage sur la même fiche : le passage fini est rangé dans run.passages, la fiche repart."""
        if (problem := self.problem()):
            return ActionResult(False, problem, False)
        with self._lock:
            blocked = f"L'agent #{run.id} travaille déjà : attends sa fin ou arrête-le." if run.running else self._blocked(run)
            if blocked:
                return ActionResult(False, blocked, False)
            before = {name: sum(p[name] for p in run.passages if p.get(name) is not None) for name in COUNTED}
            run.passages.append({
                "started_at": run.passage_started_at or run.started_at, "ended_at": run.ended_at, "status": run.status,
                "summary": run.summary, "next": why, "answer": answer,
                # les champs de la fiche sont des totaux : ce passage, c'est le total moins les passages d'avant
                **{name: None if getattr(run, name) is None else getattr(run, name) - before[name] for name in COUNTED}})
            log = self.log_path(run)
            run.log_offset = log.stat().st_size if log.is_file() else 0
            if log.is_file():  # repère dans le journal : la page de l'agent montre où reprend le travail
                cut = run.log_offset and not log.read_bytes().endswith(b"\n")  # dernière ligne coupée (agent tué) : le repère va à la suivante
                with log.open("a", encoding="utf-8") as out:
                    out.write(("\n" if cut else "") + json.dumps({"type": "jarvis", "kind": why, "text": answer}, ensure_ascii=False) + "\n")
            run.stdin, run.resume, run.status = stdin, resume, "préparation"
            run.passage_started_at, run.ended_at, run.summary = datetime.now(), None, ""
            run.log_removed = False  # un nouveau journal commence : le rangement l'effacera à son tour
            self._stopped.discard(run.id)  # l'arrêt demandé au passage d'avant ne vaut pas pour celui-ci
        self._save()
        if self.on_resume:
            self.on_resume(run)
        self._start(run)
        what = f"reprend avec {PASSAGES[why][1]}" if why in PASSAGES else "relancé"
        return ActionResult(True, f"Agent #{run.id} {what}{f', branche {run.branch}' if run.branch else ''}. Suivi sur sa page.", False, str(run.id))

FOLDER_MAX = 40
PINNED, RECENT = "Épinglées", (("Aujourd'hui", 0), ("Hier", 1), ("7 derniers jours", 7), ("30 derniers jours", 30))
OLDER = "Plus ancien"


@dataclass
class SessionGroup:
    """Un groupe du volet des sessions (page Claude)."""
    kind: str  # « epingle », « dossier » ou « date »
    label: str
    sessions: list[AgentRun]

    @property
    def key(self) -> str:  # ce que le navigateur retient d'un groupe replié
        return f"{self.kind}:{self.label}"


def session_folders(sessions: list[AgentRun]) -> list[str]:
    """Dossiers existants, par ordre alphabétique : un dossier existe tant qu'une session y est rangée."""
    return sorted({s.folder for s in sessions if s.folder}, key=str.casefold)


def session_groups(sessions: list[AgentRun], now: datetime | None = None) -> list[SessionGroup]:
    """Sessions du volet, comme dans une app de messagerie : les épinglées, puis tes dossiers (ordre alphabétique), puis
    le reste par date du dernier message. Dans chaque groupe, la plus récente d'abord ; une session épinglée ne figure
    que dans « Épinglées »."""
    today = (now or datetime.now()).date()
    sessions = sorted(sessions, key=lambda s: s.last_at, reverse=True)
    groups = [SessionGroup("epingle", PINNED, [s for s in sessions if s.pinned])]
    groups += [SessionGroup("dossier", folder, [s for s in sessions if not s.pinned and s.folder == folder]) for folder in session_folders(sessions)]
    dated: dict[str, list[AgentRun]] = {}
    for s in sessions:
        if not s.pinned and not s.folder:
            age = (today - s.last_at.date()).days
            dated.setdefault(next((label for label, days in RECENT if age <= days), OLDER), []).append(s)
    groups += [SessionGroup("date", label, dated[label]) for label in (*(label for label, _ in RECENT), OLDER) if label in dated]
    return [g for g in groups if g.sessions]


@dataclass
class Turn:
    """Un tour du fil d'une session (page Claude)."""
    role: str  # « toi » : ce que tu as écrit ; « claude » : un passage de l'agent ; « relance » : reparti avec le même brief
    text: str = ""  # sa réponse ; pendant le tour, le dernier texte qu'il a écrit (la réponse qui s'écrit, comme dans l'app)
    steps: list[tuple[str, str]] = field(default_factory=list)  # activité du passage, lue dans le journal (read_log)
    status: str = ""  # état du passage
    running: bool = False


def thread(run: AgentRun, lines: list[tuple[str, str]]) -> list[Turn]:
    """Fil d'un agent, comme une conversation : ta demande, puis pour chaque passage ce que l'agent a fait (lignes du
    journal, read_log) et répondu, et ce que tu lui as écrit ensuite. Le journal se découpe aux repères que Jarvis y écrit
    entre deux passages ; s'il en manque (journal effacé ou réécrit), seule l'activité du dernier passage est montrée."""
    segments: list[list[tuple[str, str]]] = [[]]
    for kind, text in lines:
        if kind in (REPLY, FOLLOW, RELAUNCH):
            segments.append([])
        elif kind != "fin":
            segments[-1].append((kind, text))
    passages = [*run.passages, {"summary": run.summary, "status": run.status}]
    aligned = len(segments) == len(passages)
    turns = [Turn("toi", run.request or run.prompt)]
    for i, p in enumerate(passages):
        last = i == len(passages) - 1
        report = report_of(p.get("summary"))
        steps = segments[i] if aligned else (segments[-1] if last else [])
        steps = [(kind, text) for kind, text in steps if not (kind == "texte" and text.strip() == report)]  # sa réponse n'est pas une action
        running = last and run.running
        if running and not report:  # pendant le tour, son dernier texte s'affiche déjà en réponse, et quitte la liste des actions
            at = next((n for n in range(len(steps) - 1, -1, -1) if steps[n][0] == "texte"), None)
            if at is not None:
                report, steps = steps[at][1].strip(), steps[:at] + steps[at + 1:]
        turns.append(Turn("claude", report, steps, p.get("status") or "", running))
        if not last:
            turns.append(Turn("toi", p["answer"]) if p.get("answer") else Turn("relance"))
    return turns


def message_of(event: dict) -> dict:
    """Message d'un événement du journal de claude -p : un objet en général, mais Claude Code écrit aussi des événements
    où « message » est un simple texte (vu avec 2.1.326 : la page de l'agent plantait en erreur 500)."""
    message = event.get("message") if isinstance(event, dict) else None
    return message if isinstance(message, dict) else {}


def _events(text: str):
    for line in text.split("\n"):  # pas splitlines : il coupe aussi sur U+2028 et U+0085, que JSON laisse tels quels dans un texte
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            yield {"type": "raw", "text": line}
            continue
        if isinstance(event, dict):
            yield event


PR_MADE = re.compile(r"\bgh\s+pr\s+create\b")
PUSHED = re.compile(r"\bgit\b[^|;&\n]*\spush\b")


def _blocks(event: dict) -> list[dict]:
    content = message_of(event).get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def find_pr(text: str) -> str:
    """La PR de l'agent, d'après son journal : la dernière qu'il a créée (réponse de `gh pr create`), sinon celle que cite son
    compte rendu s'il a poussé quelque chose. Un lien seulement lu ou cité (historique git, note, hook) n'est pas sa PR."""
    creating, made, pushed, report = set(), [], False, ""
    for e in _events(text or ""):
        if e.get("type") == "result":
            report = e["result"] if isinstance(e.get("result"), str) else ""
        for b in _blocks(e):
            if b.get("type") == "tool_use":
                args = b.get("input") if isinstance(b.get("input"), dict) else {}
                command = str(args.get("command") or "")
                pushed = pushed or bool(PUSHED.search(command))
                if PR_MADE.search(command):
                    creating.add(b.get("id"))
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in creating and not b.get("is_error"):
                made += PR_URL.findall(json.dumps(b.get("content"), ensure_ascii=False))
    cited = PR_URL.findall(report) if pushed else []
    return made[-1] if made else cited[-1] if cited else ""


def _tool_line(block: dict) -> str:
    args = block.get("input") or {}
    shown = args.get("command") or args.get("file_path") or args.get("pattern") or args.get("path") or ""
    return f"{block.get('name', '?')} {str(shown)[:300]}".strip()


def read_log(log: Path) -> list[tuple[str, str]]:
    """Journal lisible d'un agent : (« texte » | « outil » | « refus » | « fin » | « brut », contenu)."""
    lines = []
    text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    for e in _events(text):
        kind = e.get("type")
        if kind == "assistant":
            for block in message_of(e).get("content") or []:
                if block.get("type") == "text" and block.get("text", "").strip():
                    lines.append(("texte", block["text"].strip()))
                elif block.get("type") == "tool_use":
                    lines.append(("outil", _tool_line(block)))
        elif kind == "user":
            for block in message_of(e).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error"):
                    content = block.get("content")
                    text = content if isinstance(content, str) else " ".join(c.get("text", "") for c in content or [] if isinstance(c, dict))
                    lines.append(("refus", text.strip()[:400]))
        elif kind == "result":
            lines.append(("fin", f"{e.get('subtype', '')} · {e.get('num_turns', '?')} tours"))
        elif kind == "raw":
            lines.append(("brut", e["text"][:400]))
        elif kind == "jarvis":  # repère écrit par Jarvis entre deux passages de la même fiche
            lines.append((e.get("kind") or REPLY, e.get("text") or "Relancé avec le même brief."))
    return lines
