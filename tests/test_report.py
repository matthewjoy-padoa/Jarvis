"""État des lieux et bilan final d'un déploiement : chiffres du rapport (report.py) et pages à imprimer."""

import dataclasses
import json
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from jarvis import history, main, report
from jarvis.models import Action, Deployment, RetourRecette
from jarvis.sources.claude_runner import duration_text
from jarvis.sources.dag_watch import DagWatch

SLUG = "client-demo"
FICHE = f"/deploiements/{SLUG}"
TODAY = date(2026, 11, 20)


def deployment(**changes) -> Deployment:
    return dataclasses.replace(main.fiches.get_deployment(SLUG), **changes)


def watch(n: int, dag: str, status: str, minutes: int | None, clears: int = 0) -> DagWatch:
    started = datetime(2026, 11, 2 + n, 9, 0)
    return DagWatch(n, SLUG, "Client Démo", "demo", dag, f"run-{n}", "snap", "", started, status,
                    started + timedelta(minutes=minutes) if minutes is not None else None, clears=clears)


WATCHES = [watch(1, "demo_firm", "vert", 12), watch(2, "demo_visit", "en échec ou incomplet", 95, clears=2),
           watch(3, "demo_visit", "vert", 130), watch(4, "demo_firm", "suivi en cours", None)]


@pytest.fixture
def ended(monkeypatch):
    """La même fiche, mise en service il y a trois jours."""
    done = deployment(milestones={"kickoff": date.today() - timedelta(days=90), "deploiement": date.today() - timedelta(days=3)})
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: done if slug == SLUG else None)
    return done


def test_a_deployment_ends_the_day_after_its_last_go_live_or_when_archived():
    d = deployment(milestones={"deploiement": date(2026, 11, 10)})
    assert d.ended_on(date(2026, 11, 10)) is None  # le jour même : la mise en service est en cours
    assert d.ended_on(date(2026, 11, 11)) == date(2026, 11, 10)
    two_lots = deployment(milestones={"deploiement": date(2026, 11, 10), "deploiement_lot2": date(2026, 12, 15)})
    assert two_lots.ended_on(TODAY) is None  # un lot reste à venir
    assert two_lots.ended_on(date(2026, 12, 16)) == date(2026, 12, 15)
    archived = deployment(milestones={}, archived=True, archived_at=date(2026, 10, 1))
    assert archived.ended_on(TODAY) == date(2026, 10, 1)
    assert deployment(milestones={}).ended_on(TODAY) is None


def test_state_report_counts_what_is_open_today():
    r = report.build(deployment(), WATCHES, report.STATE, TODAY, datetime(2026, 11, 20, 12, 0))
    assert not r.final and r.title == "État des lieux"
    assert [f.label for f in r.figures] == ["intégré", "déploiement", "freeze", "injections terminées", "retours ouverts", "points de vigilance"]
    assert r.figures[1].value == "J-17" and r.figures[4].value == "3" and r.figures[4].tone == "ko"
    assert (r.retours.total, r.retours.done, r.retours.open, r.retours.ko) == (4, 1, 3, 1)
    assert [m.state for m in r.milestones] == ["past", "past", "past", "past", "next", "future", "future"]
    assert r.milestones[1].gap == 14  # réception des données, 14 jours après le kick-off
    assert [a.title for a in r.upcoming][0] == "Mapping des codes AMT à valider par le client"  # en retard d'abord


def test_holders_share_a_retour_and_show_the_oldest_wait():
    holders = {h.name: h for h in report.build(deployment(), [], report.STATE, TODAY).holders}
    assert {name: h.count for name, h in holders.items()} == {"Alex Martin": 2, "Sam Durand": 2}  # R-04 compte pour les deux
    assert holders["Alex Martin"].oldest == 30 and holders["Sam Durand"].ko == 1 and holders["Sam Durand"].oldest is None
    alone = deployment(retours=[RetourRecette("R-9", status="À faire")])
    assert [h.name for h in report.build(alone, [], report.STATE, TODAY).holders] == [report.UNASSIGNED]


def test_runs_are_summed_by_dag_and_ranked_by_length():
    runs = report.build(deployment(), WATCHES, report.FINAL, TODAY, datetime(2026, 11, 20, 12, 0)).runs
    assert (runs.total, runs.green, runs.failed, runs.running, runs.clears, runs.success) == (4, 2, 1, 1, 2, 67)
    assert runs.spent == timedelta(minutes=237)  # le run en cours ne compte pas dans le temps cumulé
    assert [(g.dag_id, g.runs, g.failed, g.last) for g in runs.by_dag] == [("demo_visit", 2, 1, "vert"), ("demo_firm", 2, 0, "suivi en cours")]
    assert [duration_text(took) for _, took in runs.longest] == ["2 h 10", "1 h 35", "12 min"]


def test_final_report_is_provisional_until_the_deployment_ends():
    before = report.build(deployment(), [], report.FINAL, TODAY)
    assert before.provisional and "provisoire" in before.lede
    after = report.build(deployment(), WATCHES, report.FINAL, date(2026, 12, 10))
    assert not after.provisional and after.ended == date(2026, 12, 7)
    assert after.lede == "Mis en service le 07/12/2026, 14 semaines après le kick-off."
    assert after.figures[0].value == "14 semaines" and after.figures[4].value == "4"
    assert dict((label, n) for label, n, _ in after.left)["Retours de recette ouverts"] == 3


def test_a_finished_project_with_nothing_open_has_nothing_left():
    d = deployment(retours=[RetourRecette("R-1", status="Validé")], actions=[Action("Tout livrer", status="Terminé")], resources=[])
    assert report.build(d, [], report.FINAL, date(2026, 12, 10)).left == []


def test_durations_read_in_days_weeks_then_months():
    assert [report.days_text(n) for n in (1, 12, 21, 98, 200)] == ["1 jour", "12 jours", "3 semaines", "14 semaines", "7 mois"]


def test_state_page_stands_alone_and_prints():
    page = TestClient(main.app).get(f"{FICHE}/rapport/etat-des-lieux")
    assert page.status_code == 200
    for expected in ("État des lieux · Intégration et reprise de données", "Client Démo", "/static/rapport.css", "window.print()",
                     "Qui a la balle", "Où ça coince", "Aucun run suivi par Jarvis"):
        assert expected in page.text
    assert "/static/style.css" not in page.text  # ni la barre ni le dock de Jarvis : une page à part
    assert "jarvis_client" not in page.headers.get("set-cookie", "")  # l'ouvrir ne change pas le client en cours


def test_final_page_says_when_it_is_provisional(demo_today):
    page = TestClient(main.app).get(f"{FICHE}/rapport/bilan").text
    assert "Bilan provisoire" in page and "Le déploiement en dates" in page and "Ce qui reste ouvert" in page


def test_final_page_of_a_finished_deployment(ended):
    page = TestClient(main.app).get(f"{FICHE}/rapport/bilan").text
    assert "Bilan provisoire" not in page and f"Mis en service le {ended.go_live:%d/%m/%Y}" in page
    assert "après le déploiement" in page


def test_unknown_kind_of_report_is_not_found():
    assert TestClient(main.app).get(f"{FICHE}/rapport/autre").status_code == 404


def test_unknown_client_has_no_report():
    assert TestClient(main.app).get("/deploiements/inconnu/rapport/bilan").status_code == 404


def test_fiche_always_offers_the_state_page_and_the_final_one_only_once_ended(demo_today):
    page = TestClient(main.app).get(f"{FICHE}/synthese").text
    assert f'href="{FICHE}/rapport/etat-des-lieux"' in page
    assert f'href="{FICHE}/rapport/bilan"' not in page and "Déploiement terminé" not in page


def test_fiche_puts_the_final_report_forward_once_ended(ended):
    page = TestClient(main.app).get(f"{FICHE}/synthese").text
    assert f"Déploiement terminé le {ended.go_live:%d/%m/%Y}" in page and page.count(f'href="{FICHE}/rapport/bilan"') == 2


# ---- Évolution : les chiffres gardés jour après jour (history.py), la comparaison sur une semaine et la courbe.

def past(day: date, opened: int, ko: int = 0, treated: int = 0, injected: int = 0, vigilance: int = 0) -> history.Point:
    return history.Point(day, {"todo": opened - ko, "ko": ko, "done": treated}, {"done": injected, "todo": 2}, 0, vigilance)


POINTS = [past(date(2026, 10, 20), 2), past(date(2026, 11, 2), 9, ko=3), past(date(2026, 11, 12), 6, ko=2, treated=1),
          past(date(2026, 11, 18), 4, ko=2, treated=1)]


def test_history_keeps_one_row_a_day_and_only_numbers(tmp_path):
    file = tmp_path / "notion" / SLUG / history.FILE
    history.record(deployment(), file, date(2026, 11, 19))
    history.record(deployment(retours=[]), file, date(2026, 11, 20))
    history.record(deployment(), file, date(2026, 11, 20))  # deuxième synchro du jour : la ligne est remplacée
    points = history.load(file)
    assert [(p.day, p.open, p.ko, p.treated) for p in points] == [(date(2026, 11, 19), 3, 1, 1), (date(2026, 11, 20), 3, 1, 1)]
    assert history.path(tmp_path / "deploiements", SLUG) == file
    row = json.loads(file.read_text())[0]
    assert set(row) == {"jour", "retours", "injections", "actions", "vigilance"}  # des compteurs, aucun texte de la fiche
    assert all(isinstance(n, int) for n in [row["actions"], row["vigilance"], *row["retours"].values(), *row["injections"].values()])


def test_unreadable_history_is_no_history(tmp_path):
    assert history.load(tmp_path / "absent.json") == []
    (tmp_path / "casse.json").write_text("[{\"jour\": \"hier\"}]")
    assert history.load(tmp_path / "casse.json") == []


def test_no_past_day_means_no_trend():
    assert report.build(deployment(), [], report.STATE, TODAY).trend is None
    assert report.build(deployment(), [], report.STATE, TODAY, points=[past(TODAY, 8)]).trend is None  # aujourd'hui seul : rien à comparer


def test_state_report_compares_with_a_week_ago():
    t = report.build(deployment(), [], report.STATE, TODAY, points=POINTS).trend
    assert t.since == date(2026, 11, 12)  # le dernier point vieux d'au moins sept jours, pas celui d'avant-hier
    moves = {m.label: (m.before, m.after, m.text, m.tone) for m in t.moves}
    assert moves["retours ouverts"] == (6, 3, "−3", "ok") and moves["retours KO"] == (2, 1, "−1", "ok")
    assert moves["retours traités"] == (1, 1, "=", "")
    assert moves["points de vigilance"][3] == "ko"  # la fiche de démo en a, le point d'il y a une semaine aucun
    assert [p.day for p in t.points] == [p.day for p in POINTS] + [TODAY] and t.points[-1].open == 3
    assert (t.peak.day, t.peak.open) == (date(2026, 11, 2), 9)


def test_a_short_history_compares_with_its_first_day():
    t = report.build(deployment(), [], report.STATE, TODAY, points=POINTS[-1:]).trend
    assert t.since == date(2026, 11, 18)


def test_chart_steps_from_day_to_day_and_marks_the_peak():
    c = report.build(deployment(), [], report.FINAL, TODAY, points=POINTS).trend.chart
    assert [v for _, v in c.ticks] == [0, 5, 10]  # pas rond au-dessus du maximum (9)
    assert c.open_line.startswith("M34") and c.open_line.count("H") == len(POINTS) and c.ko_line  # un palier par jour gardé
    assert c.LEFT < c.peak[0] < c.RIGHT and c.peak[1] < c.end[0] < c.end[1]  # le plus haut au-dessus des deux fins, KO en bas
    assert c.zones[1][2] == "02/11/2026 : 9 ouvert(s), dont 3 KO"
    flat = report.build(deployment(retours=[]), [], report.FINAL, TODAY, points=[past(date(2026, 11, 1), 0)]).trend.chart
    assert [v for _, v in flat.ticks] == [0, 1] and not flat.ko_line and flat.labels[0] == flat.end[0]  # rien d'ouvert : à zéro


def test_final_report_has_no_weekly_comparison():
    t = report.build(deployment(), [], report.FINAL, TODAY, points=POINTS).trend
    assert t.since is None and not t.moves and t.peak.open == 9 and t.peaked
    assert not report.build(deployment(), [], report.FINAL, TODAY, points=POINTS[:1]).trend.peaked  # 2 puis 3 : jamais plus haut


@pytest.fixture
def kept(monkeypatch, tmp_path):
    """Un historique de quatre jours pour la fiche de démo, sans toucher au dossier de démonstration."""
    file = tmp_path / history.FILE
    for back, opened in ((30, 2), (20, 9), (9, 6), (2, 4)):
        history.record(deployment(retours=[RetourRecette(f"R-{i}", status="À faire") for i in range(opened)]), file,
                       date.today() - timedelta(days=back))
    monkeypatch.setattr(main.history, "path", lambda folder, slug: file)


def test_pages_show_the_trend_once_days_are_kept(kept):
    client = TestClient(main.app)
    state = client.get(f"{FICHE}/rapport/etat-des-lieux").text
    assert "Ce qui a bougé" in state and "il y a 9 jour(s)" in state and 'class="chart"' in state
    assert "Pas encore d'évolution" not in state
    final = client.get(f"{FICHE}/rapport/bilan").text
    assert "Les retours au fil du projet" in final and "Au plus haut" in final and "Ce qui a bougé" not in final


def test_page_without_history_says_so_on_screen_only():
    page = TestClient(main.app).get(f"{FICHE}/rapport/etat-des-lieux").text
    assert '<p class="none no-print">Pas encore d\'évolution' in page and 'class="chart"' not in page


# ---- Frise des runs : une ligne par carte d'injection, un repère par run, placé à sa date.

def carded(n: int, card: str, status: str = "vert", minutes: int | None = 10, dag: str = "demo_visit") -> DagWatch:
    return dataclasses.replace(watch(n, dag, status, minutes), card=card)


def test_runs_are_laid_out_by_card_along_the_period():
    watches = [carded(1, "Injection des visites"), carded(2, "Injection des vaccins", "arrêté"), carded(5, "Injection des visites", "en échec ou incomplet"),
               carded(9, "", dag="demo_firm"), carded(11, "Injection des visites", "suivi en cours", None)]
    lanes = report.build(deployment(), watches, report.FINAL, TODAY, datetime(2026, 11, 20, 12, 0)).runs.lanes
    assert [(lane.label, lane.card, len(lane.marks), lane.failed) for lane in lanes] == [
        ("Injection des visites", True, 3, 1), ("Injection des vaccins", True, 1, 1), ("demo_firm", False, 1, 0)]  # ordre du premier run
    visits = lanes[0]
    assert [(at, kind) for at, kind, _ in visits.marks] == [(0.0, "done"), (40.0, "ko"), (100.0, "in_progress")]  # jours 1, 5 et 11 sur 10
    assert lanes[1].marks[0][1] == "ko"  # arrêté : compté en échec, comme dans les totaux
    assert visits.marks[1][2] == "07/11/2026 09:00 · demo_visit · snap · en échec ou incomplet · 10 min"
    assert visits.last == datetime(2026, 11, 13, 9, 0)


def test_runs_launched_at_one_moment_sit_in_the_middle():
    lanes = report.build(deployment(), [carded(1, "Injection des visites")], report.STATE, TODAY).runs.lanes
    assert [at for at, _, _ in lanes[0].marks] == [50.0]


def test_state_page_keeps_the_latest_lanes_in_their_order():
    runs = report.build(deployment(), [carded(n, f"Carte {n}") for n in range(1, 6)] + [carded(8, "Carte 1")], report.STATE, TODAY).runs
    assert [lane.label for lane in runs.latest_lanes(3)] == ["Carte 1", "Carte 4", "Carte 5"]  # la carte 1 a retourné en dernier
    assert [lane.label for lane in runs.latest_lanes(12)] == [f"Carte {n}" for n in range(1, 6)]


def test_report_page_draws_the_runs_by_card(monkeypatch):
    monkeypatch.setattr(main.dag_watch, "watches", [carded(1, "Injection des visites"), carded(3, "", "en échec ou incomplet", dag="demo_firm")])
    page = TestClient(main.app).get(f"{FICHE}/rapport/etat-des-lieux").text
    assert "Les runs dans le temps, par carte d'injection" in page and '<i class="mk m-done" style="left: 0.0%"' in page
    assert "<code>demo_firm</code> <small>hors carte</small>" in page and '<i class="mk m-ko" style="left: 100.0%"' in page
    monkeypatch.setattr(main.dag_watch, "watches", [])
    assert "Les runs dans le temps" not in TestClient(main.app).get(f"{FICHE}/rapport/etat-des-lieux").text


def test_a_share_is_full_only_when_nothing_is_left():
    assert report.Split("Injections", {"todo": 1, "done": 249}).percent == 99
    assert report.Split("Injections", {"todo": 0, "done": 250}).percent == 100 and report.Split("Injections", {}).percent == 0
    assert report.Runs(total=250, green=249, failed=1).success == 99 and report.Runs(total=2, green=2).success == 100


def test_state_page_names_the_owners_read_from_notion(monkeypatch):
    d = deployment(actions=[Action(title="Valider les statuts", status="À faire", due=date.today(), owners=["Alex Martin", "Sam Petit"]),
                            Action(title="Relancer", status="À faire", due=date.today())])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    page = TestClient(main.app).get(f"{FICHE}/rapport/etat-des-lieux").text
    assert "<td>Valider les statuts</td><td>Alex Martin, Sam Petit</td>" in page and "<td>Relancer</td><td>—</td>" in page


def test_figures_agree_with_their_number():
    d = deployment(retours=[RetourRecette("R-1", status="À faire")], actions=[Action(title="Volume", status="À faire", vigilance=True)])
    figures = {f.label: f.value for f in report.build(d, [], report.STATE, TODAY).figures}
    assert figures["retour ouvert"] == "1" and figures["point de vigilance"] == "1"


def test_what_is_left_opens_the_same_actions_it_counts():
    d = deployment(actions=[Action(title="Sans date", status="À faire"), Action(title="Firms", injection=True, status="À faire")])
    assert ("Actions non terminées", 1, "actions?tous=ouvertes") in report.build(d, [], report.FINAL, TODAY).left
