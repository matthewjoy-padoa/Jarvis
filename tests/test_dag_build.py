"""« Créer le DAG » : le bouton se remplit pendant la création, puis devient « Lancer » (main._dag_build, main.dag_build_button)."""
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jarvis import dag_creation, main
from jarvis.sources.claude_runner import Ask, AgentRun
from jarvis.sources.dags import DagChoice

FICHE = "/deploiements/client-demo"
HX = {"HX-Request": "true"}


@pytest.fixture
def page(monkeypatch):
    """amt_task en création par l'agent 4, parti il y a 10 s ; `dags` : le catalogue, vide au départ."""
    demo = main.fiches.get_deployment("client-demo")
    bare = replace(demo, orchestrator=["demo"], resources=[replace(r, dag_id="") for r in demo.resources])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: bare)
    source = {"local": True, "label": "ma-branche", "commit": "abc1234", "running": "", "error": ""}
    monkeypatch.setattr(main.dag_source, "status", lambda versioned: source)
    monkeypatch.setattr(main.dag_source, "refresh", lambda: None)
    dags: list[DagChoice] = []
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [c for c in dags if resources is None or set(resources) & set(c.resources)])
    run = AgentRun(id=4, slug="_libre", client="Libre", subject="x", branch="", prompt="", started_at=datetime.now() - timedelta(seconds=10),
                   status="en cours", about="client-demo", category=dag_creation.CATEGORY, title="Créer le DAG · Client Démo · amt_task")
    monkeypatch.setattr(main.claude, "runs", [run])
    asks: list[Ask] = []
    monkeypatch.setattr(main.claude, "pending", lambda r: asks)
    monkeypatch.setattr(main, "_dag_builds", {("client-demo", "amt_task"): 4})
    monkeypatch.setattr(main, "_creation_starts", {})
    client = TestClient(main.app)
    return SimpleNamespace(run=run, dags=dags, asks=asks, source=source, client=client,
                           get=lambda *names, **params: client.get(f"{FICHE}/creation-dag", params={"nom": names or ["amt_task"], **params}, headers=HX))


def test_the_button_fills_then_becomes_launch(page):
    going = page.get().text
    assert "Création…" in going and "ck-building" in going and "--since: -10s" in going and "etat=run" in going and "Lancer" not in going
    assert page.get(etat="run").status_code == 204  # sans changement, la barre continue seule
    page.dags.append(DagChoice("demo-etl-amt_task", "demo", "etl", "", ("amt_task",)))
    ready = page.get(etat="run").text
    assert 'value="demo-etl-amt_task"' in ready and "is-born" in ready and "--from: 0.4" in ready and ">Lancer</button>" in ready
    assert "creation-dag" not in ready  # il ne se relit plus
    page.dags.append(DagChoice("autre-etl-amt_task", "autre", "etl", "", ("amt_task",)))
    several = page.get(etat="run").text  # plusieurs DAGs la traitent : « Lancer » ouvre la carte, où se choisit le DAG
    assert f'href="{FICHE}/carte/ressource/amt_task"' in several and ">Lancer</a>" in several and "<form" not in several


def test_the_list_read_before_the_button_shows_the_same_transition_once(page):
    page.dags.append(DagChoice("demo-etl-amt_task", "demo", "etl", "", ("amt_task",)))
    d = main._get("client-demo")
    assert main._dag_born(d, "amt_task") == 0.4 and main._dag_born(d, "amt_task") is None and main._dag_born(d, "vaccine_injection") is None


def test_the_card_comes_back_ready_to_launch(page):
    assert "Création du DAG…" in page.get(lieu="carte").text and page.get(lieu="carte", etat="run").status_code == 204
    page.dags.append(DagChoice("demo-etl-amt_task", "demo", "etl", "", ("amt_task",)))
    ready = page.get(lieu="carte", etat="run")
    assert ready.headers["HX-Retarget"] == "closest .ck-card" and '<article class="ticket ck-card">' in ready.text
    assert "Lancer le DAG" in ready.text and "is-born" in ready.text
    assert "is-born" not in page.client.get(f"{FICHE}/carte/ressource/amt_task", headers=HX).text  # rouverte : plus d'effet


def test_a_permission_asked_by_claude_pauses_the_bar(page):
    page.asks.append(Ask("a1", "Edit", {"file_path": "dags/config_deployment.py"}))
    asked = page.get(etat="run").text
    assert ">Autoriser</a>" in asked and "is-waiting" in asked and f'href="{FICHE}/carte/agent/4"' in asked
    assert "Attend ton autorisation" in page.get(lieu="carte", etat="run").text and page.get(lieu="carte", etat="ask").status_code == 204


def test_a_creation_without_a_dag_is_said_and_can_start_again(page, monkeypatch):
    page.run.status, page.run.ended_at = "terminé", datetime.now()
    main._creation_starts[4] = object()  # la déclaration n'a pas changé
    assert "Création…" in page.get().text  # à l'instant : Jarvis n'en a pas encore tiré les conséquences
    page.run.ended_at = datetime.now() - timedelta(seconds=10)
    assert "À revoir" in page.get().text and "Claude a fini sans ajouter le DAG" in page.get().text
    failed = page.get(lieu="carte", etat="run")
    assert failed.headers["HX-Retarget"] == "closest .ck-card" and f'href="{FICHE}/carte/agent/4"' in failed.text and f'hx-post="{FICHE}/creer-dag/amt_task"' in failed.text
    main._creation_starts.clear()  # ajouté : le clone se relit
    assert "Création…" in page.get().text
    page.source["error"] = "ma-branche : SyntaxError"
    assert "n&#39;arrive pas à relire ton clone : ma-branche : SyntaxError" in page.get().text
    page.source["error"], page.run.ended_at = "", datetime.now() - timedelta(minutes=2)
    assert "n&#39;apparaît pas sur la branche ma-branche" in page.get().text
    page.run.status = "arrêté"
    assert "Création non terminée (arrêté)" in page.get().text
    page.run.ended_at = datetime.now() - timedelta(hours=2)
    assert "Créer le DAG" in page.get().text and "is-failed" not in page.get().text


def test_several_dags_share_one_bar_and_can_all_be_launched(page):
    main._dag_builds["client-demo", "vaccine_injection"] = 4
    names = ("amt_task", "vaccine_injection")
    card = page.client.get(f"{FICHE}/carte/creer-dags/tous", headers=HX).text
    assert "Création de 2 DAGs…" in card and 'name="branche"' not in card  # rouverte pendant la création : la barre, pas le formulaire
    page.dags.append(DagChoice("demo-etl-amt_task", "demo", "etl", "", ("amt_task",)))
    assert page.get(*names, lieu="carte", etat="run").status_code == 204  # il en manque un
    page.dags.append(DagChoice("demo-etl-vaccine", "demo", "etl", "", ("vaccine_injection",)))
    ready = page.get(*names, lieu="carte", etat="run").text
    assert "Les 2 DAGs sont créés." in ready and "Lancer amt_task" in ready and "Lancer vaccine_injection" in ready
    assert f'href="{FICHE}/carte/lancer-jalon/2"' in page.get(*names, lieu="carte", etat="run", jalon="2").text


def test_after_a_restart_a_creation_still_at_work_is_recognised_by_its_name(page):
    main._dag_builds.clear()
    assert "Création…" in page.get().text and "Créer le DAG" in page.get("vaccine_injection").text
    page.run.title = "Créer le DAG · Client Démo · vaccine"  # le début d'un autre nom n'est pas ce nom
    assert "Créer le DAG" in page.get("vaccine_injection").text


def test_the_bar_slows_down_and_never_ends_alone():
    filled = [dag_creation.Build("run", 1, s).filled for s in (0, 5, 10, 25, 60, 600)]
    assert filled == [0.0, 0.2, 0.4, 0.75, 0.92, 0.92]
