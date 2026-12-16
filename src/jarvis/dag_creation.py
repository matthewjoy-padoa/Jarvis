"""Créer le DAG qui manque à une ressource d'un client, sur la branche où se trouve le clone de travail de l'orchestrator.

Quand aucun DAG du catalogue ne traite une ressource, le cockpit propose de le créer : Jarvis ouvre une discussion Claude
dans le clone, sur sa branche telle qu'elle est (celle d'où viennent les DAGs proposés, sources/dag_source.py). Claude n'y
modifie rien sans qu'on l'accepte dans la discussion, ne committe pas et ne lance aucun DAG. Une fois le fichier changé,
Jarvis régénère le catalogue et le bouton « Lancer » remplace « Créer le DAG ».
"""
from __future__ import annotations

from jarvis.models import Deployment

CATEGORY = "création DAG"  # AgentRun.category de ces discussions
DECLARATIONS = "dags/config_deployment.py"  # où l'orchestrator déclare les DAGs de chaque client


def title(d: Deployment, resource: str) -> str:
    return f"Créer le DAG · {d.client} · {resource}"


def problem(d: Deployment, resource: str, known: list[str], source: dict, exists: bool) -> str:
    """Ce qui empêche de proposer la création ("" : rien). known : les ressources du client ; source : l'état de la source
    des DAGs (DagSource.status) ; exists : un DAG du catalogue traite déjà la ressource."""
    if resource not in known:
        return f"{resource} n'est pas une ressource de {d.client}."
    if exists:
        return f"Un DAG traite déjà {resource} : il se lance d'ici."
    if not d.orchestrator:
        return f"{d.client} n'a pas de client orchestrator dans sa configuration : renseigne sa clé avant de créer un DAG."
    if not source.get("local") or not source.get("label"):
        return "Jarvis lit le catalogue figé du dépôt, pas ton clone orchestrator : sans clone, pas de branche où créer le DAG (réglage ORCHESTRATOR_DIR)."
    return ""


def brief(d: Deployment, resource: str, branch: str, commit: str) -> str:
    """Ce que Claude reçoit : quoi créer, sur quelle branche, et ce qu'il ne fait pas."""
    customers = ", ".join(d.orchestrator)
    return f"""Crée le DAG qui manque pour injecter la ressource {resource} du client {d.client} (logiciel {d.software} ; dans l'orchestrator : {customers}).

Tu es dans le clone de travail de l'orchestrator, sur la branche {branch} (commit {commit}). Travaille sur cette branche,
telle qu'elle est : ne change pas de branche, n'en crée pas, ne committe pas et ne pousse rien. La personne relira et
committera elle-même.

Aujourd'hui, aucun DAG de ce client ne traite {resource} dans {DECLARATIONS} : c'est ce fichier que Jarvis lit pour
proposer les DAGs à lancer.

À faire, dans l'ordre :
1. Regarde comment les DAGs de ce client y sont déclarés, et comment {resource} l'est pour un autre client du même logiciel.
2. Dis en deux lignes ce que tu vas ajouter et où, puis propose la modification : elle te sera accordée ou refusée dans la
   discussion.
3. Vérifie que le fichier se charge encore, sans lancer de DAG.
4. Termine par ce que tu as changé, fichier par fichier, et par ce qui manque encore avant de pouvoir lancer.

Règles :
- N'ajoute que la déclaration du DAG. Si la ressource demande plus (extraction, mapping, transformation, requête à écrire),
  ne l'écris pas : liste ce qui manque.
- Ne lance aucun DAG, et ne lis pas les logs des DAGs Airflow.
- Rappelle la branche ({branch}) dans ta réponse finale."""
