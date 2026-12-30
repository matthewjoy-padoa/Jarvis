"""Fin d'un suivi (air.py watch) : ni sans fin, ni en échec quand on ne sait pas. Le vrai air.py, contre un faux Airflow HTTP."""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from test_dag_watch import AIRFLOW_ENV, fake_air, notif, start

from jarvis import air, dag_page, main
from jarvis.models import Deployment
from jarvis.sources.dag_watch import DagWatcher

LOST_LINE = json.dumps({"timestamp": "2026-12-01T10:01:00Z", "level": "error", "logger": "task", "event": "psycopg2.OperationalError: could not connect to server"})


class Run:
    """Un run et ses tâches, tels que les lit air.py. answers(chemin, n) : une réponse à la place de la normale (n : combien
    de fois ce chemin a été demandé)."""

    def __init__(self, state="failed", tasks=("extract",), answers=lambda path, n: None):
        self.state, self.answers, self.seen, self.cleared = state, answers, {}, []
        self.tasks = {t: {"task_id": t, "map_index": -1, "state": "failed" if state == "failed" else "success", "try_number": 1,
                          "start_date": "2026-12-01T10:00:00Z", "end_date": "2026-12-01T10:01:00Z"} for t in tasks}

    def __call__(self, r):
        self.seen[r.path] = n = self.seen.get(r.path, 0) + 1
        if special := self.answers(r.path, n):
            return special
        if r.path.endswith("/clearTaskInstances"):
            task = self.tasks[r.body["task_ids"][0]]
            task["state"], self.state = "success", "success"
            self.cleared.append(task["task_id"])
            return 200, {}
        if "/logs/" in r.path:
            return 200, LOST_LINE
        if r.path.endswith("/taskInstances"):
            return 200, {"task_instances": list(self.tasks.values()), "total_entries": len(self.tasks)}
        if "/taskInstances/" in r.path:
            return 200, self.tasks[r.path.rsplit("/", 1)[-1]]
        return 200, {"dag_run_id": "manual__1", "state": self.state, "conf": {"padoa_env": "snap"}, "start_date": "2026-12-01T10:00:00Z"}


@pytest.fixture
def follow(tmp_path, monkeypatch, airflow_server):
    """Lance le vrai suivi, sans attente entre deux passages ; rend (code de sortie ou None s'il tourne encore, sa sortie)."""
    def run(handler, seconds=15, reject=False):
        server = airflow_server(handler)
        if reject:
            normal = server.answer
            server.answer = lambda r: (401, {"detail": "Invalid credentials"}) if r.path == "/auth/token" else normal(r)
        env = {**os.environ, "AIRFLOW_URL": server.url, "AIRFLOW_USER": "user", "AIRFLOW_PASSWORD": "secret", "AIR_STATE_DIR": str(tmp_path),
               "AIR_NOTIFY": "print", "PYTHONUNBUFFERED": "1"}
        cmd = [sys.executable, "-m", "jarvis.air", "watch", "acme-etl-firm", "manual__1", "--client", "acme", "--interval", "0"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        try:
            out, _ = proc.communicate(timeout=seconds)
            return proc.returncode, out
        except subprocess.TimeoutExpired:
            proc.kill()
            return None, proc.communicate()[0]
    return run


def told(out):
    return [json.loads(line[8:])["msg"] for line in out.splitlines() if line.startswith("[notif] ")]


def test_a_run_gone_from_airflow_ends_the_watch(follow):
    code, out = follow(lambda r: (404, {"detail": "DagRun not found"}), seconds=5)
    assert code == air.LOST and [m[:1] for m in told(out)] == ["⛔"] and "n'existe plus dans Airflow" in told(out)[0]


def test_one_404_or_a_broken_airflow_never_ends_it(follow):
    path = "/api/v2/dags/acme-etl-firm/dagRuns/manual__1"
    hiccups = {1: (404, {}), 2: (502, {}), 3: (404, {}), 4: (503, {}), 5: (500, {}), 6: (502, {}), 7: (200, "<html>maintenance</html>"), 8: (404, {})}
    code, out = follow(Run("success", answers=lambda p, n: hiccups.get(n) if p == path else None))
    assert code == 0 and told(out)[-1].startswith("✅")
    assert sum("répond en erreur" in m for m in told(out)) == 1  # dit une fois, pas à chaque passage


@pytest.mark.parametrize("status", [403, 404])
def test_a_refused_clear_is_told_and_the_watch_ends(follow, status):
    run = Run(tasks=("extract", "load"), answers=lambda p, n: (status, {"detail": "no"}) if p.endswith("/clearTaskInstances") else None)
    code, out = follow(run, seconds=5)
    assert code == 1 and sum(f"refuse de la relancer (HTTP {status})" in m for m in told(out)) == 2  # une fois par tâche
    assert run.seen["/api/v2/dags/acme-etl-firm/clearTaskInstances"] == 2 * air.REFUSED_CLEARS * (2 if status == 403 else 1)  # 403 : aussi redemandé avec un nouveau jeton


def test_a_clear_that_meets_a_broken_airflow_is_tried_again(follow):
    run = Run(answers=lambda p, n: (503, {}) if p.endswith("/clearTaskInstances") and n < 4 else None)
    code, out = follow(run)
    assert code == 0 and run.cleared == ["extract"]


def test_an_unreadable_log_is_read_again_before_giving_up(follow):
    run = Run(answers=lambda p, n: (500, {}) if "/logs/" in p and n < 3 else None)
    code, out = follow(run)
    assert code == 0 and run.cleared == ["extract"] and not any("non reconnue" in m for m in told(out))
    code, out = follow(Run(tasks=("other",), answers=lambda p, n: (500, {}) if "/logs/" in p else None))  # jamais lisible : dit, et fini
    assert code == 1 and "other : erreur non reconnue, pas de relance" in told(out)[0]


def test_refused_credentials_do_not_make_the_run_failed(follow):
    code, out = follow(Run("running"), reject=True)
    assert code == air.LOST and out.splitlines()[-1].startswith("401: identifiants refusés")


@pytest.mark.parametrize("status", ["arrêté", "interrompu", "Airflow injoignable"])
def test_a_watch_that_stopped_before_the_run_is_not_a_failure(monkeypatch, status):
    d = Deployment(slug="acme", client="Acme", software="Uegar")
    w = main.dag_watch.watches.__class__([SimpleNamespace(id=1, slug="acme", status=status, group="ko", running=False, summary="", dag_id="acme-etl-firm",
                                                          padoa_env="snap", started_at=datetime.now(), ended_at=datetime.now(), run_id="r")])
    monkeypatch.setattr(main.dag_watch, "watches", w)
    monkeypatch.setattr(main.dag_chains, "chains", [])
    assert dag_page.watch_state(w[0]) == "lost" and main._run_history(d)[0]["sub"] == "snap · suivi interrompu"


def test_the_tunnel_message_goes_once_airflow_answers_again(tmp_path):
    lines = [notif("🔌 Tunnel Airflow coupé"), '[etat] {"total": 4, "finies": 1}']
    watcher = DagWatcher(tmp_path, None, AIRFLOW_ENV, command=fake_air(tmp_path, lines, sleep=30))
    w = start(watcher)
    end = time.time() + 10
    while not w.progress and time.time() < end:
        time.sleep(0.05)
    assert w.progress and w.summary == "" and w.alerts == 1
    watcher.shutdown()


def test_a_dag_whose_last_run_was_not_reached_is_not_never_launched(airflow_server):
    def handler(r):
        at = r.body["page_offset"]
        return 200, {"dag_runs": [{"dag_id": "a", "dag_run_id": f"m{i}", "state": "success"} for i in range(900)][at:at + 100], "total_entries": 900}
    server = airflow_server(handler)
    found = server.source().last_runs(["a", "b"])
    assert found["a"]["run_id"] == "m0" and found["b"] is None and len(server.seen) == 5  # pas une requête de plus
    entry = dag_page.DagEntry("b", "acme", "etl", "b", runs=[SimpleNamespace(run_id="old", group="done", summary="", status="vert")], airflow=found["b"])
    assert entry.state == "ok"  # ce que sait Jarvis, à défaut


def test_a_dag_without_any_run_is_still_never_launched(airflow_server):
    found = airflow_server(lambda r: (200, {"dag_runs": [], "total_entries": 0})).source().last_runs(["a"])
    assert found == {}


def test_a_status_back_to_where_it_was_is_not_news():
    from jarvis.sources.journal import Change, group_changes
    d, now = SimpleNamespace(slug="acme"), datetime(2026, 12, 1, 10)
    change = lambda minutes, before, after, field="statut": Change(now + timedelta(minutes=minutes), d, "carte", "Carte", "", "u", "modifie", field, before, after)
    there_and_back = [change(0, "À faire", "En cours"), change(1, "En cours", "À faire")]
    assert group_changes(there_and_back) == []
    left = group_changes([*there_and_back, change(2, None, "2026-12-24", "deadline")])[0][1][0].changes
    assert [c.field for c in left] == ["deadline"]
    assert dag_page.watch_state(SimpleNamespace(group=dag_page.DONE, status="vert", summary="")) == "ok"


@pytest.fixture
def slow(follow, monkeypatch):
    """Le même suivi, avec un passage par minute : seul un coup d'œil entre deux passages peut le finir à temps."""
    real = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: real([*cmd[:-1], "60"], **kw))
    return follow


def test_the_end_of_a_run_is_told_within_seconds(slow):
    path = "/api/v2/dags/acme-etl-firm/dagRuns/manual__1"
    running = {"dag_run_id": "manual__1", "state": "running", "conf": {"padoa_env": "snap"}, "start_date": "2026-12-01T10:00:00Z"}
    code, out = slow(Run("success", answers=lambda p, n: (200, running) if p == path and n < 2 else None), seconds=20)
    assert code == 0 and told(out)[-1].startswith("✅")


def test_a_failed_task_is_told_within_seconds(slow):
    """Le run tourne encore : seul le nombre de tâches en échec a changé."""
    tasks = "/api/v2/dags/acme-etl-firm/dagRuns/manual__1/taskInstances"
    run = Run("running", answers=lambda p, n: (200, {"task_instances": [], "total_entries": 0}) if p == tasks and n < 2 else
              (200, json.dumps({"level": "error", "event": "KeyError: 'x'"})) if "/logs/" in p else None)
    run.tasks["extract"]["state"] = "failed"
    code, out = slow(run, seconds=12)
    assert code is None and any("extract" in m for m in told(out))


def test_a_log_read_too_early_is_read_again(monkeypatch, tmp_path):
    """Passage avancé, log sans sa dernière ligne : l'échec n'est pas « non reconnu » pour de bon, la relance a lieu ensuite."""
    run, logs, waits = Run("failed"), iter(["rien d'utile", LOST_LINE]), iter([True, False, False, False])
    seen = []
    monkeypatch.setattr(air, "RUNS", str(tmp_path))
    monkeypatch.setattr(air, "notify", lambda title, msg: seen.append(msg))
    monkeypatch.setattr(air, "ti_log", lambda *a: next(logs))
    monkeypatch.setattr(air, "ti_now", lambda dag, r, t: t)
    monkeypatch.setattr(air, "tis", lambda *a: list(run.tasks.values()) if started else [])
    monkeypatch.setattr(air, "call", lambda *a, **k: {"state": run.state if started else "running", "start_date": "x"})
    monkeypatch.setattr(air, "build_report", lambda *a, **k: ("", {"duration": "1 s", "create": 0, "update": 0, "mapping_values": 0}))

    def clear(dag, r, task, index):
        run.tasks[task]["state"] = run.state = "success"
        run.cleared.append(task)
    started = []
    monkeypatch.setattr(air, "clear", clear)
    monkeypatch.setattr(air, "wait_for_news", lambda *a: started.append(1) or next(waits))
    assert air.watch("acme-etl-firm", "manual__1", 3, 0, "acme") == 0
    assert run.cleared == ["extract"] and not any("non reconnue" in m for m in seen)
