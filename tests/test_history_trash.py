"""Onglet « En cours » : un agent fini y reste un jour, puis passe dans l'historique avec les DAGs ; la croix range une ligne
dans la corbeille, d'où « Remettre » la fait revenir (history_trash.py)."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from jarvis import history_trash, main
from jarvis.main import app
from jarvis.sources.claude_runner import AgentRun
from jarvis.sources.dag_watch import DagWatch

FICHE = "/deploiements/client-demo"


def agent(i: int, hours_ago: float, status: str = "terminé", **more) -> AgentRun:
    ended = datetime.now() - timedelta(hours=hours_ago)
    return AgentRun(i, "client-demo", "Client Démo", f"retour R-{i}", f"fix-{i}", "brief", ended - timedelta(minutes=10), status,
                    ended_at=ended, **more)


@pytest.fixture
def client_runs(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "trash", history_trash.HistoryTrash(tmp_path / "corbeille.json"))
    runs = [agent(3, 2, title="Solution firm"), agent(2, 30), agent(1, 50, "échec")]
    monkeypatch.setattr(main.claude, "runs", runs)
    ended = datetime.now() - timedelta(hours=5)
    monkeypatch.setattr(main.dag_watch, "watches", [DagWatch(7, "client-demo", "Client Démo", "demo", "demo_etl_firm", "r7", "recette", "",
                                                             ended - timedelta(minutes=20), "vert", ended_at=ended)])
    return runs


def test_the_trash_hides_without_erasing_and_gives_back(tmp_path):
    trash = history_trash.HistoryTrash(tmp_path / "c.json")
    assert trash.put("acme", "agent", "3", "Agent #3 ·   Solution\nfirm") and trash.put("acme", "suivi", "7", "DAG x")
    assert not trash.put("acme", "inconnu", "1", "?") and not trash.put("acme", "agent", "", "?")
    assert trash.hidden("acme") == {"agent:3", "suivi:7"} and trash.hidden("autre") == set()
    assert {i["ref"]: i["title"] for i in trash.items("acme")}["3"] == "Agent #3 · Solution firm"  # titre remis sur une ligne
    assert trash.restore("acme", "agent", "3") and not trash.restore("acme", "agent", "3")
    assert trash.hidden("acme") == {"suivi:7"}


def test_a_finished_agent_stays_in_progress_a_day_then_goes_to_history(client_runs):
    d = main.fiches.get_deployment("client-demo")
    running = main._running(d)
    assert [r.id for r in running["agents_done"]] == [3]  # fini depuis 2 h : encore dans « En cours »
    titles = [h["title"] for h in running["history"]]
    assert "DAG demo_etl_firm" in titles and "Agent #2 · retour R-2" in titles and "Agent #1 · retour R-1" in titles
    assert not any(t.startswith("Agent #3") for t in titles)  # pas deux fois
    assert titles.index("DAG demo_etl_firm") < titles.index("Agent #2 · retour R-2") < titles.index("Agent #1 · retour R-1")  # le plus récent d'abord
    shown = TestClient(app).get(f"{FICHE}/en-cours").text
    assert "Agent #3 · Solution firm" in shown and "à lire" in shown and shown.count('hx-post="/deploiements/client-demo/historique/retirer"') == 4


def test_the_cross_moves_a_line_to_the_trash_and_restore_brings_it_back(client_runs):
    c = TestClient(app)
    gone = c.post(f"{FICHE}/historique/retirer", data={"sorte": "agent", "ref": "2", "titre": "Agent #2 · retour R-2"})
    assert gone.status_code == 200 and gone.text == ""
    c.post(f"{FICHE}/historique/retirer", data={"sorte": "agent", "ref": "3", "titre": "Agent #3 · Solution firm"})  # aussi depuis « En cours »
    shown = c.get(f"{FICHE}/en-cours").text
    assert "Agent #2 · retour R-2" not in shown and "Agent #3" not in shown and "Corbeille (2)" in shown
    card = c.get(f"{FICHE}/carte/corbeille/tout", headers={"HX-Request": "true"}).text
    assert "Agent #2 · retour R-2" in card and f'href="{FICHE}/carte/agent/2"' in card and card.count(">Remettre<") == 2
    back = c.post(f"{FICHE}/historique/remettre", data={"sorte": "agent", "ref": "2"}, headers={"HX-Request": "true"}).text
    assert back.count(">Remettre<") == 1 and "Agent #2 · retour R-2" in c.get(f"{FICHE}/en-cours").text
    assert c.post(f"{FICHE}/historique/retirer", data={"sorte": "x", "ref": "1"}).status_code == 409
