"""Arrêter un DAG en cours : la demande à Airflow (AirflowSource.stop_run), son suivi (DagWatcher.stop_run), l'enchaînement
dont il était une étape, et les boutons. Aucun appel réseau : Airflow et air.py sont remplacés."""

import json
import re
import time
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from test_cockpit import FICHE, in_cockpit, watch
from test_dag_chain import DAGS, FakeLaunch
from test_dag_watch import AIRFLOW_ENV, calls, fake_air, start, wait_done, wait_started

from jarvis import main
from jarvis.sources import UNCONFIRMED, ActionResult
from jarvis.sources.airflow import AirflowSource
from jarvis.sources.dag_chain import ChainRunner, DagChain, Step
from jarvis.sources.dag_watch import RUN_STOPPED, DagWatcher
from jarvis.sources.notifications import NotificationStore

RUN = "manual__2026-12-29T09:00:00+00:00"


class FakeAirflow:
    """Un run et ce qu'Airflow répond ; patches : les changements d'état demandés."""

    def __init__(self, state="running", conf={"padoa_env": "integration"}, answer=200, after=None):
        self.state, self.conf, self.answer, self.after, self.patches = state, conf, answer, after, []

    def __call__(self, request):
        if request.url.path == "/auth/token":
            return httpx.Response(201, json={"access_token": "jeton"})
        assert request.url.raw_path.split(b"?")[0] == b"/api/v2/dags/etl-firm/dagRuns/manual__2026-12-29T09%3A00%3A00%2B00%3A00"
        if request.method == "GET":
            return httpx.Response(200, json={"state": self.state, "conf": self.conf})
        self.patches.append((dict(request.url.params), json.loads(request.content)))
        if self.after:
            self.state = self.after
            raise httpx.ReadTimeout("trop long")
        return httpx.Response(self.answer, json={})

    def stop(self):
        return AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(self)).stop_run("etl-firm", RUN)


def test_a_running_dag_is_marked_failed_in_airflow():
    for state in ("running", "queued"):
        air = FakeAirflow(state)
        result = air.stop()
        assert result.ok and "etl-firm arrêté sur integration" in result.message and "reste dans la base" in result.message
        assert air.patches == [({"update_mask": "state"}, {"state": "failed"})]


@pytest.mark.parametrize(("air", "said"), [
    (FakeAirflow("success"), "a déjà fini dans Airflow (success)"),  # le passer en échec effacerait un run vert
    (FakeAirflow("failed"), "a déjà fini"),
    (FakeAirflow(conf={"padoa_env": "prod"}), "tourne sur prod : Jarvis n'y touche pas"),
    (FakeAirflow(conf=None), "un environnement que son run ne dit pas"),
])
def test_a_finished_or_prod_run_is_never_touched(air, said):
    result = air.stop()
    assert not result.ok and said in result.message and not air.patches


def test_a_refusal_and_a_silence_are_told_as_such():
    assert "il faut le droit de modifier les runs" in (refused := FakeAirflow(answer=403).stop()).message and not refused.ok
    assert FakeAirflow(after="failed").stop().ok  # sans réponse, mais le run relu est bien arrêté
    assert "n'a pas confirmé l'arrêt" in (unsure := FakeAirflow(after="running").stop()).message and not unsure.ok and unsure.kind == UNCONFIRMED

    def down(request):
        raise httpx.ConnectError("injoignable")
    source = AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(down))
    assert "n'est pas arrêté" in source.stop_run("etl-firm", RUN).message
    assert "non configuré" in AirflowSource("").stop_run("etl-firm", RUN).message


def test_stopping_the_run_ends_its_watch_without_a_notification(tmp_path):
    notes, ended = NotificationStore(tmp_path / "notifications.json"), []
    watcher = DagWatcher(tmp_path, notes, AIRFLOW_ENV, command=fake_air(tmp_path, ['[etat] {"finies": 45, "total": 123}'], sleep=30), on_end=ended.append)
    w = start(watcher)
    wait_started(watcher, w)
    end = time.time() + 10
    while not w.progress and time.time() < end:
        time.sleep(0.05)
    asked = []

    def stop(dag_id, run_id):
        asked.append((dag_id, run_id))
        assert not watcher.stop_run(w.id, stop).ok  # un second clic pendant la demande : rien de plus
        return ActionResult(True, "arrêté", simulated=False)
    assert watcher.stop_run(w.id, stop).ok
    wait_done(w)
    assert asked == [("acme-uegar-etl-firm", "manual__1")] and w.status == RUN_STOPPED and w.run_over and w.group == "ko"
    assert "à 45/123 tâches" in w.summary and "reste dans la base" in w.summary
    assert ended == [w] and not notes.all() and not watcher.stop_run(w.id, stop).ok


def test_a_refused_stop_leaves_the_watch_running(tmp_path):
    """Le suivi est figé pendant la demande (il relancerait les tâches coupées) ; refusée, il reprend et va à sa fin."""
    watcher = DagWatcher(tmp_path, None, AIRFLOW_ENV, command=fake_air(tmp_path, ["Suivi…"], sleep=1.5))
    w = start(watcher)
    calls(tmp_path, 1)

    def refuse(dag_id, run_id):
        time.sleep(2)  # figé : sa fin n'arrive pas pendant ce temps
        assert w.running and w.id in watcher._procs
        return ActionResult(False, "Airflow refuse", simulated=False)
    assert watcher.stop_run(w.id, refuse).message == "Airflow refuse"
    wait_done(w)
    assert w.status == "vert"


def test_an_unconfirmed_stop_ends_the_watch_too(tmp_path):
    """Airflow peut prendre l'arrêt en compte plus tard : un suivi encore là relancerait les tâches coupées."""
    watcher = DagWatcher(tmp_path, None, AIRFLOW_ENV, command=fake_air(tmp_path, ["Suivi…"], sleep=30))
    w = start(watcher)
    wait_started(watcher, w)
    assert not watcher.stop_run(w.id, lambda *run: ActionResult(False, "pas confirmé", simulated=False, kind=UNCONFIRMED)).ok
    wait_done(w)
    assert w.status == "arrêté" and not w.run_over


def test_a_dag_stopped_by_hand_ends_its_chain_without_repair(tmp_path):
    launch, notes, repaired = FakeLaunch(), NotificationStore(tmp_path / "notifications.json"), []
    runner = ChainRunner(tmp_path / "chaines.json", launch, notes)
    runner.repairer = lambda *args: repaired.append(args) or (9, "abc", "")
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    runner.watch_ended(SimpleNamespace(id=1, status=RUN_STOPPED, summary="Arrêté depuis Jarvis", running=False))
    assert not repaired and not notes.all() and launch.launched == DAGS[:1]
    assert chain.status == "arrêtée à la main" and [s.status for s in chain.steps] == [RUN_STOPPED, "non lancé", "non lancé"]
    assert chain.resumable and chain.rerunnable  # la suite, ou ce DAG, peut encore repartir


def stop_forms(html: str) -> list[tuple[str, str]]:
    return re.findall(r'class="ck-stop-form" hx-post="([^"]+)"[^>]*hx-confirm="([^"]+)"', html)


def test_every_running_dag_can_be_stopped_from_the_cockpit(demo_today, monkeypatch):
    alone, step = watch(7, 0, "suivi en cours", slug="client-demo"), watch(8, 0, "suivi en cours", slug="client-demo")
    monkeypatch.setattr(main.dag_watch, "watches", [alone, step, watch(6, 1, "vert", slug="client-demo")])
    monkeypatch.setattr(main.dag_chains, "chains", [DagChain(id=2, slug="client-demo", client="Client Démo", padoa_env="snap", started_at=step.started_at,
                                                             steps=[Step(step.dag_id, "en cours", 8), Step("dag_c")])])
    c = in_cockpit()
    forms = dict(stop_forms(c.get(f"{FICHE}/en-cours").text))
    assert set(forms) == {"/agents/suivis/7/arreter-dag", "/agents/suivis/8/arreter-dag"}
    assert "Arrêter dag_7 sur snap ?" in forms["/agents/suivis/7/arreter-dag"] and "nchaînement" not in forms["/agents/suivis/7/arreter-dag"]
    assert "enchaînement #2 s'arrête là aussi" in forms["/agents/suivis/8/arreter-dag"].replace("&#39;", "'")
    for page in (f"{FICHE}/carte/suivi/7", "/agents/suivis/7", "/agents"):  # sa carte, sa page, le tableau des runs
        assert "/agents/suivis/7/arreter-dag" in dict(stop_forms(c.get(page).text)), page
    assert not stop_forms(c.get(f"{FICHE}/carte/suivi/6").text)  # fini : rien à arrêter
    monkeypatch.setattr(main.dag_watch, "watches", [replace(alone, padoa_env="prod")])
    assert not stop_forms(c.get("/agents/suivis/7").text)


def test_a_dag_launched_elsewhere_can_be_stopped_too(demo_today, monkeypatch):
    from jarvis.sources.dags import DagChoice
    demo = main.fiches.get_deployment("client-demo")
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: replace(demo, orchestrator=["demo"]))
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [DagChoice("etl-firm", "demo", "etl", "", ("firm",))])
    monkeypatch.setattr(main.dag_catalogue, "known_dag", lambda customers, dag_id: dag_id == "etl-firm")
    env = {"value": "snap"}
    monkeypatch.setattr(main.airflow, "last_runs", lambda ids: {"etl-firm": {"state": "running", "run_id": RUN, "env": env["value"], "at": ""}})
    stopped = []
    monkeypatch.setattr(main.airflow, "stop_run", lambda *run: stopped.append(run) or ActionResult(True, "arrêté", simulated=False))
    c = in_cockpit()
    html = c.get(f"{FICHE}/en-cours").text
    assert stop_forms(html)[0][0] == f"{FICHE}/dags/arreter" and 'name="dag_id" value="etl-firm"' in html
    assert "arrêté" in c.post(f"{FICHE}/dags/arreter", data={"dag_id": "etl-firm", "run_id": RUN}).text
    assert "pas un DAG de" in c.post(f"{FICHE}/dags/arreter", data={"dag_id": "etl-autre", "run_id": RUN}).text and stopped == [("etl-firm", RUN)]
    env["value"] = "prod"
    assert not stop_forms(c.get(f"{FICHE}/en-cours").text)
