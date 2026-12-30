"""Suivi des runs lancés depuis Jarvis : après chaque « Lancer » réel, `air.py watch` (le script d'Arthur, jarvis/air.py)
tourne en tâche de fond. Il relance les tâches en échec passager (3 fois au plus), signale le reste, puis écrit un rapport.

Ses lignes « [notif] {"title", "msg"} » deviennent des notifications de Jarvis, ses lignes « [etat] {json} » l'avancement du
run (tâches finies, en cours, en échec : colonne « En cours » de la fiche) ; tout le reste va au journal du suivi.
État, journaux, rapports : data/airflow (AIR_STATE_DIR), hors de git et jamais dans le vault (valeurs client possibles).
Comme /air, le suivi ne passe que par l'API REST, avec les mêmes identifiants que le lancement : rien à régler pour les logs
(ceux des tâches viennent de l'API ; aucun fichier de logs, pas de docker exec ni de commande airflow).

Redémarrage de Jarvis (rechargement compris) : shutdown() coupe les process sans changer l'état des suivis, puis le Jarvis
suivant les relance ; air.py reprend où il en était (son état watch__<dag>__<run>.json garde relances et notifications).
"""

import json
import os
import re
import signal
import subprocess
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from jarvis.config import child_environment
from jarvis.models import DONE, IN_PROGRESS, KO, status_group
from jarvis.safe_write import write_json
from jarvis.sources import UNCONFIRMED, ActionResult
from jarvis.sources.airflow import AIR_COMMAND

WATCH_STATUSES = {"suivi en cours": IN_PROGRESS, "vert": DONE, "en échec ou incomplet": KO, "Airflow injoignable": KO,
                  "arrêté": KO, "interrompu": KO, "DAG arrêté": KO}
RUN_STOPPED = "DAG arrêté"  # le run lui-même, par la personne (stop_run) ; « arrêté » : son suivi seulement
EXIT_STATUS = {0: "vert", 1: "en échec ou incomplet", 2: "Airflow injoignable", 3: "interrompu"}  # codes de sortie de air.py watch ; 3 : on ne sait pas comment le run a fini
CLEAR = "Clear "  # début des lignes qu'air.py imprime à chaque relance d'une tâche ou d'un batch
NOTIF = "[notif] "  # préfixe des lignes JSON imprimées par air.notify sous Jarvis (AIR_NOTIFY=print)
CUT = "🔌"  # début des messages d'air.py quand Airflow ne répond plus, ou répond en erreur
ETAT = "[etat] "  # préfixe des lignes JSON d'avancement imprimées par air.watch sous Jarvis (air.progress)


def watch_options() -> list[str]:
    """Réglages du suivi (page Réglages), relus à chaque lancement : JARVIS_DAG_MAX_CLEARS (relances automatiques,
    0 = aucune) et JARVIS_DAG_INTERVAL_S (secondes entre deux vérifications). Vides : valeurs par défaut d'air.py."""
    options = []
    for key, flag in (("JARVIS_DAG_MAX_CLEARS", "--max-clears"), ("JARVIS_DAG_INTERVAL_S", "--interval")):
        value = os.getenv(key, "").strip()
        if value.isdigit():
            options += [flag, value]
    return options


@dataclass
class DagWatch:
    id: int
    slug: str
    client: str
    customer: str  # client orchestrator du DAG (catalogue), passé à air.py --client
    dag_id: str
    run_id: str
    padoa_env: str
    card: str
    started_at: datetime
    status: str
    ended_at: datetime | None = None
    summary: str = ""  # dernière notification du suivi, ou cause de sa fin
    clears: int = 0  # relances automatiques faites par le suivi (lignes « Clear <tâche> (n/max) » d'air.py)
    alerts: int = 0  # messages d'alerte reçus du suivi pendant le run : comptés dans sa notification de fin, pas notifiés un à un
    progress: dict = field(default_factory=dict)  # dernier avancement envoyé par air.py (air.progress), relevé à chaque passage

    @property
    def group(self) -> str:
        return status_group(self.status, WATCH_STATUSES)

    @property
    def running(self) -> bool:
        return self.group == IN_PROGRESS

    @property
    def resumable(self) -> bool:
        """Ses seules tâches en échec peuvent être refaites. Pas pour un run arrêté par la personne : Airflow a noté « sautées » celles
        qui n'étaient pas parties, elles ne seraient pas refaites et le run finirait vert sans elles."""
        return self.status == EXIT_STATUS[1]

    @property
    def run_over(self) -> bool:
        """Le run est fini. Faux aussi pour un suivi arrêté, interrompu ou sans Airflow : le run continue peut-être sans lui."""
        return self.status in (EXIT_STATUS[0], EXIT_STATUS[1], RUN_STOPPED)


def payload(line: str, prefix: str) -> dict | None:
    """JSON d'une ligne « [notif] {…} » ou « [etat] {…} » d'air.py ; None si illisible (le suivi continue)."""
    try:
        data = json.loads(line[len(prefix):])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def report_name(dag_id: str, run_id: str) -> str:
    """Nom du rapport écrit par air.py (build_report) pour ce run, dans <AIR_STATE_DIR>/air/."""
    return re.sub(r"[^\w.-]", "_", f"{dag_id}__{run_id}") + ".md"


class DagWatcher:
    def __init__(self, state_dir: Path, notifications=None, airflow_env: dict[str, str] | None = None,
                 command: list[str] | None = None, on_end=None):
        """airflow_env : AIRFLOW_URL, AIRFLOW_USER, AIRFLOW_PASSWORD (vide sans Airflow configuré : aucun suivi à reprendre)."""
        self.state_dir = state_dir
        self.state_file = state_dir / "suivis.json"
        self.notifications = notifications
        self.airflow_env = airflow_env or {}
        self.command = command or AIR_COMMAND  # remplacé par un faux script dans les tests
        self.on_end = on_end  # appelé avec le suivi quand il se termine (enchaînements : sources/dag_chain.py)
        self._lock = threading.RLock()
        self._procs: dict[int, subprocess.Popen] = {}
        self._stopped: dict[int, str] = {}  # arrêtés par la personne (bouton) : le suivi seul (« arrêté »), ou le run avec (RUN_STOPPED)
        self._stopping: set[int] = set()  # runs dont l'arrêt est demandé à Airflow, en ce moment
        self._rerunning: set[int] = set()  # runs finis dont la relance est demandée à Airflow, en ce moment
        self._closing = False  # Jarvis s'arrête : les suivis gardent leur état, le Jarvis suivant les reprend
        self.watches: list[DagWatch] = self._load()
        for w in self.watches:
            if w.running:
                self._spawn(w)

    # --- historique (écriture atomique, comme ClaudeRunner) -----------------------------------------------------
    def _load(self) -> list[DagWatch]:
        if not self.state_file.is_file():
            return []
        try:
            items = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state_file.replace(self.state_file.with_suffix(f".illisible-{datetime.now():%Y%m%d-%H%M%S}"))
            return []
        watches = []
        for item in items:
            for key in ("started_at", "ended_at"):
                item[key] = datetime.fromisoformat(item[key]) if item.get(key) else None
            w = DagWatch(**{k: v for k, v in item.items() if k in DagWatch.__dataclass_fields__})
            if w.running and not self.airflow_env:  # plus d'Airflow configuré : impossible de reprendre
                w.status, w.ended_at = "interrompu", datetime.now()
                w.summary = "Jarvis a redémarré sans Airflow configuré : le run continue dans Airflow, sans relances."
            watches.append(w)
        return watches

    def _save(self) -> None:
        with self._lock:
            write_json(self.state_file, [asdict(w) for w in self.watches], default=datetime.isoformat)

    def get(self, watch_id: int) -> DagWatch | None:
        return next((w for w in self.watches if w.id == watch_id), None)

    def log_path(self, w: DagWatch) -> Path:
        return self.state_dir / f"suivi-{w.id}.log"

    def log(self, w: DagWatch) -> str:
        path = self.log_path(w)
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def report(self, w: DagWatch) -> str:
        """Rapport de fin écrit par air.py (durées, loader, compare, cleaner, mappings manquants), s'il existe."""
        path = self.report_path(w)
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def report_path(self, w: DagWatch) -> Path:
        return self.state_dir / "air" / report_name(w.dag_id, w.run_id)

    # --- suivi --------------------------------------------------------------------------------------------------
    def start(self, slug: str, client: str, customer: str, dag_id: str, run_id: str, padoa_env: str, card: str) -> DagWatch:
        with self._lock:
            w = DagWatch(max((x.id for x in self.watches), default=0) + 1, slug, client, customer, dag_id, run_id,
                         padoa_env, card, datetime.now(), "suivi en cours")
            self.watches.insert(0, w)
            self._save()
        self._spawn(w)
        return w

    def _spawn(self, w: DagWatch) -> None:
        env = {**child_environment(), **self.airflow_env, "AIR_STATE_DIR": str(self.state_dir), "AIR_NOTIFY": "print", "AIR_PROGRESS": "print", "PYTHONUNBUFFERED": "1"}
        cmd = [*self.command, "watch", w.dag_id, w.run_id, "--client", w.customer, *watch_options()]
        threading.Thread(target=self._work, args=(w, cmd, env), name=f"suivi-{w.id}", daemon=True).start()

    def _work(self, w: DagWatch, cmd: list[str], env: dict[str, str]) -> None:
        notes, last = 0, ""
        try:
            with self.log_path(w).open("a", encoding="utf-8") as out:  # « a » : une reprise continue le même journal
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
                self._procs[w.id] = proc
                for line in proc.stdout:
                    if line.startswith(ETAT):  # avancement : gardé avec le suivi, pas dans son journal (une ligne par minute)
                        if (state := payload(line, ETAT)) is not None:
                            w.progress = state
                            if w.summary.startswith(CUT):  # le run vient d'être relu : Airflow répond à nouveau
                                w.summary = ""
                            self._save()
                        continue
                    out.write(line)
                    out.flush()
                    last = line.strip() or last
                    if line.startswith(CLEAR):
                        w.clears += 1
                        self._save()  # gardé tout de suite : un redémarrage de Jarvis ne remet pas le compte à zéro
                    if line.startswith(NOTIF):
                        notes += 1
                        self._note(w, (payload(line, NOTIF) or {}).get("msg", ""))
                code = proc.wait()
        except Exception as e:  # noqa: BLE001 : tout échec doit finir en état visible, pas en thread mort
            w.summary, code = f"Suivi impossible : {e}", None
        finally:
            self._procs.pop(w.id, None)
        if self._closing and w.id not in self._stopped:
            return  # Jarvis s'arrête : le suivi reste « en cours », le Jarvis suivant le reprend
        if w.id in self._stopped:
            status, done = self._stopped[w.id], w.progress
            w.summary = ("Suivi arrêté depuis Jarvis : le run continue dans Airflow, sans relances automatiques." if status != RUN_STOPPED else
                         "Arrêté depuis Jarvis" + (f" à {done['finies']}/{done['total']} tâches" if done.get("total") else "") + " : ce qui était déjà injecté reste dans la base.")
        else:
            status = EXIT_STATUS.get(code, "en échec ou incomplet")
            if code and not notes:  # sorti sans rien notifier (401, run introuvable…) : sa dernière ligne dit pourquoi
                w.summary = last[:300] or f"Code de sortie {code} : voir le journal du suivi."
        w.progress = {}  # avancement d'un run fini : plus montré, pas gardé
        if w.id not in self._stopped:  # arrêté par toi : rien à t'apprendre. Avant de dire le suivi fini : qui le voit fini a sa notification
            self._notify_end(w, status)
        w.status, w.ended_at = status, datetime.now()
        self._save()
        if self.on_end:
            try:
                self.on_end(w)
            except Exception as e:  # noqa: BLE001 : la fin du suivi est déjà enregistrée, la suite ne doit pas tuer le thread
                w.summary = f"{w.summary} · suite de l'enchaînement impossible : {e}".strip(" ·")
                self._save()

    def _note(self, w: DagWatch, msg: str) -> None:
        """Un message du suivi pendant le run (tâche en échec, relance, run fini) : gardé comme résumé du suivi, visible
        sur sa page et dans « En cours ». Il ne fait pas une notification à lui seul : une seule par DAG, à la fin."""
        w.summary = msg
        if not msg.startswith("✅"):
            w.alerts += 1
        self._save()

    def _notify_end(self, w: DagWatch, status: str) -> None:
        """La seule notification d'un DAG suivi : son issue, avec le nombre d'alertes relevées en route. Clé du suivi et
        de son heure de départ : une reprise après un redémarrage de Jarvis ne la double pas."""
        if not self.notifications:
            return
        level = "info" if status == "vert" else "warning" if w.summary.startswith("⚠️") else "urgent"
        others = w.alerts - (0 if status == "vert" else 1)  # la dernière alerte est l'issue elle-même
        detail = (w.summary or f"Suivi terminé : {status}.") + (f" · {others} autre{'s' if others > 1 else ''} alerte{'s' if others > 1 else ''} pendant le run" if others > 0 else "")
        self.notifications.add(f"suivi:{w.id}:{w.started_at.isoformat()}", "dag", level, f"{w.dag_id} · {w.padoa_env}",
                               detail, f"/agents/suivis/{w.id}", w.client)

    @staticmethod
    def _end(proc: subprocess.Popen, timeout: float = 5) -> None:
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()

    def stop(self, watch_id: int) -> bool:
        """Arrête le suivi (pas le run : il continue dans Airflow, sans relances automatiques)."""
        proc = self._procs.get(watch_id)
        if not proc:
            return False
        self._stopped.setdefault(watch_id, "arrêté")
        threading.Thread(target=self._end, args=(proc,), daemon=True).start()
        return True

    def stop_run(self, watch_id: int, stop) -> ActionResult:
        """Arrête le run lui-même, et son suivi avec. stop(dag_id, run_id) : la demande faite à Airflow (AirflowSource.stop_run).
        Le suivi est figé pendant ce temps : il relancerait les tâches qu'Airflow vient de couper. Refusée, il reprend ; sans
        réponse, il s'arrête : si Airflow la prend en compte plus tard, il ferait repartir le run."""
        with self._lock:
            w, proc = self.get(watch_id), self._procs.get(watch_id)
            if not w or not proc or watch_id in self._stopping or watch_id in self._stopped:
                return ActionResult(False, "Ce DAG vient de finir, ou son arrêt est déjà demandé.", simulated=False)
            self._stopping.add(watch_id)
        ended = False
        try:
            proc.send_signal(signal.SIGSTOP)
            result = stop(w.dag_id, w.run_id)
            if ended := result.ok or result.kind == UNCONFIRMED:
                self._stopped[watch_id] = RUN_STOPPED if result.ok else "arrêté"
                proc.terminate()  # pris en compte au réveil, avant toute relance
            return result
        finally:
            proc.send_signal(signal.SIGCONT)
            self._stopping.discard(watch_id)
            if ended:
                threading.Thread(target=self._end, args=(proc,), daemon=True).start()

    def rerun(self, watch_id: int, rerun, ready=None) -> ActionResult:
        """Refait le run de ce suivi, qui reprend du début : même run dans Airflow, même suivi ici. rerun(dag_id, run_id) : la
        demande faite à Airflow (AirflowSource.rerun). ready(suivi) : appelé une fois acceptée, avant que le suivi reparte (un
        enchaînement s'y prépare : sinon, un run très court finirait sans qu'il le voie)."""
        with self._lock:
            w = self.get(watch_id)
            if not w or w.running or watch_id in self._procs or watch_id in self._rerunning:
                return ActionResult(False, "Ce DAG tourne déjà, ou sa relance est déjà demandée.", simulated=False)
            self._rerunning.add(watch_id)
        try:
            result = rerun(w.dag_id, w.run_id)
            if not result.ok:
                return result
            # Ce qu'air.py avait retenu de ce run (relances faites, messages dits) et son rapport ne valent plus ; il les écrit de nouveau.
            self.report_path(w).unlink(missing_ok=True)
            (self.state_dir / "air" / report_name(f"watch__{w.dag_id}", w.run_id)).with_suffix(".json").unlink(missing_ok=True)
            with self._lock:
                self._stopped.pop(watch_id, None)
                w.status, w.started_at, w.ended_at, w.summary = "suivi en cours", datetime.now(), None, ""
                w.clears, w.alerts, w.progress = 0, 0, {}
                self.watches.remove(w)
                self.watches.insert(0, w)  # le plus récent d'abord
                self._save()
            if ready:
                ready(w)
            self._spawn(w)
            return result
        finally:
            self._rerunning.discard(watch_id)

    def shutdown(self) -> None:
        """Arrêt de Jarvis : coupe les process (sinon ils survivraient) sans changer l'état ; le Jarvis suivant reprend."""
        self._closing = True
        for proc in list(self._procs.values()):
            self._end(proc)
