"""Airflow local de l'orchestrator : le démarrer depuis Jarvis, comme on ouvre la base d'un client.

Jarvis ne réécrit rien : il lance, dans le clone de l'orchestrator (ORCHESTRATOR_DIR), la commande de démarrage de
l'équipe, « docker compose … up -d --build » sur docker/docker-compose.local.yaml (et docker-compose.linux.yaml sous Linux,
s'il existe). Une autre commande se donne dans le réglage AIRFLOW_START. Il ne l'arrête jamais : des DAGs peuvent y tourner.

« Lancé » se lit sur le port de son interface, celui d'AIRFLOW_BASE_URL : Airflow est fait de conteneurs docker, il survit
à Jarvis. Ce port est annoncé à Jarvis.app avec ceux des bases (/jarvis/ports), qui le transfère sur le poste s'il n'est
pas déjà dans les siens. Une adresse qui n'est pas celle de la machine de Jarvis : rien à démarrer d'ici.

La sortie de la commande n'est pas gardée : seule sa dernière ligne, quand elle échoue. Jarvis ne lit jamais les logs
d'Airflow.
"""

import os
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from jarvis.config import child_environment
from jarvis.sources.client_db import listening

COMPOSE = Path("docker") / "docker-compose.local.yaml"
COMPOSE_LINUX = Path("docker") / "docker-compose.linux.yaml"  # ce que l'équipe ajoute sous Linux (la VM)
LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1")
START_TIMEOUT = 30 * 60  # s : la première construction de l'image est longue
UP_TIMEOUT = 180  # s laissées à l'interface pour répondre une fois les conteneurs démarrés


def port(base_url: str) -> int | None:
    """Port de l'interface d'Airflow quand elle est sur la machine de Jarvis ; None : ailleurs, ou adresse illisible."""
    try:
        parts = urlsplit(base_url or "")
        return (parts.port or (443 if parts.scheme == "https" else 80)) if parts.hostname in LOCAL_HOSTS else None
    except ValueError:
        return None


def command(repo: Path) -> list[str]:
    """Commande de démarrage : AIRFLOW_START, sinon celle de l'équipe ; vide sans fichier compose dans le clone."""
    chosen = shlex.split(os.getenv("AIRFLOW_START") or "")
    if chosen:
        return chosen
    if not (repo / COMPOSE).is_file():
        return []
    files = [COMPOSE, *([COMPOSE_LINUX] if sys.platform.startswith("linux") and (repo / COMPOSE_LINUX).is_file() else [])]
    return ["docker", "compose", *(part for f in files for part in ("-f", str(f))), "up", "-d", "--build"]


@dataclass
class State:
    """Où en est l'Airflow local. status : « arrêté », « démarrage » (since), « lancé », « erreur » (error)."""
    status: str = "arrêté"
    error: str = ""
    since: datetime | None = None


class LocalAirflow:
    """Un démarrage à la fois ; son état vit en mémoire, « lancé » se lit sur le port."""

    def __init__(self):
        self._lock = threading.Lock()
        self._run: State | None = None  # démarrage en cours, ou dernière erreur

    def problem(self, repo: Path, base_url: str) -> str:
        """Ce qui empêche de démarrer Airflow d'ici ("" : rien)."""
        if not base_url:
            return "Adresse d'Airflow non renseignée (AIRFLOW_BASE_URL, dans Réglages)."
        if port(base_url) is None:
            return f"Airflow n'est pas sur la machine de Jarvis ({base_url}) : rien à démarrer d'ici."
        try:
            chosen = command(repo)
        except ValueError as e:  # guillemet non fermé…
            return f"La commande de démarrage d'Airflow est mal écrite ({e}) : corrige AIRFLOW_START dans Réglages."
        if not chosen:
            return (f"Fichier {COMPOSE} introuvable dans le clone de l'orchestrator ({repo}) : vérifie ORCHESTRATOR_DIR, ou donne "
                    "la commande de démarrage dans AIRFLOW_START (Réglages).")
        return ""

    def state(self, base_url: str) -> State:
        with self._lock:
            run = self._run
        if run and run.status == "démarrage":
            return run
        local = port(base_url)
        if local and listening(local):  # hors du verrou : le test du port peut attendre une demi-seconde
            return State("lancé")
        return run or State()  # une erreur reste affichée jusqu'au prochain essai

    def start(self, repo: Path, base_url: str) -> State:
        """Lance la commande de démarrage en tâche de fond ; sans effet si Airflow répond déjà ou démarre déjà."""
        if (problem := self.problem(repo, base_url)):
            return State("erreur", problem)
        current = self.state(base_url)
        if current.status in ("lancé", "démarrage"):
            return current
        run = State("démarrage", since=datetime.now())
        with self._lock:
            if self._run and self._run.status == "démarrage":
                return self._run
            self._run = run
        threading.Thread(target=self._work, args=(command(repo), repo, port(base_url), run), name="airflow-local", daemon=True).start()
        return run

    def _work(self, cmd: list[str], repo: Path, local: int, run: State) -> None:
        error = ""
        try:
            done = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, errors="replace", timeout=START_TIMEOUT, check=False,
                                  stdin=subprocess.DEVNULL, env=child_environment())
            if done.returncode:
                lines = [line.strip() for line in (done.stderr or done.stdout).splitlines() if line.strip()]
                error = f"Le démarrage a échoué : {lines[-1][:300] if lines else f'code de sortie {done.returncode}'}"
        except subprocess.TimeoutExpired:
            error = f"Le démarrage n'a pas fini en {START_TIMEOUT // 60} minutes : il est arrêté."
        except OSError as e:
            error = f"Commande de démarrage introuvable ({cmd[0]}) : {e.strerror or e}."
        except Exception as e:  # noqa: BLE001 : un démarrage doit toujours finir, sinon le bouton reste sur « Airflow démarre… »
            error = f"Le démarrage a échoué ({type(e).__name__})."
        if not error:
            end = time.monotonic() + UP_TIMEOUT
            while not listening(local) and time.monotonic() < end:
                time.sleep(2)
            if not listening(local):
                error = f"Les conteneurs sont démarrés, mais l'interface ne répond pas encore sur le port {local} : réessaie dans un instant."
        with self._lock:
            self._run = State("erreur", error) if error else None
