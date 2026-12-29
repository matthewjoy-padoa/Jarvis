"""Notifications : stockage dédoublonné, urgences après une synchro, agent terminé, échéance du jour, API et panneau."""

import fcntl
import subprocess
import sys
import time
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from jarvis import main
from jarvis.models import Action, Deployment, RetourRecette
from jarvis.sources import notifications
from jarvis.sources.claude_runner import ClaudeRunner
from jarvis.sources.notifications import MAX_KEPT, NotificationStore
from jarvis.sync_notion import sync_notes
from conftest import instant_agents

R = "https://app.notion.com/" + "a" * 26 + "01db10"
C = "https://app.notion.com/" + "c" * 32
WHEN = "2026-11-06T10:00:00"


@pytest.fixture
def store(tmp_path):
    return NotificationStore(tmp_path / "notifications.json")


def test_same_key_is_notified_once(store):
    assert store.add("k1", "sync", "urgent", "Titre") is not None
    assert store.add("k1", "sync", "urgent", "Titre") is None
    store.add("k2", "agent", "info", "Autre")
    assert [n.key for n in store.all()] == ["k2", "k1"] and len(store.unread()) == 2
    store.mark_read([store.all()[0].id])
    assert [n.key for n in store.unread()] == ["k1"]
    store.mark_read()
    assert store.unread() == [] and [n.key for n in store.after(1)] == ["k2"]


def test_sync_notes_flag_urgent_changes():
    soon = (date.today() + timedelta(days=1)).isoformat()
    caches = {
        "recette": {R: {"url": R, "statut": "OPS - Vérifié et pas OK", "type_donnees": "AMT"}},
        "actions": {C: {"url": C, "intitule": "Injection des firms", "statut": "En cours", "injection": 1}},
    }
    events = [
        {"base": "recette", "url": R, "type": "modifie", "champ": "statut", "avant": "À faire", "apres": "OPS - Vérifié et pas OK"},
        {"base": "actions", "url": C, "type": "modifie", "champ": "statut_injection", "avant": "A faire", "apres": "Vérification KO recette"},
        {"base": "actions", "url": C, "type": "modifie", "champ": "vigilance", "avant": None, "apres": "__YES__"},
        {"base": "actions", "url": C, "type": "modifie", "champ": "deadline", "avant": None, "apres": soon},
        {"base": "actions", "url": C, "type": "modifie", "champ": "statut", "avant": "À faire", "apres": "En cours"},  # pas urgent
    ]
    notes = sync_notes("acme", "Acme", events, caches, WHEN)
    urgent = [n for n in notes if n["level"] == "urgent"]
    assert [n["detail"] for n in urgent] == ["retour passé en OPS - Vérifié et pas OK", "injection passée en Vérification KO recette",
                                             "point de vigilance levé", f"deadline amenée au {date.fromisoformat(soon).strftime('%d/%m')}"]
    assert urgent[0]["title"] == "Acme · Retour 01DB10 · AMT" and urgent[0]["link"] == "/deploiements/acme/recette?tous=true#01DB10"
    assert [n["detail"] for n in notes if n["level"] == "info"] == ["1 autre(s) changement(s) depuis la synchro précédente"]


def test_new_open_retour_is_urgent_and_far_deadline_is_not():
    caches = {"recette": {R: {"url": R, "statut": "À faire"}}, "actions": {C: {"url": C, "statut": "À faire"}}}
    far = (date.today() + timedelta(days=30)).isoformat()
    notes = sync_notes("acme", "Acme", [{"base": "recette", "url": R, "type": "nouveau"},
                                        {"base": "actions", "url": C, "type": "modifie", "champ": "deadline", "apres": far}], caches, WHEN)
    assert [(n["level"], n["detail"]) for n in notes] == [("urgent", "nouveau retour de recette"),
                                                         ("info", "1 autre(s) changement(s) depuis la synchro précédente")]


def test_agent_end_is_notified(store, tmp_path):
    runner = instant_agents(ClaudeRunner(tmp_path, tmp_path / "agents", notifications=store))
    d = Deployment(slug="acme", client="Acme", software="Uegar", retours=[RetourRecette(id="01DB10", status="À faire")])
    runner.launch_retour(d, d.retours[0], prompt="brief")
    note = store.all()[0]
    assert note.kind == "agent" and note.title == "Agent #1 terminé · Acme" and runner.runs[0].status == "terminé" and not runner.runs[0].simulated


@pytest.fixture
def app(store, monkeypatch):
    today = date.today()
    d = Deployment(slug="acme", client="Acme", software="Uegar", milestones={"freeze": today},
                   actions=[Action(title="Envoyer le planning", due=today), Action(title="Plus tard", due=today + timedelta(days=3))])
    monkeypatch.setattr(main.fiches, "list_deployments", lambda: [d])
    monkeypatch.setattr(main, "notifications", store)
    return TestClient(main.app)


def test_deadlines_of_the_day_once(app, store):
    app.get("/notifications/compte")
    app.get("/notifications/compte")
    titles = sorted(n.detail for n in store.all() if n.kind == "deadline")
    assert titles == ["Action : Envoyer le planning", "Jalon : Freeze"]


def test_bell_panel_and_mark_read(app, store):
    assert 'class="bell-count urgent"' in app.get("/notifications/compte").text
    panel = app.get("/notifications/panneau").text
    assert "Acme · échéance aujourd&#39;hui" in panel and "Tout marquer comme lu" in panel
    r = app.post("/notifications/lu")
    assert r.headers["HX-Trigger"] == "notifs-changed" and store.unread() == []
    assert app.get("/notifications/compte").text.strip() == ""
    assert "Notifications" in app.get("/notifications").text


def test_new_notifications_api(app, store):
    items = app.get("/notifications/nouvelles?apres=0").json()
    assert len(items) == 2 and {i["level"] for i in items} == {"urgent"}
    assert app.get(f"/notifications/nouvelles?apres={max(i['id'] for i in items)}").json() == []


def test_notification_links_navigate_and_mark_read_separately(app, store):
    panel = app.get("/notifications/panneau").text
    assert "hx-post" not in panel.split('<ul class="notif-list">', 1)[1].split("</ul>", 1)[0]  # htmx bloquerait la navigation
    assert "data-read-id=" in panel
    first = store.all()[0]
    app.post("/notifications/lu", data={"id": first.id})
    assert next(n for n in store.all() if n.id == first.id).read


def test_old_notion_links_in_notifications_are_fixed(store):
    store.add("old", "deadline", "urgent", "Acme · échéance aujourd'hui", link="https://app.notion.com/" + "a" * 32)
    assert store.all()[0].link == "https://app.notion.com/p/" + "a" * 32


# ------------------------------------------------------------ Fichier partagé, abîmé, ou longtemps rempli
def test_two_processes_writing_at_once_lose_nothing(tmp_path):
    """La synchro Notion écrit dans le même fichier depuis son propre processus."""
    path = tmp_path / "notifications.json"
    code = ("import sys; from pathlib import Path; from jarvis.sources.notifications import NotificationStore\n"
            "store = NotificationStore(Path(sys.argv[1]))\nfor i in range(60): store.add(f'{sys.argv[2]}{i}', 'sync', 'info', 'N')")
    writers = [subprocess.Popen([sys.executable, "-c", code, str(path), name]) for name in "ab"]
    assert [w.wait(timeout=50) for w in writers] == [0, 0]
    notes = NotificationStore(path).all()
    assert len(notes) == 120 and len({n.id for n in notes}) == 120


def test_a_lock_held_elsewhere_never_blocks_a_page(store, monkeypatch):
    monkeypatch.setattr(notifications, "LOCK_WAIT_S", 0.2)
    with store.lock_path.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)  # un autre processus resté bloqué
        began = time.monotonic()
        assert store.add("k1", "sync", "info", "N") is not None
        assert 0.2 <= time.monotonic() - began < 2


def test_unreadable_files_are_set_aside_and_the_bell_goes_on(store):
    store.path.write_text("[{", encoding="utf-8")
    store.state_path.write_text("{", encoding="utf-8")
    assert store.all() == [] and store.load_state() == {}
    assert store.add("k1", "sync", "info", "N") is not None and [n.key for n in store.all()] == ["k1"]
    assert [p.read_text(encoding="utf-8") for p in sorted(store.path.parent.glob("*.illisible-*"))] == ["{", "[{"]


def test_one_failing_job_does_not_stop_the_background_round(monkeypatch):
    done = []
    for name in ("_check_claude_login", "_check_restart", "_auto_sync", "_bau_descriptions", "_check_published"):
        monkeypatch.setattr(main, name, lambda name=name: done.append(name))
    monkeypatch.setattr(main.dag_source, "refresh", lambda: None)
    monkeypatch.setattr(main.client_directory, "refresh_if_stale", lambda: None)
    monkeypatch.setattr(main.claude, "tidy", lambda: None)
    monkeypatch.setattr(main, "_deadline_notes", lambda: 1 / 0)
    monkeypatch.setattr(main.web_push, "pump", lambda _store: done.append("pump") or 1 / 0)
    main._push_round()
    assert done == ["pump", "_check_claude_login", "_check_restart", "_auto_sync", "_bau_descriptions", "_check_published"]


def test_a_reminder_still_due_is_not_notified_again_after_many_others(store):
    store.add("rappel:1:2026-11-20", "rappel", "info", "Rappel : oublié")
    store.add_many([{"key": f"k{i}", "kind": "sync", "level": "info", "title": "N"} for i in range(MAX_KEPT + 5)])
    assert store.add("rappel:1:2026-11-20", "rappel", "info", "Rappel : oublié") is None
    assert len(store.all()) == MAX_KEPT + 1  # les autres restent bornées
