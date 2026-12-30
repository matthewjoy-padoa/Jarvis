"""Notifications en direct : reçues dès qu'elles sont écrites, et rien sur le Mac tant que Jarvis est à l'écran."""

import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from jarvis import live_notes, main
from jarvis.sources.notifications import NotificationStore

HERE = {"origin": "http://testserver"}


class Push:
    """Remplace web_push : garde, à chaque tour, si Jarvis était à l'écran."""

    def __init__(self):
        self.quiet = []

    def pump(self, store, quiet=False):
        self.quiet.append(quiet)


@pytest.fixture
def push():
    return Push()


@pytest.fixture
def store(tmp_path):
    return NotificationStore(tmp_path / "notifications.json")


@pytest.fixture
def app(store, push, monkeypatch):
    """Jarvis avec sa boucle d'envoi, sans ses autres tâches de fond."""
    from contextlib import asynccontextmanager
    import asyncio

    @asynccontextmanager
    async def only_notes(_app):
        task = asyncio.create_task(main._notes_loop())
        yield
        task.cancel()

    monkeypatch.setattr(main, "notifications", store)
    monkeypatch.setattr(main, "web_push", push)
    monkeypatch.setattr(main, "live", live_notes.LiveNotes())
    monkeypatch.setattr(live_notes, "GRACE_S", 0.3)
    monkeypatch.setattr(main, "NOTES_EVERY", 0.05)
    monkeypatch.setattr(main.app.router, "lifespan_context", only_notes)
    with TestClient(main.app) as client:
        yield client


def page(app, query=""):
    return app.websocket_connect(f"/notifications/direct?{query}", headers=HERE)


def until(condition, seconds=3):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "rien n'est arrivé à temps"
        time.sleep(0.02)


def test_a_note_reaches_every_open_page_at_once(app, store):
    with page(app) as one, page(app) as two:
        assert one.receive_json() == {"vu": 0, "montrer": True, "notes": []} and two.receive_json()["notes"] == []
        started = time.monotonic()
        store.add("k1", "agent", "urgent", "Agent terminé", "PR ouverte", "/agents")
        for ws in (one, two):
            assert ws.receive_json() == {"vu": 1, "montrer": True, "notes": [
                {"id": 1, "key": "k1", "title": "Agent terminé", "detail": "PR ouverte", "link": "/agents", "level": "urgent"}]}
        assert time.monotonic() - started < 1.5


def test_a_note_written_by_another_process_arrives_too(app, store):
    with page(app) as ws:
        ws.receive_json()
        code = f"from pathlib import Path; from jarvis.sources.notifications import NotificationStore as S; S(Path({str(store.path)!r})).add('k1', 'sync', 'info', 'Synchro')"
        subprocess.run([sys.executable, "-c", code], check=True)
        assert ws.receive_json()["notes"][0]["key"] == "k1"


def test_nothing_goes_to_the_mac_while_a_page_is_on_screen(app, store, push):
    with page(app, "devant=0") as behind, page(app, "devant=1") as front:
        assert behind.receive_json() and front.receive_json()["montrer"] is False
        until(lambda: push.quiet)
        push.quiet.clear()
        store.add("k1", "agent", "info", "Sous les yeux")
        assert behind.receive_json()["montrer"] is False and front.receive_json()["notes"]  # la page cachée se tait aussi
        until(lambda: push.quiet == [True])
        front.send_text("0")  # autre application au premier plan
        until(lambda: not main.live.on_screen())
        store.add("k2", "agent", "info", "Ailleurs")
        assert front.receive_json()["montrer"] is True
        until(lambda: push.quiet == [True, False])


def test_going_from_page_to_page_is_still_being_on_jarvis(app, store, push):
    with page(app, "devant=1") as ws:
        ws.receive_json()
        until(lambda: push.quiet)
    push.quiet.clear()
    store.add("k1", "agent", "info", "Entre deux pages")
    with page(app, "devant=1&vu=0") as ws:
        first = ws.receive_json()
        assert first["montrer"] is False and [n["key"] for n in first["notes"]] == ["k1"]
        until(lambda: push.quiet == [True])
    push.quiet.clear()
    store.add("k2", "agent", "info", "Jarvis fermé")  # aucune page ne s'ouvre ensuite : la notification part
    until(lambda: push.quiet == [False])


def test_a_page_catches_up_on_what_it_missed_only(app, store):
    for key in ("k1", "k2", "k3"):
        store.add(key, "sync", "info", key)
    with page(app, "vu=1") as back, page(app) as first_visit, page(app, "vu=900") as reset:
        assert [n["key"] for n in back.receive_json()["notes"]] == ["k2", "k3"]
        assert first_visit.receive_json() == {"vu": 3, "montrer": True, "notes": []}
        assert reset.receive_json()["vu"] == 3  # notifications remises à zéro : la suite arrive quand même
        store.add("k4", "sync", "info", "k4")
        assert [n["key"] for n in reset.receive_json()["notes"]] == ["k4"]


def test_an_older_reading_never_overtakes_a_newer_one(app, store, monkeypatch):
    """La page s'ouvre et lit lentement pendant qu'une notification s'écrit : elle la reçoit une fois, dans l'ordre."""
    until(lambda: main.web_push.quiet)
    read, slow = store.all, [True]

    def all_():
        notes = read()
        if slow and slow.pop():
            store.add("k1", "agent", "info", "Pendant la lecture")
            time.sleep(0.4)
        return notes
    monkeypatch.setattr(store, "all", all_)
    with page(app, "vu=0") as ws:
        assert [ws.receive_json()["vu"], ws.receive_json()["vu"]] == [0, 1]


def test_a_failure_waits_for_the_next_note_instead_of_looping(app, store, push, monkeypatch):
    until(lambda: push.quiet)
    tries, read = [], store.all
    monkeypatch.setattr(store, "all", lambda: tries.append(1) or 1 / 0)
    store.add("k1", "agent", "info", "Illisible")
    until(lambda: tries)
    time.sleep(0.4)  # huit tours de la boucle
    assert len(tries) == 1
    monkeypatch.setattr(store, "all", read)
    push.quiet.clear()
    store.add("k2", "agent", "info", "Lisible")
    until(lambda: push.quiet)


@pytest.mark.parametrize("headers", [{}, {"origin": "https://ailleurs.test"}, {"origin": "http://ailleurs.test", "host": "ailleurs.test"}])
def test_another_site_cannot_listen(app, headers):
    with pytest.raises(WebSocketDisconnect), app.websocket_connect("/notifications/direct", headers=headers) as ws:
        ws.receive_json()
    assert main.live.pages == []
