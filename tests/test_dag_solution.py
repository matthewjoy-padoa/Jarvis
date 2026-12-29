"""« Proposer une solution » aux erreurs de DAGs : un run, les DAGs en échec d'un groupe ou d'un enchaînement (dag_solution.py)."""

from dataclasses import replace
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from jarvis import dag_errors, dag_solution, main
from jarvis.main import app
from jarvis.sources import ActionResult
from jarvis.sources.dag_watch import DagWatch

FICHE = "/deploiements/client-demo"
FAILED, INCOMPLETE = "en échec ou incomplet", "Run fini : vert mais incomplet : 1 tâche en échec."


def watch(i: int, status: str = FAILED, dag: str = "", **more) -> DagWatch:
    start = datetime(2026, 12, 29, 9) - timedelta(hours=i)
    return DagWatch(id=i, slug="client-demo", client="Client Démo", customer="demo", dag_id=dag or f"demo_etl_{i}", run_id=f"run-{i}",
                    padoa_env="recette", card="", started_at=start, status=status, ended_at=start + timedelta(minutes=20), **more)


def test_only_finished_runs_in_error_are_analysed():
    assert dag_solution.failed(watch(1)) and dag_solution.failed(watch(2, summary=INCOMPLETE))  # vert, mais des tâches en échec
    assert not dag_solution.failed(watch(3, "vert")) and not dag_solution.failed(replace(watch(4, "suivi en cours"), ended_at=None)) and not dag_solution.failed(None)


def test_the_brief_points_to_the_masked_sheets_and_asks_for_a_common_cause(tmp_path):
    d = main.fiches.get_deployment("client-demo")
    one = watch(1, dag="demo_etl_group_administratif", summary="Échec : KeyError 'Martin Dupont'")  # le résumé cite le log : jamais repris
    sheet = tmp_path / "masque" / "fiche.md"
    single = dag_solution.brief(d, [(one, sheet, None)], "le suivi de demo_etl_group_administratif")
    assert "demo_etl_group_administratif sur recette · en échec" in single and str(sheet) in single and "rapport de fin masqué : aucun" in single
    assert "Plusieurs tâches en échec dans ce run" in single and "Martin Dupont" not in single and "ne modifie aucun fichier" in single
    assert "Ne lis pas les logs d'Airflow" in single and "(le suivi de demo_etl_group_administratif)" in single
    several = dag_solution.brief(d, [(one, sheet, None), (watch(2, dag="demo_etl_firm"), None, None)])
    assert "2 run(s) en échec" in several and "cause commune" in several and "fiche d'erreur masquée : aucune" in several
    assert dag_solution.title(d, [one]) == "Solution · Client Démo · demo_etl_group_administratif"
    assert dag_solution.title(d, [one, watch(2), watch(3)]) == "Solution · Client Démo · 3 DAGs"


def test_one_agent_is_launched_on_the_runs_in_error_only(monkeypatch, tmp_path):
    runs = [watch(5, dag="demo_etl_firm"), watch(3, "vert", dag="demo_etl_site"), watch(2, dag="demo_etl_employee", summary=INCOMPLETE),
            replace(watch(1), slug="autre-client")]
    monkeypatch.setattr(main.dag_watch, "watches", runs)
    monkeypatch.setattr(main.dag_watch, "state_dir", tmp_path)
    prepared, launched = [], []

    def prepare(dag_id, run_id, repo, state_dir, airflow_env):
        prepared.append((dag_id, run_id))
        sheet = dag_errors.sheet_path(state_dir, dag_id, run_id)
        sheet.parent.mkdir(parents=True, exist_ok=True)
        sheet.write_text("> Masqué par Jarvis", encoding="utf-8")
        return sheet, None
    monkeypatch.setattr(main.dag_repair, "prepare", prepare)
    monkeypatch.setattr(main.claude, "launch_about", lambda text, title, about, category, tools=(), **k:
                        launched.append((text, title, about, category, tools)) or ActionResult(True, "ok", False, "42"))

    c = TestClient(app)
    r = c.post(f"{FICHE}/solution", data={"suivis": "5,3,2,1,99", "origine": "le groupe administratif"})
    assert r.status_code == 200 and "Agent lancé sur 2 run(s) en échec" in r.text and r.headers.get("HX-Trigger") == "ck-discussion"
    assert sorted(prepared) == [("demo_etl_employee", "run-2"), ("demo_etl_firm", "run-5")]  # ni le run vert, ni celui d'un autre client
    text, title, about, category, tools = launched[0]
    assert (title, about, category) == ("Solution · Client Démo · 2 DAGs", "client-demo", dag_solution.CATEGORY)
    assert tools == (f"Read(/{tmp_path / dag_errors.MASKED}/**)",) and "demo_etl_firm" in text and "demo_etl_employee" in text and "(le groupe administratif)" in text

    refused = c.post(f"{FICHE}/solution", data={"suivis": "3"})
    assert "Aucun run fini en erreur" in refused.text and len(launched) == 1


def test_the_button_is_offered_only_for_runs_in_error():
    monkeypatch_runs = [watch(5), watch(3, "vert")]
    main.dag_watch.watches[:0] = monkeypatch_runs
    try:
        failed_runs = main.templates.env.globals["failed_runs"]
        assert failed_runs([5, 3, 5, 0, 99]) == [5]
        button = main.templates.env.from_string('{% import "_cockpit_bits.html" as bits %}{{ bits.solve("client-demo", ids, "le groupe x") }}')
        shown = button.render(ids=[5, 3], failed_runs=failed_runs)
        assert 'hx-post="/deploiements/client-demo/solution"' in shown and 'name="suivis" value="5"' in shown and "Proposer une solution" in shown
        assert "aux " not in shown and button.render(ids=[3], failed_runs=failed_runs).strip() == ""
    finally:
        del main.dag_watch.watches[:2]
