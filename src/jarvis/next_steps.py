"""Ce qui attend sur l'écran d'un client (cockpit), trié, un bouton par ligne : colonnes « Actions à faire » et « Injections ».

Chaque ligne ouvre la carte ou le ticket où l'on agit déjà ; un DAG déjà passé ici se lance de sa ligne (Step.run), quel que soit
son état, sauf s'il tourne ou va partir. Ce qu'attend un agent ou un enchaînement arrêté est dans la troisième colonne, « En cours ».
« Injections » ne montre que des ressources : les DAGs de groupe ont leur vue (group_view.py). Une ressource que son groupe vient de
traiter dit ce qu'il a donné pour elle (resource_runs.py), quel que soit son jalon, mais ne lance jamais ce groupe : sans DAG à elle, sa ligne propose de le créer.
Le même état des DAGs sert à préparer le lancement d'un jalon (milestone_plan) : ses DAGs dans l'ordre conseillé.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime

from jarvis import cockpit, dag_creation, dag_page, dag_report, group_view
from jarvis.models import DONE, IN_PROGRESS, KO, TODO, Deployment
from jarvis.resource_runs import UNREAD, Outcome
from jarvis.sources import dags as dag_catalogue

ACTIONS, INJECTIONS = "actions", "injections"  # les colonnes
UNLINKED = "sans-ressource"  # la sorte des cartes d'injection sans ressource liée, montrée aussi dans la vue « Groupes »
SHOWN = 3  # lignes montrées par sorte dans « Actions à faire » ; le reste se déplie, pour qu'une sorte nombreuse ne cache pas les suivantes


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
    kind: str = ""  # type d'un retour inté ↔ delivery (« Demande inté », « Retour CDP »)
    replies: tuple[Step, ...] = ()  # retours ouverts sur cette carte, montrés dessous
    ticket: bool = True  # s'ouvre dans la fenêtre des cartes ; sinon, une page
    run: str = ""  # DAG que lance le bouton de la ligne ; `button` devient alors un lien (vide : aucun)
    running: bool = False  # son DAG tourne : le bouton dit « En cours » et ouvre son suivi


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
    column: str  # la colonne où elle se range
    more: str  # « autres actions » : ce que dit la ligne qui déplie le reste ; vide : tout est montré, sans repli
    steps: list[Step] = field(default_factory=list)
    shown: int = SHOWN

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


def _failures(d: Deployment, states: dict, report_lines, skip: set[str], stack: str) -> tuple[list[Step], list[Step], set[str]]:
    """Les DAGs en échec, les verts dont le compte rendu relève quelque chose, et les ressources dont ils parlent (pas une
    seconde ligne plus bas)."""
    found, noted, told = [], [], set()
    for line in report_lines:
        entry = states.get(line.entry.dag_id)
        if not line.problem or line.entry.dag_id in skip or _superseded(entry, line):
            continue
        told.add(line.entry.dag_id)
        broken = line.state != "ok"
        (found if broken else noted).append(
            Step(line.entry.name, " · ".join([line.state_label if broken else "Vert", stack, *line.notes]), "Voir l'erreur" if broken else "Voir le détail",
                 cockpit.card_url(d.slug, "suivi", line.watch.id), KO if broken else IN_PROGRESS, at=line.watch.started_at, run=line.entry.dag_id))
    # en échec d'après Airflow, sans suivi de Jarvis : pas de carte à ouvrir, la page des DAGs montre le run
    for e in states.values():
        if e.state == "ko" and e.airflow and e.dag_id not in told | skip:
            told.add(e.dag_id)
            found.append(Step(e.name, f"En échec · {stack} · lancé hors de Jarvis", "Voir", f"/deploiements/{d.slug}/dags", KO, ticket=False, run=e.dag_id))
    return found, noted, {r for dag_id in told if dag_id in states for r in states[dag_id].resources}


def _run_link(d: Deployment, watch) -> dict:
    """Ce qu'ouvre la ligne d'un run : son suivi, sinon (lancé hors de Jarvis) la page des DAGs."""
    return {"href": cockpit.card_url(d.slug, "suivi", watch.id) if watch else f"/deploiements/{d.slug}/dags", "ticket": bool(watch)}


def _group_step(d: Deployment, resource: str, x: Outcome, label: str, stack: str, run: str) -> Step:
    """La ligne d'une ressource que son groupe a traitée en dernier. label : son jalon ; run : son propre DAG, que lance son bouton
    (vide : aucun, ou le groupe tourne encore)."""
    if x.state == UNREAD:
        where = f"{x.entry.name} : {x.text}"  # l'échec est peut-être celui d'une autre ressource : c'est du groupe qu'on parle
    else:
        where = f"{x.text} · {x.entry.name}{', encore en cours' if x.running and x.state not in ('run', 'wait') else ''}"
    note = dag_report.unlinked_note(x.unlinked) if x.unlinked else ""
    if x.running:
        button = "En cours" if x.state == "run" else "Suivre"
    elif x.entry.watch:
        button = x.see
    else:
        button = "Voir"
    return Step(resource, " · ".join(filter(None, (where, stack, note, label))), button, group=IN_PROGRESS if x.unlinked and x.green else x.group,
                at=x.entry.at, run="" if x.running else run, running=x.state == "run", **_run_link(d, x.entry.watch))


def _others(d: Deployment, states: dict, live: dict[str, Live], shown: set[str], stack: str) -> list[Step]:
    """states : ses DAGs de ressource. Les autres DAGs du client déjà passés sur cet environnement, tous jalons et injections terminées compris : de quoi
    relancer n'importe lequel. shown : ceux qui ont déjà leur ligne."""
    return [Step(e.name, " · ".join((dag_page.STATES[e.state], stack, e.kind_label)), "Voir le suivi" if e.last else "", group=dag_report.GROUPS[e.state],
                 at=e.last.started_at if e.last else None, run=e.dag_id, **_run_link(d, e.last))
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
                found.setdefault(resource, group.label)
    return found


def tally(sections: list[Section]) -> tuple[int, int]:
    """(ce qui est à faire, dont les retours inté ↔ delivery) : une carte qui porte des retours compte pour eux, pas pour elle."""
    todo = [r for section in sections for s in section.steps for r in (s.replies or (s,))]
    return len(todo), sum(bool(r.kind) for r in todo)


def _with_replies(d: Deployment, exchanges_of, loose, card_step, opens, today: date) -> list[Step]:
    """Les cartes Notion qui portent un retour inté ↔ delivery ouvert (action, injection, d'une autre équipe…), chacune avec
    ses retours dessous, les retards en tête ; puis les retours dont la carte n'est pas connue (loose : sans carte)."""
    def reply(x, where: str = "") -> Step:
        return Step(x.title, " · ".join(filter(None, (x.status.lower(), ", ".join(x.owners) or "à prendre", where))), "Répondre" if x.is_exchange else "Ouvrir", group=x.group,
                    kind=x.retour_type, **opens(x), **_due(x, today))

    known: dict[str, object] = {}
    for a in d.actions:
        known.setdefault(a.ref, a)
    cards, alone = [], [reply(x, "sans carte") for x in loose]
    for ref, refs in exchanges_of.items():
        card = known.get(ref)
        if not card:  # rattachée à une carte que la synchro n'a pas lue
            alone += [reply(x, "carte non lue") for x in refs]
            continue
        cards.append(card_step(card, tuple(map(reply, refs))))
    return sorted(cards + alone, key=lambda s: not (s.late or any(r.late for r in s.replies)))


def sections(d: Deployment, *, tickets, exchanges_of, loose, milestones, retours, states, report_lines, busy: set[str], stack: str,
             can_create: bool, ticket_url, live: dict[str, Live] | None = None, outcomes: dict[str, Outcome] | None = None, narrowed: bool = False,
             today: date | None = None) -> list[Section]:
    """Les lignes des deux colonnes, sorte par sorte, dans l'ordre où les traiter ; une sorte sans ligne n'y est pas.

    tickets, exchanges_of (par carte, ce qui va dessous : cockpit.subtasks_by_ticket), loose (ceux sans carte) et retours (de recette) : déjà
    réduits à ce qui est à moi quand le filtre « Moi » est actif. states : dag_states. report_lines : dag_report.lines.
    busy : DAGs dont un enchaînement s'occupe. live : où en sont les DAGs lancés, qui gardent leur ligne. can_create : Jarvis peut créer un DAG sur la branche du clone.
    outcomes : ce que son groupe a donné pour une ressource, quand c'est son dernier run (resource_runs.by_name).
    ticket_url(client, sorte, référence) : l'adresse d'un ticket (main.ticket_url). narrowed : milestones est réduit
    à un seul jalon ; seuls les DAGs de ses ressources restent, échecs compris."""
    today = today or date.today()
    late, later = [], []
    # une carte sans référence Notion n'a pas de fenêtre à ouvrir : la page des actions
    opens = lambda a: {"href": ticket_url(d.slug, "action", a.ref) if a.ref else f"/deploiements/{d.slug}/actions", "ticket": bool(a.ref)}

    def card_step(a, replies: tuple[Step, ...] = ()) -> Step:
        what = ("Injection", a.milestone) if a.injection else (a.status, ", ".join(a.responsibles))
        return Step(a.title, " · ".join(filter(None, what)), "Ouvrir", group=a.group, replies=replies, **opens(a), **_due(a, today))

    asked = _with_replies(d, exchanges_of, loose, card_step, opens, today)
    for a in tickets:
        if a.ref in exchanges_of:
            continue  # plus haut, avec ses retours
        step = card_step(a)
        (late if step.late else later).append(step)
    fixes = [Step(r.ligne or r.data_type or "Type de données non précisé", " · ".join(filter(None, (r.id, r.resource, r.status))), "Traiter",
                  ticket_url(d.slug, "retour", r.id), r.group, **_due(r, today)) for r in retours]

    launched, outcomes = live or {}, outcomes or {}
    # un DAG de groupe n'a jamais sa propre ligne ici (il a sa vue) : il ne sert qu'à dire où en est une ressource
    groups = {k for k, e in states.items() if e.is_group}
    own_states = everything = {k: e for k, e in states.items() if not e.is_group}  # everything : tous jalons compris
    # son groupe est passé après lui : ce que son dernier run disait de la ressource ne vaut plus
    replaced = {k for k, e in own_states.items() if e.kind != dag_page.CED and all(r in outcomes and outcomes[r].entry.customer == e.customer for r in e.resources)}
    report_lines = [line for line in report_lines if not line.entry.is_group]
    if narrowed:
        own = {r for group in milestones for line, _ in group.lines for r in line["resources"]}
        states = {k: e for k, e in states.items() if own & set(e.resources)}
        own_states = {k: e for k, e in everything.items() if k in states}
        report_lines = [line for line in report_lines if line.entry.dag_id in states]
    failures, noted, told = _failures(d, own_states, report_lines, busy | replaced, stack)
    launch, create, close, following = [], [], [], []
    passed = []  # ce qu'un groupe a passé d'autre : ressources d'un autre jalon, ou déjà terminées dans Notion
    unlinked = [Step(a.title, f"{group.label} · sans ressource liée", "Ouvrir", group=a.group, **opens(a), **_due(a, today))
                for group in milestones for a in group.unlinked]  # aucun DAG à lancer : elles s'ouvrent, comme une action
    dags = [e for e in states.values() if e.kind != dag_page.CED]  # le DAG des documents n'injecte pas la ressource
    live = {k: x for k, x in launched.items() if k in states}
    for e in dags:
        if e.state == "run" and e.dag_id not in live:
            live[e.dag_id] = Live("en cours, lancé hors de Jarvis", "", IN_PROGRESS, 0, running=True)
    shown: set[str] = set()  # DAGs lancés dont une ressource à faire a dit où ils en sont
    own_dag = {r.name: r.dag_id for r in d.resources if r.dag_id and r.dag_id not in groups}  # DAG nommé dans la fiche, sans être au catalogue

    def follow(dag_id: str, title: str, what: str, card: str = "", run: str | None = None) -> tuple[int, Step]:
        """La ligne d'un DAG lancé ; card : ce qu'elle ouvre tant qu'il n'a pas de suivi ; run : le DAG à relancer, si ce n'est pas lui (vide : aucun)."""
        x = live[dag_id]
        again = x.stopped_on == stack  # arrêté sur un autre environnement : le relancer partirait sur celui de l'écran
        run = dag_id if run is None else run
        button = ("En cours" if x.running else "Suivre") if not again else "Voir le suivi" if x.href else "" if run else "Ouvrir"
        return x.rank, Step(title, f"{x.text} · {what}", button, x.href or card or f"/deploiements/{d.slug}/dags", x.group, ticket=bool(x.href or card), run=run if again else "", running=x.running)

    to_do = _resources_to_do(d, milestones)

    def by_group(resource: str, run: str) -> None:
        """La ressource que son groupe a traitée en dernier, avec les lignes de son état."""
        x = outcomes[resource]
        step = _group_step(d, resource, x, to_do.get(resource, ""), stack, run)
        if x.running:
            following.append(({"run": 0, "ko": 0, "blocked": 0, "ok": 3}.get(x.state, 2), step))
        elif not x.green:
            failures.append(step)
        elif x.unlinked:
            noted.append(step)
        elif resource in to_do:
            close.append(replace(step, sub=f"{step.sub}, pas encore terminé dans Notion", group=IN_PROGRESS, button="" if run else "Ouvrir",
                                 href=cockpit.card_url(d.slug, "ressource", resource), ticket=True))
        else:
            passed.append(step)

    def outdated(dag_id: str, x: Outcome) -> bool:
        """Ce que live dit de ce DAG, le résultat du groupe le dit déjà : c'est lui qui tourne, ou un run d'avant, fini."""
        said = live[dag_id]
        if said.running:
            return x.running and dag_id == x.entry.dag_id
        return said.stopped_on == stack and said.rank == 0

    for resource, label in to_do.items():
        card, of = cockpit.card_url(d.slug, "ressource", resource), [e for e in dags if resource in e.resources]
        alone = [e for e in of if not e.is_group]
        best, newest = dags_of(states, resource), dag_page.latest(alone)
        first = best[0].dag_id if best else own_dag.get(resource, "")  # celui que lance sa ligne : le sien, jamais celui de son groupe
        lives = [e.dag_id for e in of if e.dag_id in live]
        if (x := outcomes.get(resource)) and all(outdated(dag_id, x) for dag_id in lives):
            shown.update(lives)
            by_group(resource, first)
        elif not of and not first:
            if can_create:
                create.append(Step(resource, f"{label} · pas encore de DAG", "Créer le DAG", card))
        elif lives:
            shown.update(lives)
            followed = states[min(lives, key=lambda dag_id: live[dag_id].rank)]
            again, what = (first, f"{followed.name} · {label}") if followed.is_group else (followed.dag_id, label)
            following.append(follow(followed.dag_id, resource, what, card, again))
        elif resource in told or any(e.state in ("ko", "warn") for e in alone):
            continue  # plus haut avec son erreur
        elif newest and newest.state == "lost":
            failures.append(Step(resource, f"{dag_page.STATES[newest.state].lower()} · {stack}", "Voir le suivi" if newest.watch else "Voir",
                                 group=dag_report.GROUPS[newest.state], at=newest.at, run=first, **_run_link(d, newest.watch)))
        elif newest:  # vert : le sien qui l'est, sinon celui qu'elle lance d'habitude
            green = min((e for e in alone if e.state == "ok"), key=_kind_rank, default=None)
            run = green.dag_id if green else first
            close.append(Step(resource, f"{label} · vert sur {stack}, pas encore terminé dans Notion", "" if run else "Ouvrir", card, IN_PROGRESS, run=run))
        elif not first:  # seul son groupe la traite : il se lance de sa vue, pas d'ici
            create.append(Step(resource, f"{label} · pas de DAG à elle, seulement celui du {min(of, key=_kind_rank).name}", "Créer le DAG" if can_create else "Ouvrir", card))
        else:
            choices = [e.dag_id for e in best] or [first]
            only = choices[0] if len(choices) == 1 else ""  # plusieurs DAGs au choix : sa carte les propose
            launch.append(Step(resource, f"{label} · pas encore lancé sur {stack}", "" if only else "Lancer", card, run=only))
    for resource, x in outcomes.items():  # plus à faire dans Notion, sans carte, ou d'un autre jalon
        if resource in to_do:
            continue
        own_dags = dags_of(everything, resource)
        run = own_dags[0].dag_id if own_dags else ""
        # hors de ce que montre l'écran, ou un échec du groupe qui est peut-être celui d'une autre : replié en bas
        aside = x.state == UNREAD or (narrowed and resource not in own)
        if not aside and all(outdated(e.dag_id, x) for e in [*own_dags, x.entry] if e.dag_id in live):
            shown.update(e.dag_id for e in own_dags)
            by_group(resource, run)
        elif run not in launched or launched[run].stopped_on:
            passed.append(_group_step(d, resource, x, "", stack, run))
    for dag_id in (live.keys() & own_states.keys()) - shown:  # lancé sur une ressource déjà terminée dans Notion : il garde aussi sa ligne
        e = states[dag_id]
        following.append(follow(dag_id, e.name, e.kind_label))
    found = [Section("erreurs", INJECTIONS, "", failures),
             Section("retours-cdp", ACTIONS, "autres cartes avec un retour", asked, shown=5),
             Section("tickets", ACTIONS, "autres actions", late + later, shown=7),  # les retards en tête
             Section("recette", ACTIONS, "autres retours de recette", fixes),
             Section("suivre", INJECTIONS, "", [s for _, s in sorted(following, key=lambda x: (x[0], x[1].title))]),  # lancés : ils restent à l'écran
             Section("lancer", INJECTIONS, "", launch),  # colonne « Injections » : tout est montré, elle défile
             Section(UNLINKED, INJECTIONS, "", unlinked),
             Section("verts", INJECTIONS, "", noted + close)]
    lines = {s.run for section in found for s in section.steps}
    passed += _others(d, everything, launched, lines | {s.run for s in passed}, stack)
    found += [Section("passes", INJECTIONS, f"déjà passés sur {stack}", sorted(passed, key=lambda s: s.title), shown=0),
              Section("creer", INJECTIONS, "", create)]
    return [s for s in found if s.steps]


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
    missing: list[str]  # ressources du jalon à faire, sans DAG, et sans client orchestrator où le créer
    ordered: bool  # l'ordre suit les dépendances déclarées dans l'orchestrator ; sinon celui de la liste
    new: list[dag_page.DagEntry] = field(default_factory=list)  # DAGs qui manquent, à créer avant de lancer ; dag_id : le nom de leur création (la ressource, ou dag_creation.GROUP + clé du groupe)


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
    return _cover([states[g["dags"][0].dag_id] for g in groups if g["dags"] and g["dags"][0].dag_id in states], resources)  # l'ETL du groupe d'abord


def _cover(dags: list[dag_page.DagEntry], resources: list[str]) -> list[dag_page.DagEntry]:
    todo = lambda e: {(e.customer, r) for r in e.resources if r in resources}
    left, found = {x for e in dags for x in todo(e)}, []
    while left:
        found.append(min(dags, key=lambda e: (-len(todo(e) & left), len(e.resources))))
        left -= todo(found[-1])
    return found


def _to_create(resource: str, customer: str) -> dag_page.DagEntry:
    return dag_page.DagEntry(resource, customer, "etl", resource, (resource,))


def _group_to_create(g: dict) -> dag_page.DagEntry:
    name = dag_creation.GROUP + group_view.key_of(g)
    return dag_page.DagEntry(name, g["customer"], "etl_group", dag_creation.label(name), tuple(g["resources"]))


def milestone_plan(group, states: dict, needs: dict, extra=(), groups=(), customer: str = "") -> Plan:
    """Les DAGs des injections à faire d'un jalon, dans l'ordre où les lancer (dag_page.launch_order). Pour chaque ressource, la
    sorte de DAG la plus complète (l'ETL s'il existe). groups : ceux de l'orchestrator, quand le jalon se lance par groupes
    (vue « Groupes ») ; une ressource dont aucun groupe n'a de DAG garde alors le sien. extra : des DAGs ajoutés à la demande
    (une ressource d'un autre jalon dont ceux-ci ont besoin). Lesquels peuvent partir : launch_checks.
    Les DAGs qui manquent sont à part (Plan.new) : par groupes, ceux des groupes du jalon qui n'en ont pas, à côté des DAGs que
    leurs ressources ont déjà ; sinon ceux des ressources sans DAG à elles (customer : le client orchestrator où les créer)."""
    wanted, missing = {x for x in extra if x in states}, []
    by_group = groups_for(group.to_inject, states, groups)
    treated = {r for e in by_group for r in e.resources}
    new = _cover([_group_to_create(g) for g in groups if not g["dags"]], [r for r in group.to_inject if r not in treated])
    grouped = {r for e in new for r in e.resources}
    wanted |= {e.dag_id for e in by_group}
    for resource in group.to_inject:
        covered = {e.customer for e in by_group if resource in e.resources}
        found = dags_of(states, resource)
        wanted |= {e.dag_id for e in found if e.customer not in covered}
        if not found and not covered and resource not in grouped:
            new.append(_to_create(resource, customer)) if customer else missing.append(resource)
    return Plan(dag_page.launch_order([e for x, e in states.items() if x in wanted], needs), missing, bool(needs), new)
