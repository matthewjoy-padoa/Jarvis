"""InteCG, le jeu de cartes à collectionner de l'équipe (dépôt intecg, à part) : un DAG ou un agent lancé dans Jarvis a
une chance de rapporter un booster bonus.

Jarvis n'écrit jamais dans le jeu et n'a besoin ni de son dépôt ni d'un droit dessus. Il tire au sort au lancement
(roll, le même calcul que le jeu), annonce le gain tout de suite et garde la clé du lancement gagnant (Boosters). Le
lien InteCG ouvre ensuite le jeu avec ces clés dans l'adresse (« ?jarvis=cle1,cle2 ») : c'est le jeu du joueur, là où
il tourne (son Mac, le plus souvent), qui refait le tirage, écarte une clé déjà comptée, applique le maximum du jour et
crédite. Jarvis ne sait donc pas ce que le jeu a retenu : il renvoie ses clés pendant KEPT_DAYS jours, sans risque.

Le lien InteCG du pied de page démarre aussi le jeu quand son dépôt est sur la machine de Jarvis (start) : dépôt mis à
jour en avance rapide, paquets npm installés s'ils manquent ou ont changé, puis « npm run dev », détaché, comme le fait
Flow Digger. Jeu déjà lancé : Jarvis y emmène sans toucher à son dépôt. Sans dépôt sur la machine, le lien ouvre
l'adresse du jeu telle quelle : au joueur de l'avoir démarré sur son poste.

INTECG_URL=aucun (Réglages) : ni lien ni booster.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from jarvis.config import child_environment, data_dir
from jarvis.safe_write import write_json
from jarvis.sources import flow_digger
from jarvis.sources.flow_digger import Launch

DEFAULT_URL = "http://localhost:5173"  # port par défaut de « npm run dev » (Vite), vu depuis le navigateur du joueur
OFF = "aucun"  # INTECG_URL=aucun : pas de lien avec InteCG
INSTALL_TIMEOUT = 300  # s, « npm install »
# Règles du jeu (intecg : src/game/config.ts, JARVIS_DROP_CHANCE et JARVIS_DAILY_MAX), à garder accordées : c'est le
# jeu qui tranche, un écart ferait seulement annoncer ici un booster qu'il refuse.
CHANCE = 0.05
DAILY_MAX = 2
KEPT_DAYS = 7  # une clé gagnante est renvoyée au jeu pendant une semaine (maximum du jour dépassé, jeu fermé…)
_starting = threading.Lock()  # deux clics rapprochés : le second attend le premier au lieu de lancer un second serveur
# Où chercher npm quand le PATH de Jarvis ne l'a pas : Jarvis démarré par son service ou par Jarvis.app (ssh sans
# terminal) n'a pas le PATH d'un terminal, où nvm (~/.bashrc) et Homebrew (~/.zprofile) ajoutent leur dossier.
NODE_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")


def folder() -> Path | None:
    """Dossier du dépôt du jeu : INTECG_DIR, s'il contient package.json. Il n'y a pas d'emplacement convenu : au premier
    lancement, Jarvis cherche le clone sur la machine et note ce réglage (first_launch)."""
    chosen = os.getenv("INTECG_DIR")  # vide : rien, surtout pas le dossier courant
    return Path(chosen).expanduser() if chosen and (Path(chosen).expanduser() / "package.json").is_file() else None


def url() -> str:
    """Adresse du jeu vue depuis le navigateur du joueur : INTECG_URL, sinon celle de « npm run dev » sur son poste.
    Vide (INTECG_URL=aucun, adresse qui n'est pas http, port ou hôte illisible) : pas de lien avec InteCG."""
    value = os.getenv("INTECG_URL", "").strip().rstrip("/")
    if not value:
        return DEFAULT_URL
    try:
        urlsplit(value).port  # « http://localhost:abc » : ValueError
    except ValueError:
        return ""
    return value if value.startswith(("http://", "https://")) else ""


def _address() -> tuple[str, int]:
    parts = urlsplit(url() or DEFAULT_URL)
    return parts.hostname or "localhost", parts.port or (443 if parts.scheme == "https" else 80)


def running() -> bool:
    try:
        with socket.create_connection(_address(), timeout=0.5):  # « localhost » : Vite n'écoute parfois qu'en IPv6
            return True
    except OSError:
        return False


def _stale_packages(repo: Path) -> bool:
    """Paquets npm absents, ou package-lock.json changé depuis leur installation (une mise à jour en a ajouté)."""
    installed, lock = repo / "node_modules" / ".package-lock.json", repo / "package-lock.json"
    return not installed.is_file() or (lock.is_file() and lock.stat().st_mtime > installed.stat().st_mtime)


def npm_dir(env: dict[str, str]) -> Path | None:
    """Dossier de npm, à mettre en tête du PATH du jeu (npm y trouve aussi node) : celui du PATH de Jarvis, sinon la
    version de Node la plus récente installée par nvm (NVM_DIR, ~/.nvm par défaut), sinon NODE_DIRS."""
    found = shutil.which("npm", path=env.get("PATH"))
    if found:
        return Path(found).parent
    nvm = Path(env.get("NVM_DIR") or Path(env.get("HOME") or Path.home()) / ".nvm") / "versions" / "node"
    by_version = sorted(nvm.glob("v*/bin"), key=lambda d: [int(n) for n in re.findall(r"\d+", d.parent.name)], reverse=True)
    return next((d for d in (*by_version, *map(Path, NODE_DIRS)) if os.access(d / "npm", os.X_OK)), None)


def start(wait: float = 40, force: bool = False) -> Launch:
    """Démarre le jeu s'il ne répond pas et attend qu'il écoute ; ne lance jamais un second serveur. Avant de le
    démarrer, met son dépôt à jour (avance rapide seulement) ; si la mise à jour échoue, ne lance rien sauf avec
    force=True (version déjà présente)."""
    if running():
        return Launch(url=url())
    with _starting:
        return _start(wait, force)


def _start(wait: float, force: bool) -> Launch:
    if running():
        return Launch(url=url())  # lancé pendant qu'on attendait le verrou
    repo = folder()
    if not repo:
        return Launch(error="InteCG introuvable : clone le dépôt intecg sur la machine de Jarvis, puis redémarre Jarvis "
                            "(il le cherche au démarrage) ou indique son dossier dans INTECG_DIR (Réglages).")
    updated = ""
    if not force:
        ok, updated = flow_digger.update(repo)
        if not ok:
            return Launch(error=f"Mise à jour d'InteCG impossible, il n'a pas été lancé. {updated}", can_force=True)
    env, journal = child_environment(), data_dir() / "intecg.log"
    npm = npm_dir(env)
    if not npm:
        return Launch(error="npm introuvable sur la machine de Jarvis : ni dans son PATH, ni dans nvm (~/.nvm), ni dans "
                            f"{' ou '.join(NODE_DIRS)}. Installe Node, ou démarre le jeu à la main (« npm run dev » dans {repo}).")
    env["PATH"] = os.pathsep.join(p for p in (str(npm), env.get("PATH")) if p)
    journal.parent.mkdir(parents=True, exist_ok=True)
    try:
        with journal.open("ab") as out:  # détaché : survit à un redémarrage de Jarvis
            note = f"mis à jour {updated}" if updated else ("sans mise à jour (lancé quand même)" if force else "déjà à jour")
            out.write(f"--- Jarvis : démarrage d'InteCG, {note} ---\n".encode())
            out.flush()
            if _stale_packages(repo):
                install = subprocess.run(["npm", "install", "--no-audit", "--no-fund"], cwd=repo, env=env, stdin=subprocess.DEVNULL,
                                         stdout=out, stderr=subprocess.STDOUT, timeout=INSTALL_TIMEOUT)
                if install.returncode:
                    return Launch(error=f"« npm install » a échoué dans {repo} : son journal est dans {journal}.")
            subprocess.Popen(["npm", "run", "dev", "--", "--port", str(_address()[1]), "--strictPort"], cwd=repo, env=env,
                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    except subprocess.TimeoutExpired:
        return Launch(error=f"« npm install » n'a pas fini en {INSTALL_TIMEOUT} s : son journal est dans {journal}.")
    except OSError as e:
        return Launch(error=f"Impossible de lancer InteCG avec {npm / 'npm'} ({e.strerror or e}).")
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if running():
            return Launch(url=url())
        time.sleep(0.3)
    return Launch(error=f"InteCG ne répond pas sur le port {_address()[1]} après {wait:.0f} s : son journal est dans {journal}.")


def roll(key: str) -> float:
    """Tirage d'un lancement, de 0 (inclus) à 1 (exclu), toujours le même pour une clé : celui du jeu (intecg,
    server/dbPlugin.ts, jarvisRoll), qui le refait avant de créditer."""
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:4], "big") / 2**32


class Boosters:
    """Boosters gagnés ici, gardés dans data/intecg-boosters.json ([{key, won, sent}]) jusqu'à ce que le jeu les
    encaisse par le lien InteCG."""

    def __init__(self, notifications=None, path: Path | None = None, chance: float = CHANCE):
        self.notifications, self._path, self.chance = notifications, path, chance
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path or data_dir() / "intecg-boosters.json"

    def _kept(self, now: datetime) -> list[dict]:
        """Clés encore renvoyées au jeu : gagnées depuis moins de KEPT_DAYS jours. Fichier illisible : aucune."""
        try:
            items = json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else []
            return [i for i in items if datetime.fromisoformat(i["won"]) > now - timedelta(days=KEPT_DAYS)]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def earned(self, kind: str, number: int, started: datetime, label: str, client: str = "") -> bool:
        """Un lancement vient d'avoir lieu : kind (dag ou agent, aussi l'icône de la notification), son numéro dans
        Jarvis et son heure, qui font la clé avec un aléa (« dag:12:20261127103000:a3f9c2e1 » : unique d'un Jarvis à
        l'autre, impossible à deviner). Vrai si le tirage est gagnant et le maximum du jour pas atteint : le booster
        est alors gardé et annoncé. N'échoue jamais : un souci ici ne doit pas gêner un lancement."""
        if not url():
            return False
        key = f"{kind}:{number}:{started:%Y%m%d%H%M%S}:{secrets.token_hex(4)}"
        if roll(key) >= self.chance:
            return False
        now = datetime.now()
        try:
            with self._lock:
                kept = self._kept(now)
                if sum(datetime.fromisoformat(i["won"]).date() == now.date() for i in kept) >= DAILY_MAX:
                    return False
                write_json(self.path, [*kept, {"key": key, "won": now.isoformat(timespec="seconds"), "sent": False}])
            if self.notifications:
                self.notifications.add(f"intecg:{key}", kind, "info", f"InteCG · booster gagné ({label})",
                                       "À récupérer en ouvrant InteCG par son lien, en bas de page.", "", client)
        except Exception:  # noqa: BLE001 : disque plein, fichier illisible… le lancement, lui, a eu lieu
            return False
        return True

    def waiting(self) -> int:
        """Boosters gagnés que le lien InteCG n'a pas encore portés au jeu."""
        return sum(not i.get("sent") for i in self._kept(datetime.now()))

    def claim_url(self) -> str:
        """Adresse du jeu avec les clés à encaisser, toutes marquées « portées » : le jeu ignore celles qu'il a déjà
        comptées, et celles que le maximum du jour écarte repartiront au prochain clic."""
        base = url()
        with self._lock:
            kept = self._kept(datetime.now())
            if not base or not kept:
                return base
            try:
                write_json(self.path, [{**i, "sent": True} for i in kept])
            except OSError:
                pass
        return f"{base}/?jarvis={','.join(i['key'] for i in kept)}"
