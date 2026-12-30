"""Relancer un DAG ou un enchaînement en erreur sans en créer un autre : la demande à Airflow (AirflowSource.rerun), le suivi qui
repart (DagWatcher.rerun), l'enchaînement avec lui, et la partie « En erreur » de « En cours ». Aucun appel réseau."""
import json
import re
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from test_cockpit import FICHE, in_cockpit, watch
from test_dag_stop import RUN, FakeAirflow
from test_dag_watch import AIRFLOW_ENV, calls, fake_air, start, wait_done

from jarvis import main
from jarvis.sources import MISSING, ActionResult
from jarvis.sources.airflow import AirflowSource
from jarvis.sources.dag_chain import ChainRunner, DagChain, Step
from jarvis.sources.dag_watch import RUN_STOPPED, DagWatcher

KO = "en échec ou incomplet"


class Airflow(FakeAirflow):
    """Comme pour l'arrêt ; patches : ce qui est demandé à clearTaskInstances."""
    entries = 4

    def __call__(self, request):
        if request.method != "POST" or request.url.path == "/auth/token":
            return super().__call__(request)
        assert request.url.path == "/api/v2/dags/etl-firm/clearTaskInstances"
        self.patches.append(json.loads(request.content))
        if self.after:
            self.state = self.after
            raise httpx.ReadTimeout("trop long")
        return httpx.Response(self.answer, json={"total_entries": self.entries})

    def rerun(self, only_failed=False):
        return AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(self)).rerun("etl-firm", RUN, only_failed)


def test_the_same_run_starts_again_whole_or_only_its_failed_tasks():
    for only_failed in (False, True):
        air = Airflow("failed")
        result = air.rerun(only_failed)
        assert result.ok and result.message == "etl-firm relancé sur integration"
        assert air.patches == [{"dry_run": False, "dag_run_id": RUN, "only_failed": only_failed, "reset_dag_runs": True}]


@pytest.mark.parametrize(("air", "said"), [
    (Airflow("running"), "tourne déjà"), (Airflow("queued"), "tourne déjà"),
    (Airflow("failed", conf={"padoa_env": "prod"}), "a tourné sur prod : Jarvis ne le relance pas"),
    (Airflow("failed", conf=None), "un environnement que son run ne dit pas")])
def test_a_running_or_prod_run_is_not_rerun(air, said):
    result = air.rerun()
    assert not result.ok and said in result.message and not air.patches


def test_what_airflow_refuses_or_does_not_answer_is_told():
    assert "il faut le droit" in Airflow("failed", answer=403).rerun().message
    assert Airflow("failed", after="queued").rerun().ok  # sans réponse, mais le run relu est bien reparti
    assert "n'est pas reparti" in Airflow("failed", after="failed").rerun().message
    nothing = Airflow("success")
    nothing.entries = 0
    assert "aucune tâche en échec à refaire" in nothing.rerun(only_failed=True).message
    gone = AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(
        lambda r: httpx.Response(201, json={"access_token": "x"}) if r.url.path == "/auth/token" else httpx.Response(404, json={}))).rerun("etl-firm", RUN, False)
    assert not gone.ok and gone.kind == MISSING
    assert "non configuré" in AirflowSource("").rerun("etl-firm", RUN, False).message


def test_the_watch_starts_again_as_new_without_another_line(tmp_path):
    watcher = DagWatcher(tmp_path, None, AIRFLOW_ENV, command=fake_air(tmp_path, ["Clear t (1/3)"], code=1))
    w, other = start(watcher), None
    wait_done(w)
    other = start(watcher)
    wait_done(other)
    kept = tmp_path / "air" / "watch__acme-uegar-etl-firm__manual__1.json"
    kept.parent.mkdir(exist_ok=True)
    kept.write_text('{"clears": {"t": 3}}')
    watcher.report_path(w).write_text("40 mappings manquants")
    before, seen = w.started_at, []
    assert watcher.rerun(w.id, lambda *run: ActionResult(False, "refusé", simulated=False)).message == "refusé" and w.status == KO and kept.exists()

    def rerun(dag_id, run_id):
        assert not watcher.rerun(w.id, rerun).ok  # un second clic pendant la demande
        return ActionResult(True, "relancé", simulated=False)
    assert watcher.rerun(w.id, rerun, ready=lambda x: seen.append((x.running, x.clears, x.summary, watcher.report(x)))).ok
    assert seen == [(True, 0, "", "")] and not kept.exists() and w.started_at > before  # air.py repart de zéro
    wait_done(w)
    assert [x.id for x in watcher.watches] == [w.id, other.id] and w.clears == 1 and len(calls(tmp_path, 3)) == 3


@pytest.fixture
def error(demo_today, monkeypatch, tmp_path):
    """Un enchaînement arrêté sur dag_9, un DAG seul en échec (dag_5), un que la personne a arrêté (dag_3)."""
    now, asked, launched = datetime.now(), [], []
    ago = lambda hours: now - timedelta(hours=hours)
    failed = lambda n, hours, status=KO, dag="": replace(watch(n, 0, status, slug="client-demo"), started_at=ago(hours + 1), ended_at=ago(hours), **({"dag_id": dag} if dag else {}))
    monkeypatch.setattr(main.dag_watch, "watches", [failed(9, 1), failed(5, 2), failed(3, 3, RUN_STOPPED), failed(2, 24 * 9)])
    runner = ChainRunner(tmp_path / "chaines.json", lambda dag_id, *a: launched.append(dag_id) or (ActionResult(True, "ok", simulated=False, run_id="n"), SimpleNamespace(id=50)))
    runner.chains = [DagChain(4, "client-demo", "Client Démo", "snap", [Step("dag_8", "vert", 8), Step("dag_9", KO, 9, "❌ en échec"), Step("dag_e", "non lancé")],
                              ago(3), status="arrêtée à l'étape 2", ended_at=ago(1))]
    monkeypatch.setattr(main, "dag_chains", runner)
    monkeypatch.setattr(main, "_runs_already", lambda *a: "")
    monkeypatch.setattr(main, "_base_check", lambda *a, **k: ("", None))
    monkeypatch.setattr(main.dag_watch, "_spawn", lambda w: None)
    answer = SimpleNamespace(result=ActionResult(True, "relancé", simulated=False))
    monkeypatch.setattr(main.airflow, "rerun", lambda dag_id, run_id, only_failed: asked.append((dag_id, only_failed)) or answer.result)
    return SimpleNamespace(c=in_cockpit(), chain=runner.chains[0], asked=asked, launched=launched, answer=answer, failed=failed,
                           read=lambda: in_cockpit().get(f"{FICHE}/en-cours").text)


def errors(html: str) -> list[str]:
    part = html.partition('<ul class="ck-errors">')[2].partition("</ul>")[0]
    return re.findall(r">(Enchaînement #\d+|DAG dag_\w+)", part)


def test_what_failed_has_its_own_part_with_what_reruns_it(error):
    html = error.read()
    assert errors(html) == ["Enchaînement #4", "DAG dag_5"] and '>En erreur <span class="muted">· 2<' in html
    assert html.count(">Relancer</button>") == html.count(">Reprendre</button>") == 2 and ">Passer outre</button>" in html
    history = html.partition(">Historique")[2]
    assert "dag_3" in history and "dag_5" not in history and "Enchaînement #4" not in history  # une seule ligne chacun


def test_a_chain_goes_on_with_the_same_number_and_the_same_run(error):
    said = error.c.post("/agents/chaines/4/relancer", data={"mode": "reprendre"}).text.replace("&#39;", "'")
    assert "Enchaînement #4 reparti sur snap : dag_9 reprend ses tâches en échec, la suite après lui." in said
    assert error.asked == [("dag_9", True)] and not error.launched and len(main.dag_chains.chains) == 1 and len(main.dag_watch.watches) == 4
    assert error.chain.running and [s.status for s in error.chain.steps] == ["vert", "en cours", "en attente"] and error.chain.steps[1].watch_id == 9
    assert errors(error.read()) == ["DAG dag_5"]
    w = main.dag_watch.get(9)
    w.status = "vert"
    main.dag_chains.watch_ended(w)  # vert cette fois : la suite part
    assert error.launched == ["dag_e"]


def test_a_dag_reruns_in_its_own_line_and_a_refusal_changes_nothing(error):
    error.answer.result = ActionResult(False, "Airflow refuse", simulated=False)
    assert "Airflow refuse" in error.c.post("/agents/suivis/5/relancer").text and "Airflow refuse" in error.c.post("/agents/chaines/4/relancer").text
    assert errors(error.read()) == ["Enchaînement #4", "DAG dag_5"] and not error.chain.running
    error.answer.result = ActionResult(True, "dag_5 relancé sur snap", simulated=False)
    assert "dag_5 relancé sur snap" in error.c.post("/agents/suivis/5/relancer").text
    assert error.asked[-1] == ("dag_5", False) and main.dag_watch.get(5).running and len(main.dag_watch.watches) == 4
    assert errors(error.read()) == ["Enchaînement #4"] and error.c.post("/agents/suivis/99/relancer").status_code == 404


def test_a_run_airflow_no_longer_has_starts_as_a_new_one(error):
    error.answer.result = ActionResult(False, "plus ce run", simulated=False, kind=MISSING)
    assert "dag_9 relancé" in error.c.post("/agents/chaines/4/relancer").text
    assert error.launched == ["dag_9"] and len(main.dag_chains.chains) == 1  # le même enchaînement


def test_an_error_leaves_the_part_once_something_replayed_it(error):
    main.dag_watch.watches.insert(0, replace(error.failed(10, 0, "vert", dag="dag_9"), started_at=datetime.now()))
    main.dag_watch.watches.insert(0, replace(error.failed(11, 0, "vert", dag="dag_5"), started_at=datetime.now()))
    assert errors(error.read()) == []


def test_the_card_of_a_run_offers_the_same(error):
    card = lambda n: error.c.get(f"{FICHE}/carte/suivi/{n}", headers={"HX-Request": "true"}).text
    assert 'hx-post="/agents/chaines/4/relancer"' in card(9) and "/agents/suivis/9/relancer" not in card(9)
    assert "/agents/suivis/5/relancer" in card(5) and "/agents/suivis/3/relancer" in card(3)  # arrêté par la personne : relançable aussi


def test_a_run_stopped_by_hand_restarts_whole_never_only_its_failed_tasks(error):
    """Airflow a noté « sautées » les tâches qui n'étaient pas parties : une reprise finirait vert sans elles."""
    html = error.c.get(f"{FICHE}/carte/suivi/3", headers={"HX-Request": "true"}).text
    assert ">Relancer</button>" in html and ">Reprendre</button>" not in html
    assert "relance-le en entier" in error.c.post("/agents/suivis/3/relancer", data={"mode": "reprendre"}).text and not error.asked
    assert error.c.post("/agents/suivis/3/relancer").status_code == 200 and error.asked == [("dag_3", False)]
