"""Catalogue des DAGs d'injection (généré par sync/dags/generer_catalogue.py depuis la config de l'orchestrator) :
quels DAGs peuvent injecter les ressources d'une carte. Celui du clone orchestrator local (data/dags/catalogue.json,
généré par sources/dag_source.py) ; à défaut, le catalogue versionné sync/dags/catalogue.json (copie figée de main)."""

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from jarvis.config import PROJECT_ROOT, data_dir

CATALOGUE = PROJECT_ROOT / "sync" / "dags" / "catalogue.json"
LOCAL = data_dir() / "dags" / "catalogue.json"  # catalogue du clone orchestrator local, s'il a été généré
# Ordre de proposition : DAG de la ressource seule d'abord, puis DAG du groupe qui la contient.
TYPE_ORDER = {"etl": 0, "transform_and_load": 1, "etl_group": 2, "transform_and_load-group": 3}
TYPE_LABELS = {
    "etl": "ETL ressource",
    "transform_and_load": "Transform & load ressource",
    "etl_group": "ETL groupe",
    "transform_and_load-group": "Transform & load groupe",
}


@dataclass(frozen=True)
class DagChoice:
    dag_id: str
    customer: str
    type: str
    groupe: str
    resources: tuple[str, ...]  # ressources de la carte traitées par ce DAG

    @property
    def label(self) -> str:
        what = f"groupe {self.groupe}" if self.groupe else ", ".join(self.resources)
        return f"{TYPE_LABELS.get(self.type, self.type)} · {what} ({self.customer})"

    @property
    def short(self) -> str:
        """Libellé court, là où la ligne dit déjà la ressource : « ETL », « Transform & load », « ETL groupe medical »."""
        kind = TYPE_LABELS.get(self.type, self.type)
        return f"{kind} {self.groupe}" if self.groupe else kind.removesuffix(" ressource")


@lru_cache(maxsize=4)
def _load(path: str, mtime: float) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def catalogue(path: Path | None = None) -> dict:
    """Le catalogue demandé, sinon celui du clone local, sinon le versionné (relu seulement s'il a changé)."""
    for candidate in [path] if path else [LOCAL, CATALOGUE]:
        try:
            return _load(str(candidate), candidate.stat().st_mtime)
        except FileNotFoundError:
            continue
    return {"clients": {}}


def dags_for(customers: list[str], resources: list[str] | None = None, path: Path | None = None) -> list[DagChoice]:
    """DAGs des clients orchestrator donnés qui traitent au moins une des ressources de la carte.
    Sans liste de ressources (None) : tous leurs DAGs, pour la commande « >dag » de la palette."""
    choices, clients = [], catalogue(path)["clients"]
    for customer in customers:
        for dag_id, dag in ((clients.get(customer) or {}).get("dags") or {}).items():
            hit = tuple(dag["ressources"]) if resources is None else tuple(r for r in dag["ressources"] if r in resources)
            if hit:
                choices.append(DagChoice(dag_id, customer, dag["type"], dag.get("groupe", ""), hit))
    return sorted(choices, key=lambda c: (TYPE_ORDER.get(c.type, 9), c.customer, c.dag_id))


def groups_for(customers: list[str], path: Path | None = None) -> list[dict]:
    """Groupes de ressources des clients orchestrator, d'après leurs DAG de groupe :
    {groupe, customer, resources, dags: [DagChoice]} (l'ETL du groupe d'abord, puis son transform & load)."""
    groups: dict[tuple[str, str], dict] = {}
    for c in dags_for(customers, path=path):
        if c.groupe:
            group = groups.setdefault((c.customer, c.groupe), {"groupe": c.groupe, "customer": c.customer, "resources": c.resources, "dags": []})
            group["dags"].append(c)
    return sorted(groups.values(), key=lambda g: (g["customer"], g["groupe"]))


def ced_for(customers: list[str], path: Path | None = None) -> list[dict]:
    """DAG CED de chaque client orchestrator : {customer, dag_id, ressources: {ressource: [{requete, niveau}]}}."""
    out, clients = [], catalogue(path)["clients"]
    for customer in customers:
        ced = (clients.get(customer) or {}).get("ced")
        if ced:
            out.append({"customer": customer, **ced})
    return out


class MappingKind(NamedTuple):
    label: str
    help: str
    launch: str  # « stack » (choix de la stack), « sans stack » (le DAG n'a pas padoa_env), « airflow » (paramètres à fournir dans Airflow)


# DAGs de mapping (sans ressource), par type (valeur de DagName ; liste du générateur : MAPPING_DAG_NAMES).
# Paramètres dans l'orchestrator (dags/dag_params/dag_params.py) : EXTRACT (avec padoa_env) pour les trois « mapping-* »,
# REVERSE_MAPPING (sans padoa_env) pour reverse-mappings ; mapping-tracking exige un Google Sheet : à lancer depuis Airflow.
MAPPING_KINDS = {
    "mapping-location": MappingKind("Lieux", "Génère le mapping des lieux (centres, salles)", "stack"),
    "mapping-standard": MappingKind("Standard", "Génère les mappings standard du client", "stack"),
    "mapping-user_sector": MappingKind("Secteurs utilisateurs", "Génère le mapping des secteurs des utilisateurs", "stack"),
    "reverse-mappings": MappingKind("Mappings inverses", "Réécrit les mappings à partir de leur état actuel", "sans stack"),
    "mapping-tracking": MappingKind("Suivi des mappings", "Crée les pages de suivi dans Notion depuis un Google Sheet", "airflow"),
}
MAPPING_ORDER = {kind: i for i, kind in enumerate(MAPPING_KINDS)}


@dataclass(frozen=True)
class MappingChoice:
    dag_id: str
    customer: str
    type: str

    @property
    def kind(self) -> MappingKind:
        """Libellé, aide et mode de lancement ; un type inconnu de Jarvis n'est pas lancé d'ici (« airflow »)."""
        return MAPPING_KINDS.get(self.type) or MappingKind(self.type, "", "airflow")


def mappings_for(customers: list[str], path: Path | None = None) -> list[MappingChoice]:
    """DAGs de mapping actifs des clients orchestrator donnés, dans l'ordre de MAPPING_KINDS."""
    clients = catalogue(path)["clients"]
    choices = [MappingChoice(dag_id, customer, kind) for customer in customers
               for dag_id, kind in ((clients.get(customer) or {}).get("mappings") or {}).items()]
    return sorted(choices, key=lambda m: (m.customer, MAPPING_ORDER.get(m.type, len(MAPPING_ORDER))))


def dag_customer(customers: list[str], dag_id: str, path: Path | None = None) -> str:
    """Client orchestrator dont ce DAG se lance depuis Jarvis (injection, CED, ou mapping qui ne se lance pas depuis
    Airflow seulement) ; "" sinon. Sert à refuser un DAG inconnu et à rattacher le suivi du run au bon client."""
    clients = catalogue(path)["clients"]
    for customer in customers:
        entry = clients.get(customer) or {}
        kind = (entry.get("mappings") or {}).get(dag_id)
        if dag_id in (entry.get("dags") or {}) or dag_id == (entry.get("ced") or {}).get("dag_id") or \
                (kind and MappingChoice(dag_id, customer, kind).kind.launch != "airflow"):
            return customer
    return ""


def known_dag(customers: list[str], dag_id: str, path: Path | None = None) -> bool:
    return bool(dag_customer(customers, dag_id, path))


def softwares_of(customers: list[str], path: Path | None = None) -> set[str]:
    """Logiciels des clients orchestrator d'après le catalogue, et leur racine, comme dans les scopes des titres de PR
    (« preventiel_postgres » → aussi « preventiel », « medtra_4 » → aussi « medtra »)."""
    clients = catalogue(path)["clients"]
    found = {str(name).lower() for c in customers if (name := (clients.get(c) or {}).get("logiciel"))}
    return found | {name.split("_")[0] for name in found}
