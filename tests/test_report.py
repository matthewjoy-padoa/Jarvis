"""État des lieux et bilan final d'un déploiement : chiffres du rapport (report.py) et pages à imprimer."""

import dataclasses
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from deploy_hub import main, report
from deploy_hub.models import Action, Deployment, RetourRecette
from deploy_hub.sources.claude_runner import duration_text
from deploy_hub.sources.dag_watch import DagWatch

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


def test_final_page_says_when_it_is_provisional():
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


def test_fiche_always_offers_the_state_page_and_the_final_one_only_once_ended():
    page = TestClient(main.app).get(f"{FICHE}/synthese").text
    assert f'href="{FICHE}/rapport/etat-des-lieux"' in page
    assert f'href="{FICHE}/rapport/bilan"' not in page and "Déploiement terminé" not in page


def test_fiche_puts_the_final_report_forward_once_ended(ended):
    page = TestClient(main.app).get(f"{FICHE}/synthese").text
    assert f"Déploiement terminé le {ended.go_live:%d/%m/%Y}" in page and page.count(f'href="{FICHE}/rapport/bilan"') == 2
