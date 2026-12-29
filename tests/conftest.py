import os
import tempfile

# Avant tout import de jarvis : le .env du développeur ne doit pas influencer les tests.
os.environ["JARVIS_ENV_FILE"] = os.devnull

from jarvis.config import PROJECT_ROOT  # noqa: E402

# Les tests lisent les fiches fictives, jamais data/ (fiches réelles synchronisées depuis Notion).
os.environ.setdefault("JARVIS_DEPLOYMENTS_DIR", str(PROJECT_ROOT / "demo" / "deploiements"))
# Les notifications des tests vont dans un dossier temporaire, jamais dans demo/ ni data/.
os.environ.setdefault("JARVIS_NOTIFICATIONS", str(__import__("pathlib").Path(tempfile.mkdtemp()) / "notifications.json"))
# Données écrites par l'app (historique et journaux des agents…) : dossier temporaire, jamais data/.
os.environ.setdefault("JARVIS_DATA_DIR", tempfile.mkdtemp())
# Configuration des clients : dossier temporaire vide, jamais config/ (les vrais clients du développeur).
os.environ.setdefault("JARVIS_CONFIG_DIR", tempfile.mkdtemp())
# Clone orchestrator : dossier vide, jamais le vrai clone (sa branche servirait au catalogue des DAGs et serait générée).
os.environ["ORCHESTRATOR_DIR"] = tempfile.mkdtemp()
# Jamais le vrai Claude Code : la boucle de fond (relecture de l'annuaire des clients) tourne dès qu'un test démarre l'app.
# Les tests qui lancent claude passent leur faux binaire explicitement.
os.environ["CLAUDE_BIN"] = os.path.join(tempfile.mkdtemp(), "claude-absent")
# Jamais le vrai InteCG : un agent ou un DAG lancé par un test ne doit créditer de booster à personne.
os.environ["INTECG_URL"] = "aucun"
os.environ["INTECG_DIR"] = tempfile.mkdtemp()  # dossier vide : pas le dépôt du jeu du développeur
# Dossiers tous réglés : le premier lancement (first_launch) ne cherche rien sur la machine du développeur et n'écrit aucun .env.
os.environ["FLOW_DIGGER_DIR"] = tempfile.mkdtemp()
os.environ["DB_BUILDER_DIR"] = tempfile.mkdtemp()  # dossier vide : pas le script de connexion aux bases du développeur

# Suite lancée en arrière-plan (« pytest & ») : le shell fait ignorer SIGINT, et les faux agents, qui en héritent, ne
# s'arrêteraient qu'au bout du délai. Avec un gestionnaire posé ici, leurs process retrouvent le comportement normal.
import signal  # noqa: E402
if signal.getsignal(signal.SIGINT) == signal.SIG_IGN:
    signal.signal(signal.SIGINT, signal.default_int_handler)

# Le nom d'hôte du TestClient : admis ici seulement, le code livré ne connaît que les noms locaux (main.LocalNamesOnly).
from jarvis import shell  # noqa: E402
shell.LOCAL_NAMES = shell.LOCAL_NAMES | {"testserver"}

import json
import sys
import threading
from dataclasses import dataclass, field
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest  # noqa: E402

# Jour où les fiches de demo/ sont « en cours » : Client Démo à 25 jours de sa mise en service, Client Exemple à 67.
DEMO_TODAY = date(2026, 11, 12)


@pytest.fixture(autouse=True)
def no_git_email(monkeypatch):
    """« Moi » : l'adresse git du développeur ne le fait reconnaître dans aucun test."""
    from jarvis import main
    monkeypatch.setattr(main, "_git_email", lambda: "")


@pytest.fixture
def demo_today(monkeypatch):
    """Pour un test qui lit les fiches de demo/, aux dates écrites en dur, et suppose leur déploiement à venir : l'app se
    croit le DEMO_TODAY, quel que soit le jour où tournent les tests. Seul date.today() est figé, dans les modules de jarvis ;
    datetime.now() reste l'heure réelle."""
    class Kind(type):
        def __instancecheck__(cls, value):  # une vraie date reste une date pour le code de l'app
            return isinstance(value, date)

    class DemoDate(date, metaclass=Kind):
        @classmethod
        def today(cls):
            return DEMO_TODAY

    for name, module in list(sys.modules.items()):
        if name.split(".")[0] == "jarvis" and getattr(module, "date", None) is date:
            monkeypatch.setattr(module, "date", DemoDate)
    return DEMO_TODAY


def instant_agents(runner):
    """Doublure de test des agents : ni claude ni worktree, l'agent finit aussitôt (« terminé »). L'app, elle, lance toujours
    de vrais agents : il n'y a plus de mode démo."""
    runner.problem = lambda: None
    runner._start = lambda run: runner.finished(run, "terminé")
    return runner


@pytest.fixture(autouse=True)
def _old_interface_unless_asked(monkeypatch):
    """Un client de test sans cookie voit l'interface d'avant : la plupart des tests de pages portent sur elle. Le cockpit se
    demande par son cookie (test_cockpit.in_cockpit) ; le vrai défaut, le cockpit, a ses tests dans test_cockpit.py."""
    from jarvis import main
    monkeypatch.setattr(main, "DEFAULT_INTERFACE", "classique")


@pytest.fixture(autouse=True)
def _agents_finish_at_once(monkeypatch):
    from jarvis import main
    monkeypatch.setattr(main.claude, "problem", lambda: None)
    monkeypatch.setattr(main.claude, "_start", lambda run: main.claude.finished(run, "terminé"))
    monkeypatch.setattr(main.claude, "folders", lambda: [main.claude.orchestrator_dir])  # pas de recherche dans le vrai dossier personnel
    # Jamais de « git fetch » du dossier de Jarvis quand un test fait tourner la boucle de fond : rien de publié.
    monkeypatch.setattr(main.running_code, "published", main.running_code.Published)
    # Aucun test ne pousse ni n'ouvre de PR : la PR d'une branche s'essaie avec un dépôt et un faux gh (test_branch_pr.py).
    monkeypatch.setattr(main.branch_prs, "update_later", lambda *args: None)
    monkeypatch.setattr(main, "_dag_builds", {})  # les créations de DAG d'un test ne remplissent pas les boutons d'un autre


@dataclass
class Seen:
    """Requête reçue par le faux Airflow."""
    method: str
    path: str
    params: dict = field(default_factory=dict)  # paramètre → liste de valeurs
    body: dict | None = None
    headers: dict = field(default_factory=dict)


def airflow(dag=None, runs=(), tasks=()):
    """Réponses d'un Airflow sain, à ajuster : `dag` complète la fiche du DAG (ex. {"is_paused": True}), `runs` les runs en
    cours, `tasks` ses tâches. Un POST crée le run manual__1."""
    def handler(request: Seen):
        if request.method == "POST":
            return 200, {"dag_run_id": "manual__1", "state": "queued"}
        if request.path.endswith("/dagRuns"):
            return 200, {"dag_runs": list(runs), "total_entries": len(runs)}
        if request.path.endswith("/tasks"):
            return 200, {"tasks": list(tasks)}
        return 200, {"dag_id": request.path.rsplit("/", 1)[-1], "is_paused": False, "is_stale": False, **(dag or {})}
    return handler


airflow_ok = airflow()


class FakeAirflow:
    """Vrai serveur HTTP local (127.0.0.1, port libre) : air.py, lancé en sous-processus, lui parle comme à l'Airflow de la VM.
    handler(Seen) -> (statut, corps JSON) ; chaque requête est notée dans `seen`. Comme Airflow 3 : jeton demandé à
    /auth/token (identifiants notés dans `logins`), API v1 absente, run refusé sans logical_date. `token` : le jeton valable."""

    def __init__(self, handler=airflow_ok):
        self.handler, self.seen, self.logins, self.token = handler, [], [], "jeton-1"
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                url = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                req = Seen(self.command, url.path, parse_qs(url.query), json.loads(raw) if raw else None,
                           {k.lower(): v for k, v in self.headers.items()})
                status, body = fake.answer(req)
                data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = _answer

            def log_message(self, *args):  # pas de bruit dans la sortie des tests
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def answer(self, req):
        if req.path == "/auth/token":
            self.logins.append(req.body)
            return 201, {"access_token": self.token}
        self.seen.append(req)
        if req.path.startswith("/api/v1"):
            return 404, {"error": "/api/v1 has been removed in Airflow 3"}
        if req.headers.get("authorization") != f"Bearer {self.token}":
            return 403, {"detail": "Invalid JWT token"}
        if req.method == "POST" and req.path.endswith("/dagRuns") and "logical_date" not in req.body:
            return 422, {"detail": "logical_date: Field required"}
        return self.handler(req)

    def source(self, user="user", password="secret"):
        from jarvis.sources.airflow import AirflowSource
        return AirflowSource(self.url, user, password)

    def posted_runs(self, dag_id):
        return [r.body for r in self.seen if r.method == "POST" and r.path == f"/api/v2/dags/{dag_id}/dagRuns"]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def airflow_server():
    """Fabrique de faux Airflow (voir FakeAirflow) ; tous arrêtés à la fin du test."""
    servers = []

    def start(handler=airflow_ok):
        servers.append(FakeAirflow(handler))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


@pytest.fixture
def fake_airflow(monkeypatch, tmp_path):
    """Airflow configuré mais factice, pour les tests du parcours dans Jarvis : tout lancement réussit (run manual__1) sans
    lancer air.py (testé contre un faux Airflow HTTP dans test_dags.py et test_stacks.py) ; le suivi du run ne lance rien."""
    from jarvis import main
    from jarvis.sources.airflow import AirflowSource
    from jarvis.sources.dag_watch import DagWatcher

    airflow = AirflowSource("http://airflow.test", "user", "secret")
    monkeypatch.setattr(airflow, "_air_run", lambda dag_id, padoa_env, launch, prod_authorized=False:
                        (True, f"DAG   : {dag_id}\n" + ("Lancé : run_id manual__1\n" if launch else "")))
    monkeypatch.setattr(main, "airflow", airflow)
    monkeypatch.setattr(main, "dag_watch", DagWatcher(tmp_path / "suivis", command=["true"]))
    return airflow
