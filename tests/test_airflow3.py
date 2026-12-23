"""Airflow 3 : jeton, API v2, logs structurés, relance d'un lot (air.py et sources/airflow.py, contre un faux Airflow HTTP)."""

import json

import pytest
from conftest import airflow

from jarvis import air
from jarvis.sources.airflow import AirflowSource


@pytest.fixture
def linked(airflow_server, monkeypatch):
    """air.py (importé) branché sur un faux Airflow, sans jeton gardé d'un autre test."""
    def link(handler=None):
        server = airflow_server(handler or airflow())
        monkeypatch.setattr(air, "BASE", server.url)
        monkeypatch.setattr(air, "_token", None)
        monkeypatch.setenv("AIRFLOW_USER", "user")
        monkeypatch.setenv("AIRFLOW_PASSWORD", "secret")
        return server
    return link


def record(event, level="error", logger="task", **more):
    return json.dumps({"timestamp": "2026-12-23T10:00:00Z", "level": level, "logger": logger, "event": event, **more}, ensure_ascii=False)


def error(kind, value, **more):
    return {"exc_type": kind, "exc_value": value, "frames": [{"filename": "/opt/x.py", "lineno": 12, "name": "load"}], **more}


def test_an_expired_token_is_asked_again_once_by_air_and_by_the_app(linked):
    server = linked()
    source = AirflowSource(server.url, "user", "secret")
    assert air.call("GET", "/api/v2/dags/x")["dag_id"] == "x" and source.http.get("/dags/x").status_code == 200
    server.token = "jeton-2"  # Airflow redémarré ou jeton expiré : il répond 403
    assert air.call("GET", "/api/v2/dags/x")["dag_id"] == "x" and source.http.get("/dags/x").status_code == 200
    assert len(server.logins) == 4  # un par client, puis un nouveau chacun
    server.handler = lambda request: (403, {"detail": "Forbidden"})  # un vrai refus : pas de boucle
    with pytest.raises(RuntimeError, match="HTTP 403 GET"):
        air.call("GET", "/api/v2/dags/x")
    assert source.http.get("/dags/x").status_code == 403 and len(server.logins) == 6


def test_an_airflow_2_is_named(linked, monkeypatch):
    server = linked()
    monkeypatch.setattr(server, "answer", lambda request: (404, {}))
    with pytest.raises(RuntimeError, match="Airflow 3 attendu"):
        air.call("GET", "/api/v2/dags/x")


def test_one_batch_is_cleared_alone_and_a_plain_task_by_its_name(linked):
    server = linked()
    air.clear("d", "manual__1", "load", 4)
    air.clear("d", "manual__1", "extract")
    assert [r.path for r in server.seen] == ["/api/v2/dags/d/clearTaskInstances"] * 2
    assert [r.body["task_ids"] for r in server.seen] == [[["load", 4]], ["extract"]]
    assert all(r.body["only_failed"] and r.body["include_downstream"] and not r.body["dry_run"] for r in server.seen)


def test_last_runs_reads_every_page_of_100(linked):
    def handler(request):
        runs = [{"dag_id": "a", "dag_run_id": f"a{i}"} for i in range(100)] + [{"dag_id": "b", "dag_run_id": "b0"}]
        start = request.body["page_offset"]
        return 200, {"dag_runs": runs[start:start + 100], "total_entries": 101}
    server = linked(handler)
    assert {k: v["dag_run_id"] for k, v in air.last_runs(["a", "b", "jamais"]).items()} == {"a": "a0", "b": "b0"}
    assert [r.body["page_offset"] for r in server.seen] == [0, 100] and air.last_runs([]) == {}


@pytest.mark.parametrize(("lines", "kind", "last"), [
    ([record("Task failed with exception", error_detail=[error("KeyError", "'firm_id'")])], "fatal", "KeyError: 'firm_id'"),
    ([record("Task failed with exception", error_detail=[error("OperationalError", "could not connect to server")])], "transient",
     "OperationalError: could not connect to server"),
    ([record("début", "info"), record("Process terminated by signal", "critical", signal=-9, signal_name="SIGKILL")], "killed", None),
    ([record("Process exited", exit_code=-9)], "killed", None),
    ([record("valeur a\u2028b\x85c", error_detail=[error("KeyError", "'x'")])], "fatal", "KeyError: 'x'"),
    ([record("quelque chose d'inattendu")], "unknown", None),
])
def test_structured_logs_are_classified_like_the_old_text_ones(linked, lines, kind, last):
    server = linked(lambda request: (200, "\n".join(lines) + "\n"))
    log = air.ti_log("d", "manual__1", {"task_id": "load", "map_index": 2, "try_number": 1})
    found, part = air.classify(log)
    assert found == kind and (last is None or air.last_error_line(part) == last)
    asked = server.seen[0]
    assert asked.headers["accept"] == "application/x-ndjson" and asked.params["map_index"] == ["2"]


def test_a_chained_exception_ends_on_the_raised_one():
    log = air.render_log(record("échec", error_detail=[error("ValueError", "levée"), error("KeyError", "cause", is_cause=True)]))
    assert log.splitlines()[0] == "[2026-12-23T10:00:00Z] {task} ERROR - échec"
    assert log.index("KeyError: cause") < log.index("ValueError: levée") and log.endswith("ValueError: levée")
    assert air.render_log("pas du JSON\n[1]") == "pas du JSON\n[1]"


def test_the_report_still_reads_volumes_cleaner_and_mappings_from_structured_logs():
    loader = json.dumps({"client_name": "acme", "step": "loader", "resource": "firm", "type_value": "create", "value": 12})
    dash = "-" * 21
    cleaner = f"Résumé des incohérences\n{dash}\nTypes d'incohérences\n{dash}\n3 > Alerte\n{dash}\nÉléments incohérents spécifiques par colonnes\n{dash}\n3 > Alerte"
    log = air.render_log("\n".join([record(loader, "info", "src.logging"), record(cleaner, "info"), record("suite", "info"),
                                    record('Les valeurs "A" (3), "B" (1) ne sont pas présentes dans le mapping SECTEUR.', "warning")]))
    assert [r["value"] for r in air.json_records(log)] == [12]
    blocks = air.cleaner_blocks(log)
    assert len(blocks) == 1 and "3 > Alerte" in blocks[0] and "suite" not in blocks[0]
    found = [m for line in log.splitlines() if (m := air.MAPPING_RE.search(line))]
    assert air.VALUE_RE.findall(found[0].group(1)) == [("A", "3"), ("B", "1")] and found[0].group(2) == "SECTEUR"
