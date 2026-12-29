"""Suivi d'un run (run_follow.py) : son déroulé étape par étape, la cause d'un échec, son résultat, et la carte qui le montre."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from test_cockpit import FICHE, in_cockpit, watch
from test_dag_watch import notif

from jarvis import dag_report, main, run_follow
from jarvis.sources.dag_watch import DagWatch

T0 = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)
TL = "transform_and_load_firm"
GROUP = "elt_all_resources_base"


def ti(task: str, state: str = "", start: int = 0, end: int = 0, index: int = -1, tries: int = 1) -> dict:
    """Une tâche, comme AirflowSource.run_tasks ; start et end : secondes depuis le départ du run."""
    at = lambda s: (T0 + timedelta(seconds=s)).isoformat()
    began = state not in ("", "upstream_failed", "skipped")
    return {"task": task, "state": state, "start": at(start) if began else "", "end": at(end) if began and end else "", "tries": tries if began else 0, "index": index}


def run(status: str = "suivi en cours", dag: str = "acme-etl-firm", n: int = 1, took: int = 0, **extra) -> DagWatch:
    start = datetime(2026, 12, 29, 10, 0)
    return DagWatch(n, "acme", "Acme", "acme", dag, "manual__2026-12-29T09:00:00+00:00", "snap", "", start, status, start + timedelta(minutes=took) if took else None, **extra)


def shape(parts) -> list[tuple[str, str]]:
    return [(p.name, p.text) for p in parts]


LIVE = [ti("reporting.send_to_slack"), ti(f"{TL}.loader_action_create"), ti(f"{TL}.compare_and_identify"), ti(f"{TL}.clean"), ti(f"{TL}.end_resource"),
        ti(f"{TL}.transform", "running", 32, index=1), ti(f"{TL}.transform", "success", 32, 40, index=0), ti(f"{TL}.download_source_files", "success", 30, 32),
        ti("extract_firm.compute_and_normalize_firm.normalize_firm_batched_queries", "success", 10, 30), ti("wake_up_backend", "success", 0, 5), ti("check_connections.check_storage", "success", 5, 9)]


def test_a_single_resource_run_shows_its_stages_in_order():
    follow = run_follow.build(run(), [run()], LIVE, ["firm"], False, "", "")
    assert shape(follow.parts) == [("Préparation", "réussie"), ("Extraction", "réussie"), ("Transformation", "en cours : transform · 2/3 tâches"), ("Nettoyage", "en attente"),
                                   ("Comparaison avec la base", "en attente"), ("Injection", "en attente"), ("Fin de la ressource", "en attente"), ("Fin du run", "en attente")]
    assert (follow.done, follow.total, follow.now, follow.broken) == (5, 11, "Transformation", [])
    preparation, _, transformation, *_ = follow.parts
    assert preparation.took == timedelta(seconds=9) and [p.name for p in preparation.parts] == ["wake_up_backend", "check_storage"]
    assert transformation.took is None and transformation.since and shape(transformation.parts) == [("download_source_files", "réussi"), ("transform", "1/2 lots")]


def test_a_group_run_shows_its_resources_then_their_stages():
    tasks = [ti("wake_up_backend", "success", 0, 5)]
    for resource, states in {"firm": ("success", "success", "success"), "firm_info": ("success", "failed", "upstream_failed"), "inconnue": ("success", "running", "")}.items():
        tasks += [ti(f"{GROUP}.transform_and_load_{resource}.{step}", s, 5, 9) for step, s in zip(("transform", "clean", "loader_action_create"), states)]
    log = "\n".join([notif(f"❌ etl_group-base · {GROUP}.transform_and_load_firm_info.clean : erreur de code/données, pas de relance. Va voir : KeyError: 'x'"),
                     f"Clear {GROUP}.transform_and_load_firm.transform (1/3) : disque plein", "[notif] {pas du json", notif("❌ etl_group-base en échec · voir le rapport")])
    follow = run_follow.build(run(dag="acme-etl_group-base"), [], tasks, ["firm", "firm_info"], False, log, "", "http://airflow.test/")
    assert [p.name for p in follow.parts] == ["Préparation", "firm", "firm_info", "inconnue"]  # celle que le catalogue ignore est montrée aussi
    assert [p.color for p in follow.parts[2].parts] == ["done", "ko", "other"]  # rouge : ce qui a échoué, pas ce qui en découle
    assert follow.now == "inconnue · Nettoyage" and follow.events == [
        "❌ clean en échec : KeyError: 'x' (erreur de code/données, pas de relance)", "↻ transform relancée (1/3) : disque plein", "❌ etl_group-base en échec · voir le rapport"]
    [(where, task)] = follow.broken
    assert (where, task.name, task.why) == ("firm_info · Nettoyage", "clean", "KeyError: 'x' (erreur de code/données, pas de relance)")
    assert task.url == f"http://airflow.test/dags/acme-etl_group-base/runs/manual__2026-12-29T09%3A00%3A00%2B00%3A00/tasks/{GROUP}.transform_and_load_firm_info.clean"


def test_a_failed_batch_is_named_and_a_task_that_never_started_says_so():
    tasks = [ti(f"{TL}.transform", "success", 0, 4, index=0), ti(f"{TL}.transform", "failed", 0, 6, index=1, tries=4), ti(f"{TL}.clean", "upstream_failed"), ti("reporting.send_to_slack")]
    follow = run_follow.build(run("en échec ou incomplet", took=1), [], tasks, ["firm"], True, notif(f"❌ etl-firm · {TL}.transform[1] : échoue encore après 3 relances. Va voir : OOM"), "", "http://airflow.test")
    [(_, task)] = follow.broken
    assert task.text == "1/2 lots, 1 en échec · 4 essais" and task.why == "OOM (échoue encore après 3 relances)" and task.url.endswith(f"/tasks/{TL}.transform/mapped/1")
    assert task.took == timedelta(seconds=6) and follow.now == "" and shape(follow.parts[-1].parts) == [("send_to_slack", "pas lancée")]


def test_a_dag_without_any_known_resource_lists_its_tasks():
    follow = run_follow.build(run(dag="acme-ced"), [], [ti("copie", "running", 1), ti("wake_up_backend", "success", 0, 1)], [], False, "", "")
    assert shape(follow.parts) == [("Préparation", "réussie"), ("Tâches du run", "en cours : copie · 0/1 tâches")]


def test_a_shared_extraction_is_not_taken_for_a_resource():
    tasks = [ti("extract_archive.unzip", "success", 0, 1), ti("extract_firm.query", "success", 1, 2), ti(f"{TL}.clean", "running", 2)]
    assert [p.name for p in run_follow.build(run(), [], tasks, [], False, "", "").parts] == ["Préparation", "Extraction", "Nettoyage"]


def test_the_last_green_run_of_the_same_dag_gives_the_usual_time():
    others = [run("en échec ou incomplet", n=5, took=2), run("vert", "acme-autre", n=4, took=3), run("vert", n=3, took=14), run("vert", n=2, took=20)]
    assert run_follow.build(run(n=6), [run(n=6), *others], None, [], False, "", "").before == timedelta(minutes=14)
    assert run_follow.build(run(n=6), others[:2], None, [], False, "", "").before is None


def test_the_end_report_is_cut_into_parts():
    report = "## ✅ x\n- Run\n\n### Volumétrie injectée (loader) · 12 créations · 3 mises à jour\n| resource | create |\n|---|---:|\n| firm | 12 |\n\n### Tâches les plus longues\n| a |\n|---|\n\n⚠️ Tâches en échec : `x`"
    head, injected, longest, failed = dag_report.sections(report)
    assert head == ("Le run", "- Run") and failed == ("Tâches en échec", "`x`")
    assert injected[0] == "Injecté · 12 créations · 3 mises à jour" and "| firm | 12 |" in injected[1]
    assert longest[0] == "Tâches les plus longues" and "Tâches en échec" not in longest[1]
    assert dag_report.sections("") == [] and dag_report.sections("rien à découper") == [("Le run", "rien à découper")]


def test_the_journal_is_said_in_plain_words_without_the_report_it_copies():
    start = "Suivi de etl-firm / r (relances max 3 par tâche, toutes les 60 s)"
    log = "\n".join([start, "Vague de 2 batchs en parallèle", start, "Erreur API : 500", "Erreur API : 500", notif("✅ etl-firm vert"), "## ✅ etl-firm", "| firm | 12 |"])
    assert run_follow.told(log) == ({}, ["Suivi démarré : 3 relances au plus par tâche, vérifié toutes les 60 s", "Vague de 2 batchs en parallèle",
                                         "Suivi repris : 3 relances au plus par tâche, vérifié toutes les 60 s", "Erreur API : 500 × 2", "✅ etl-firm vert"])


@pytest.fixture
def followed(demo_today, monkeypatch):
    seen = {"tasks": LIVE, "log": "", "report": "", "asked": []}
    monkeypatch.setattr(main.airflow, "run_tasks", lambda dag_id, run_id, over: seen["asked"].append(over) or seen["tasks"])
    monkeypatch.setattr(main.dag_watch, "log", lambda w: seen["log"])
    monkeypatch.setattr(main.dag_watch, "report", lambda w: seen["report"])

    def show(status: str, page: str = f"{FICHE}/carte/suivi/7", env: str = "snap", **extra) -> str:
        monkeypatch.setattr(main.dag_watch, "watches", [replace(watch(7, 0, status, slug="client-demo", **extra), padoa_env=env)])
        return in_cockpit().get(page, headers={"HX-Request": "true"} if "/carte/" in page else {}).text
    seen["show"] = show
    return seen


def test_the_card_sums_up_a_run_then_stops_reading_it(followed):
    followed["log"] = "Suivi démarré\nClear load (1/3) : OOM"
    live = followed["show"]("suivi en cours")
    assert f'hx-get="{FICHE}/carte/suivi/7" hx-trigger="every 5s' in live and "closest('.drawer[hidden]')" in live.replace("&#39;", "'") and 'aria-valuenow="5"' in live and "<strong>5/11 tâches</strong> · Transformation" in live
    assert "<strong>Extraction</strong>" in live and "↻ load relancée (1/3) : OOM" in live and 'href="/agents/suivis/7">Ouvrir en grand' in live
    followed["report"] = "### Volumétrie injectée (loader) · 12 créations"
    done = followed["show"]("vert", summary="✅ firm vert · 12 créés", clears=2)
    assert "every 5s" not in done and "✅ firm vert · 12 créés" in done and "<dt>Relances automatiques</dt><dd>2</dd>" in done
    assert done.index("En échec" if "En échec" in done else "Réussi") < done.index("Déroulé") < done.index("Journal du suivi") and "<details class=\"fold\" open" not in done  # l'état d'abord, le détail replié
    assert followed["asked"] == [False, True]
    assert '<span class="badge">snap</span>' in done and '<span class="badge g-ko">prod</span>' in followed["show"]("vert", env="prod")
    followed["show"]("arrêté")
    assert followed["asked"][-1] is False  # suivi arrêté par la personne : le run continue peut-être


def test_the_page_shows_everything_and_refreshes_only_itself(followed):
    page = followed["show"]("suivi en cours", "/agents/suivis/7")
    assert 'hx-get="/agents/suivis/7/journal"' in page and "<strong>Extraction</strong>" in page and "Arrêter le suivi" in page
    assert "Airflow n'a pas encore donné" not in page and "Volumes" not in page and "<dt>Run</dt><dd><code>r</code></dd>" in page
    followed["report"] = "### Volumétrie injectée (loader) · 12 créations\n| resource | create |\n|---|---:|\n| firm | 12 |"
    followed["log"] = "Clear load (1/3) : OOM\n" + notif("✅ firm vert")
    done = followed["show"]("vert", "/agents/suivis/7")
    assert "/journal" not in done and "Arrêter le suivi" not in done and "<h3>Volumes</h3>" in done and "<th>Créées</th>" in done and "<td>firm</td>" in done
    assert done.index("<li>✅ firm vert</li>") < done.index("<li>↻ load relancée") and "Texte brut" in done
    followed["tasks"] = None
    assert "Airflow n'a pas encore donné les tâches" in followed["show"]("suivi en cours", "/agents/suivis/7/journal").replace("&#39;", "'")
    assert "injoignable, ou run effacé" in followed["show"]("vert")


def test_what_airflow_says_is_escaped(followed):
    followed["log"] = "[notif] " + json.dumps({"title": "x", "msg": f"❌ firm · {TL}.clean : <script>alert(1)</script>"})
    followed["tasks"] = [ti(f"{TL}.clean", "failed", 0, 1)]
    html = followed["show"]("en échec ou incomplet")
    assert "<script>alert(1)" not in html and "&lt;script&gt;alert(1)" in html


REPORT = """## ❌ acme-etl-firm · snap · failed
- Run `r`

### Volumétrie injectée (loader) · 1 204 créations · 31 mises à jour
| resource | create | update |
|---|---:|---:|
| firm | 1 204 | 31 |

### Compare and identify
| resource | in flow only | flow ≠ db | not linked mandatory | not linked optional |
|---|---:|---:|---:|---:|
| firm | 1 204 | 31 | 18 | – |
| site | 2 | 0 | 0 | – |

### Tâches les plus longues
| task | instances | durée cumulée |
|---|---:|---:|
| clean | 1 | 3 min |

⚠️ Tâches en échec : `clean`

### Mappings manquants (3 valeurs)
**type_visite** · 2 valeurs · volumétrie 9

`mappings.py` :
```python
    'A': ENUM_TODO.TODO,  # 5
    'B': ENUM_TODO.TODO,  # 4
```
Excel / Google Sheet (mapping · valeur · volumétrie) :
```
type_visite\tA\t5
type_visite\tB\t4
```
Slack (ops) :
```
2 nouvelles valeurs de mapping à valider
```
**sexe** · 1 valeurs · volumétrie 1

`mappings.py` :
```python
    'X': ENUM_TODO.TODO,  # 1
```
"""


def test_volumes_and_mappings_come_out_of_the_report_ready_to_paste():
    follow = run_follow.build(run("en échec ou incomplet", took=5), [], [ti(f"{TL}.clean", "failed", 0, 9)], ["firm"], True, "", REPORT)
    heads, rows = follow.volumes  # le chargement et la comparaison en un tableau, une ligne par ressource
    assert heads[:5] == ["Ressource", "Créées", "Mises à jour", "Absentes de la base", "Différentes de la base"] and run_follow.ALERT in heads
    assert rows == [["firm", "1 204", "31", "1 204", "31", "18", "–"], ["site", "–", "–", "2", "0", "0", "–"]]
    visit, sexe = follow.mappings
    assert (visit.name, visit.values, visit.volume) == ("type_visite", 2, "9") and [who for who, _ in visit.copies] == ["le code", "la feuille", "Slack"]
    assert visit.copies[1][1] == "type_visite\tA\t5\ntype_visite\tB\t4" and [t for _, t in sexe.copies] == ["    'X': ENUM_TODO.TODO,  # 1"]
    assert [title for title, _ in follow.report] == ["Le run", "Tâches les plus longues"] and follow.remarks == []  # rien d'écrit deux fois


def test_the_bars_of_a_run_follow_its_time():
    tasks = [ti("wake_up_backend", "success", 0, 20), ti(f"{TL}.transform", "success", 20, 60), ti(f"{TL}.clean", "failed", 60, 100), ti(f"{TL}.loader_action_create", "upstream_failed")]
    follow = run_follow.build(run("en échec ou incomplet", took=2), [], tasks, ["firm"], True, "", "")
    bars = {p.name: follow.bars(p) for p in follow.parts}
    assert (bars["Préparation"], bars["Transformation"], bars["Nettoyage"], bars["Injection"]) == ([(0.0, 20.0, "done")], [(20.0, 40.0, "done")], [(60.0, 40.0, "ko")], [])
    group = [ti(f"{GROUP}.transform_and_load_firm.{t}", "success", a, b) for t, a, b in (("transform", 0, 50), ("clean", 50, 100))] + [ti(f"{GROUP}.transform_and_load_site.clean")]
    follow = run_follow.build(run(dag="acme-etl_group-base", took=2), [], group, ["firm", "site"], True, "", "")
    assert follow.bars(follow.parts[0]) == [(0.0, 50.0, "done"), (50.0, 50.0, "done")]  # une ressource : une barre par étape


def test_a_failed_run_offers_what_can_follow_and_says_its_cause_first(followed, monkeypatch):
    from jarvis.sources.dag_chain import DagChain, Step
    failed = "en échec ou incomplet"
    monkeypatch.setattr(main.dag_chains, "chains", [DagChain(id=4, slug="client-demo", client="Client Démo", padoa_env="snap", started_at=datetime.now(),
                                                             steps=[Step("dag_7", failed, 7), Step("dag_e", "non lancé")], status="arrêtée à l'étape 1")])
    followed["tasks"], followed["log"] = None, notif(f"❌ firm · {TL}.clean : erreur de code/données, pas de relance. Va voir : KeyError: 'x'")
    shown = followed["show"](failed, summary="❌ firm en échec")
    assert shown.index("En échec</span>") < shown.index("KeyError: ") < shown.index("Relancer et continuer") < shown.index("Passer outre") < shown.index("Déroulé")
    assert 'hx-post="/agents/chaines/4/relancer"' in shown and 'hx-post="/agents/chaines/4/continuer"' in shown and "❌ firm en échec" not in shown.split("Déroulé")[0]
    assert run_follow.cause(main.dag_watch.watches[0], followed["log"]).startswith("clean : KeyError: ") and run_follow.cause(run(summary="Résumé"), "") == "Résumé"


def test_an_error_settled_since_is_not_shown_on_a_green_run():
    log = notif(f"❌ acme-etl-firm · {TL}.clean : erreur de code/données, pas de relance. Va voir : KeyError: 'x'")
    causes = lambda status, tasks: run_follow.build(run(status), [], tasks, ["firm"], True, log, "").causes
    assert causes("vert", [ti(f"{TL}.clean", "success", 5, 9, tries=2)]) == causes("vert", None) == {}
    assert "clean" in causes("en échec ou incomplet", None)  # sans les tâches d'Airflow, le journal reste la seule explication
