"""Avancement d'un DAG suivi dans la colonne « En cours » : air.py le résume à chaque passage (ligne « [etat] »),
le suivi de Jarvis le garde, la ligne du DAG le montre (tâches finies, en cours, échecs)."""

import json
import re
from datetime import UTC, datetime, timedelta

from test_cockpit import FICHE, column, in_cockpit, watch
from test_dag_watch import AIRFLOW_ENV, fake_air, notif, start, wait_done

from jarvis import air, main
from jarvis.sources.dag_watch import DagWatcher


def ti(task_id, state, map_index=-1, try_number=1, start_date=None):
    return {"task_id": task_id, "state": state, "map_index": map_index, "try_number": try_number, "start_date": start_date}


def test_air_sums_up_the_run_without_any_client_value():
    tis = [ti("extract", "success"), ti("clean", "skipped"), ti("transform_and_load_firm.load", "running", start_date="2026-12-18T09:00:00+00:00"),
           ti("transform_and_load_location.load", "failed", try_number=2), ti("transform_and_load_vaccine.load", "failed"),
           ti("report", "upstream_failed"), ti("batch", "queued", map_index=0), ti("batch", "success", map_index=1)]
    st = {"clears": {"transform_and_load_location.load": 1}, "notified": {"transform_and_load_vaccine.load#1": "fatal"},
          "wave": {"task_id": "batch", "par": 2}}
    assert air.progress(tis, st, 3) == {
        "total": 8, "finies": 3, "en_attente": 1, "amont": 1, "max_relances": 3, "vague": {"tache": "batch", "lots": 2},
        "en_cours": [{"tache": "transform_and_load_firm.load", "depuis": "2026-12-18T09:00:00+00:00"}],
        "echecs": [{"tache": "transform_and_load_location.load", "relances": 1, "bloquee": False},
                   {"tache": "transform_and_load_vaccine.load", "relances": 0, "bloquee": True}]}


def test_the_watch_keeps_the_last_progress_and_leaves_it_out_of_its_journal(tmp_path):
    first = {"total": 4, "finies": 1, "en_cours": [], "en_attente": 3, "echecs": [], "amont": 0, "max_relances": 3, "vague": None}
    last = {**first, "finies": 4, "en_attente": 0}
    lines = ["[etat] " + json.dumps(first), "[etat] {pas du json", "[etat] " + json.dumps(last), notif("✅ etl-firm vert")]
    watcher = DagWatcher(tmp_path / "airflow", None, AIRFLOW_ENV, command=fake_air(tmp_path, lines))
    w = start(watcher)
    seen = []
    watcher._save = lambda: seen.append(dict(w.progress))  # chaque relevé est gardé avec le suivi (redémarrage)
    wait_done(w)
    assert last in seen and "[etat]" not in watcher.log(w)
    assert w.progress == {}  # run fini : l'avancement n'est plus montré ni gardé


def test_the_running_column_shows_tasks_done_running_and_failed(demo_today, monkeypatch):
    since = (datetime.now(UTC) - timedelta(minutes=3)).isoformat()
    progress = {"total": 23, "finies": 14, "en_attente": 6, "amont": 2, "max_relances": 3, "vague": {"tache": "batch", "lots": 2},
                "en_cours": [{"tache": "transform_and_load_firm.load", "depuis": since}],
                "echecs": [{"tache": "transform_and_load_location.clean", "relances": 1, "bloquee": False},
                           {"tache": "transform_and_load_vaccine.load", "relances": 0, "bloquee": True}]}
    monkeypatch.setattr(main.dag_watch, "watches", [watch(7, 0, "suivi en cours", slug="client-demo", progress=progress)])
    running = column(in_cockpit().get(FICHE).text, "en_cours")
    assert 'aria-valuenow="14"' in running and 'style="width: 61%"' in running and "14/23 tâches" in running
    # ce qui coince se lit sur la ligne, le détail des tâches au survol
    assert '<b class="is-ko">1 en échec</b>' in running and '<b class="is-ko">2 bloquées</b>' in running and "1 en nouvel essai" in running
    detail = re.search(r'<small title="([^"]*)">14/23', running)[1]
    assert "en cours : transform_and_load_firm.load (3 min)" in detail and "6 en attente" in detail and "lots de batch par vagues de 2" in detail
    assert "transform_and_load_vaccine.load : à regarder, pas de relance automatique" in detail and "transform_and_load_location.clean : en échec, relancée 1/3" in detail


def test_no_progress_yet_no_bar(demo_today, monkeypatch):
    monkeypatch.setattr(main.dag_watch, "watches", [watch(7, 0, "suivi en cours", slug="client-demo")])
    running = column(in_cockpit().get(FICHE).text, "en_cours")
    assert "/carte/suivi/7" in running and "progressbar" not in running


def test_a_chain_shows_its_running_step_progress_and_unfolds_on_all_its_steps(demo_today, monkeypatch):
    from jarvis.sources.dag_chain import DagChain, Step
    progress = {"total": 10, "finies": 4, "en_cours": [], "en_attente": 6, "echecs": [], "amont": 0, "max_relances": 3, "vague": None}
    monkeypatch.setattr(main.dag_watch, "watches", [watch(8, 0, "suivi en cours", slug="client-demo", progress=progress), watch(6, 1, "vert", slug="client-demo")])
    chain = DagChain(id=2, slug="client-demo", client="Client Démo", padoa_env="integration", started_at=datetime(2026, 11, 12, 9, 0),
                     steps=[Step("dag_a", "vert", 6), Step("dag_b", "en cours", 8), Step("dag_c")])
    monkeypatch.setattr(main.dag_chains, "chains", [chain])
    live = in_cockpit().get(f"{FICHE}/en-cours").text.partition('class="ck-history"')[0]
    summary, steps = live.split('<summary class="unfold"')[1].split("</summary>")[0], live.split('<ol class="ck-chain-steps">')[1].split("</ol>")[0]
    assert "4/10 tâches" in summary and "dag_b, puis 1 autre" in summary  # visible même replié
    assert [s for s in ("dag_a", "dag_b", "dag_c") if s in steps] == ["dag_a", "dag_b", "dag_c"] and "progressbar" not in steps
