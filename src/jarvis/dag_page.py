"""Page « Tous les DAGs » d'un client (cockpit) : chaque DAG du catalogue avec son dernier run et son jalon.

Une liste dense à filtrer (type, dernier run, jalon, recherche), d'où on lance un DAG seul ou plusieurs à la suite. Rien de
nouveau ne part d'ici : le lancement est celui de l'onglet Injections (/actions/injection, aperçu et confirmation de dag.js),
l'enchaînement celui de sources/dag_chain.py (/actions/chaine : le suivant ne part que si le précédent finit vert).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from jarvis.models import DONE, IN_PROGRESS, Deployment, milestone_number
from jarvis.sources import dags as dag_catalogue

CED = "ced"
KINDS = {"etl": "ETL", "transform_and_load": "Transform & load", "etl_group": "ETL de groupe",
         "transform_and_load-group": "Transform & load de groupe", CED: "CED"}
KIND_ORDER = list(KINDS)
STATES = {"ko": "En échec", "run": "En cours", "ok": "OK", "none": "Jamais lancé"}  # dernier run suivi, ce qui coince d'abord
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

    @property
    def kind_label(self) -> str:
        return KINDS.get(self.kind, self.kind)

    @property
    def last(self):
        return self.runs[0] if self.runs else None

    @property
    def state(self) -> str:
        """État de son dernier run suivi : ok, ko, run (en cours) ou none (jamais lancé depuis Jarvis)."""
        if not self.runs:
            return "none"
        return {DONE: "ok", IN_PROGRESS: "run"}.get(self.last.group, "ko")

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


def entries(d: Deployment, watches=()) -> list[DagEntry]:
    """Tous les DAGs du client au catalogue (ressource, groupe, CED), rangés par jalon puis par nom."""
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
    kind_rank = {k: i for i, k in enumerate(KIND_ORDER)}
    return sorted(found, key=lambda e: (_milestone_order(e.milestone), e.name, kind_rank.get(e.kind, 99), e.dag_id))


def facets(found: list[DagEntry]) -> dict[str, list[tuple[str, str, int]]]:
    """Filtres de la page : (valeur, libellé, nombre de DAGs) pour le type, le dernier run et le jalon ; rien de vide."""
    def count(key, values):
        return [(value, label, n) for value, label in values if (n := sum(key(e) == value for e in found))]
    milestones = sorted({e.milestone for e in found}, key=_milestone_order)
    return {"kind": count(lambda e: e.kind, KINDS.items()),
            "state": count(lambda e: e.state, STATES.items()),
            "milestone": count(lambda e: e.milestone, [(m, m or "Sans jalon") for m in milestones])}
