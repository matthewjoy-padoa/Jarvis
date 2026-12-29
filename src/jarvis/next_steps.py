"""L'écran d'un client (cockpit) : « À toi de jouer », une seule liste rangée par échéance (agenda), et les injections, une ligne par
ressource (injections).

Chaque ligne ouvre la carte ou le ticket où l'on agit déjà ; un DAG se lance de sa ligne (Step.run), quel que soit son état,
sauf s'il tourne ou va partir. Ce qu'attend un agent ou un enchaînement arrêté est en tête de « À toi de jouer » (main._waiting).
« Injections » ne montre que des ressources : les DAGs de groupe ont leur vue (group_view.py). Une ressource que son groupe vient de
traiter dit quand même où elle en est, mais ne lance jamais ce groupe : sans DAG à elle, sa ligne propose de le créer.
Le même état des DAGs sert à préparer le lancement d'un jalon (milestone_plan) : ses DAGs dans l'ordre conseillé.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from jarvis import cockpit, dag_page, report
from jarvis.models import DONE, IN_PROGRESS, KO, TODO, Deployment, due_gap, milestone_number
from jarvis.sources import dags as dag_catalogue
from jarvis.sources.journal import DAYS

ACTIONS, INJECTIONS = "actions", "injections"  # les deux listes relues par la page
UNLINKED = "sans-ressource"  # la sorte des cartes d'injection sans ressource liée, montrée aussi dans la vue « Groupes »
SHOWN = 8  # lignes montrées par groupe dans « À toi de jouer » ; le reste se déplie, pour qu'un groupe nombreux ne cache pas les suivants
WEEKDAYS = tuple(f"{day[:3]}." for day in DAYS)
TEAMS = {"INTE": "Inté"}  # nom d'une équipe sur l'étiquette d'une action ; les autres gardent leur sigle


@dataclass(frozen=True)
class Step:
    """Une ligne de la liste : ce qui attend, et le bouton qui y mène."""
    title: str
    sub: str
    button: str
    href: str
    group: str = TODO  # couleur de la pastille
    due: date | None = None
    late: bool = False
    at: datetime | None = None  # moment du run dont parle la ligne
    tag: tuple[str, str] = ("", "")  # étiquette de gauche : ce que c'est, puis son numéro ou son équipe
    replies: tuple[Step, ...] = ()  # retours ouverts sur cette carte, montrés dessous
    ticket: bool = True  # s'ouvre dans la fenêtre des cartes ; sinon, une page
    run: str = ""  # DAG que lance le bouton de la ligne ; `button` devient alors un lien (vide : aucun)
    running: bool = False  # son DAG tourne : le bouton dit « En cours » et ouvre son suivi
    new_tab: bool = False  # mène hors de Jarvis (GitHub)

    @property
    def when(self) -> str:
        """Son échéance : « 3 j de retard », « aujourd'hui », « demain », « jeu. 31/12 »."""
        if not self.due:
            return ""
        days = (self.due - date.today()).days
        return due_gap(self.due, date.today())[1] if days < 2 else f"{WEEKDAYS[self.due.weekday()]} {self.due:%d/%m}"

    @property
    def first_due(self) -> date | None:
        """L'échéance la plus proche, la sienne ou celle d'un retour qu'elle porte."""
        return min(filter(None, (self.due, *(r.due for r in self.replies))), default=None)


@dataclass(frozen=True)
class Live:
    """Où en est un DAG lancé, ou prévu dans un enchaînement (main._live_dags)."""
    text: str
    href: str  # la carte de son suivi ou de son agent ; vide : celle de la ressource
    group: str
    rank: int  # ce qui tourne d'abord, puis ce qui se répare, puis ce qui attend
    stopped_on: str = ""  # environnement où il est arrêté, donc relançable ; vide : il tourne ou va partir
    running: bool = False


@dataclass
class Section:
    """Les lignes d'une même sorte, dans l'ordre où les traiter."""
    key: str
    more: str  # « autres » : ce que dit la ligne qui déplie le reste ; vide : tout est montré, sans repli
    steps: list[Step] = field(default_factory=list)
    shown: int = SHOWN
    title: str = ""  # titre du groupe dans « À toi de jouer »

    @property
    def first(self) -> list[Step]:
        return self.steps[:self.shown] if self.more else self.steps

    @property
    def rest(self) -> list[Step]:
        return self.steps[self.shown:] if self.more else []


def dag_states(d: Deployment, watches, last_runs, stack: str) -> dict[str, dag_page.DagEntry]:
    """Les DAGs du client avec leur dernier run sur cet environnement : {dag_id: DagEntry}. Un run lu dans Airflow sur un
    autre environnement ne dit rien de celui-ci : seuls les suivis de Jarvis comptent alors, sauf s'il tourne encore."""
    found = dag_page.entries(d, [w for w in watches if w.padoa_env == stack], last_runs)
    for e in found:
        if e.airflow is not None and e.state != "run" and e.airflow.get("env") != stack:
            e.airflow = None
    return {e.dag_id: e for e in found}


def _superseded(entry: dag_page.DagEntry | None, line) -> bool:
    """Ce que dit le suivi de Jarvis ne vaut plus : Airflow a un run plus récent (lancé ailleurs), ou ce même run, repris
    depuis, tourne ou a fini vert."""
    if not entry or not entry.airflow:
        return False
    return entry.airflow.get("run_id") not in (None, "", line.watch.run_id) or entry.state == "run" or (line.state == "ko" and entry.state == "ok")


def _failures(d: Deployment, states: dict, report_lines, busy: set[str]) -> tuple[list[Step], list[Step], set[str]]:
    """Les DAGs en échec, les verts dont le compte rendu relève quelque chose, et les ressources dont ils parlent (pas une
    seconde ligne plus bas)."""
    found, noted, told = [], [], set()
    for line in report_lines:
        entry = states.get(line.entry.dag_id)
        if not line.problem or line.entry.dag_id in busy or _superseded(entry, line):
            continue
        told.add(line.entry.dag_id)
        broken, (group, word) = line.state != "ok", cockpit.run_issue(line.state, line.watch)
        (found if broken else noted).append(
            Step(line.entry.name, " · ".join([word, *line.notes]), "",
                 cockpit.card_url(d.slug, "suivi", line.watch.id), group if broken else IN_PROGRESS, at=line.watch.started_at, run=line.entry.dag_id))
    # en échec d'après Airflow, sans suivi de Jarvis : pas de carte à ouvrir, la page des DAGs montre le run
    for e in states.values():
        if e.state == "ko" and e.airflow and e.dag_id not in told | busy:
            told.add(e.dag_id)
            found.append(Step(e.name, "En échec · lancé hors de Jarvis", "", f"/deploiements/{d.slug}/dags", KO, ticket=False, run=e.dag_id))
    return found, noted, {r for dag_id in told if dag_id in states for r in states[dag_id].resources}


def _run_link(d: Deployment, watch) -> dict:
    """Ce qu'ouvre la ligne d'un run : son suivi, sinon (lancé hors de Jarvis) la page des DAGs."""
    return {"href": cockpit.card_url(d.slug, "suivi", watch.id) if watch else f"/deploiements/{d.slug}/dags", "ticket": bool(watch)}


def _others(d: Deployment, states: dict, live: dict[str, Live], shown: set[str]) -> list[Step]:
    """states : ses DAGs de ressource. Les autres DAGs du client déjà passés sur cet environnement, tous jalons et injections terminées compris : de quoi
    relancer n'importe lequel. shown : ceux qui ont déjà leur ligne."""
    return [Step(e.name, f"{cockpit.run_issue(e.state, e.watch)[1]} · {e.kind_label}", "", group=cockpit.run_issue(e.state, e.watch)[0],
                 at=e.at, run=e.dag_id, **_run_link(d, e.watch))
            for e in sorted(states.values(), key=lambda e: (e.name, e.dag_id))
            if e.state in ("ok", "warn", "ko", "lost") and e.dag_id not in shown and (e.dag_id not in live or live[e.dag_id].stopped_on)]


def _due(items, today: date) -> dict:
    return {"due": items.due, "late": bool(items.due and items.due < today)}


def _resources_to_do(d: Deployment, milestones) -> dict[str, str]:
    """Les ressources qui restent à injecter, dans l'ordre des jalons, avec le nom du premier qui les attend. Sans carte
    d'injection lue dans Notion : celles de la fiche."""
    if not d.injection_cards:
        return {r.name: r.status for r in d.resources if r.group != DONE}
    found: dict[str, str] = {}
    for group in milestones:
        for line, _ in group.todo:
            for resource in line["resources"]:
                found.setdefault(resource, short_label(group))
    return found


# --- À toi de jouer -----------------------------------------------------------------------------------------------------------

def _tag(card) -> tuple[str, str]:
    """L'étiquette d'une carte Notion : un retour inté ↔ delivery (son type), une injection (son jalon), une action (son équipe)."""
    if card.retour_type:
        what, _, who = card.retour_type.partition(" ")
        return what, who[:1].upper() + who[1:]
    if card.injection:
        number = milestone_number(card.milestone)
        return ("Injection", "") if number is None else ("Jalon", str(number))
    return "Action", next((TEAMS.get(t, t) for t in card.teams), "")


def _card(d: Deployment, a, ticket_url, today: date, replies=(), where: str = "") -> Step:
    """La ligne d'une carte Notion (action, injection, retour inté ↔ delivery), avec les retours ouverts dessus. Sans référence
    Notion, elle n'a pas de fenêtre à ouvrir : la page des actions."""
    who = ", ".join(a.owners) or "à prendre" if a.retour_type else ", ".join(a.responsibles)
    return Step(a.title, " · ".join(filter(None, (a.status, who, where))), "Ouvrir", ticket_url(d.slug, "action", a.ref) if a.ref else f"/deploiements/{d.slug}/actions",
                a.group, tag=_tag(a), ticket=bool(a.ref), replies=tuple(_card(d, x, ticket_url, today) for x in replies), **_due(a, today))


def pulls_to_read(agent_prs, branch_pr: dict) -> list[Step]:
    """Les PR à relire : celle de la branche du clone (branch_pr.py), celles qu'un agent a ouvertes."""
    number = lambda url: "#" + url.rstrip("/").rsplit("/", 1)[-1] if url else ""
    found = []
    if branch_pr:
        said = f"Pas à jour : {branch_pr['problem']}" if branch_pr["problem"] else "À relire sur GitHub"
        found.append(Step(f"Branche {branch_pr['branch']}", said, "Relire" if branch_pr["url"] else "", branch_pr["url"], KO if branch_pr["problem"] else TODO,
                          tag=("PR", number(branch_pr["url"])), at=branch_pr["at"], ticket=False, new_tab=True))
    return found + [Step(r.name, f"Agent #{r.id} · à relire sur GitHub", "Relire", r.pr_url, tag=("PR", number(r.pr_url)), ticket=False, new_tab=True) for r in agent_prs]


def agenda(d: Deployment, *, cards, exchanges_of, loose, retours, ticket_url, pulls=(), today: date | None = None) -> list[Section]:
    """« À toi de jouer » : une seule liste, par échéance. Aujourd'hui (retards en tête), cette semaine, ensuite ; dans chaque
    groupe ce qui est KO d'abord, puis la date. Un groupe sans ligne n'y est pas.

    cards (actions), exchanges_of (ce qui va sous chaque carte : cockpit.subtasks_by_ticket), loose (les retours sans carte) et
    retours (de recette) : déjà réduits à ce qui est à moi quand le filtre « Moi » est actif. Une carte se range à la plus proche
    échéance de ce qu'elle porte. pulls : pulls_to_read. ticket_url(client, sorte, référence) : l'adresse d'un ticket (main.ticket_url)."""
    today = today or date.today()
    card = lambda a, replies=(), where="": _card(d, a, ticket_url, today, replies, where)
    known: dict[str, object] = {}
    for a in d.actions:
        known.setdefault(a.ref, a)
    found = [card(x, where="sans carte") for x in loose]
    for ref, refs in exchanges_of.items():  # une carte non lue par la synchro : ses retours restent, seuls
        found += [card(known[ref], refs)] if ref in known else [card(x, where="carte non lue") for x in refs]
    found += [card(a) for a in cards if a.ref not in exchanges_of]
    found += [Step(r.subject, " · ".join(filter(None, (r.status, r.resource))), "Traiter",
                   ticket_url(d.slug, "retour", r.id), r.group, tag=("Retour", r.id), **_due(r, today)) for r in retours]
    # les PR d'abord : à échéance égale (aucune), elles passent devant les cartes sans date
    found = sorted([*pulls, *found], key=lambda s: (s.first_due is None or s.first_due >= today, s.group != KO, s.first_due or date.max))
    sunday = today + timedelta(days=6 - today.weekday())
    groups = [Section("aujourdhui", "autres", title="Aujourd'hui"), Section("semaine", "autres", title="Cette semaine"), Section("ensuite", "autres", title="Ensuite")]
    for s in found:
        due = s.first_due
        groups[2 if due is None or due > sunday else 1 if due > today else 0].steps.append(s)
    return [g for g in groups if g.steps]


def blocking(d: Deployment, vigilance, exchanges_of, ticket_url, today: date | None = None) -> Section:
    """Avant la mise en production : les ressources et les types de retour qui ont un KO, puis les points de vigilance."""
    points = [Step(p["label"], f"{p['open']} {'injection' if p['kind'] == 'injection' else 'retour'}{'s' if p['open'] > 1 else ''} à fermer", "Ouvrir", cockpit.card_url(d.slug, "ressource", p["resources"][0]) if p["resources"] else p["href"], KO,
                   tag=("Injection" if p["kind"] == "injection" else "Recette", f"{p['counts'][KO]} KO"), ticket=bool(p["resources"])) for p in d.blocking_points]
    watched = [replace(_card(d, a, ticket_url, today or date.today(), exchanges_of.get(a.ref, ())), tag=("Vigilance", _tag(a)[1])) for a in vigilance]
    return Section("bloquants", "autres", points + watched, title="Ce qui bloque la prod")


def from_production(d: Deployment) -> Section:
    """Après le déploiement : les remontées lues dans Notion."""
    return Section("remontees", "autres", [Step(m.title, " · ".join(filter(None, (m.contexte, m.status))), "Ouvrir", cockpit.card_url(d.slug, "remontee", cockpit.card_key(m)), "other",
                                                tag=("Remontée", f"{m.posted:%d/%m}" if m.posted else "")) for m in d.remontees], title="Remontées de la prod")


def ahead(d: Deployment, sections: list[Section], today: date | None = None) -> list[Step]:
    """Quand rien n'attend : la prochaine injection à lancer (sections : injections), puis le prochain jalon du projet."""
    today = today or date.today()
    first = next((s for kind in ("erreurs", "lancer", "creer") for x in sections if x.key == kind for s in x.steps if not s.running), None)
    mark = next((m for m in report.milestones(d, today) if m.state == "next"), None)
    left = sum(a.group != DONE and a.due is not None and a.due <= mark.day for a in d.actions) if mark else 0
    return [*([replace(first, tag=("Injection", "À lancer" if first.run else "À voir"))] if first else []),
            *([Step(mark.label, f"{left} carte{'s' if left > 1 else ''} à finir avant" if left else "Aucune carte à finir avant", "Ouvrir", cockpit.card_url(d.slug, "jalon", mark.key),
                    tag=("Jalon", f"J-{mark.delta}" if mark.delta else "Jour J"), due=mark.day)] if mark else [])]


# --- Injections ---------------------------------------------------------------------------------------------------------------

def injections(d: Deployment, *, milestones, states, report_lines, busy: set[str], stack: str, can_create: bool, ticket_url,
               live: dict[str, Live] | None = None, narrowed: bool = False, today: date | None = None) -> list[Section]:
    """Les ressources à injecter, sorte par sorte, dans l'ordre où les traiter ; une sorte sans ligne n'y est pas.

    milestones : les jalons inté, déjà réduits à ce qui m'attend quand le filtre « Moi » est actif. states : dag_states.
    report_lines : dag_report.lines. busy : DAGs dont un enchaînement s'occupe. live : où en sont les DAGs lancés, qui gardent leur
    ligne. can_create : Jarvis peut créer un DAG sur la branche du clone. narrowed : milestones est réduit (un seul jalon, ou
    filtre « Moi ») ; seuls les DAGs de ses ressources restent, échecs compris."""
    today = today or date.today()
    alone = len(milestones) == 1  # un seul jalon à l'écran : son nom est au-dessus de la liste, pas sur chaque ligne
    say = lambda label, *parts: " · ".join(filter(None, ("" if alone else label, *parts)))
    launched = live or {}
    # un DAG de groupe n'a jamais sa propre ligne ici (il a sa vue) : il ne sert qu'à dire où en est une ressource
    groups = {k for k, e in states.items() if e.is_group}
    own_states = everything = {k: e for k, e in states.items() if not e.is_group}  # everything : tous jalons compris
    report_lines = [line for line in report_lines if not line.entry.is_group]
    if narrowed:
        own = {r for group in milestones for line, _ in group.lines for r in line["resources"]}
        states = {k: e for k, e in states.items() if own & set(e.resources)}
        own_states = {k: e for k, e in everything.items() if k in states}
        report_lines = [line for line in report_lines if line.entry.dag_id in states]
    failures, noted, told = _failures(d, own_states, report_lines, busy)
    launch, create, close, following, finished = [], [], [], [], []
    unlinked = [replace(_card(d, a, ticket_url, today), sub=say(short_label(group), "Sans ressource liée"))
                for group in milestones for a in group.unlinked]  # aucun DAG à lancer : elles s'ouvrent, comme une action
    dags = [e for e in states.values() if e.kind != dag_page.CED]  # le DAG des documents n'injecte pas la ressource
    live = {k: x for k, x in launched.items() if k in states}
    for e in dags:
        if e.state == "run" and e.dag_id not in live:
            live[e.dag_id] = Live("en cours, lancé hors de Jarvis", "", IN_PROGRESS, 0, running=True)
    shown: set[str] = set()  # DAGs lancés dont une ressource à faire a dit où ils en sont
    own_dag = {r.name: r.dag_id for r in d.resources if r.dag_id and r.dag_id not in groups}  # DAG nommé dans la fiche, sans être au catalogue

    def follow(dag_id: str, title: str, what: str = "", card: str = "", run: str | None = None) -> tuple[int, Step]:
        """La ligne d'un DAG lancé ; card : ce qu'elle ouvre tant qu'il n'a pas de suivi ; run : le DAG à relancer, si ce n'est pas lui (vide : aucun)."""
        x = live[dag_id]
        again = x.stopped_on == stack  # arrêté sur un autre environnement : le relancer partirait sur celui de l'écran
        run = dag_id if run is None else run
        button = ("En cours" if x.running else "Suivre") if not again else "" if run else "Ouvrir"
        return x.rank, Step(title, " · ".join(filter(None, (x.text[:1].upper() + x.text[1:], what))), button, x.href or card or f"/deploiements/{d.slug}/dags", x.group,
                            ticket=bool(x.href or card), run=run if again else "", running=x.running)

    todo = _resources_to_do(d, milestones)
    for resource, label in todo.items():
        card, of = cockpit.card_url(d.slug, "ressource", resource), [e for e in dags if resource in e.resources]
        best, newest = dags_of(states, resource), dag_page.latest(of)
        first = best[0].dag_id if best else own_dag.get(resource, "")  # celui que lance sa ligne : le sien, jamais celui de son groupe
        if not of and not first:
            create.append(Step(resource, say(label, "Pas encore de DAG"), "Créer le DAG" if can_create else "Ouvrir", card))
        elif lives := [e.dag_id for e in of if e.dag_id in live]:
            shown.update(lives)
            followed = states[min(lives, key=lambda dag_id: live[dag_id].rank)]
            again, what = (first, say(label, followed.name)) if followed.is_group else (followed.dag_id, say(label))
            following.append(follow(followed.dag_id, resource, what, card, again))
        elif resource in told or any(e.state in ("ko", "warn") and not e.is_group for e in of):
            continue  # plus haut avec son erreur
        elif newest and newest.state in ("ko", "warn", "lost"):  # son groupe : l'échec est peut-être celui d'une autre ressource, la ligne le nomme
            failures.append(Step(resource, f"{newest.name} : {cockpit.run_issue(newest.state, newest.watch)[1].lower()}", "", group=cockpit.run_issue(newest.state, newest.watch)[0], at=newest.at, run=first,
                                 **_run_link(d, newest.watch)))
        elif newest:  # vert : le sien qui l'est, sinon celui qu'elle lance d'habitude
            green = min((e for e in of if e.state == "ok" and not e.is_group), key=_kind_rank, default=None)
            run = green.dag_id if green else first
            close.append(Step(resource, say(label, "Réussi, à terminer dans Notion"), "" if run else "Ouvrir", card, IN_PROGRESS, run=run))
        elif not first:  # seul son groupe la traite : il se lance de sa vue, pas d'ici
            create.append(Step(resource, say(label, f"Seulement le DAG du {min(of, key=_kind_rank).name}"), "Créer le DAG" if can_create else "Ouvrir", card))
        else:
            choices = [e.dag_id for e in best] or [first]
            only = choices[0] if len(choices) == 1 else ""  # plusieurs DAGs au choix : sa carte les propose
            launch.append(Step(resource, say(label, "Pas encore lancé"), "" if only else "Lancer", card, run=only))
    for dag_id in (live.keys() & own_states.keys()) - shown:  # lancé sur une ressource déjà terminée dans Notion : il garde aussi sa ligne
        e = states[dag_id]
        shown.add(dag_id)
        following.append(follow(dag_id, e.name))
    for resource, label in _finished(d, milestones).items():  # le jalon se lit en entier : ce qui est fini se relance aussi
        own_dags = [e for e in own_states.values() if resource in e.resources]
        if resource in todo or resource in told or any(e.dag_id in shown or e.state in ("ko", "warn") for e in own_dags):
            continue
        best = dags_of(own_states, resource)
        run = best[0].dag_id if len(best) == 1 else own_dag.get(resource, "") if not best else ""
        finished.append(Step(resource, say(label, "Terminé"), "" if run else "Lancer" if best else "Ouvrir", cockpit.card_url(d.slug, "ressource", resource), DONE, run=run))
    found = [Section("erreurs", "", failures),
             Section("suivre", "", [s for _, s in sorted(following, key=lambda x: (x[0], x[1].title))]),  # lancés : ils restent à l'écran
             Section("lancer", "", launch),  # tout est montré, la liste défile
             Section(UNLINKED, "", unlinked),
             Section("verts", "", noted + close),
             Section("creer", "", create),
             Section("terminees", "terminée" + "s" * (len(finished) > 1), finished, shown=len(finished) if alone else 0)]
    lines = {s.run for section in found for s in section.steps}
    others = _others(d, everything, launched, lines)
    found.append(Section("passes", f"déjà passé{'s' * (len(others) > 1)} sur {stack}", others, shown=0))
    return [s for s in found if s.steps]


def short_label(milestone) -> str:
    """« Jalon 2 », sans son intitulé, pour une ligne ; sans numéro, son nom."""
    return milestone.label if milestone.number is None else f"Jalon {milestone.number}"


def _finished(d: Deployment, milestones) -> dict[str, str]:
    """Les ressources dont toutes les cartes d'injection sont terminées : {ressource: jalon}. Sans carte, comme _resources_to_do."""
    if not d.injection_cards:
        return {r.name: "" for r in d.resources if r.group == DONE}
    left = {id(line) for group in milestones for line, _ in group.todo}
    return {r: short_label(group) for group in reversed(milestones) for line, _ in group.lines if id(line) not in left for r in line["resources"]}


# --- Lancer un jalon ----------------------------------------------------------------------------------------------------------

def current_milestone(milestones):
    """Le jalon en cours : le premier (dans l'ordre) où il reste une injection à faire."""
    return next((g for g in milestones if g.name and g.todo), None)


def launchable_milestone(milestones, picked=None):
    """Le jalon à lancer : celui que l'écran montre, sinon le premier où il reste une ressource à injecter. Un jalon dont
    toutes les cartes à faire sont sans ressource liée n'a aucun DAG à lancer."""
    return next((g for g in ([picked] if picked else milestones) if (picked or g.name) and g.to_inject), None)


@dataclass(frozen=True)
class Plan:
    entries: list[dag_page.DagEntry]  # dans l'ordre où les lancer
    missing: list[str]  # ressources du jalon à faire, sans DAG
    ordered: bool  # l'ordre suit les dépendances déclarées dans l'orchestrator ; sinon celui de la liste


def _kind_rank(e: dag_page.DagEntry) -> int:
    """La sorte de DAG la plus complète d'abord (l'ETL s'il existe)."""
    return dag_catalogue.TYPE_ORDER.get(e.kind, len(dag_catalogue.TYPE_ORDER))


def dags_of(states: dict, resource: str) -> list[dag_page.DagEntry]:
    """Les DAGs à lancer pour cette ressource : ceux de la sorte la plus complète (l'ETL s'il existe). Jamais le CED, ni celui
    d'un groupe, qui injecterait aussi les autres."""
    of = [e for e in states.values() if resource in e.resources and e.kind != dag_page.CED and not e.is_group]
    best = min(map(_kind_rank, of), default=None)
    return [e for e in of if _kind_rank(e) == best]


def dags_before(states: dict, resource: str, by_groups: bool) -> list[dag_page.DagEntry]:
    """Les DAGs à ajouter avant un DAG qui a besoin de cette ressource : les siens ; sans DAG à elle, et seulement quand le
    jalon se lance par groupes, le plus petit de ses groupes (son ETL d'abord)."""
    of = [e for e in states.values() if e.is_group and resource in e.resources] if by_groups else []
    return dags_of(states, resource) or sorted(of, key=lambda e: (e.kind != "etl_group", len(e.resources)))[:1]


def groups_for(resources: list[str], states: dict, groups: list[dict]) -> list[dag_page.DagEntry]:
    """Les DAGs de groupe à lancer pour ces ressources (groups : sources/dags.all_groups). Des groupes se recouvrent : celui
    qui en traite le plus d'abord, puis le plus petit, et jamais un groupe dont tout ce qui est à faire l'est déjà par un autre."""
    dags = [states[g["dags"][0].dag_id] for g in groups if g["dags"] and g["dags"][0].dag_id in states]  # l'ETL du groupe d'abord
    todo = lambda e: {(e.customer, r) for r in e.resources if r in resources}
    left, found = {x for e in dags for x in todo(e)}, []
    while left:
        found.append(min(dags, key=lambda e: (-len(todo(e) & left), len(e.resources))))
        left -= todo(found[-1])
    return found


def milestone_plan(group, states: dict, needs: dict, extra=(), groups=()) -> Plan:
    """Les DAGs des injections à faire d'un jalon, dans l'ordre où les lancer (dag_page.launch_order). Pour chaque ressource, la
    sorte de DAG la plus complète (l'ETL s'il existe). groups : ceux de l'orchestrator, quand le jalon se lance par groupes
    (vue « Groupes ») ; une ressource dont aucun groupe n'a de DAG garde alors le sien. extra : des DAGs ajoutés à la demande
    (une ressource d'un autre jalon dont ceux-ci ont besoin). Lesquels peuvent partir : launch_checks."""
    wanted, missing = {x for x in extra if x in states}, []
    by_group = groups_for(group.to_inject, states, groups)
    wanted |= {e.dag_id for e in by_group}
    for resource in group.to_inject:
        covered = {e.customer for e in by_group if resource in e.resources}
        found = dags_of(states, resource)
        wanted |= {e.dag_id for e in found if e.customer not in covered}
        if not found and not covered:
            missing.append(resource)
    return Plan(dag_page.launch_order([e for x, e in states.items() if x in wanted], needs), missing, bool(needs))
