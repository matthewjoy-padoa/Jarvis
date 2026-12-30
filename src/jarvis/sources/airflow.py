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

import os
import re
import subprocess
import threading
import sys
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote

import time

import httpx

from jarvis.config import child_environment, data_dir, secret
from jarvis.sources import ALREADY_RUNNING, MISSING, UNCONFIRMED, ActionResult, import_errors

# Stacks proposées. La prod existe côté orchestrator mais est désactivée ici (décision du 2026-11-05) :
# pour la réactiver, l'ajouter à cette liste (la confirmation « PROD » à taper est déjà en place).
PADOA_ENVS = ("integration", "snap", "recette")
RUN_GOING = ("running", "queued")  # états d'un run qu'on peut encore arrêter
CONFIRM_PROD = "PROD"  # à taper pour lancer sur la prod, si elle est réactivée
# `air.py run --yes` fait au plus 5 appels (DAG, runs en cours, tâches, sortie de pause, création du run) de 60 s chacun :
# ne jamais le couper avant, sinon un run créé passerait pour un échec (pas de suivi, et un second clic le doublerait).
AIR_TIMEOUT_S = 5 * 60 + 30
STOP_TIMEOUT_S = 60  # arrêt d'un run : Airflow change l'état de toutes ses tâches avant de répondre
PREVIEW_TIMEOUT_S = 60  # aperçu : lecture seule, le couper ne laisse rien à moitié fait
AIR_COMMAND = [sys.executable, "-m", "jarvis.air"]  # air.py, pour le lancement et pour le suivi (dag_watch.py)
LAUNCHED = re.compile(r"^Lancé : run_id (\S+)", re.MULTILINE)  # ligne imprimée par `air.py run --yes`
PREVIEW_END = "(aperçu"  # dernière ligne de l'aperçu (« relancer avec --yes ») : sans intérêt dans Jarvis


RUNS_PAGE, RUNS_PAGES = 100, 5  # dernier run de chaque DAG : runs lus par lot, et nombre de lots au plus
RUNS_TIMEOUT = 4  # s : une page n'attend pas Airflow plus longtemps
TASKS_PAGES = 30  # tâches d'un run : lots de RUNS_PAGE lus au plus ; au-delà, le détail n'est pas montré
TASKS_KEPT = 60  # s pendant lesquelles les tâches d'un run fini sont gardées (il peut être repris) ; en cours : RUNS_KEPT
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


class Kept:
    """Une lecture d'Airflow gardée RUNS_KEPT secondes, un échec aussi : plusieurs parties d'une page qui se relisent ensemble
    n'interrogent Airflow qu'une fois. Une seule valeur gardée : celle du client affiché."""

    def __init__(self):
        self._lock, self._key, self._at, self._value = threading.Lock(), None, 0.0, None

    def get(self, key: tuple, read):
        with self._lock:
            now = time.monotonic()
            if key != self._key or now - self._at >= RUNS_KEPT:
                self._value = read(*key)
                self._key, self._at = key, now
            return self._value


class AirflowSource:
    def __init__(self, base_url: str, user: str = "", password: str = "", transport: httpx.BaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.live = bool(base_url and user and password)
        self.user, self.password = user, password  # transmis à air.py par l'environnement, jamais affichés
        self.runs: list[DagRun] = []
        self._last_runs, self._trouble = Kept(), Kept()
        self._tasks: dict[tuple[str, str], tuple[float, bool, list[dict] | None]] = {}  # (DAG, run) → (gardé jusqu'à, run fini, ses tâches)
        self._tasks_lock = threading.Lock()  # plusieurs groupes lus en même temps (resource_runs) : aucun n'efface la lecture d'un autre
        self._silent_until = 0.0  # Airflow injoignable : aucune tâche demandée d'ici là, chaque groupe déplié attendrait RUNS_TIMEOUT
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

    def _run(self, dag_id: str, run_id: str) -> str:
        return f"/dags/{quote(dag_id, safe='')}/dagRuns/{quote(run_id, safe='')}"

    def _read_run(self, path: str) -> tuple[str | None, str]:
        """(son état, son environnement ; "" : il ne le dit pas) d'un run, relu à l'instant."""
        r = self.http.get(path)
        r.raise_for_status()
        return r.json().get("state"), (r.json().get("conf") or {}).get("padoa_env", "")

    def stop_run(self, dag_id: str, run_id: str) -> ActionResult:
        """Arrête un run en cours : Airflow le passe en échec, interrompt ses tâches en cours et ne lance pas les suivantes. Relu
        juste avant : un run fini entre-temps n'est pas touché (il passerait de vert à en échec), ni un run de prod ou dont
        l'environnement n'est pas dit."""
        said = lambda ok, message: ActionResult(ok, message, simulated=False)
        if not self.live:
            return self._refused(PADOA_ENVS[0])
        path, asked = self._run(dag_id, run_id), False
        try:
            state, env = self._read_run(path)
            if state not in RUN_GOING:
                return said(False, f"{dag_id} a déjà fini dans Airflow ({state}) : rien à arrêter.")
            if env not in PADOA_ENVS:
                return said(False, f"{dag_id} tourne sur {env or 'un environnement que son run ne dit pas'} : Jarvis n'y touche pas, arrête-le dans Airflow.")
            asked = True
            self.http.patch(path, params={"update_mask": "state"}, json={"state": "failed"}, timeout=STOP_TIMEOUT_S).raise_for_status()
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            return said(False, f"Airflow refuse d'arrêter {dag_id} ({code}) : " + (
                "il faut le droit de modifier les runs." if code in (401, 403) else "ce run n'existe plus." if code == 404 else "réessaie, ou arrête-le dans Airflow."))
        except (httpx.HTTPError, ValueError):
            if not asked:
                return said(False, f"Airflow injoignable ({self.base_url}) : {dag_id} n'est pas arrêté.")
            if self._still_going(path):
                return ActionResult(False, f"Airflow n'a pas confirmé l'arrêt de {dag_id} : regarde dans Airflow s'il tourne encore. Jarvis ne le suit plus et ne relance aucune de ses tâches.", simulated=False, kind=UNCONFIRMED)
        self._last_runs, self._tasks = Kept(), {}  # lus avant l'arrêt
        return said(True, f"{dag_id} arrêté sur {env}. Ce qui était déjà injecté reste dans la base.")

    def rerun(self, dag_id: str, run_id: str, only_failed: bool) -> ActionResult:
        """Refait un run fini, sans en créer un autre : toutes ses tâches, ou seulement celles qui ont échoué ou ont été bloquées
        (only_failed) ; Airflow les remet à zéro et le run repart, avec le code d'aujourd'hui. Relu juste avant : un run en cours,
        de prod ou dont l'environnement n'est pas dit n'est pas touché. kind MISSING : Airflow n'a plus ce run."""
        said = lambda ok, message, kind="": ActionResult(ok, message, simulated=False, kind=kind)
        if not self.live:
            return self._refused(PADOA_ENVS[0])
        path, asked = self._run(dag_id, run_id), False
        try:
            state, env = self._read_run(path)
            if state in RUN_GOING:
                return said(False, f"{dag_id} tourne déjà dans Airflow : attends sa fin avant de le relancer.")
            if env not in PADOA_ENVS:
                return said(False, f"{dag_id} a tourné sur {env or 'un environnement que son run ne dit pas'} : Jarvis ne le relance pas.")
            asked = True
            r = self.http.post(f"/dags/{quote(dag_id, safe='')}/clearTaskInstances", timeout=STOP_TIMEOUT_S,
                               json={"dry_run": False, "dag_run_id": run_id, "only_failed": only_failed, "reset_dag_runs": True})
            r.raise_for_status()
            if not r.json().get("total_entries", 1):
                return said(False, f"{dag_id} n'a aucune tâche {'en échec ' if only_failed else ''}à refaire dans ce run.")
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            return said(False, f"Airflow refuse de relancer {dag_id} ({code}) : " + (
                "il faut le droit de modifier les runs." if code in (401, 403) else "il n'a plus ce run, ou ne charge plus ce DAG." if code == 404 else "réessaie, ou relance-le dans Airflow."),
                MISSING if code == 404 and not asked else "")
        except (httpx.HTTPError, ValueError):
            if not asked:
                return said(False, f"Airflow injoignable ({self.base_url}) : {dag_id} n'est pas relancé.")
            if not self._still_going(path):
                return said(False, f"Airflow n'a pas répondu, et {dag_id} n'est pas reparti : réessaie.")
        self._last_runs, self._tasks = Kept(), {}  # lus avant la relance
        return said(True, f"{dag_id} relancé sur {env}")

    def _still_going(self, path: str) -> bool:
        """Après une demande d'arrêt ou de relance sans réponse : vrai si le run tourne encore, ou si on ne sait pas."""
        try:
            r = self.http.get(path)
            r.raise_for_status()
            return r.json().get("state") in (*RUN_GOING, None)
        except (httpx.HTTPError, ValueError):
            return True

    def _import_errors(self) -> list[dict]:
        """Les fichiers de DAG qu'Airflow n'arrive pas à lire, avec leur trace."""
        r = self.http.get("/importErrors", params={"limit": 100}, timeout=RUNS_TIMEOUT)
        r.raise_for_status()
        return r.json().get("import_errors") or []

    def _is_active(self, customer: str) -> bool | None:
        """Airflow génère-t-il les DAGs de ce client ? Même règle que l'orchestrator (dag_params/utils.py, is_active_client) :
        une Variable active_clients vide les laisse tous, sinon le client doit être dans son texte. None : pas lu."""
        try:
            r = self.http.get("/variables/active_clients", timeout=RUNS_TIMEOUT)
            if r.status_code == 404:
                return True
            r.raise_for_status()
            named = r.json().get("value")
        except (httpx.HTTPError, ValueError):
            return None
        return not named or customer in str(named)

    def loading(self, customer: str) -> Loading:
        """Pourquoi un DAG de ce client manque dans Airflow : le client est-il dans la Variable active_clients, et quels
        fichiers de DAG sont en erreur d'import (leur nom seulement, pas la trace). Lecture seule."""
        if not self.live:
            return Loading(None, [])
        try:
            broken = sorted({import_errors.short_name(str(e.get("filename") or "")) for e in self._import_errors()} - {""})
        except (httpx.HTTPError, ValueError):
            broken = []
        return Loading(self._is_active(customer), broken)

    def trouble(self, customers: list[str], dag_ids: list[str]) -> import_errors.Trouble | None:
        """Ce qui empêche Airflow de charger les DAGs de ces clients (dag_ids : ceux du catalogue) ; None si rien ne leur
        manque, ou si Airflow ne répond pas. Une erreur qui ne touche aucun de leurs DAGs n'est pas dite. Lecture seule,
        gardée RUNS_KEPT secondes."""
        if not self.live or not customers:
            return None
        return self._trouble.get((tuple(sorted(customers)), tuple(sorted(dag_ids))), self._read_trouble)

    def _read_trouble(self, customers: tuple[str, ...], dag_ids: tuple[str, ...]) -> import_errors.Trouble | None:
        try:
            loaded = {dag_id for customer in customers for dag_id in self._loaded(customer)}
            missing = tuple(x for x in dag_ids if x not in loaded)
            if dag_ids and not missing:
                return None
            inactive = tuple(c for c in customers if self._is_active(c) is False)
            # aucun client actif : cela suffit à expliquer l'absence de leurs DAGs, une erreur ailleurs n'y est pour rien
            causes = import_errors.causes(self._import_errors()) if len(inactive) < len(customers) else ()
        except (httpx.HTTPError, ValueError, KeyError):
            return None
        stopped = self._processor_stopped()
        return import_errors.Trouble(causes, missing, len(dag_ids), inactive, stopped) if causes or missing or stopped else None

    def _processor_stopped(self) -> bool:
        """Le programme d'Airflow qui lit les fichiers de DAG est arrêté ; False si Airflow ne le dit pas."""
        try:
            r = self.http.get("/monitor/health", timeout=RUNS_TIMEOUT)
            r.raise_for_status()
            return (r.json().get("dag_processor") or {}).get("status") == "unhealthy"
        except (httpx.HTTPError, ValueError):
            return False

    def _loaded(self, customer: str) -> set[str]:
        """Les DAGs de ce client qu'Airflow a chargés, et dont le fichier se lit encore."""
        found = set()
        for page in range(RUNS_PAGES):
            r = self.http.get("/dags", timeout=RUNS_TIMEOUT, params={"dag_id_pattern": customer, "limit": RUNS_PAGE, "offset": page * RUNS_PAGE})
            r.raise_for_status()
            dags = r.json().get("dags") or []
            found |= {x["dag_id"] for x in dags if not x.get("has_import_errors") and not x.get("is_stale")}
            if len(dags) < RUNS_PAGE:
                break
        return found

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

    def last_runs(self, dag_ids: list[str]) -> dict[str, dict | None] | None:
        """Dernier run de chaque DAG d'après Airflow, lancé d'ici ou non : {dag_id: {"state", "run_id", "env", "at"}} (state :
        success, failed, running, queued ; env : la stack du run ; at : son départ, en ISO). Lu par lots (RUNS_PAGE runs, les plus récents d'abord,
        RUNS_PAGES lots au plus) et gardé RUNS_KEPT secondes. Un DAG absent n'a aucun run ; à None, son dernier run est plus ancien
        que ceux lus. None : Airflow non configuré ou injoignable."""
        if not self.live or not dag_ids:
            return None
        return self._last_runs.get(tuple(sorted(dag_ids)), self._read_last_runs)

    def _read_last_runs(self, *dag_ids: str) -> dict[str, dict | None] | None:
        found: dict[str, dict | None] = {}
        try:
            for page in range(RUNS_PAGES):
                r = self.http.post("/dags/~/dagRuns/list", timeout=RUNS_TIMEOUT, json={
                    "dag_ids": list(dag_ids), "order_by": "-run_after", "page_limit": RUNS_PAGE, "page_offset": page * RUNS_PAGE})
                r.raise_for_status()
                runs = r.json().get("dag_runs") or []
                for run in runs:
                    found.setdefault(run["dag_id"], {"state": run.get("state") or "", "run_id": run.get("dag_run_id") or "",
                                                    "env": (run.get("conf") or {}).get("padoa_env", ""),
                                                    "at": run.get("start_date") or run.get("run_after") or ""})
                if len(runs) < RUNS_PAGE or len(found) == len(dag_ids):
                    break
            else:  # il reste des runs plus anciens : un DAG absent d'ici n'est pas lu, il n'est pas « jamais lancé »
                found |= {x: None for x in dag_ids if x not in found}
        except httpx.TransportError:
            self._silent_until = time.monotonic() + RUNS_KEPT  # run_tasks n'attend pas une seconde fois
            return None
        except (httpx.HTTPError, ValueError, KeyError):
            return None
        return found

    def run_tasks(self, dag_id: str, run_id: str, over: bool) -> list[dict] | None:
        """Les tâches d'un run et leur état : [{"task", "state", "start", "end", "tries", "index"}], une entrée par lot pour une tâche découpée. Jamais
        leurs logs. over : le run est fini, sa lecture est gardée plus longtemps ; longue à lire (gros run), elle l'est aussi. None : pas lu."""
        if not self.live or not run_id:
            return None
        now = time.monotonic()
        until, was_over, found = self._tasks.get((dag_id, run_id), (0.0, False, None))
        if was_over == over and now < until:
            return found
        if now < self._silent_until:
            return None
        found = self._read_tasks(dag_id, run_id)
        read = time.monotonic()
        until = read + (TASKS_KEPT if over and found is not None else max(RUNS_KEPT, 4 * (read - now)))
        with self._tasks_lock:
            self._tasks = {k: v for k, v in self._tasks.items() if read < v[0]} | {(dag_id, run_id): (until, over, found)}
        return found

    def _read_tasks(self, dag_id: str, run_id: str) -> list[dict] | None:
        found: list[dict] = []
        try:
            for page in range(TASKS_PAGES):
                r = self.http.get(f"{self._run(dag_id, run_id)}/taskInstances", timeout=RUNS_TIMEOUT,
                                  params={"limit": RUNS_PAGE, "offset": page * RUNS_PAGE})
                r.raise_for_status()
                tasks = r.json().get("task_instances") or []
                found += [{"task": t["task_id"], "state": t.get("state") or "", "start": t.get("start_date") or "", "end": t.get("end_date") or "",
                           "tries": t.get("try_number") or 0, "index": t.get("map_index", -1)} for t in tasks]
                if len(tasks) < RUNS_PAGE:
                    return found
        except httpx.TransportError:
            self._silent_until = time.monotonic() + RUNS_KEPT
        except (httpx.HTTPError, ValueError, KeyError):
            pass
        return None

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
