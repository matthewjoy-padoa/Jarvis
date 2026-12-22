"""Créer le DAG qui manque à une ressource d'un client, dans le clone de travail de l'orchestrator, sur la branche choisie.

Quand aucun DAG du catalogue ne traite une ressource, le cockpit propose de le créer. La carte demande sur quelle branche :
par défaut celle où se trouve le clone, à remplacer par le nom d'une autre. Jarvis crée alors cette branche à partir de
l'actuelle (ou s'y place si elle existe déjà), puis ouvre une discussion Claude dans le clone.
Claude n'y modifie rien sans qu'on l'accepte dans la discussion, ne committe pas et ne lance aucun DAG. Une fois le
fichier changé, Jarvis régénère le catalogue (sources/dag_source.py suit la branche du clone) et le bouton « Lancer »
remplace « Créer le DAG ».
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from jarvis.config import child_environment
from jarvis.models import Deployment

CATEGORY = "création DAG"  # AgentRun.category de ces discussions
DECLARATIONS = "dags/config_deployment.py"  # où l'orchestrator déclare les DAGs de chaque client


PROTECTED = ("main", "master")  # on n'y va pas pour créer un DAG : une branche par sujet


def proposed_branch(d: Deployment, resource: str = "") -> str:
    """Nom suggéré pour une nouvelle branche : client de l'orchestrator, ressource, « dag » ; sans ressource (plusieurs
    DAGs d'un coup) : client, « dags »."""
    return re.sub(r"[^a-z0-9_]+", "_", f"{(d.orchestrator or [d.slug])[0]}_{resource + '_dag' if resource else 'dags'}".lower()).strip("_")


def default_branch(d: Deployment, resource: str, current: str) -> str:
    """Branche préremplie dans la carte : celle où se trouve le clone ; sur une branche principale, le nom suggéré (on n'y
    crée pas de DAG directement)."""
    return proposed_branch(d, resource) if current in PROTECTED or not current else current


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60, check=False,
                          stdin=subprocess.DEVNULL, env={**child_environment(), "GIT_TERMINAL_PROMPT": "0"})


def place_on_branch(repo: Path, name: str, current: str) -> tuple[str, str]:
    """Place le clone sur la branche demandée : (ce qui a été fait, "") ou ("", ce qui l'empêche). Créée à partir de la
    branche actuelle si elle n'existe pas (les modifications en cours suivent), rejointe sinon ; le nom de la branche
    actuelle ne change rien. Rien n'est commité ni poussé."""
    if name == current:
        return f"sur la branche {name}, où se trouve ton clone", ""
    if name in PROTECTED:
        return "", f"Pas de création de DAG sur {name} : choisis une branche à toi."
    try:
        if _git(repo, "check-ref-format", "--branch", name).returncode != 0:
            return "", f"« {name} » n'est pas un nom de branche valide (pas d'espace, ni « .. », ni « ~ ^ : ? * [ »)."
        exists = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}").returncode == 0
        done = _git(repo, "switch", name) if exists else _git(repo, "switch", "-c", name)
    except (OSError, subprocess.SubprocessError) as e:
        return "", f"git n'a pas répondu dans le clone de l'orchestrator ({e.__class__.__name__})."
    if done.returncode != 0:
        why = (done.stderr.strip().splitlines() or ["raison inconnue"])[-1]
        return "", f"Impossible de {'rejoindre' if exists else 'créer'} la branche {name} : {why}"
    return (f"sur la branche {name}, qui existait déjà" if exists else f"sur la branche {name}, créée à partir de {current}"), ""


BRANCHES_SHOWN = 12  # branches proposées par le bouton « Branche » : les dernières sur lesquelles on a commité


def branches(repo: Path) -> list[str]:
    """Branches locales du clone, celle du dernier commit d'abord, sans les branches principales (on n'y travaille pas
    d'ici). Vide si git ne répond pas."""
    try:
        out = _git(repo, "for-each-ref", "--sort=-committerdate", "--format=%(refname:short)", "refs/heads")
    except (OSError, subprocess.SubprocessError):
        return []
    names = [name for name in out.stdout.splitlines() if name and name not in PROTECTED] if out.returncode == 0 else []
    return names[:BRANCHES_SHOWN]


def head(repo: Path) -> str:
    """Commit où se trouve le clone (abrégé) ; vide si git ne répond pas."""
    try:
        out = _git(repo, "rev-parse", "--short", "HEAD")
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def title(d: Deployment, resources: "str | list[str]") -> str:
    """Nom de la discussion : la ressource, ou leur nombre quand il y en a plusieurs."""
    names = [resources] if isinstance(resources, str) else list(resources)
    return f"Créer le DAG · {d.client} · {names[0]}" if len(names) == 1 else f"Créer {len(names)} DAGs · {d.client}"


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


def brief(d: Deployment, resources: "str | list[str]", branch: str, commit: str, mappings_written: bool = False) -> str:
    """Ce que Claude reçoit : la ou les déclarations à ajouter, sur quelle branche, et rien d'autre. Créer un DAG est une
    modification courte de l'orchestrator : pas d'exploration, pas de vérification. mappings_written : Jarvis vient d'écrire
    les mappings de ces ressources (dag_mappings.py) : Claude n'y touche pas."""
    written = ("\n- Jarvis vient d'écrire les mappings de ces ressources dans le dossier du client (src/mappings, fichiers non commités) :"
               "\n  n'y touche pas et ne les relis pas." if mappings_written else "")
    names = [resources] if isinstance(resources, str) else list(resources)
    customers = ", ".join(d.orchestrator)
    what = f"du DAG qui manque pour la ressource {names[0]}" if len(names) == 1 else f"des DAGs qui manquent pour les ressources {', '.join(names)}"
    return f"""Ajoute dans {DECLARATIONS} la déclaration {what} du client {d.client} (logiciel {d.software} ; dans l'orchestrator : {customers}).

Tu es dans le clone de travail de l'orchestrator, sur la branche {branch} (commit {commit}) : Jarvis vient d'y placer le
clone, à la demande de la personne. Ne change pas de branche, n'en crée pas, ne committe pas et ne pousse rien.

C'est une modification courte et connue : calque chaque déclaration sur celles des autres ressources de ce client dans ce
fichier, et propose la modification tout de suite, en une seule fois. Pas d'exploration du dépôt, pas de test, pas de
vérification.

Règles :
- N'ajoute que la déclaration. Si une ressource demande plus (extraction, mapping, transformation), ne l'écris pas : dis-le
  en une ligne.
- Ne lance aucun DAG, et ne lis pas les logs des DAGs Airflow.{written}
- Réponds en trois lignes au plus : ce que tu as ajouté, et la branche ({branch})."""
