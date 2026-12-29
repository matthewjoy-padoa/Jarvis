import os
import re
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# Environnement reçu au lancement, avant le .env (load_env_file) : Jarvis redémarré depuis l'app (running_code.restart)
# repart avec, comme relancé de son terminal ; le .env y est relu, et les variables fixées hors .env y gardent la main.
START_ENVIRON = dict(os.environ)


@dataclass(frozen=True)
class Settings:
    deployments_dir: Path
    airflow_base_url: str
    orchestrator_dir: Path


def clients_dir(root: Path = PROJECT_ROOT) -> Path:
    """Configuration des clients de l'utilisateur (un yaml par client). Hors git : chacun configure les siens.
    JARVIS_CONFIG_DIR la place ailleurs (seulement pour le dossier du projet)."""
    if root == PROJECT_ROOT and os.getenv("JARVIS_CONFIG_DIR"):
        return Path(os.environ["JARVIS_CONFIG_DIR"]).expanduser() / "clients"
    return root / "config" / "clients"


def data_dir(root: Path = PROJECT_ROOT) -> Path:
    """Données synchronisées (fiches, caches, journal, notifications). Hors git. JARVIS_DATA_DIR la place ailleurs."""
    if root == PROJECT_ROOT and os.getenv("JARVIS_DATA_DIR"):
        return Path(os.environ["JARVIS_DATA_DIR"]).expanduser()
    return root / "data"


def deployments_dir(root: Path = PROJECT_ROOT) -> Path:
    """Fiches de déploiement lues par l'app (JARVIS_DEPLOYMENTS_DIR : fiches de démo des tests)."""
    if root == PROJECT_ROOT and os.getenv("JARVIS_DEPLOYMENTS_DIR"):
        return Path(os.environ["JARVIS_DEPLOYMENTS_DIR"]).expanduser()
    return data_dir(root) / "deploiements"


ENV_FILE_KEYS: set[str] = set()  # variables venues du .env : réglages de Jarvis, jamais transmis aux agents
PROCESS_KEYS: set[str] = set()  # variables du .env déjà fixées par l'environnement du processus (vm.conf…) : elles gagnent


QUOTED = re.compile(r"""\s*(["'])(.*?)\1(?=\s*$|\s* #)""")  # valeur entre deux guillemets pareils, seuls avant le commentaire


def parse_env_line(line: str) -> tuple[str, str] | None:
    """« CLÉ=valeur  # commentaire » → (clé, valeur) ; None pour une ligne vide ou un commentaire. Les guillemets ne sont
    retirés que s'ils entourent toute la valeur : ceux de « sh -c 'make airflow' » en font partie."""
    key, sep, value = line.partition("=")
    key = key.strip()
    if not sep or not key or key.startswith("#"):
        return None
    if quoted := QUOTED.match(value):
        return key, quoted[2]
    return key, value.split(" #")[0].strip()


def env_line(key: str, value: str, old: str = "") -> str:
    """Ligne du .env qui, relue par parse_env_line, redonne exactement cette valeur : entre guillemets si elle en a besoin.
    old : la ligne remplacée, dont le commentaire de fin est gardé."""
    raw = old.partition("=")[2]
    rest = raw[quoted.end():] if (quoted := QUOTED.match(raw)) else raw[len(raw.split(" #")[0].rstrip()):]
    note = rest if " #" in rest else ""
    lines = (f"{key}={quote}{value}{quote}{end}" for end in (note, "") for quote in ("", '"', "'"))
    return next((line for line in lines if parse_env_line(line) == (key, value)), f"{key}={value}")


def load_env_file(path: Path | None = None) -> None:
    """Variables de .env (non versionné) ajoutées à l'environnement, sans écraser celles déjà définies."""
    path = path or Path(os.getenv("JARVIS_ENV_FILE") or PROJECT_ROOT / ".env")
    if not path.is_file():
        return
    restrict(path)
    for line in path.read_text(encoding="utf-8").splitlines():
        if not (parsed := parse_env_line(line)):
            continue
        key, value = parsed
        if key in os.environ and key not in ENV_FILE_KEYS:  # l'environnement garde la main
            PROCESS_KEYS.add(key)
            continue
        ENV_FILE_KEYS.add(key)
        os.environ[key] = value


def restrict(path: Path) -> bool:
    """Fichier de secrets lisible par d'autres utilisateurs (groupe, autres) : ramené à 600. True s'il a fallu le faire."""
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077 and path.is_file() and not path.is_char_device():
            path.chmod(0o600)
            print(f"Jarvis : {path.name} était lisible par d'autres utilisateurs ({mode:o}), droits ramenés à 600.", file=sys.stderr)
            return True
    except OSError:
        pass
    return False


PRIVATE_KEYS = ("NOTION_TOKEN", "AIRFLOW_USER", "AIRFLOW_PASSWORD")


def child_environment() -> dict[str, str]:
    """Environnement donné aux processus lancés par Jarvis (agents, shell, Flow Digger) : sans ses secrets, sans les
    réglages de son .env, et sans session de gestionnaire de mots de passe héritée du terminal (OP_SESSION_* : elle ouvrirait
    tous les coffres du compte aux agents)."""
    return {k: v for k, v in os.environ.items()
            if k not in PRIVATE_KEYS and k not in ENV_FILE_KEYS and not k.startswith("OP_SESSION_")}


OLD_REFERENCE = "op://"  # ancienne référence à un gestionnaire de mots de passe : Jarvis ne les lit plus (0.8.7)


def plain(value: str) -> str:
    """Valeur d'un secret, utilisable telle quelle ; "" pour une ancienne référence restée dans .env : elle vaut « non
    renseigné » (rien n'est envoyé à sa place à Airflow ni à Notion) et Réglages la signale à remplacer."""
    value = (value or "").strip()
    return "" if value.startswith(OLD_REFERENCE) else value


def secret(name: str) -> str:
    """Secret de Jarvis (NOTION_TOKEN, AIRFLOW_USER, AIRFLOW_PASSWORD), tel qu'enregistré dans les réglages."""
    return plain(os.getenv(name, ""))


def private_dir_problem(path: Path) -> str:
    """Raison de refuser un dossier de données ou de configuration : dans un dépôt git sans y être ignoré, git pourrait le pousser.
    "" s'il est hors de tout dépôt ou ignoré. Le dossier n'a pas besoin d'exister (on part de son premier parent existant)."""
    path = path.expanduser().resolve()
    existing = next((p for p in (path, *path.parents) if p.is_dir()), None)
    if existing is None:
        return ""
    try:
        top = subprocess.run(["git", "-C", str(existing), "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10)
        if top.returncode:
            return ""  # hors de tout dépôt git
        root = Path(top.stdout.strip()).resolve()
        ignored = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", str(path.relative_to(root)) + "/"],
                                 capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""  # git absent : rien à pousser
    if ignored.returncode == 0:
        return ""
    return f"{path} est dans le dépôt git {root} sans y être ignoré : git pourrait pousser des données client. Ajoute-le au .gitignore ou choisis un dossier hors du dépôt."


def ensure_private_dirs(root: Path = PROJECT_ROOT) -> None:
    """Refuse de démarrer si les données ou la configuration des clients atterriraient dans un dossier versionné."""
    problems = [p for p in (private_dir_problem(data_dir(root)), private_dir_problem(clients_dir(root))) if p]
    if problems:
        raise SystemExit("Jarvis ne démarre pas : " + " ".join(problems))


ORCHESTRATOR_REPO = "integration-orchestrator"
SEARCH_DEPTH = 5  # niveaux sous le dossier personnel : chacun range ses dépôts où il veut ; mesuré bien sous la seconde
SKIPPED_DIRS = {"node_modules", "Library", "logs"}  # lourds ou sans clone ; les dossiers cachés sont sautés aussi


def git_origin(folder: Path, timeout: float = 10) -> str:
    """Adresse d'origine du dépôt git de ce dossier ; "" sans dépôt, sans origine, ou si git est absent ou bloqué."""
    try:
        return subprocess.run(["git", "-C", str(folder), "remote", "get-url", "origin"],
                              capture_output=True, text=True, timeout=timeout).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def git_repos(home: Path | None = None):
    """Dépôts git sous le dossier personnel, sur SEARCH_DEPTH niveaux : des clones, pas leurs worktrees (.git y est un
    fichier). Ne lit que des noms de dossiers, et ne descend pas dans un dépôt."""
    pending = [(home or Path.home(), 0)]
    while pending:
        folder, depth = pending.pop()
        if depth and (folder / ".git").is_dir():  # pas le dossier personnel lui-même, parfois versionné (dotfiles)
            yield folder
            continue
        if depth == SEARCH_DEPTH:
            continue
        try:
            pending += [(Path(entry.path), depth + 1) for entry in os.scandir(folder)
                        if entry.is_dir(follow_symlinks=False) and not entry.name.startswith(".") and entry.name not in SKIPPED_DIRS]
        except OSError:
            pass  # dossier illisible : on passe


def git_clones(repos: tuple[str, ...], home: Path | None = None) -> dict[str, list[Path]]:
    """Pour chaque nom de dépôt, ses clones sous le dossier personnel (git_repos) dont l'origine nomme ce dépôt, le plus
    récemment mis à jour (dernier fetch) d'abord. Un seul parcours pour tous les noms."""
    found = {repo: [] for repo in repos}
    for folder in git_repos(home):
        origin = git_origin(folder, timeout=2)  # délai court : un dépôt bloqué ne retient pas le démarrage
        for repo in repos:
            if repo in origin:
                found[repo].append(folder)

    def updated(clone: Path) -> float:
        fetched = clone / ".git" / "FETCH_HEAD"
        return (fetched if fetched.exists() else clone / ".git" / "HEAD").stat().st_mtime
    return {repo: sorted(clones, key=updated, reverse=True) for repo, clones in found.items()}


def load_settings() -> Settings:
    return Settings(
        deployments_dir=deployments_dir(),
        airflow_base_url=os.getenv("AIRFLOW_BASE_URL", "http://localhost:8080"),
        # « ORCHESTRATOR_DIR= » (vide, comme dans .env.example) et aucun clone trouvé au premier lancement
        # (first_launch.note_folders) : valeur par défaut, pas « . » (le dossier de Jarvis, vu sur la VM)
        orchestrator_dir=Path(os.getenv("ORCHESTRATOR_DIR") or f"~/{ORCHESTRATOR_REPO}").expanduser(),
    )


DEFAULT_TZ = "Europe/Paris"


def apply_timezone() -> str:
    """Heure de Jarvis : Europe/Paris par défaut (JARVIS_TZ pour un autre fuseau), quelle que soit l'heure du serveur.
    Vu le 2026-11-18 : la VM est en UTC, et tout ce que Jarvis affiche et note (dernière synchro, notifications, agents)
    avait une heure de retard. Le fuseau vaut pour le processus et ce qu'il lance (claude, suivi des DAG)."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    name = os.getenv("JARVIS_TZ") or DEFAULT_TZ
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        name = DEFAULT_TZ  # fuseau inconnu : celui par défaut plutôt que l'heure du serveur
    os.environ["TZ"] = name
    if hasattr(time, "tzset"):
        time.tzset()
    return name


# Lu dès l'import : l'app comme la synchro en ligne de commande (routine) voient les mêmes réglages, et la même heure.
load_env_file()
apply_timezone()
