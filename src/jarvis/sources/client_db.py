"""Base de données d'intégration d'un client : le tunnel qui y mène, ouvert depuis sa fiche.

Jarvis ne sait rien de la base ni du coffre : il lance le script de connexion de l'équipe (tools/connect_db.sh du dépôt
integration-db-builder, DB_BUILDER_DIR), qui lit les identifiants dans Vault et démarre le conteneur chisel du tunnel. Le
nom de la base et son port local sont ceux de la fiche du client (Configurer) ; le conteneur s'appelle chisel_<client>.

Jeton Vault absent ou expiré : le script lance « vault login », qui attend une connexion dans le navigateur. Jarvis montre
alors le lien à ouvrir ; la connexion faite, Vault répond sur le port 8250 de la machine de Jarvis (celui que Jarvis.app
transfère depuis le Mac) et le script reprend seul.

La sortie du script n'est jamais gardée ni montrée : elle contient les identifiants de la base. Jarvis n'y lit que le lien
de connexion à Vault et quelques phrases connues (MARKS) qui disent comment il a fini.

Une vérification du rapport des réparations (ask) passe par ce tunnel, à la demande de la personne et d'elle seule : une
lecture, dont le résultat va à son navigateur. Il n'est ni enregistré, ni journalisé, ni donné à un agent.
"""

import csv
import io
import os
import re
import signal
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from jarvis import client_config
from jarvis.config import child_environment

SCRIPT = Path("tools") / "connect_db.sh"
REPO = "integration-db-builder"  # nom du dépôt dans l'origine git : first_launch le cherche sur la machine et note DB_BUILDER_DIR
OPEN_TIMEOUT = 600  # s : connexion à Vault comprise ; au-delà, le script est arrêté
LOGIN_URL = re.compile(r"^\s*(https://\S+)\s*$")  # la ligne du lien, seule, après « Launching browser to: »
# Phrases du script (ou de vault, docker) → ce qu'elles veulent dire. Rien d'autre n'est retenu de sa sortie.
MARKS = {"ready": "You are all set", "unreachable": "Something went wrong", "login": "Launching browser to",
         "denied": "permission denied", "no_vault": "vault command is required", "no_docker": "Cannot connect to the Docker daemon",
         "port_taken": "port is already allocated"}
FINAL = {"ready", "unreachable"}  # dernières phrases du script : après elles, plus rien à lire
ERRORS = {
    "denied": "Vault refuse de donner les identifiants de cette base : vérifie tes droits sur ce client, et le nom de la base dans sa configuration.",
    "no_vault": "La commande vault est introuvable sur la machine de Jarvis.",
    "no_docker": "Docker ne répond pas sur la machine de Jarvis : le tunnel est un conteneur.",
    "port_taken": "Le port local est déjà pris par un autre conteneur : choisis-en un autre dans la configuration du client, ou coupe l'autre tunnel.",
    "unreachable": "Le tunnel est lancé mais la base ne répond pas : vérifie son nom dans la configuration du client.",
}


ROWS_MAX, QUERY_TIMEOUT_S = 50, 30  # une vérification compte des lignes, elle ne les exporte pas
# Le script de l'équipe donne les identifiants à ce shell ; les fonctions l'empêchent de relancer le tunnel déjà ouvert et
# d'attendre une connexion à Vault. Sa sortie, qui porte les identifiants, est jetée.
ASK = """docker() { :; }; pg_isready() { :; }; sleep() { :; }
vault() { [ "$1" = login ] && exit 3; command vault "$@"; }
source "$1" "$2" >/dev/null 2>&1
[ -n "$PGPASSWORD" ] && [ "$PGPASSWORD" != null ] || exit 4
export PGDATABASE="$3"
exec psql -X -q -w --csv -c "$4"
"""


@dataclass(frozen=True)
class Answer:
    """Ce que rend une vérification : ses colonnes et ses lignes, ou ce qui l'a empêchée."""
    error: str = ""
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    database: str = ""
    more: bool = False  # il y avait plus de ROWS_MAX lignes


def read_only(sql: str) -> str:
    """La requête, prise comme sous-requête d'un SELECT : Postgres refuse alors tout ce qui n'est pas une lecture. ValueError si
    elle contient plusieurs instructions."""
    sql = sql.strip().rstrip(";").strip()
    if not re.match(r"(?:--[^\n]*\n|\s)*(select|with)\b", sql, re.I):
        raise ValueError("Une vérification est une seule requête, qui commence par SELECT ou WITH.")
    if ";" in sql:
        raise ValueError("Une seule requête à la fois : retire le « ; ».")
    return f"SELECT * FROM (\n{sql}\n) AS verification LIMIT {ROWS_MAX + 1}"


def script() -> Path | None:
    """Script de connexion de l'équipe : DB_BUILDER_DIR/tools/connect_db.sh, s'il existe."""
    chosen = os.getenv("DB_BUILDER_DIR")  # vide : rien, surtout pas le dossier courant
    path = Path(chosen).expanduser() / SCRIPT if chosen else None
    return path if path and path.is_file() else None


def container(slug: str) -> str:
    return "chisel_" + re.sub(r"[^a-z0-9]+", "_", slug.lower()).strip("_")


def listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


HELLO, ANSWER_TIMEOUT = bytes.fromhex("0000000804d2162f"), 3  # « parles-tu TLS ? », premier message permis par Postgres : ni identifiant, ni requête


def answers(port: int) -> bool:
    """La base répond au bout du tunnel. Un port ouvert ne suffit pas : docker le garde ouvert même quand le tunnel est mort."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=ANSWER_TIMEOUT) as s:
            s.sendall(HELLO)
            return bool(s.recv(1))
    except OSError:
        return False


@dataclass
class State:
    """Où en est le tunnel d'un client. status : « fermé », « ouverture », « vault » (connexion attendue : login_url),
    « ouvert », « erreur » (error)."""
    status: str = "fermé"
    login_url: str = ""
    error: str = ""

    @property
    def busy(self) -> bool:
        """Le script tourne : ouverture en cours, ou connexion à Vault attendue."""
        return self.status in ("ouverture", "vault")


class ClientDatabases:
    """Tunnels ouverts depuis Jarvis : un passage du script à la fois par client. L'état d'une ouverture vit en mémoire ;
    le tunnel, lui, est un conteneur docker : il survit à Jarvis, et « ouvert » se lit sur son port."""

    def __init__(self):
        self._lock = threading.Lock()
        self._runs: dict[str, State] = {}  # ouverture en cours ou dernière erreur, par client
        self._procs: dict[str, subprocess.Popen] = {}

    def problem(self, config) -> str:
        """Ce qui empêche d'ouvrir la base de ce client ("" : rien)."""
        if not config.db_name or not config.db_port:
            return "Base non renseignée : indique son nom et son port local dans la configuration du client."
        try:  # un yaml retouché à la main n'est pas passé par le formulaire
            client_config.check_database_form(config.db_name, config.db_port)
        except client_config.ConfigError:
            return "Nom de base ou port invalide dans la configuration du client."
        if not script():
            return (f"Script de connexion introuvable : clone {REPO} sur la machine de Jarvis, ou indique son dossier dans "
                    "DB_BUILDER_DIR (Réglages).")
        return ""

    def state(self, config) -> State:
        with self._lock:
            run = self._runs.get(config.slug)
        if run:  # en cours, ou en erreur : avant le port, qui peut répondre pour un autre tunnel (« port déjà pris ») ou sans base au bout
            return run  # une erreur reste affichée jusqu'au prochain essai, ou jusqu'à « Couper »
        if config.db_port and listening(config.db_port):  # hors du verrou : le test du port peut attendre une demi-seconde
            return State("ouvert")
        return State()

    def open(self, config) -> State:
        """Lance le script pour ce client (remplace un tunnel déjà ouvert du même nom, comme le fait le script) et rend
        la main : l'avancement se lit avec state()."""
        if (problem := self.problem(config)):
            return State("erreur", error=problem)
        with self._lock:
            run = self._runs.get(config.slug)
            if run and run.busy:
                return run
            run = self._runs[config.slug] = State("ouverture")
        threading.Thread(target=self._work, args=(config.slug, config.db_name, config.db_port, run), name=f"base-{config.slug}", daemon=True).start()
        return run

    def ask(self, config, database_of, sql: str) -> Answer:
        """Lance une vérification sur cette base du client, tunnel ouvert : une seule requête, dans une transaction en lecture
        seule. database_of() → sa base source, demandée une fois le reste en ordre. Rien n'est gardé de ce qu'elle rend."""
        try:
            query = read_only(sql)
        except ValueError as e:
            return Answer(str(e))
        if (problem := self.problem(config)):
            return Answer(problem)
        if self.state(config).status != "ouvert":
            return Answer("La base n'est pas ouverte : « Ouvrir la base », sur l'écran du client, puis relance.")
        if not (database := database_of()):
            return Answer("Airflow ne donne pas la base source de ce client : vérifie qu'il répond.")
        env = {**child_environment(), "LOCAL_PORT": str(config.db_port), "PGCONNECT_TIMEOUT": "10",
               "PGOPTIONS": f"-c default_transaction_read_only=on -c statement_timeout={QUERY_TIMEOUT_S * 1000}"}
        try:
            proc = subprocess.Popen(["bash", "-c", ASK, "verification", str(script()), config.db_name, database, query], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", env=env, start_new_session=True)
        except OSError as e:
            return Answer(f"Impossible de lancer la requête ({e.strerror or e}).")
        try:
            out, err = proc.communicate(timeout=QUERY_TIMEOUT_S + 20)
        except subprocess.TimeoutExpired:
            _kill(proc)
            proc.communicate()
            return Answer("La base n'a pas répondu à temps.")
        if proc.returncode in (3, 4):
            return Answer("Vault ne donne plus les identifiants de cette base : « Relancer » la base, sur l'écran du client, puis réessaie.")
        if proc.returncode:
            return Answer(err.strip()[:600] or f"psql s'est arrêté (code {proc.returncode}).")
        head, *rows = list(csv.reader(io.StringIO(out))) or [[]]
        return Answer("", tuple(head), tuple(map(tuple, rows[:ROWS_MAX])), database, len(rows) > ROWS_MAX)

    def _command(self, name: str) -> list[str]:
        # « source » : le script finit par « return », et exporte les identifiants dans son shell, qui meurt avec lui
        return ["bash", "-c", 'source "$1" "$2"', "connect_db", str(script()), name]

    def _work(self, slug: str, name: str, port: int, run: State) -> None:
        seen: set[str] = set()
        env = {**child_environment(), "CHISEL_CONTAINER_NAME": container(slug), "LOCAL_PORT": str(port)}
        try:
            proc = subprocess.Popen(self._command(name), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, errors="replace", env=env, start_new_session=True)
        except OSError as e:
            run.status, run.error = "erreur", f"Impossible de lancer le script de connexion ({e.strerror or e})."
            return
        self._procs[slug] = proc
        timer = threading.Timer(OPEN_TIMEOUT, _kill, args=(proc,))
        timer.start()
        try:
            for line in proc.stdout:  # lue au fil de l'eau, jamais gardée : elle porte les identifiants de la base
                seen.update(key for key, mark in MARKS.items() if mark in line)
                if "login" in seen and not run.login_url and (found := LOGIN_URL.match(line)):
                    run.login_url, run.status = found.group(1), "vault"
                elif run.status == "vault" and "Creating chisel" in line:
                    run.status, run.login_url = "ouverture", ""  # connexion faite : le script a repris
                if seen & FINAL:  # le script a tout dit : ne pas attendre qu'un programme laissé derrière lui ferme la sortie
                    break
            proc.stdout.close()
            code = proc.wait()
        finally:
            timer.cancel()
            if self._procs.get(slug) is proc:  # « Annuler » puis « Ouvrir » : un passage plus récent a pu prendre la place
                del self._procs[slug]
        run.login_url = ""
        if "ready" in seen:
            with self._lock:
                if self._runs.get(slug) is run:
                    del self._runs[slug]  # ouvert : l'état se lit désormais sur le port
            return
        run.status = "erreur"
        if code < 0 and not seen & FINAL:  # arrêté (délai, « Annuler »), pas simplement coupé après sa dernière phrase
            run.error = ("Personne ne s'est connecté à Vault à temps : réessaie, et ouvre le lien proposé." if "login" in seen
                         else "Le script de connexion a été arrêté avant la fin.")
        else:
            run.error = next((text for key, text in ERRORS.items() if key in seen),
                             "Connexion à Vault refusée ou abandonnée : réessaie." if "login" in seen
                             else f"Le script de connexion s'est arrêté sans ouvrir le tunnel (code {code}).")

    def close(self, config) -> State:
        """Coupe le tunnel du client : arrête une ouverture en cours et retire son conteneur."""
        if (proc := self._procs.get(config.slug)):
            _kill(proc)
        with self._lock:
            self._runs.pop(config.slug, None)
        try:
            done = subprocess.run(["docker", "rm", "-f", container(config.slug)], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            return State("erreur", error=f"Impossible de retirer le conteneur du tunnel ({e}).")
        if done.returncode and "No such container" not in done.stderr:
            return State("erreur", error="Docker n'a pas pu retirer le conteneur du tunnel.")
        end = time.monotonic() + 3
        while config.db_port and listening(config.db_port) and time.monotonic() < end:
            time.sleep(0.2)
        return self.state(config)

    def shutdown(self) -> None:
        """Arrêt de Jarvis : arrête les scripts en attente, qui garderaient le port de Vault. Les tunnels ouverts restent."""
        for proc in list(self._procs.values()):
            _kill(proc)


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)  # le script et ce qu'il a lancé (vault login en attente)
    except (ProcessLookupError, PermissionError):
        pass
