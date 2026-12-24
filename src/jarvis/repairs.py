"""Rapport des réparations d'un client : pour chaque DAG confié à un agent (dag_repair.py), d'où venait l'erreur, ce qui a
changé, et si la relance montre qu'elle a disparu.

La conclusion de l'agent est gardée ici (data/airflow/reparations.json : noms de DAG et de fichiers, phrases de l'agent, qui ne
lit que des fichiers masqués). La vérification, elle, n'est jamais notée : elle se lit à chaque affichage dans le dernier run
du même DAG parti après la réparation, lancé par Jarvis ou par la personne.
"""
from __future__ import annotations

import json
import logging
import threading
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from jarvis.dag_repair import FIXED, GIVEN_UP, OUTSIDE, QUESTION, TO_VALIDATE, TRANSIENT, outcome
from jarvis.models import DONE, IN_PROGRESS, KO, TODO
from jarvis.safe_write import write_json

log = logging.getLogger(__name__)
STOPPED = "arrêté"  # l'agent n'a pas fini
# Conclusion → (d'où vient l'erreur, ce que dit la pastille tant que le DAG n'est pas reparti, ce qu'il reste à faire).
CONCLUSIONS = {
    FIXED: ("Dans le code", "Corrigé, pas encore relancé", "Relance le DAG pour vérifier la correction."),
    TO_VALIDATE: ("Dans le code", "Correction à valider", "Vérifie sa cause avec les requêtes, puis tranche : valide la correction, ou remonte le problème dans Notion."),
    OUTSIDE: ("Pas dans le code", "Pas un problème de code", "Rien à corriger dans le code. Une fois la cause réglée, relance le DAG pour vérifier."),
    QUESTION: ("Un choix à faire", "Question pour toi", "Réponds à l'agent : s'il modifie le code, Jarvis relance le DAG ensuite."),
    TRANSIENT: ("Échec passager", "Passager, pas encore relancé", "Relance le DAG pour vérifier."),
    GIVEN_UP: ("Non trouvée", "Cause non trouvée", "Donne à l'agent ce qu'il lui manque, ou regarde le suivi du run."),
    STOPPED: ("Non trouvée", "Agent arrêté avant la fin", "Relance l'agent, ou regarde le suivi du run."),
}
KEPT = 200  # réparations gardées, tous clients confondus


@dataclass
class Repair:
    agent: int  # numéro de l'agent (AgentRun.id)
    slug: str
    dag_id: str
    padoa_env: str
    started_at: datetime
    issue: str = ""  # l'erreur de départ, telle que le suivi ou le compte rendu l'a dite
    kind: str = ""  # sa conclusion (clé de CONCLUSIONS) ; vide : il travaille
    note: str = ""  # la cause, en une phrase
    files: list[str] = field(default_factory=list)  # fichiers commités
    ended_at: datetime | None = None
    trouble: str = ""  # pourquoi Jarvis n'a pas pu relancer le DAG
    branch: str = ""  # la branche du clone à la fin de l'agent
    commits: list[str] = field(default_factory=list)  # ses commits, le plus récent d'abord
    loose: list[str] = field(default_factory=list)  # ce qu'il a modifié sans le committer
    checks: list[dict] = field(default_factory=list)  # ses vérifications SQL ({title, sql}) ; jamais leur résultat
    unneeded: str = ""  # pourquoi aucune vérification SQL n'est utile, d'après l'agent
    asked: bool = False  # Jarvis lui a demandé ses vérifications, une fois : il ne redemande pas seul
    raised_at: datetime | None = None  # remontée dans Notion : la correction n'est pas gardée
    raised_url: str = ""  # la carte où c'est écrit

    @property
    def lacks_checks(self) -> bool:
        """Une cause à vérifier, sans requête ni raison de s'en passer."""
        return self.kind in (TO_VALIDATE, OUTSIDE) and not (self.checks or self.unneeded or self.raised_at)

    @property
    def committed(self) -> bool:
        """Sa correction est entièrement commitée : elle peut partir telle quelle."""
        return bool(self.commits) and not self.loose


@dataclass(frozen=True)
class Row:
    """Une réparation et ce qu'a donné le DAG ensuite. after : le run de vérification ; still : l'erreur qu'il montre encore."""
    repair: Repair
    after: object = None
    still: str = ""

    @property
    def status(self) -> tuple[str, str]:
        """(couleur, mot)"""
        if not self.repair.ended_at:
            return IN_PROGRESS, "L'agent travaille"
        if self.raised:
            return IN_PROGRESS, "Remonté dans Notion"
        if not self.after:
            return TODO, CONCLUSIONS[self.repair.kind][1]
        if self.after.running:
            return IN_PROGRESS, "Relancé, en cours"
        if self.still:
            return KO, "Relancé, toujours en erreur"
        return DONE, "Relancé, correction vérifiée" if self.repair.files else "Relancé, plus d'erreur"

    @property
    def raised(self) -> bool:
        """Remontée dans Notion, et le DAG n'est pas reparti depuis."""
        return bool(self.repair.raised_at) and not (self.after and self.after.started_at > self.repair.raised_at)

    @property
    def undecided(self) -> bool:
        """À la personne de trancher : valider ou remonter."""
        return bool(self.repair.ended_at) and self.group in (TODO, KO)

    @property
    def can_accept(self) -> bool:
        """Il y a une correction à valider."""
        return self.group == TODO and self.repair.kind in (TO_VALIDATE, FIXED)

    @property
    def group(self) -> str:
        return self.status[0]

    @property
    def label(self) -> str:
        return self.status[1]

    @property
    def where(self) -> str:
        return CONCLUSIONS[self.repair.kind][0] if self.repair.ended_at else ""

    @property
    def todo(self) -> str:
        """Ce qu'il reste à faire à la personne ; "" : rien."""
        if self.group == KO:
            return "La relance montre encore l'erreur : " + ("la correction ne suffit pas. Dis-le à l'agent, ou regarde le suivi." if self.repair.files else "elle n'est pas réglée.")
        return CONCLUSIONS[self.repair.kind][2] if self.group == TODO else ""


class Repairs:
    def __init__(self, state_file: Path):
        self.state_file = state_file
        self._lock = threading.RLock()
        self.items: list[Repair] = self._load()  # la plus récente d'abord

    def _load(self) -> list[Repair]:
        try:
            found = json.loads(self.state_file.read_text(encoding="utf-8"))
            known = Repair.__dataclass_fields__  # un champ d'une autre version de Jarvis est ignoré
            return [Repair(**{**{k: v for k, v in i.items() if k in known}, "started_at": datetime.fromisoformat(i["started_at"]),
                              **{k: datetime.fromisoformat(i[k]) if i.get(k) else None for k in ("ended_at", "raised_at")}}) for i in found]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("reparations.json illisible : les réparations passées ne sont pas reprises")
            return []

    def _save(self) -> None:
        write_json(self.state_file, [asdict(r) for r in self.items], default=datetime.isoformat)

    def get(self, agent: int) -> Repair | None:
        return next((r for r in self.items if r.agent == agent), None)

    def add(self, *new: Repair) -> None:
        with self._lock:
            agents = {r.agent for r in new}
            self.items = sorted([*new, *(r for r in self.items if r.agent not in agents)], key=lambda r: r.started_at, reverse=True)[:KEPT]
            self._save()

    def conclude(self, agent: int, kind: str, note: str, files: list[str], branch: str, commits: list[str], loose: list[str]) -> Repair | None:
        """Fin d'un passage de l'agent. Les fichiers et les commits s'ajoutent à ceux de ses passages d'avant."""
        with self._lock:
            if not (repair := self.get(agent)):
                return None
            repair.kind, repair.note, repair.trouble = kind, note, ""
            repair.files, repair.ended_at = sorted({*repair.files, *files}), datetime.now()
            repair.branch, repair.commits, repair.loose = branch or repair.branch, list(dict.fromkeys([*commits, *repair.commits])), list(loose)
            repair.raised_at, repair.raised_url = None, ""
            if kind != STOPPED:  # une nouvelle cause : les vérifications de la précédente ne valent plus
                repair.checks, repair.unneeded, repair.asked = [], "", False
            self._save()
            return repair

    def keep_checks(self, agent: int, checks: list[dict], unneeded: str) -> None:
        with self._lock:
            if (checks or unneeded) and (repair := self.get(agent)):
                repair.checks, repair.unneeded = checks, "" if checks else unneeded
                self._save()

    def checks_asked(self, repair: Repair, asked: bool = True) -> None:
        with self._lock:
            repair.asked = asked
            self._save()

    def validate(self, repair: Repair) -> None:
        """La personne valide une correction déjà commitée : le prochain run la vérifie."""
        with self._lock:
            repair.kind, repair.ended_at = FIXED, datetime.now()
            self._save()

    def raised(self, repair: Repair, url: str, reverted: bool) -> None:
        """Le problème est écrit dans Notion ; reverted : la correction a été retirée du clone."""
        with self._lock:
            repair.raised_at, repair.raised_url = datetime.now(), url
            if reverted:
                repair.files, repair.commits = [], []
            self._save()

    def not_relaunched(self, repair: Repair, why: str) -> None:
        with self._lock:
            repair.trouble = why
            self._save()

    def adopt(self, chains, find_agent, issue_of) -> None:
        """Les réparations d'avant ce rapport, relues dans les enchaînements (la dernière de chaque étape).
        issue_of(étape) → l'erreur que montre son run : le message de l'étape, lui, est déjà la conclusion de l'agent."""
        found = []
        for chain in chains:
            for step in chain.steps:
                run = find_agent(step.repair_run) if step.repair_run and not self.get(step.repair_run) else None
                if run and run.ended_at:
                    kind, note = outcome(run.summary) if run.group != KO else (STOPPED, run.status)
                    found.append(Repair(run.id, chain.slug, step.dag_id, chain.padoa_env, run.started_at, issue_of(step),
                                    kind, note, [], run.ended_at))
        if found:
            self.add(*found)

    def rows(self, slug: str, watches, still_wrong, days: int | None = None) -> list[Row]:
        """Les réparations d'un client, la plus récente d'abord ; days : seulement la dernière de chaque DAG, sur ces derniers
        jours (« En cours » se relit toutes les 5 s, et still_wrong lit un rapport sur le disque). still_wrong(suivi fini) → l'erreur qu'il montre, "" si aucune."""
        found, newer = [], {}  # newer : début de la réparation suivante du même DAG, qui borne les runs qui vérifient celle-ci
        for r in (r for r in self.items if r.slug == slug):
            key = (r.dag_id, r.padoa_env)
            if days and (key in newer or datetime.now() - (r.ended_at or datetime.now()) > timedelta(days=days)):
                continue
            runs = [w for w in watches if (w.dag_id, w.padoa_env) == key and w.slug == slug and r.ended_at and w.started_at > r.ended_at
                    and (key not in newer or w.started_at < newer[key])]
            after = max(runs, key=lambda w: w.started_at, default=None)
            found.append(Row(r, after, still_wrong(after) if after and not after.running else ""))
            newer[key] = r.started_at
        return found


def by_dag(rows: list[Row]) -> list[tuple[Row, list[Row]]]:
    """Par DAG et environnement : sa dernière réparation, et les tentatives d'avant. Celles qui attendent quelque chose d'abord."""
    groups: dict[tuple, list[Row]] = {}
    for row in rows:
        groups.setdefault((row.repair.dag_id, row.repair.padoa_env), []).append(row)
    order = (KO, TODO, IN_PROGRESS, DONE)
    return sorted(((some[0], some[1:]) for some in groups.values()), key=lambda x: order.index(x[0].group))


def summary(rows: list[Row]) -> tuple[str, str] | None:
    """(couleur, résumé) pour « En cours » : « Correction à valider : 2 · … » ; None : aucune réparation."""
    last = [row for row, _ in by_dag(rows)]
    return (last[0].group, " · ".join(f"{label} : {n}" for label, n in Counter(row.label for row in last).items())) if last else None
