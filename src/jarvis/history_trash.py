"""Corbeille de l'historique « En cours » d'un client : ce que la petite croix en a retiré (un DAG suivi, un enchaînement, un
agent). Rien n'est effacé : l'élément est seulement caché de l'historique, et la corbeille le rend (« Remettre »).

Une ligne par élément retiré, rangée par client dans data/historique-corbeille.json (hors git) : sa sorte et sa référence
(KINDS), le titre qu'il avait dans l'historique et quand il a été retiré.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

from jarvis.safe_write import write_json

KINDS = ("suivi", "chaine", "agent")  # un DAG suivi (DagWatch.id), un enchaînement (Chain.id), un agent (AgentRun.id)
TITLE_MAX = 200


class HistoryTrash:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def _read(self) -> dict[str, list[dict]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def items(self, slug: str) -> list[dict]:
        """Ce qui est dans la corbeille de ce client, le plus récemment retiré d'abord."""
        return sorted(self._read().get(slug, []), key=lambda i: i.get("at", ""), reverse=True)

    def hidden(self, slug: str) -> set[str]:
        """Clés « sorte:référence » de ce que l'historique ne montre plus."""
        return {key(i["kind"], i["ref"]) for i in self._read().get(slug, [])}

    def put(self, slug: str, kind: str, ref: str, title: str) -> bool:
        if kind not in KINDS or not ref:
            return False
        with self._lock:
            data = self._read()
            kept = [i for i in data.get(slug, []) if key(i["kind"], i["ref"]) != key(kind, ref)]
            data[slug] = [*kept, {"kind": kind, "ref": ref, "title": " ".join(title.split())[:TITLE_MAX], "at": datetime.now().isoformat(timespec="seconds")}]
            write_json(self.path, data, indent=1)
        return True

    def restore(self, slug: str, kind: str, ref: str) -> bool:
        with self._lock:
            data = self._read()
            kept = [i for i in data.get(slug, []) if key(i["kind"], i["ref"]) != key(kind, ref)]
            if len(kept) == len(data.get(slug, [])):
                return False
            data[slug] = kept
            write_json(self.path, data, indent=1)
        return True


def key(kind: str, ref) -> str:
    return f"{kind}:{ref}"
