"""Un seul refus pour tous les lancements (main._launch_watched) : un DAG qui tourne, qui part déjà, ou qui partage une
ressource avec un DAG en cours. Un faux Airflow HTTP garde les runs créés ; le suivi est un script qui dort."""

import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jarvis import main
from jarvis.client_config import ClientConfig
from jarvis.models import Deployment
from jarvis.sources.dag_chain import ChainRunner
from jarvis.sources.dag_watch import DagWatcher

FIRM, VISIT, ADMIN = "acme-etl-firm", "acme-etl-visit", "acme-etl_group-admin"
DAGS = {FIRM: {"type": "etl", "ressources": ["firm"]}, VISIT: {"type": "etl", "ressources": ["visit"]},
        ADMIN: {"type": "etl_group", "groupe": "admin", "ressources": ["firm", "employee"]}}


class Runs:
    """Airflow qui se souvient de ses runs en cours : {dag_id: [run_id]}. slow : secondes que prend chaque création de run."""

    def __init__(self):
        self.started, self.lock, self.slow, self.creating = {}, threading.Lock(), 0.0, threading.Event()

    def __call__(self, request):
        dag_id = (request.path.split("/") + [""] * 5)[4]
        if request.method == "POST" and request.path.endswith("/dagRuns"):
            self.creating.set()
            time.sleep(self.slow)
            with self.lock:
                runs = self.started.setdefault(dag_id, [])
                runs.append(f"manual__{len(runs) + 1}")
                return 200, {"dag_run_id": runs[-1], "state": "queued"}
        if request.path.endswith("/dagRuns"):
            with self.lock:
                return 200, {"dag_runs": [{"dag_run_id": x} for x in self.started.get(dag_id, [])]}
        if request.path.endswith("/tasks"):
            return 200, {"tasks": []}
        if request.path.endswith("/list"):
            return 200, {"dag_runs": []}
        return 200, {"dag_id": dag_id, "is_paused": False, "is_stale": False}


@pytest.fixture
def app(tmp_path, monkeypatch, airflow_server):
    catalogue = tmp_path / "catalogue.json"
    catalogue.write_text(json.dumps({"clients": {"acme": {"dags": DAGS}}}))
    monkeypatch.setattr(main.dag_catalogue, "LOCAL", tmp_path / "absent.json")
    monkeypatch.setattr(main.dag_catalogue, "CATALOGUE", catalogue)
    d = Deployment(slug="acme", client="Acme", software="Uegar", orchestrator=["acme"])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d if slug == "acme" else None)
    client = TestClient(main.app)
    client.runs = Runs()
    monkeypatch.setattr(main, "airflow", airflow_server(client.runs).source())
    asleep = tmp_path / "dort.py"
    asleep.write_text("import time\ntime.sleep(60)\n")
    watcher = DagWatcher(tmp_path / "airflow", None, {}, command=[sys.executable, str(asleep)])
    monkeypatch.setattr(main, "dag_watch", watcher)
    monkeypatch.setattr(main, "dag_chains", ChainRunner(tmp_path / "chaines.json", lambda dag, env, slug, card: main._launch_watched(dag, env, d, card)))
    main.dag_chains.get_watch = watcher.get
    client.launch = lambda dag, env="snap": client.post("/actions/injection/acme", data={"dag_id": dag, "padoa_env": env}).text
    client.chain = lambda *dags, **more: client.post("/actions/chaine/acme", data={"dag_id": list(dags), "padoa_env": "snap", **more}).text
    yield client
    watcher.shutdown()


def together(*calls, timeout=30):
    """Les réponses d'appels faits en même temps ; échoue si l'un ne rend pas la main (interblocage)."""
    found = [None] * len(calls)
    threads = [threading.Thread(target=lambda i=i, call=call: found.__setitem__(i, call()), daemon=True) for i, call in enumerate(calls)]
    end = time.monotonic() + timeout
    for t in threads:
        t.start()
    for t in threads:
        t.join(max(0, end - time.monotonic()))
    assert not any(t.is_alive() for t in threads), "un lancement ne rend jamais la main"
    return found


def test_two_requests_at_once_launch_one_run(app):
    app.runs.slow = .3
    answers = together(lambda: app.launch(FIRM), lambda: app.launch(FIRM))
    assert app.runs.started == {FIRM: ["manual__1"]} and sum("result ko" in a for a in answers) == 1


def test_two_dags_of_one_resource_at_once_launch_one(app):
    app.runs.slow = .3
    answers = together(lambda: app.launch(ADMIN), lambda: app.launch(FIRM))
    assert sum(map(len, app.runs.started.values())) == 1 and sum("traite aussi firm" in a for a in answers) == 1


def test_another_environment_or_resource_still_launches(app):
    app.launch(ADMIN)
    app.launch(FIRM, "recette")
    app.launch(VISIT)
    assert set(app.runs.started) == {ADMIN, FIRM, VISIT}


def test_a_refused_launch_leaves_nothing_behind(app, monkeypatch):
    monkeypatch.setattr(main.airflow, "trigger_dag", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        main._launch_watched(FIRM, "snap", main.fiches.get_deployment("acme"))
    monkeypatch.undo()
    assert main._departures == [] and main._chain_departures == []


def test_a_chain_does_not_launch_a_dag_that_runs(app):
    app.launch(FIRM)
    assert "tourne déjà" in app.chain(FIRM, VISIT) and app.runs.started == {FIRM: ["manual__1"]}
    assert main.dag_chains.chains == []  # refusé d'emblée : pas d'enchaînement mort-né


def test_a_chain_does_not_launch_a_resource_being_loaded(app):
    app.launch(ADMIN)
    assert "traite aussi firm" in app.chain(FIRM, VISIT) and app.runs.started == {ADMIN: ["manual__1"]}


def test_a_later_step_refused_stops_the_chain_with_its_reason(app):
    app.chain(VISIT, FIRM)
    app.launch(ADMIN)
    chain = main.dag_chains.get(1)
    first = main.dag_watch.get(chain.steps[0].watch_id)
    first.status = "vert"
    main.dag_chains.watch_ended(first)
    assert FIRM not in app.runs.started and not chain.running and "traite aussi firm" in chain.steps[1].message and chain.rerunnable


def test_a_second_chain_with_the_same_dag_is_refused(app):
    assert "Enchaînement #1 lancé" in app.chain(VISIT, FIRM)
    assert "déjà dans l&#39;enchaînement #1" in app.chain(FIRM, ADMIN) and len(main.dag_chains.chains) == 1
    assert "Enchaînement #2 lancé" in app.chain(FIRM, ADMIN, padoa_env="recette")  # un autre environnement


def test_the_same_chain_sent_twice_at_once_starts_once(app):
    app.runs.slow = .3
    together(lambda: app.chain(VISIT, FIRM), lambda: app.chain(VISIT, FIRM))
    assert len(main.dag_chains.chains) == 1 and app.runs.started == {VISIT: ["manual__1"]}


def test_a_refused_restart_leaves_the_chain_as_it_was(app):
    app.chain(VISIT, FIRM)
    chain = main.dag_chains.get(1)
    chain.steps[0].status, chain.steps[1].status, chain.status = "réparation à valider", "non lancé", "arrêtée à l'étape 1"
    before = [s.status for s in chain.steps]
    assert "tourne déjà" in app.post("/agents/chaines/1/relancer").text  # le run de visit est encore là
    assert [s.status for s in chain.steps] == before and chain.to_validate
    app.launch(ADMIN)
    assert "traite aussi firm" in app.post("/agents/chaines/1/continuer").text and [s.status for s in chain.steps] == before


def test_a_milestone_still_waits_for_a_running_dag(app):
    app.launch(ADMIN)
    assert "Enchaînement #1 lancé" in app.chain(FIRM, VISIT, jalon="1") and app.runs.started == {ADMIN: ["manual__1"]}
    assert [(s.dag_id, s.adopted, s.status) for s in main.dag_chains.get(1).steps] == [(ADMIN, True, "en cours"), (FIRM, False, "en attente"), (VISIT, False, "en attente")]
    ended = main.dag_watch.watches[0]
    ended.status = "vert"
    main.dag_chains.watch_ended(ended)
    assert app.runs.started == {ADMIN: ["manual__1"], FIRM: ["manual__1"]}


def test_chains_and_launches_together_never_lock_each_other_nor_the_pages(app):
    app.runs.slow = 2
    slow = [lambda: app.chain(VISIT, FIRM), lambda: app.launch(ADMIN), lambda: app.launch(VISIT), lambda: app.chain(ADMIN, VISIT)]

    def end_of_a_run():  # le fil d'un suivi qui finit pendant ces lancements : il prend le verrou des enchaînements
        app.runs.creating.wait(10)
        main.dag_chains.watch_ended(SimpleNamespace(id=99, status="vert", summary="", slug="acme"))

    def page():  # une page relue pendant qu'Airflow tarde n'attend pas
        app.runs.creating.wait(10)
        at = time.monotonic()
        assert app.get("/agents").status_code == 200
        return time.monotonic() - at

    *_, seconds = together(*slow, end_of_a_run, page)
    assert seconds < 1.5
    assert all(len(runs) == 1 for runs in app.runs.started.values())


def test_the_dag_of_a_resource_card_keeps_its_client_and_the_same_refusals(app, monkeypatch):
    form = {"padoa_env": "snap", "slug": "acme"}
    monkeypatch.setattr(main.client_config, "load", lambda slug: ClientConfig(slug="acme", client="Acme", page_id="0" * 32, db_name="base-acme", db_port=15999))
    monkeypatch.setattr(main, "databases", SimpleNamespace(state=lambda config: main.client_db.State()))
    assert "La base de Acme est fermée." in app.post(f"/actions/dag/{FIRM}", data=form).text and app.runs.started == {}  # la base d'abord
    app.post(f"/actions/dag/{FIRM}", data={**form, "base": main.WITHOUT_BASE})
    w = main.dag_watch.watches[0]
    assert (w.slug, w.client, w.customer) == ("acme", "Acme", "acme")
    assert "traite aussi firm" in app.post(f"/actions/dag/{ADMIN}", data={**form, "base": main.WITHOUT_BASE}).text


def test_a_double_click_on_the_chain_form_is_sent_once():
    html = (main.HERE / "templates" / "_injections_blocks.html").read_text(encoding="utf-8")
    assert 'hx-disabled-elt="find button[type=submit]" data-chain-form' in html
