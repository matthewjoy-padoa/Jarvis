"""Notifications de l'app : agent terminé, changements urgents après une synchro, deadline du jour.

Stockées dans data/notifications.json (exclu de git : titres de retours et de cartes). Chaque notification a une clé :
une même clé n'est jamais notifiée deux fois (ex. « deadline:<url>:<date> »). Les 500 plus récentes sont gardées, et les
rappels plus anciens : un rappel pas encore fait serait sinon notifié de nouveau.

La synchro Notion y écrit aussi, depuis son propre processus : lire puis réécrire se fait sous un verrou de fichier.
"""

import fcntl
import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from jarvis.safe_write import read_json, write_json

MAX_KEPT = 500
LOCK_WAIT_S = 2  # attente au plus d'un autre processus ; au-delà on écrit quand même : une page n'attend jamais davantage
LEVELS = ("urgent", "info")
KINDS = {"agent": "bot", "sync": "sync", "deadline": "calendar", "dag": "play", "rappel": "bell"}  # icônes de templates/_icons.html
_lock = threading.Lock()
log = logging.getLogger("uvicorn.error")


@dataclass
class Notification:
    id: int
    key: str
    kind: str  # agent | sync | deadline | dag | rappel
    level: str  # urgent | info
    title: str
    detail: str = ""
    link: str = ""
    client: str = ""
    created: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    read: bool = False

    def __post_init__(self):
        # Liens Notion enregistrés avant la correction du « /p/ » (models.notion_link) : rendus ouvrables.
        from jarvis.models import notion_link
        self.link = notion_link(self.link)

    @property
    def icon(self) -> str:
        return KINDS.get(self.kind, "bell")

    @property
    def when(self) -> datetime:
        return datetime.fromisoformat(self.created)


class NotificationStore:
    def __init__(self, path: Path):
        self.path = path

    @property
    def lock_path(self) -> Path:
        """Fichier du verrou, à part : notifications.json est remplacé à chaque écriture, un verrou posé dessus partirait avec."""
        return self.path.with_name(f".{self.path.name}.lock")

    @contextmanager
    def _alone(self):
        """Lire, modifier, réécrire sans qu'un autre fil ni un autre processus n'écrive entre-temps."""
        with _lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.lock_path.open("a") as held:  # fermé : verrou rendu, même si le processus est tué
                end = time.monotonic() + LOCK_WAIT_S
                while True:
                    try:
                        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= end:
                            log.warning("notifications.json : verrou tenu par un autre processus, écriture sans l'attendre.")
                            break
                        time.sleep(0.01)
                    except OSError:  # disque sans verrou (partage réseau) : comme avant
                        break
                yield

    def _load(self) -> list[dict]:
        return read_json(self.path, [])

    def _save(self, items: list[dict]) -> None:
        write_json(self.path, [i for i in items[:-MAX_KEPT] if i["kind"] == "rappel"] + items[-MAX_KEPT:])

    def add_many(self, notes: list[dict]) -> list[Notification]:
        """Ajoute les notifications dont la clé est nouvelle ; renvoie celles ajoutées."""
        with self._alone():
            items = self._load()
            keys = {i["key"] for i in items}
            next_id = max((i["id"] for i in items), default=0) + 1
            added = []
            for n in notes:
                if n["key"] in keys:
                    continue
                note = Notification(id=next_id, **n)
                items.append(asdict(note))
                keys.add(note.key)
                added.append(note)
                next_id += 1
            if added:
                self._save(items)
            return added

    def add(self, key: str, kind: str, level: str, title: str, detail: str = "", link: str = "", client: str = "") -> Notification | None:
        added = self.add_many([{"key": key, "kind": kind, "level": level, "title": title, "detail": detail, "link": link, "client": client}])
        return added[0] if added else None

    def all(self) -> list[Notification]:
        return [Notification(**i) for i in reversed(self._load())]

    def unread(self) -> list[Notification]:
        return [n for n in self.all() if not n.read]

    def stamp(self) -> tuple[int, int] | None:
        """Change à chaque écriture, d'ici ou d'un autre processus (le fichier est remplacé). Coûte une lecture de sa fiche."""
        try:
            info = self.path.stat()
        except OSError:
            return None
        return info.st_ino, info.st_mtime_ns

    @property
    def state_path(self) -> Path:
        return self.path.with_name("etat-veilles.json")

    def load_state(self) -> dict:
        """État des veilles (ex. dernière pastille vue par client), à côté du fichier des notifications."""
        return read_json(self.state_path, {})

    def save_state(self, state: dict) -> None:
        write_json(self.state_path, state)

    def mark_read(self, ids: list[int] | None = None) -> None:
        with self._alone():
            items = self._load()
            for i in items:
                if ids is None or i["id"] in ids:
                    i["read"] = True
            self._save(items)
