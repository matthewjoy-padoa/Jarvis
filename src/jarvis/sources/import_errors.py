"""Ce qu'Airflow dit du chargement des DAGs, réduit à ses causes.

Une seule ligne fausse dans un fichier partagé (dags/config_deployment.py) fait échouer tous les fichiers de DAG qui le
lisent : Airflow donne alors une erreur par fichier, toutes pour la même raison. Ici, une cause = un message et l'endroit du
code qui le provoque, avec les fichiers touchés.

Ces erreurs viennent de la lecture du code par Airflow (GET /importErrors), jamais du log d'un run. Leur texte est montré à
l'écran seulement : un agent ne reçoit que le nom des fichiers (launch_checks.brief).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

FRAME = re.compile(r'^\s*File "([^"]+)", line (\d+)', re.MULTILINE)
MESSAGE_CHARS = 300


@dataclass(frozen=True)
class Cause:
    message: str  # « AttributeError: … »
    where: str  # « dags/config_deployment.py:2486 » ; vide si la trace ne montre aucun fichier du dépôt
    files: tuple[str, ...]  # fichiers de DAG qu'elle empêche de charger


@dataclass(frozen=True)
class Trouble:
    """Pourquoi des DAGs d'un client manquent dans Airflow (AirflowSource.trouble)."""
    causes: tuple[Cause, ...] = ()  # la plus répandue d'abord
    missing: tuple[str, ...] = ()  # DAGs du client qu'Airflow n'a pas, ou plus à jour
    total: int = 0  # DAGs du client au catalogue
    inactive: tuple[str, ...] = ()  # clients orchestrator absents de active_clients
    stopped: bool = False  # le programme d'Airflow qui lit les fichiers de DAG ne tourne plus


def short_name(filename: str) -> str:
    """Chemin d'un fichier de DAG sans le dossier où Airflow l'a monté."""
    return filename.rsplit("/dags/", 1)[-1] if filename.startswith("/") else filename


def _where(filename: str, frames: list[tuple[str, str]]) -> str:
    """Le dernier endroit du dépôt par où passe l'erreur (pas une bibliothèque). La racine du dépôt se déduit du fichier de
    DAG lui-même, premier de la trace ; à défaut, tout ce qui est sous dags/."""
    root = next((path[:-len(filename)] for path, _ in frames if not filename.startswith("/") and path.endswith("/" + filename)), "")
    for path, line in reversed(frames):
        if "site-packages/" in path:
            continue
        if root and path.startswith(root):
            return f"{path[len(root):]}:{line}"
        if not root and "/dags/" in path:
            return f"{short_name(path)}:{line}"
    return ""


def _message(trace: str) -> str:
    """Le message de l'erreur : la première ligne non indentée après le dernier fichier cité, sinon la dernière ligne."""
    last = max((m.end() for m in FRAME.finditer(trace)), default=0)
    lines = [line for line in trace[last:].splitlines()[1 if last else 0:] if line.strip()]
    return next((line for line in lines if not line[0].isspace()), lines[-1] if lines else "erreur sans message").strip()[:MESSAGE_CHARS]


def causes(errors: list[dict]) -> tuple[Cause, ...]:
    """Les erreurs d'import d'Airflow (GET /importErrors) regroupées par cause."""
    found: dict[tuple[str, str], set[str]] = {}
    for e in errors:
        filename, trace = str(e.get("filename") or ""), str(e.get("stack_trace") or "")
        if filename:
            found.setdefault((_message(trace), _where(filename, FRAME.findall(trace))), set()).add(short_name(filename))
    return tuple(sorted((Cause(message, where, tuple(sorted(files))) for (message, where), files in found.items()),
                        key=lambda c: (-len(c.files), c.where, c.message)))
