"""Airflow de l'orchestrator (par défaut celui de la VM), via l'API REST v2 (Airflow 3).

Lancement d'un DAG : par air.py (le script du skill /air, jarvis/air.py), comme /air :
- aperçu (`air.py run DAG STACK`) : DAG, stack, ressources, avertissements (run déjà en cours…), montré dans la confirmation ;
- lancement (`air.py run DAG STACK --yes`) : refuse un DAG qui n'est plus chargé par Airflow, sort de pause un DAG en pause
  (sinon le run attendrait), puis crée le run avec le paramètre `padoa_env`.
Stacks : integration, snap ou recette ; prod désactivée (contrôlé aussi par `handle_padoa_env_coherence` dans
dags/dag_params/handle_functions.py de l'orchestrator). Ce module lit aussi l'état des runs (httpx, sans air.py).
Ni ce module ni air.py ne lisent de fichier de logs : le suivi (dag_watch.py → air.py) lit ceux de ses tâches par l'API REST.

Actif dès que AIRFLOW_BASE_URL, AIRFLOW_USER et AIRFLOW_PASSWORD sont renseignés (environnement ou .env de l'app) ;
sinon aucun DAG n'est lancé et le message dit quoi régler.
"""

import ast
import json
import os
import re
import subprocess
import threading
import sys
from dataclasses import dataclass
from datetime import datetime

import time

import httpx

from jarvis.config import child_environment, data_dir, secret
from jarvis.sources import ALREADY_RUNNING, MISSING, ActionResult

# Stacks proposées. La prod existe côté orchestrator mais est désactivée ici (décision du 2026-11-05) :
# pour la réactiver, l'ajouter à cette liste (la confirmation « PROD » à taper est déjà en place).
PADOA_ENVS = ("integration", "snap", "recette")
CONFIRM_PROD = "PROD"  # à taper pour lancer sur la prod, si elle est réactivée
# `air.py run --yes` fait au plus 5 appels (DAG, runs en cours, tâches, sortie de pause, création du run) de 60 s chacun :
# ne jamais le couper avant, sinon un run créé passerait pour un échec (pas de suivi, et un second clic le doublerait).
AIR_TIMEOUT_S = 5 * 60 + 30
PREVIEW_TIMEOUT_S = 60  # aperçu : lecture seule, le couper ne laisse rien à moitié fait
AIR_COMMAND = [sys.executable, "-m", "jarvis.air"]  # air.py, pour le lancement et pour le suivi (dag_watch.py)
LAUNCHED = re.compile(r"^Lancé : run_id (\S+)", re.MULTILINE)  # ligne imprimée par `air.py run --yes`
PREVIEW_END = "(aperçu"  # dernière ligne de l'aperçu (« relancer avec --yes ») : sans intérêt dans Jarvis


RUNS_PAGE, RUNS_PAGES = 100, 5  # dernier run de chaque DAG : runs lus par lot, et nombre de lots au plus
RUNS_TIMEOUT = 4  # s : une page n'attend pas Airflow plus longtemps
RUNS_KEPT = 8  # s pendant lesquelles ce relevé est gardé (un échec aussi : un Airflow éteint ne ralentit qu'une page sur quelques-unes)


@dataclass
class DagRun:
    dag_id: str
    padoa_env: str
    client: str
    card: str
    started_at: datetime
    result: str
    simulated: bool
    run_id: str = ""  # run créé par un lancement réel : il a alors son suivi (sources/dag_watch.py)


class TokenAuth(httpx.Auth):
    """Accès à Airflow 3 : un jeton demandé à /auth/token avec les identifiants, gardé, et redemandé une fois s'il est refusé
    (Airflow répond 403 à un jeton expiré). Sans jeton, la requête part sans : c'est la réponse d'Airflow qui dit pourquoi."""
    requires_response_body = True

    def __init__(self, base_url: str, user: str, password: str):
        self.url, self.login, self.token = f"{base_url}/auth/token", {"username": user, "password": password}, ""

    def _ask(self, request: httpx.Request):
        answer = yield httpx.Request("POST", self.url, json=self.login, extensions=request.extensions)  # même délai que la requête
        try:
            self.token = answer.json()["access_token"] if answer.is_success else ""
        except (ValueError, KeyError, TypeError):
            self.token = ""

    def auth_flow(self, request: httpx.Request):
        fresh = not self.token
        if fresh:
            yield from self._ask(request)
        for last in (fresh, True):
            if self.token:
                request.headers["Authorization"] = f"Bearer {self.token}"
            response = yield request
            if last or response.status_code not in (401, 403):
                return
            yield from self._ask(request)


# Ce que disent les messages d'échec quand le DAG manque dans Airflow (_air_error, air.py run) ; tout autre échec ne dit rien du DAG.
RUNNING_NOTE = "run(s) déjà en cours"  # avertissement d'air.py dans l'aperçu
NOT_LOADED = ("absent de cet Airflow", "n'est plus chargé par Airflow")


@dataclass(frozen=True)
class Loading:
    """Ce qu'Airflow dit du chargement des DAGs d'un client (AirflowSource.loading)."""
    active: bool | None  # dans active_clients ; None : pas lu
    broken: list[str]  # fichiers de DAG en erreur d'import, depuis dags/


class AirflowSource:
    def __init__(self, base_url: str, user: str = "", password: str = "", transport: httpx.BaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.live = bool(base_url and user and password)
        self.user, self.password = user, password  # transmis à air.py par l'environnement, jamais affichés
        self.runs: list[DagRun] = []
        self._last_runs_lock = threading.Lock()  # plusieurs parties d'une page se relisent ensemble : une seule interroge Airflow
        self._last_runs: dict[tuple, tuple[float, dict]] = {}  # dernier relevé des runs (last_runs), gardé quelques secondes
        self.http = httpx.Client(base_url=f"{self.base_url}/api/v2", auth=TokenAuth(self.base_url, user, password), timeout=20, transport=transport) if self.live else None

    @classmethod
    def from_env(cls) -> "AirflowSource":
        return cls(os.getenv("AIRFLOW_BASE_URL", ""), secret("AIRFLOW_USER"), secret("AIRFLOW_PASSWORD"))

    def air_env(self) -> dict[str, str]:
        """Réglages Airflow donnés à air.py (lancement et suivi) ; vide sans Airflow configuré."""
        return {"AIRFLOW_URL": self.base_url, "AIRFLOW_USER": self.user, "AIRFLOW_PASSWORD": self.password} if self.live else {}

    def _log(self, dag_id, padoa_env, client, card, result: ActionResult) -> ActionResult:
        self.runs.insert(0, DagRun(dag_id, padoa_env, client, card, datetime.now(), result.message, result.simulated, result.run_id))
        return result

    def _refused(self, padoa_env: str) -> ActionResult | None:
        """Ce qui empêche tout appel à Airflow (stack ou réglages) ; None si rien."""
        if padoa_env == "prod" and "prod" not in PADOA_ENVS:
            return ActionResult(False, "Lancement en prod désactivé dans Jarvis.", simulated=False)
        if padoa_env not in PADOA_ENVS:
            return ActionResult(False, f"Environnement inconnu : {padoa_env}", simulated=False)
        if not self.live:
            return ActionResult(False, "Airflow non configuré : renseigne AIRFLOW_BASE_URL, AIRFLOW_USER et AIRFLOW_PASSWORD dans Réglages.",
                                simulated=False)
        return None

    def _air_run(self, dag_id: str, padoa_env: str, launch: bool, prod_authorized: bool = False) -> tuple[bool, str]:
        """`air.py run` (aperçu, ou lancement avec --yes) : (réussi, sortie). Identifiants par l'environnement, jamais en argument.
        prod_authorized : la personne a tapé PROD (vérifié par la route) ; sans lui, air.py refuse la prod."""
        flags = (["--yes"] + (["--prod-authorized"] if prod_authorized else [])) if launch else []
        return self._air(["run", *flags, "--", dag_id, padoa_env], AIR_TIMEOUT_S if launch else PREVIEW_TIMEOUT_S, dag_id)  # « -- » : un dag_id en « -… » n'est pas une option

    def _air(self, args: list[str], timeout: int, dag_id: str = "") -> tuple[bool, str]:
        """Une commande d'air.py : (réussie, sortie ou message d'échec). dag_id : le DAG dont elle s'occupe, s'il y en a un."""
        args = [*AIR_COMMAND, *args]
        env = {**child_environment(), **self.air_env(), "AIR_STATE_DIR": str(data_dir() / "airflow"), "AIR_NOTIFY": "print"}
        try:
            out = subprocess.run(args, capture_output=True, text=True, env=env, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return False, f"Airflow ne répond pas ({self.base_url}) après {timeout} s."
        except OSError as e:
            return False, f"air.py n'a pas pu être lancé : {e}"
        if out.returncode:
            return False, self._air_error(dag_id, out.stderr.strip() or out.stdout.strip())
        return True, out.stdout

    def _air_error(self, dag_id: str, text: str) -> str:
        """Message d'échec d'air.py, dit avec les mots de Jarvis (réglages dans Réglages, pas dans .claude/air.env)."""
        if denied := re.match(r"(401)\b", text) or re.search(r"HTTP (40[13]) (GET|POST)", text):
            return f"Airflow refuse l'accès ({denied.group(1)}) : vérifie AIRFLOW_USER / AIRFLOW_PASSWORD dans Réglages."
        if dag_id and re.search(r"HTTP 40[13] PATCH", text):
            return (f"{dag_id} est en pause et Airflow refuse de l'en sortir : il faut le droit de modifier les DAGs, "
                    "ou le sortir de pause dans l'interface.")
        if f"HTTP 404 GET /api/v2/dags/{dag_id}" in text:
            return f"{dag_id} absent de cet Airflow (client inactif ou erreur d'import ?)"
        if text.startswith("🔌"):
            return f"Airflow injoignable ({self.base_url}) : vérifie le tunnel, les VPN et qu'Airflow tourne."
        lines = [line for line in text.splitlines() if line.strip()]
        return lines[-1] if lines else "air.py a échoué sans message."

    def preview(self, dag_id: str, padoa_env: str) -> ActionResult:
        """Aperçu d'air.py avant la confirmation : lignes DAG, Stack, Ressources et avertissements. Ne lance rien.
        kind : MISSING (le DAG n'est pas chargé dans cet Airflow) ou ALREADY_RUNNING."""
        if refused := self._refused(padoa_env):
            return refused
        ok, text = self._air_run(dag_id, padoa_env, launch=False)
        if ok:
            text = "\n".join(line for line in text.splitlines() if line.strip() and not line.startswith(PREVIEW_END))
        kind = (ALREADY_RUNNING if RUNNING_NOTE in text else "") if ok else MISSING if any(said in text for said in NOT_LOADED) else ""
        return ActionResult(ok, text, simulated=False, kind=kind)

    def trigger_dag(self, dag_id: str, padoa_env: str = "integration", client: str = "", card: str = "",
                    prod_authorized: bool = False) -> ActionResult:
        if refused := self._refused(padoa_env):
            return refused
        ok, text = self._air_run(dag_id, padoa_env, launch=True, prod_authorized=prod_authorized)
        if not ok:
            return ActionResult(False, text, simulated=False)
        run = LAUNCHED.search(text)
        if not run:
            return ActionResult(False, f"air.py n'a pas donné de run_id : {text.strip()[-300:]}", simulated=False)
        warnings = "".join(f" · {line.strip()}" for line in text.splitlines() if line.startswith("⚠️"))
        return self._log(dag_id, padoa_env, client, card, ActionResult(
            True, f"{dag_id} lancé sur {padoa_env} (run {run.group(1)}){warnings}", simulated=False, run_id=run.group(1)))

    def loading(self, customer: str) -> Loading:
        """Pourquoi un DAG de ce client manque dans Airflow : le client est-il dans la Variable active_clients, et quels
        fichiers de DAG sont en erreur d'import (leur nom seulement, pas la trace). Lecture seule."""
        active, broken = None, []
        if not self.live:
            return Loading(None, [])
        try:
            r = self.http.get("/variables/active_clients", timeout=RUNS_TIMEOUT)
            r.raise_for_status()
            raw = r.json().get("value") or "[]"
            try:
                active = customer in json.loads(raw)
            except ValueError:
                active = customer in ast.literal_eval(raw)
        except (httpx.HTTPError, ValueError, SyntaxError, TypeError):
            pass
        try:
            r = self.http.get("/importErrors", params={"limit": 100}, timeout=RUNS_TIMEOUT)
            r.raise_for_status()
            broken = sorted({str(e.get("filename") or "").rsplit("/dags/", 1)[-1] for e in r.json().get("import_errors") or []} - {""})
        except (httpx.HTTPError, ValueError):
            pass
        return Loading(active, broken)

    def source_database(self, customer: str) -> str:
        """La base que lit l'extraction de ce client (sa connexion <client>_old_software_db) ; "" si Airflow ne la donne pas."""
        if not self.live:
            return ""
        try:
            r = self.http.get(f"/connections/{customer}_old_software_db", timeout=RUNS_TIMEOUT)
            r.raise_for_status()
            return r.json().get("schema") or ""
        except (httpx.HTTPError, ValueError):
            return ""

    def activate(self, customer: str) -> ActionResult:
        """Ajoute le client à la Variable active_clients d'Airflow (air.py add-client), à la demande de la personne."""
        if not self.live:
            return self._refused(PADOA_ENVS[0])
        ok, text = self._air(["add-client", "--", customer], PREVIEW_TIMEOUT_S)
        if re.search(r"HTTP 40[13] PATCH", text):
            text = f"Airflow refuse d'ajouter {customer} à ses clients actifs : il faut le droit de modifier la Variable active_clients."
        return ActionResult(ok, f"{customer} est dans les clients actifs d'Airflow. Laisse-lui le temps de charger ses DAGs, puis revérifie." if ok else text, simulated=False)

    def last_runs(self, dag_ids: list[str]) -> dict[str, dict] | None:
        """Dernier run de chaque DAG d'après Airflow, lancé d'ici ou non : {dag_id: {"state", "run_id", "env"}} (state :
        success, failed, running, queued ; env : la stack du run). Lu par lots (RUNS_PAGE runs, les plus récents d'abord,
        RUNS_PAGES lots au plus) et gardé RUNS_KEPT secondes. None : Airflow non configuré ou injoignable."""
        if not self.live or not dag_ids:
            return None
        with self._last_runs_lock:
            return self._read_last_runs(tuple(sorted(dag_ids)))

    def _read_last_runs(self, key: tuple[str, ...]) -> dict[str, dict] | None:
        now = time.monotonic()
        kept = self._last_runs.get(key)
        if kept and now - kept[0] < RUNS_KEPT:
            return kept[1]
        found: dict[str, dict] = {}
        try:
            for page in range(RUNS_PAGES):
                r = self.http.post("/dags/~/dagRuns/list", timeout=RUNS_TIMEOUT, json={
                    "dag_ids": list(key), "order_by": "-run_after", "page_limit": RUNS_PAGE, "page_offset": page * RUNS_PAGE})
                r.raise_for_status()
                runs = r.json().get("dag_runs") or []
                for run in runs:
                    found.setdefault(run["dag_id"], {"state": run.get("state") or "", "run_id": run.get("dag_run_id") or "",
                                                    "env": (run.get("conf") or {}).get("padoa_env", "")})
                if len(runs) < RUNS_PAGE or len(found) == len(key):
                    break
        except (httpx.HTTPError, ValueError, KeyError):
            found = None
        self._last_runs = {key: (now, found)}  # une seule liste gardée : celle du client affiché
        return found

    def last_run_state(self, dag_id: str) -> str:
        if not self.live:
            return "—"
        try:
            r = self.http.get(f"/dags/{dag_id}/dagRuns", params={"order_by": "-run_after", "limit": 1})
            r.raise_for_status()
            runs = r.json().get("dag_runs") or []
            return runs[0]["state"] if runs else "jamais lancé"
        except httpx.HTTPError:
            return "inconnu"
