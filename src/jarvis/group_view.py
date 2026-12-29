"""Vue « Groupes » de la colonne « Injections » d'un client (cockpit) : tous ses groupes de ressources, et leur détail déplié.

Les groupes sont ceux que l'orchestrator définit pour le client, avec ou sans DAG à eux (sources/dags.all_groups). Un groupe
qui a son DAG se lance par lui. Sans lui, sa ligne propose de le créer (carte « groupe », main._group_card), et les DAGs de ses
ressources peuvent partir à la suite, en un enchaînement.

Déplié, un groupe montre ses ressources dans l'ordre de leurs dépendances, comme les étapes d'un enchaînement. Leur état vient
de leur dernier run : celui du groupe (l'état de ses tâches dans Airflow, AirflowSource.run_tasks, jamais leurs logs) ou celui de leur propre DAG,
s'il est plus récent. Les tâches d'un run ne sont lues que pour un groupe déplié.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from jarvis import cockpit, dag_page, dag_report
from jarvis.models import DONE, IN_PROGRESS, KO, TODO, Deployment
from jarvis.sources import dags as dag_catalogue

RESOURCE_KINDS = ("etl", "transform_and_load")  # DAG d'une seule ressource
# État d'une ressource : ceux d'un DAG (dag_page.STATES), plus ceux que seul un groupe connaît.
COLORS = {**dag_report.GROUPS, "wait": TODO, "blocked": KO, "unread": "other", "nodag": "other"}
FINISHED, FAILED, BLOCKED = {"success", "skipped", "removed"}, {"failed"}, "upstream_failed"
RUNNING, AFTER_FAILURE = {"running", "restarting", "deferred"}, {"up_for_retry", "up_for_reschedule"}
NAMED = 2  # tâches nommées sur la ligne d'une ressource ; les autres sont comptées


@dataclass
class Resource:
    """Une ressource du groupe, et où elle en est."""
    name: str
    state: str  # clé de COLORS
    text: str
    at: datetime | None = None  # départ du run de son propre DAG ; celui du groupe est dit sur la ligne du groupe
    notion: str = ""  # statut de sa carte d'injection
    dag_id: str = ""  # son propre DAG ; vide : elle n'en a pas
    href: str = ""  # sa carte ; vide : Notion ne la connaît pas pour ce client, elle n'a pas de carte

    @property
    def color(self) -> str:
        return COLORS[self.state]


@dataclass
class Group:
    name: str
    key: str  # la désigne dans une adresse (groupes dépliés)
    resources: list[Resource]
    color: str
    text: str
    at: datetime | None
    launch: list[str]  # DAGs que lance son bouton, dans l'ordre ; vide : aucun
    chained: bool  # pas de DAG de groupe : ces DAGs partent en un enchaînement
    busy: bool  # un DAG de ses ressources tourne ou va partir : son bouton dit « En cours »
    href: str = ""  # la carte du suivi de ce qui tourne, ou de son dernier run
    others: list[dag_page.DagEntry] = field(default_factory=list)  # ses autres DAGs (transform & load), lancés du détail
    create: str = ""  # il n'a pas de DAG à lui : la carte qui le crée ; vide : il en a un, ou Jarvis ne peut pas en créer
    unread: bool = False  # déplié, mais Airflow n'a pas donné l'état des tâches de son run
    progress: dict | None = None  # avancement de son run en cours (_cockpit_bits.html, dag_progress)
    around: str = ""  # échec d'une tâche qui n'est à aucune ressource (connexions, compte rendu…)
    remarks: list[str] = field(default_factory=list)  # à savoir avant de le lancer (cockpit.group_risks)
    failed: list[int] = field(default_factory=list)  # suivis de ses runs en erreur (le sien, ceux de ses ressources) : « Proposer une solution »

    @property
    def missing(self) -> list[str]:
        """Ressources que « Lancer » laisse de côté : ni DAG de groupe, ni DAG à elles."""
        return [r.name for r in self.resources if not r.dag_id] if self.chained else []


@dataclass
class View:
    here: list[Group]  # ceux du jalon affiché
    others: list[Group]


def short(names: list[str]) -> str:
    unique = list(dict.fromkeys(names))
    return ", ".join(unique[:NAMED]) + (f" et {len(unique) - NAMED} autre{'s' if len(unique) > NAMED + 1 else ''}" if len(unique) > NAMED else "")


def key_of(found: dict) -> str:
    """Ce qui désigne un groupe (sources/dags.all_groups) dans une adresse."""
    return f"{found['customer']}.{found['groupe']}"


def owner(task_id: str, resources: set[str]) -> str:
    """La ressource dont s'occupe une tâche d'un DAG de groupe, d'après ses blocs : « transform_and_load_<ressource> » ou
    « extract_<ressource> » dans un ETL de groupe, « <ressource> » dans un transform & load de groupe. Vide : aucune."""
    for block in task_id.split(".")[:-1]:
        for name in (block, block.removeprefix("transform_and_load_"), block.removeprefix("extract_")):
            if name in resources:
                return name
    return ""


def resources_in(tasks: list[dict]) -> set[str]:
    """Les ressources que ces tâches nomment elles-mêmes, par un bloc « transform_and_load_<ressource> ». Pas par « extract_… » :
    l'orchestrator a aussi un bloc « extract_archive »."""
    prefix = "transform_and_load_"
    return {block.removeprefix(prefix) for t in tasks for block in t["task"].split(".")[:-1] if block.startswith(prefix)}


def step(task_id: str) -> str:
    """Le nom court d'une tâche, sans ses blocs."""
    return task_id.rsplit(".", 1)[-1]


def by_resource(tasks: list[dict] | None, resources) -> dict[str, list[dict]]:
    """Les tâches d'un run rangées par ressource ; sous une clé vide, celles qui n'en nomment aucune."""
    names, found = set(resources), {}
    for t in tasks or ():
        found.setdefault(owner(t["task"], names), []).append(t)
    return found


def from_tasks(tasks: list[dict], over: bool, stopped: bool = False) -> tuple[str, str]:
    """(état, texte) d'une ressource d'après ses tâches dans le run du groupe ; over : ce run est fini ; stopped : la personne
    l'a arrêté, et une tâche sautée peut alors être une tâche jamais partie (DagEntry.stopped)."""
    states = Counter(t["state"] for t in tasks)
    done = sum(states[s] for s in FINISHED)
    count = f"{done}/{len(tasks)} tâches"
    if failed := [step(t["task"]) for t in tasks if t["state"] in FAILED]:
        return "ko", f"en échec : {short(failed)}"
    if states[BLOCKED]:
        return "blocked", "arrêtée : une tâche avant elle a échoué"
    if done == len(tasks):
        if not states["success"]:
            return "none", "sautée"
        return ("none", "groupe arrêté, peut-être pas finie") if stopped and states["skipped"] else ("ok", "vert")
    if over:
        return "none", f"pas finie · {count}"
    if active := [step(t["task"]) for t in tasks if t["state"] in RUNNING]:
        return "run", f"en cours : {short(active)} · {count}"
    if any(t["state"] in AFTER_FAILURE for t in tasks):
        return "run", f"nouvel essai prévu · {count}"
    return ("run", f"en cours · {count}") if done else ("wait", "en attente")


def _progress(tasks: list[dict], resources: set[str]) -> dict:
    """L'avancement d'un run, au format de air.progress ; les échecs sont dits sur la ligne de leur ressource."""
    label = lambda t: " · ".join(filter(None, (owner(t["task"], resources), step(t["task"]))))
    active = [t for t in tasks if t["state"] in RUNNING]
    finished = sum(t["state"] in FINISHED for t in tasks)
    stuck = sum(t["state"] in FAILED or t["state"] == BLOCKED for t in tasks)
    return {"total": len(tasks), "finies": finished, "en_cours": [{"tache": label(t), "depuis": t["start"]} for t in active],
            "en_attente": len(tasks) - finished - len(active) - stuck, "echecs": [], "amont": 0, "vague": None, "max_relances": 0}


def _group(d: Deployment, found: dict, states: dict, active: dict, needs: dict, needed, dags_of: dict, stack: str, cards: dict, known: set[str], is_open: bool, run_tasks, can_create: bool) -> Group:
    key, names = key_of(found), dag_page.in_order(found["resources"], needed)
    own_dags = [states[c.dag_id] for c in found["dags"] if c.dag_id in states]  # l'ETL du groupe d'abord
    run = dag_page.latest(own_dags)
    tasks = None
    if run and is_open:
        tasks = run_tasks(run.dag_id, run.run_id, run.state != "run")
    everything, tasks_of = set(names), by_resource(tasks, names)

    resources, from_group = [], 0
    for name in names:
        of = dags_of.get((found["customer"], name), [])
        own, alive = dag_page.latest(of), next((active[e.dag_id] for e in of if e.dag_id in active), None)
        line = Resource(name, "none", "jamais lancée", notion=cards.get(name, ""), dag_id=of[0].dag_id if of else "",
                        href=cockpit.card_url(d.slug, "ressource", name) if name in cards or name in known else "")
        if alive:
            line.state, line.text = "run" if alive.running or alive.group == IN_PROGRESS else "wait", alive.text
        elif own and own.state == "run":
            line.state, line.text = "run", "en cours, lancée hors de Jarvis"
        elif run and (run.state == "run" or not own or (run.at or datetime.min) >= (own.at or datetime.min)):
            from_group += 1
            if tasks_of.get(name):
                line.state, line.text = from_tasks(tasks_of[name], run.state != "run", run.stopped)
            elif run.state == "ok":
                line.state, line.text = "ok", "vert"
            else:
                line.state, line.text = "unread", "état inconnu" if is_open else "lecture…"
        elif own:
            line.state, line.text, line.at = own.state, {"ok": "vert", "warn": "vert, incomplet", "ko": "en échec", "lost": "suivi interrompu"}[own.state], own.at
        elif not of and not own_dags:
            line.state, line.text = "nodag", "pas de DAG"
        resources.append(line)

    count = Counter(r.state for r in resources)
    alive = next((active[e.dag_id] for e in own_dags if e.dag_id in active), None)
    busy = bool(alive or count["run"] or count["wait"] or (run and run.state == "run"))
    broken = count["ko"] + count["blocked"] + count["warn"]
    green = f"{count['ok']}/{len(resources)} verte{'s' if count['ok'] > 1 else ''} sur {stack}"
    if alive:
        text = alive.text
    elif run and run.state == "run":
        text = "en cours, lancé hors de Jarvis"
    elif busy:
        text = f"en cours : {short([r.name for r in resources if r.state == 'run'] or [r.name for r in resources if r.state == 'wait'])} · {green}"
    elif run and from_group == len(resources):
        text = f"{dag_page.STATES[run.state].lower() if run.state != 'ok' else 'vert'} sur {stack}"
    elif count["ok"] or broken:
        text = green + (f" · {broken} en échec" if broken else "")
    else:
        text = f"jamais lancé sur {stack}" if own_dags or any(r.dag_id for r in resources) else "aucun DAG"
    failed = broken or (run and from_group and run.state in ("ko", "warn"))
    launch = [own_dags[0].dag_id] if own_dags else list(dict.fromkeys(r.dag_id for r in resources if r.dag_id))
    following = next((x.href for x in ([alive] if alive else [active[r.dag_id] for r in resources if r.dag_id in active]) if x.href), "")
    last = cockpit.card_url(d.slug, "suivi", run.watch.id) if run and run.watch else ""
    lost = [step(t["task"]) for t in tasks_of.get("", ()) if t["state"] in FAILED]
    # ses runs en erreur suivis par Jarvis : celui de son DAG s'il compte encore, puis ceux des DAGs de ses ressources
    failed_runs = [e.watch.id for e in ([run] if run and from_group else []) + [dag_page.latest(dags_of.get((found["customer"], r.name), [])) for r in resources]
                   if e and e.state in ("ko", "warn") and e.watch]
    return Group(
        found["groupe"], key, resources, IN_PROGRESS if busy else KO if failed else DONE if count["ok"] == len(resources) else TODO, text,
        None if busy else max([r.at for r in resources if r.at] + ([run.at] if from_group and run.at else []), default=None), launch, not own_dags, busy, following or last, own_dags[1:],
        cockpit.card_url(d.slug, "groupe", key) if can_create and not own_dags else "",
        unread=bool(run) and is_open and tasks is None, progress=(run.watch.progress if run.watch else None) or _progress(tasks, everything) if tasks and run.state == "run" else None,
        around=f"Hors des ressources, en échec : {short(lost)}" if lost else "",
        failed=list(dict.fromkeys(failed_runs)),
        remarks=cockpit.group_risks(d, names if own_dags else [r.name for r in resources if r.dag_id], not own_dags or own_dags[0].kind == "etl_group", needs) if is_open and not busy else [])


def build(d: Deployment, groups: list[dict], states: dict, live: dict, needs: dict, stack: str, run_tasks, milestone=None, opened=(), can_create=False) -> View:
    """groups : sources/dags.all_groups. states : next_steps.dag_states. live : où en sont les DAGs lancés (main._live_dags).
    run_tasks : AirflowSource.run_tasks. milestone : le jalon affiché (cockpit.MilestoneGroup) ; None : tous.
    opened : les clés des groupes dépliés. can_create : Jarvis peut créer un DAG sur la branche du clone."""
    cards = {r: line["cards"][0].status for line in d.injection_lines for r in line["resources"]}
    here = {r for line, _ in milestone.lines for r in line["resources"]} if milestone else set()
    opened, known = set(opened), {r.name for r in d.resources}
    active, needed = {k: x for k, x in live.items() if not x.stopped_on}, dag_page.all_needs(needs)
    dags_of: dict[tuple[str, str], list] = {}  # (client, ressource) → ses propres DAGs, le plus complet d'abord
    for e in sorted((e for e in states.values() if e.kind in RESOURCE_KINDS), key=lambda e: dag_catalogue.TYPE_ORDER[e.kind]):
        for r in e.resources:
            dags_of.setdefault((e.customer, r), []).append(e)
    view = View([], [])
    for found in groups:
        group = _group(d, found, states, active, needs, needed, dags_of, stack, cards, known, key_of(found) in opened, run_tasks, can_create)
        (view.here if here & set(found["resources"]) else view.others).append(group)
    return view
