"""Notifications en direct : chaque page ouverte reste reliée à Jarvis par un WebSocket (/notifications/direct).

Dans un sens, Jarvis lui envoie les nouvelles notifications dès qu'elles sont écrites. Dans l'autre, la page dit si elle est à
l'écran (visible, et sa fenêtre active) : tant qu'une page l'est, aucune notification ne part vers le Mac, la cloche suffit.
WebSocket plutôt qu'un flux HTTP : un navigateur n'ouvre que six connexions HTTP par site, et six onglets bloqueraient Jarvis.
"""

import asyncio
import time
from dataclasses import dataclass

from fastapi import WebSocket, WebSocketDisconnect

from jarvis import shell
from jarvis.sources.notifications import Notification, NotificationStore

GRACE_S = 3  # entre deux pages de Jarvis, plus aucune n'est à l'écran un instant : on attend la suivante avant de décider


@dataclass(eq=False)
class Page:
    ws: WebSocket
    front: bool  # à l'écran
    last: int | None  # dernière notification reçue ; None : jamais venue, elle part de la plus récente


class LiveNotes:
    def __init__(self):
        self.pages: list[Page] = []
        self._turn = asyncio.Lock()  # lire puis envoyer d'un trait : une lecture plus ancienne ne passe pas après une récente
        self._left = float("-inf")  # moment où la dernière page à l'écran s'est fermée

    def on_screen(self) -> bool:
        return any(p.front for p in self.pages)

    async def settle(self) -> None:
        """Une page à l'écran vient de se fermer : laisse à la suivante le temps de s'ouvrir (lien suivi, rechargement)."""
        while not self.on_screen() and (left := self._left + GRACE_S - time.monotonic()) > 0:
            await asyncio.sleep(min(left, 0.1))

    async def tell(self, store: NotificationStore, quiet: bool) -> None:
        """À chaque page, ce qui est arrivé ; « quiet » : Jarvis est à l'écran, aucune n'affiche de notification du Mac."""
        async with self._turn:
            notes = await asyncio.to_thread(store.all)
            for page in list(self.pages):
                await self._send(page, notes, quiet)

    async def _send(self, page: Page, notes: list[Notification], quiet: bool, hello: bool = False) -> None:
        """Ce que cette page n'a pas encore."""
        latest = max((n.id for n in notes), default=0)
        known = latest if page.last is None else min(page.last, latest)  # au-delà : les notifications ont été remises à zéro
        fresh = sorted((n for n in notes if n.id > known), key=lambda n: n.id)
        page.last = latest
        if not fresh and not hello:
            return
        try:
            await page.ws.send_json({"vu": latest, "montrer": not quiet, "notes": [
                {"id": n.id, "key": n.key, "title": n.title, "detail": n.detail, "link": n.link, "level": n.level} for n in fresh]})
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass  # page fermée entre-temps : follow() la retire

    async def follow(self, ws: WebSocket, store: NotificationStore) -> None:
        """Suit une page jusqu'à sa fermeture. Les notifications nomment des clients : seule une page de Jarvis les reçoit."""
        if reason := shell.not_from_jarvis(ws):
            await ws.close(code=shell.REFUSED, reason=reason)
            return
        await ws.accept()
        seen = ws.query_params.get("vu", "")
        page = Page(ws, ws.query_params.get("devant") == "1", int(seen) if seen.isdecimal() else None)
        self.pages.append(page)
        try:
            async with self._turn:
                await self._send(page, await asyncio.to_thread(store.all), self.on_screen(), hello=True)
            while True:
                page.front = await ws.receive_text() == "1"
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            self.pages.remove(page)
            if page.front:
                self._left = time.monotonic()
