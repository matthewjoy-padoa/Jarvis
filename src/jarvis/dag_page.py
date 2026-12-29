"""Page « Tous les DAGs » d'un client (cockpit) : chaque DAG du catalogue avec son dernier run et son jalon.

Une liste dense à filtrer (type, dernier run, jalon, recherche), d'où on lance un DAG seul ou plusieurs à la suite. Rien de
nouveau ne part d'ici : le lancement est celui de l'onglet Injections (/actions/injection, aperçu et confirmation de dag.js),
l'enchaînement celui de sources/dag_chain.py (/actions/chaine : le suivant ne part que si le précédent finit vert).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from jarvis.models import DONE, IN_PROGRESS, Deployment, milestone_number
from jarvis.sources import dags as dag_catalogue
from jarvis.sources.dag_chain import INCOMPLETE  # ce qu'écrit le suivi (air.py) pour un run vert dont des tâches ont échoué
from jarvis.sources.dag_watch import EXIT_STATUS, RUN_STOPPED

CED = "ced"
KINDS = {"etl": "ETL", "transform_and_load": "Transform & load", "etl_group": "ETL de groupe",
         "transform_and_load-group": "Transform & load de groupe", CED: "CED"}
KIND_ORDER = list(KINDS)
GROUP_KINDS = ("etl_group", "transform_and_load-group")
# État du dernier run, ce qui coince d'abord. « warn » : Airflow dit le run vert, mais des tâches y ont échoué ou sont
# restées bloquées (c'est le suivi de Jarvis, air.py, qui le relève : « vert mais incomplet »).
STATES = {"ko": "En échec", "warn": "Réussi, incomplet", "run": "En cours", "ok": "Réussi", "lost": "Suivi interrompu", "none": "Jamais lancé"}
AIRFLOW_STATES = {"success": "ok", "failed": "ko", "running": "run", "queued": "run"}


LOST_WATCH = ("arrêté", "interrompu", "Airflow injoignable")  # le suivi s'est arrêté avant le run : son issue n'est pas connue


def watch_state(w) -> str:
    """État que le suivi de Jarvis donne à un run."""
    if w.group == IN_PROGRESS:
        return "run"
    if w.group == DONE:
        return "ok"
    if w.status in LOST_WATCH:
        return "lost"
    return "warn" if INCOMPLETE in (w.summary or "") else "ko"


GREEN, FAILED = EXIT_STATUS[0], EXIT_STATUS[1]
WORDS = {"suivi en cours": STATES["run"], GREEN: STATES["ok"], FAILED: STATES["ko"], RUN_STOPPED: "Arrêté", **dict.fromkeys(LOST_WATCH, STATES["lost"])}


def state_word(status: str, note: str = "") -> str:
    """L'état d'un run, d'une étape ou d'un enchaînement en clair (filtre « etat ») : les mots de STATES, les mêmes sur tous les
    écrans. note : le résumé du suivi, qui dit « vert mais incomplet » ; un état propre aux enchaînements garde son nom."""
    if status == FAILED and INCOMPLETE in (note or ""):
        return STATES["warn"]
    return WORDS.get(status) or status[:1].upper() + status[1:]


RECENT = timedelta(days=7)  # un échec plus vieux n'est plus « récent » : il reste dans la liste et l'historique


def recent_failures(watches, slug: str, listed=(), now: datetime | None = None) -> list:
    """Les échecs encore d'actualité d'un client, le plus récent d'abord : le dernier run suivi d'un DAG sur un environnement,
    fini en échec ou incomplet depuis moins de RECENT. Relancé depuis (en cours ou vert) ou arrêté par la personne : rien à dire.
    listed : les DagEntry du client, dont le dernier run d'après Airflow peut avoir été lancé ailleurs."""
    settled = {(e.dag_id, e.env) for e in listed if e.airflow and not e.watch and e.state in ("ok", "run")}
    last: dict[tuple, object] = {}
    for w in watches:
        if w.slug == slug and ((key := (w.dag_id, w.padoa_env)) not in last or w.started_at > last[key].started_at):
            last[key] = w
    found = [w for w in last.values() if watch_state(w) in ("ko", "warn") and w.status != RUN_STOPPED and (w.dag_id, w.padoa_env) not in settled and (now or datetime.now()) - (w.ended_at or w.started_at) < RECENT]
    return sorted(found, key=lambda w: w.started_at, reverse=True)


RUNS_SHOWN = 3  # derniers runs montrés dans le panneau d'un DAG


@dataclass
class DagEntry:
    dag_id: str
    customer: str
    kind: str  # clé de KINDS
    name: str  # ce que traite le DAG : sa ressource, son groupe, ou « documents » pour le CED
    resources: tuple[str, ...] = ()
    milestone: str = ""  # jalon inté des cartes d'injection de ses ressources (le plus petit numéro) ; vide : aucun
    runs: list = field(default_factory=list)  # suivis de ses runs (DagWatch), le plus récent d'abord
    airflow: dict | None = None  # son dernier run d'après Airflow (AirflowSource.last_runs), lancé d'ici ou non ; None : pas lu

    @property
    def kind_label(self) -> str:
        return KINDS.get(self.kind, self.kind)

    @property
    def is_group(self) -> bool:
        """Il traite tout un groupe de ressources."""
        return self.kind in GROUP_KINDS

    @property
    def last(self):
        return self.runs[0] if self.runs else None

    @property
    def state(self) -> str:
        """État de son dernier run (clé de STATES). Airflow fait foi quand il a pu être lu : un DAG lancé ailleurs que dans
        Jarvis a ainsi son état. Le suivi de Jarvis de ce même run le précise (vert mais incomplet). Sans Airflow, seuls
        les runs suivis par Jarvis comptent."""
        if self.airflow is None:
            return watch_state(self.last) if self.runs else "none"
        state = AIRFLOW_STATES.get(self.airflow.get("state", ""), "none")
        return "warn" if state == "ok" and self.watch and watch_state(self.watch) == "warn" else state

    @property
    def state_label(self) -> str:
        return STATES[self.state]

    def runs_on(self, stack: str) -> bool:
        """Il tourne en ce moment sur cette stack (ou on ne sait pas où) : un second lancement serait refusé."""
        return self.state == "run" and self.env in ("", stack)

    @property
    def run_id(self) -> str:
        """Le run dont parle son état."""
        if self.airflow is None:
            return self.last.run_id if self.last else ""
        return self.airflow.get("run_id", "")

    @property
    def watch(self):
        """Le suivi de Jarvis de ce run ; None s'il a été lancé ailleurs."""
        return next((w for w in self.runs if w.run_id and w.run_id == self.run_id), None)

    @property
    def at(self) -> datetime | None:
        """Quand ce run est parti, à l'heure d'ici."""
        try:
            return datetime.fromisoformat(self.airflow["at"]).astimezone().replace(tzinfo=None)
        except (KeyError, TypeError, ValueError):
            return self.watch.started_at if self.watch else None

    @property
    def env(self) -> str:
        """L'environnement de ce run ; "" : inconnu, ou jamais lancé."""
        return (self.last.padoa_env if self.last else "") if self.airflow is None else self.airflow.get("env") or ""

    @property
    def state_note(self) -> str:
        """D'où vient l'état affiché, en une phrase (info-bulle, panneau)."""
        if self.state == "warn":
            same = next((w for w in self.runs if INCOMPLETE in (w.summary or "")), None)
            return (same.summary if same else "") or "Run réussi dans Airflow, mais des tâches ont échoué."
        if self.airflow is None:
            return "D'après les runs suivis par Jarvis (Airflow n'a pas pu être lu)." if self.runs else "Jamais lancé depuis Jarvis (Airflow n'a pas pu être lu)."
        if not self.airflow:
            return "Aucun run de ce DAG dans Airflow."
        return f"Dernier run dans Airflow : {self.airflow.get('state') or 'état inconnu'}" + (f", sur {self.airflow['env']}" if self.airflow.get("env") else "") + "."

    @property
    def card(self) -> str:
        """« Carte » notée sur le lancement (journal des runs) : ce que traite le DAG."""
        return self.name

    @property
    def search(self) -> str:
        return " ".join([self.name, self.kind_label, self.dag_id, self.milestone, *self.resources]).lower()


def _milestone_order(name: str) -> tuple:
    number = milestone_number(name)
    return (not name, number is None, number or 0, name)


def entries(d: Deployment, watches=(), last_runs=None) -> list[DagEntry]:
    """Tous les DAGs du client au catalogue (ressource, groupe, CED), rangés par jalon puis par nom. last_runs(dag_ids) :
    le dernier run de chaque DAG d'après Airflow (AirflowSource.last_runs) ; absent ou None en retour : pas lu."""
    by_resource: dict[str, list[str]] = {}
    for a in d.injection_cards:
        if a.milestone:
            for r in a.resources:
                by_resource.setdefault(r, []).append(a.milestone)
    runs: dict[str, list] = {}
    for w in watches:
        if w.slug == d.slug:
            runs.setdefault(w.dag_id, []).append(w)

    def milestone(resources) -> str:
        return min((m for r in resources for m in by_resource.get(r, ())), key=_milestone_order, default="")

    found = [DagEntry(c.dag_id, c.customer, c.type, f"groupe {c.groupe}" if c.groupe else ", ".join(c.resources), tuple(c.resources),
                      milestone(c.resources), runs.get(c.dag_id, []))
             for c in dag_catalogue.dags_for(d.orchestrator)]
    found += [DagEntry(c["dag_id"], c["customer"], CED, "documents", tuple(c.get("ressources") or ()), milestone(c.get("ressources") or ()),
                       runs.get(c["dag_id"], []))
              for c in dag_catalogue.ced_for(d.orchestrator)]
    seen = last_runs([e.dag_id for e in found]) if last_runs and found else None
    if seen is not None:
        for e in found:
            e.airflow = seen.get(e.dag_id, {})
    kind_rank = {k: i for i, k in enumerate(KIND_ORDER)}
    return sorted(found, key=lambda e: (_milestone_order(e.milestone), e.name, kind_rank.get(e.kind, 99), e.dag_id))


def all_needs(needs: dict[str, set[str]]):
    """resource → tout ce dont elle a besoin, directement ou non (needs : {ressource: ressources nécessaires})."""
    upstream: dict[str, set[str]] = {}

    def of(resource: str) -> set[str]:
        if resource not in upstream:
            upstream[resource] = set()  # posé d'abord : une dépendance circulaire ne tourne pas en rond
            direct = needs.get(resource, set())
            upstream[resource] = direct | {r for d in direct for r in of(d)}
        return upstream[resource]

    return of


def latest(found) -> DagEntry | None:
    """Celui de ces DAGs dont le run compte : il tourne, sinon c'est le plus récent ; None : aucun n'a tourné."""
    return max((e for e in found if e.state != "none"), key=lambda e: (e.state == "run", e.at or datetime.min), default=None)


def in_order(items, before) -> list:
    """Chaque élément après ceux de before(élément) ; à égalité, ou en cas de cycle, l'ordre donné."""
    left, found = list(items), []
    while left:
        ready = next((x for x in left if not (before(x) - {x}) & set(left)), left[0])  # left[0] : cycle, on suit la liste
        found.append(ready)
        left.remove(ready)
    return found


def advised_ranks(found: list[DagEntry], needs: dict[str, set[str]]) -> dict[str, int]:
    """Rang conseillé de chaque DAG pour un enchaînement : un DAG passe après ceux qui traitent une ressource dont les
    siennes ont besoin, directement ou non (needs : {ressource: ressources nécessaires}, sources/dags.dependencies). À
    besoin égal, et quand deux DAGs ont besoin l'un de l'autre (groupes), l'ordre de la liste : jalon, puis nom. Trier des
    DAGs cochés par ce rang donne leur ordre conseillé, quels qu'ils soient. Vide sans dépendances connues."""
    if not needs:
        return {}
    needed = all_needs(needs)
    own = {e.dag_id: set(e.resources) for e in found}
    wanted = {e.dag_id: {r for mine in e.resources for r in needed(mine)} - own[e.dag_id] for e in found}
    # a passe avant b si b a besoin d'une ressource de a, et pas l'inverse
    after = {b: {a for a in own if a != b and own[a] & wanted[b] and not own[b] & wanted[a]} for b in own}
    return {dag: rank for rank, dag in enumerate(in_order(own, after.__getitem__))}


# Ce qu'un DAG fait en plus du sien : l'ETL d'une ressource comprend son transform & load ; celui d'un groupe, l'ETL et le
# transform & load de ses ressources.
REACH = {"etl": ("transform_and_load",), "etl_group": ("etl", "transform_and_load", "transform_and_load-group"), "transform_and_load-group": ("transform_and_load",)}


def covers(found: list[DagEntry]) -> dict[str, list[str]]:
    """Pour chaque DAG, ceux dont il fait déjà tout le travail : les lancer aussi traiterait deux fois les mêmes ressources."""
    return {e.dag_id: [o.dag_id for o in found if o.kind in REACH.get(e.kind, ()) and o.resources and set(o.resources) <= set(e.resources)] for e in found}


def launch_order(found: list[DagEntry], needs: dict[str, set[str]]) -> list[DagEntry]:
    """Ces DAGs dans l'ordre où les lancer à la suite : chacun après ceux du même client qui traitent une ressource dont les
    siennes ont besoin, directement ou non ; à égalité, l'ordre donné. Seuls ces DAGs comptent, pas le reste du catalogue.
    Deux groupes peuvent avoir besoin l'un de l'autre : le premier est alors celui à qui il manquera le moins de ressources."""
    needed = all_needs(needs)
    own = {e.dag_id: {(e.customer, r) for r in e.resources} for e in found}
    wanted = {e.dag_id: {(e.customer, r) for mine in e.resources for r in needed(mine)} - own[e.dag_id] for e in found}
    left, order, done = list(own), [], set()

    def blockers(dag: str) -> set[str]:
        """Les DAGs à placer avant lui, de proche en proche."""
        seen, follow = set(), [dag]
        while follow:
            wants = wanted[follow.pop()]
            new = [x for x in left if x not in seen and own[x] & wants]
            seen.update(new)
            follow += new
        return seen - {dag}

    while left:
        before = {dag: blockers(dag) for dag in left}
        # Prêt, ou dans une boucle que rien d'autre ne retient : un DAG derrière la boucle attend qu'elle soit passée.
        free = [dag for dag in left if all(dag in before[x] for x in before[dag])]
        coming = set().union(*(own[x] for x in left)) - done
        first = min(free, key=lambda dag: (bool(before[dag]), len(wanted[dag] & coming)))
        order.append(first)
        left.remove(first)
        done |= own[first]
    return sorted(found, key=lambda e: order.index(e.dag_id))


def facets(found: list[DagEntry]) -> dict[str, list[tuple[str, str, int]]]:
    """Filtres de la page : (valeur, libellé, nombre de DAGs) pour le type, le dernier run et le jalon ; rien de vide, sauf
    les états du dernier run, tous listés : la page les met à jour en direct, et un état vide peut se remplir."""
    def count(key, values, keep_empty=False):
        return [(value, label, n) for value, label in values if (n := sum(key(e) == value for e in found)) or keep_empty]
    milestones = sorted({e.milestone for e in found}, key=_milestone_order)
    return {"kind": count(lambda e: e.kind, KINDS.items()),
            "state": count(lambda e: e.state, STATES.items(), keep_empty=True),
            "milestone": count(lambda e: e.milestone, [(m, m or "Sans jalon") for m in milestones])}
