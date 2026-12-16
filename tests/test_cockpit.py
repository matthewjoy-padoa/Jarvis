"""Interface « cockpit » : bascule par navigateur (cookie), barre du haut réduite, écran d'un client rangé par étape."""

import re
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jarvis import cockpit, main
from jarvis.main import INTERFACE_COOKIE, app
from jarvis.models import Deployment
from jarvis.sources.claude_runner import WAITING, AgentRun
from jarvis.sources.dag_watch import DagWatch

FICHE = "/deploiements/client-demo"
TODAY = date(2026, 11, 12)


def in_cockpit() -> TestClient:
    c = TestClient(app)
    r = c.post("/interface", data={"interface": "cockpit", "vers": FICHE}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == FICHE and r.cookies.get(INTERFACE_COOKIE) == "cockpit"
    return c


def columns(html: str) -> list[str]:
    return re.findall(r'<h2 id="ck-([a-z_]+)">', html)


def project(**milestones) -> Deployment:
    return Deployment(slug="x", client="X", software="Logiciel", milestones=milestones)


def at(days: int, hour: int = 0) -> datetime:
    """Un moment, `days` jours avant TODAY."""
    return datetime.combine(TODAY - timedelta(days=days), datetime.min.time()).replace(hour=hour)


def watch(i: int, days: int, status: str = "vert", slug: str = "x", **more) -> DagWatch:
    return DagWatch(id=i, slug=slug, client="X", customer="x", dag_id=f"dag_{i}", run_id="r", padoa_env="snap", card="", started_at=at(days, 10), status=status, **more)


def stage_key(d: Deployment) -> str:
    return cockpit.STAGES[cockpit.stage_index(d, TODAY)].key


@pytest.mark.parametrize("milestones, stage", [
    ({}, "cadrage"),
    ({"kickoff": TODAY - timedelta(days=5), "reception_donnees": TODAY + timedelta(days=3)}, "cadrage"),
    ({"reception_donnees": TODAY, "recette_1": TODAY + timedelta(days=20)}, "construction"),
    ({"reception_donnees": TODAY - timedelta(days=40), "recette_1": TODAY - timedelta(days=1), "freeze": TODAY + timedelta(days=9)}, "recette"),
    ({"recette_1": TODAY - timedelta(days=30), "freeze": TODAY, "deploiement": TODAY + timedelta(days=10)}, "mise-en-production"),
    ({"freeze": TODAY - timedelta(days=10), "deploiement": TODAY}, "mise-en-production"),  # le jour du déploiement en fait encore partie
    ({"freeze": TODAY - timedelta(days=10), "deploiement": TODAY - timedelta(days=1)}, "apres"),
])
def test_stage_follows_the_milestones(milestones, stage):
    assert stage_key(project(**milestones)) == stage


def test_second_batch_still_to_deploy_keeps_the_project_in_production_stage():
    lots = {"freeze": TODAY - timedelta(days=20), "deploiement": TODAY - timedelta(days=4), "deploiement_lot2": TODAY + timedelta(days=15)}
    assert stage_key(project(**lots)) == "mise-en-production"
    lots["deploiement_lot2"] = TODAY - timedelta(days=1)
    assert stage_key(project(**lots)) == "apres"


def test_archived_client_is_after_its_deployment():
    d = project(recette_1=TODAY + timedelta(days=5))
    d.archived = True
    assert stage_key(d) == "apres"


def test_old_interface_by_default_with_the_cockpit_one_click_away():
    c = TestClient(app)
    r = c.get(FICHE, follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == f"{FICHE}/synthese"
    page = c.get(f"{FICHE}/synthese").text
    assert 'data-interface="cockpit"' not in page and "cockpit.css" not in page
    assert 'name="interface" value="cockpit"' in page and "Essayer le cockpit" in page  # bascule du pied de page
    assert 'class="console-fab"' in page and 'class="dock"' in page


def test_cockpit_bar_replaces_navigation_dock_and_floating_buttons(demo_today):
    page = in_cockpit().get(FICHE).text
    assert 'data-interface="cockpit"' in page and "/static/cockpit.css" in page
    assert '<nav class="nav"' not in page and "console-fab" not in page and 'class="dock"' not in page
    bar = page.split('<header class="topbar ck-bar">', 1)[1].split("</header>", 1)[0]
    for hook in ("data-client-switch", "data-palette-open", "data-notes-open", "data-console-open", 'id="notif-panel"', 'id="theme-toggle"'):
        assert hook in bar, hook
    assert bar.count('name="interface" value="classique"') == 2 and "Revenir à l'ancienne version" in bar  # l'icône et le menu « ⋯ »
    assert 'name="interface"' not in page.split("</header>", 1)[1]  # plus de bascule en pied de page : elle est dans la barre
    assert f'href="{FICHE}/accompagnement"' in bar  # les onglets de la fiche, en vues en grand
    assert 'href="/bau"' in bar and 'href="/agents"' in bar and 'href="/reglages"' in bar  # le menu « ⋯ » mène à tout le reste


def test_client_screen_shows_the_columns_of_its_stage(demo_today):
    c = in_cockpit()
    page = c.get(FICHE).text  # Client Démo : recette 1 passée, freeze à venir
    assert "Étape 3 sur 5" in page and columns(page) == ["retours", "injections", "en_cours"]
    assert "J-25" in page and 'class="is-next" aria-current="step"' in page and "Recette 2" in page and "dans 5 j" in page
    assert re.search(r'class="ck-pill is-stage" href="[^"]+"[^>]*>snap-recette ↗', page)  # l'environnement de l'étape ressort
    assert f'data-ticket href="{FICHE}/ticket/retour/' in page  # une ligne ouvre la fenêtre du ticket
    assert f'href="{FICHE}/recette"' in page and f'href="{FICHE}/injections"' in page  # les vues en grand
    other = c.get("/deploiements/client-exemple").text  # Client Exemple : données reçues, recette 1 à venir
    assert "Étape 2 sur 5" in other and columns(other) == ["a_traiter", "injections", "en_cours"]


@pytest.mark.parametrize("stage", cockpit.STAGES, ids=lambda s: s.key)
def test_every_stage_screen_renders(demo_today, stage):
    r = in_cockpit().get(f"{FICHE}?etape={stage.key}")
    assert r.status_code == 200 and columns(r.text) == list(stage.columns)
    assert f"Étape {cockpit.STAGES.index(stage) + 1} sur 5" in r.text
    assert ("Aperçu : le projet est à l'étape 3" in r.text) == (stage.key != "recette")


def test_other_pages_keep_working_under_the_cockpit_bar():
    c = in_cockpit()
    for path in ("/", "/clients", "/agents", "/deadlines", "/reglages", f"{FICHE}/recette"):
        r = c.get(path)
        assert r.status_code == 200 and '<header class="topbar ck-bar">' in r.text, path


def test_trying_the_cockpit_from_a_fiche_tab_opens_the_client_screen():
    c = TestClient(app)
    r = c.post("/interface", data={"interface": "cockpit", "vers": f"{FICHE}/recette?vue=kanban"}, follow_redirects=False)
    assert r.headers["location"] == FICHE
    assert c.post("/interface", data={"interface": "cockpit", "vers": "/agents"}, follow_redirects=False).headers["location"] == "/agents"


def test_changing_client_stays_in_the_cockpit():
    c = in_cockpit()
    for vers in (FICHE, f"{FICHE}?etape=apres"):
        r = c.get("/client/client-exemple", params={"vers": vers}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/deploiements/client-exemple"
    r = c.get("/client/client-exemple", params={"vers": f"{FICHE}/recette"}, follow_redirects=False)
    assert r.headers["location"] == "/deploiements/client-exemple/recette"  # une vue en grand garde son onglet


def test_switch_back_to_the_old_interface():
    c = in_cockpit()
    r = c.post("/interface", data={"interface": "classique", "vers": f"{FICHE}/recette"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"{FICHE}/recette"
    assert INTERFACE_COOKIE not in c.cookies
    assert c.get(FICHE, follow_redirects=False).status_code == 307
    assert c.post("/interface", data={"interface": "cockpit", "vers": "https://ailleurs.example"}, follow_redirects=False).headers["location"] == "/"


# --- Cartes de détail et résumé par étape ---------------------------------------------------------------------------------

CARD_LINKS = re.compile(rf'data-ticket (?:class="[^"]*" )?href="(/deploiements/[a-z-]+/(?:carte|ticket)/[^"]+)"')


def card(c: TestClient, kind: str, ref, slug: str = "client-demo", htmx: bool = True):
    return c.get(f"/deploiements/{slug}/carte/{kind}/{ref}", headers={"HX-Request": "true"} if htmx else {})


def assert_cards_open(c: TestClient, html: str) -> set[str]:
    """Chaque lien de carte ou de ticket annoncé par une page ou une carte mène à une fenêtre qui existe."""
    links = set(CARD_LINKS.findall(html))
    for url in sorted(links):
        r = c.get(url, headers={"HX-Request": "true"})
        assert r.status_code == 200 and '<article class="ticket' in r.text and "<html" not in r.text, url
    return links


def test_everything_on_the_client_screen_opens_a_card(demo_today):
    c = in_cockpit()
    links = assert_cards_open(c, c.get(FICHE).text)
    assert {f"{FICHE}/carte/etape/recette", f"{FICHE}/carte/jalon/recette_2", f"{FICHE}/carte/jalon/deploiement", f"{FICHE}/carte/ressource/firm"} <= links
    for stage in cockpit.STAGES:  # les écrans des autres étapes aussi (règles au cadrage, remontées après le déploiement)
        assert_cards_open(c, c.get(f"{FICHE}?etape={stage.key}").text)
    assert not [row for row in re.findall(r'<li class="ck-row[^"]*"[^>]*>.*?</li>', c.get(FICHE).text, re.S) if "<a " not in row]  # aucune ligne sans lien


def test_a_card_opens_as_a_page_too_and_unknown_cards_are_404(demo_today):
    c = in_cockpit()
    full = card(c, "jalon", "freeze", htmx=False)
    assert full.status_code == 200 and "<html" in full.text and "Freeze" in full.text and "À finir avant ce jalon" in full.text
    for kind, ref in (("jalon", "inconnu"), ("etape", "inconnue"), ("ressource", "inconnue"), ("regle", "99"), ("regle", "x"),
                      ("regle", "²"), ("agent", "999999"), ("suivi", "999999"), ("autre", "1")):
        assert card(c, kind, ref).status_code == 404, (kind, ref)


def test_stage_card_shows_summary_history_and_the_other_stages(demo_today):
    page = card(in_cockpit(), "etape", "recette").text
    assert "Étape 3 sur 5" in page and "En cours" in page and "depuis 23 j, encore 15 j" in page
    assert "Recette 1" in page and "À venir : Recette 2 le 17/11" in page  # jalon passé dans l'historique, jalon à venir annoncé
    assert page.count('data-ticket href="/deploiements/client-demo/carte/etape/') == 5  # passer d'une étape à l'autre


def test_stage_report_counts_what_happened_between_its_two_dates():
    d = project(kickoff=TODAY - timedelta(days=70), reception_donnees=TODAY - timedelta(days=60), recette_1=TODAY - timedelta(days=20),
                freeze=TODAY + timedelta(days=10), deploiement=TODAY + timedelta(days=20))
    run = lambda i, days, pr="": SimpleNamespace(id=i, started_at=at(days, 10), name=f"retour {i}", status="terminé", group="done", pr_url=pr)
    change = lambda days, kind, status=True: SimpleNamespace(
        when=at(days, 9), type=kind, is_status=status, label="Retour R-01", field_label="statut", before="À faire", after="Terminé", verb="nouveau",
        link="/deploiements/x/ticket/retour/R-01", group_of=lambda value: "done")
    point = lambda days, injected, treated, opened: SimpleNamespace(day=TODAY - timedelta(days=days), injected=injected, treated=treated, open=opened)
    report = cockpit.stage_report(
        d, 1, TODAY,
        changes=[change(30, "modifie"), change(31, "nouveau"), change(32, "modifie", status=False), change(5, "modifie")],
        watches=[watch(1, 50), watch(2, 40, "en échec ou incomplet"), watch(3, 3)],
        runs=[run(7, 45, "https://github.com/o/r/pull/1"), run(8, 2)],
        points=[point(59, 0, 0, 4), point(21, 6, 3, 2), point(1, 9, 9, 0)])
    assert (report.state, report.start, report.end) == ("past", TODAY - timedelta(days=60), TODAY - timedelta(days=20))
    assert dict(report.figures) == {
        "Durée": f"40 j, du {report.start:%d/%m} au {report.end - timedelta(days=1):%d/%m/%Y}", "DAG lancés": "2, dont 1 en échec",
        "Agents lancés": "1, dont 1 PR", "Changements de statut": "1", "Retours et cartes créés": "1",
        "Injections terminées": "+6 (de 0 à 6)", "Retours traités": "+3 (de 0 à 3)", "Retours ouverts": "4 au début, 2 à la fin"}
    assert [e.kind for e in report.events] == ["notion", "notion", "dag", "agent", "dag", "jalon"]  # le plus récent d'abord
    assert report.events[0].detail == "statut : À faire → Terminé" and report.events[1].detail == "nouveau" and report.events[-1].title == "Réception des données"
    future = cockpit.stage_report(d, 3, TODAY, watches=[watch(4, 1)])
    assert future.state == "future" and not future.events and future.ahead == [("Freeze", TODAY + timedelta(days=10)), ("Déploiement", TODAY + timedelta(days=20))]
    assert dict(future.figures) == {"Commence": f"le {TODAY + timedelta(days=10):%d/%m/%Y}, dans 10 j"}


def test_agents_and_dag_watches_have_their_row_their_card_and_their_place_in_the_history(demo_today, monkeypatch):
    run = lambda i, status, **more: AgentRun(id=i, slug="client-demo", client="Client Démo", subject=f"retour R-0{i}", branch="", prompt="",
                                             started_at=datetime(2026, 11, 11, 14, i), status=status, **more)
    monkeypatch.setattr(main.claude, "runs", [run(1, WAITING, summary="Trouvé.\n\nQuestions :\n1. Je garde les examens sans date ?"),
                                              run(2, "terminé", pr_url="https://github.com/exemple/depot/pull/1"), run(3, WAITING), run(4, "en cours", reply_to=3)])
    monkeypatch.setattr(main.dag_watch, "watches", [watch(7, 0, "suivi en cours", slug="client-demo", clears=2)])
    c = in_cockpit()
    column = c.get(FICHE).text.split('id="ck-en_cours"', 1)[1].split("</section>", 1)[0]
    assert re.findall(r'/carte/(agent|suivi)/(\d+)"', column) == [("agent", "1"), ("agent", "4"), ("suivi", "7")]  # #3 : sa suite #4 traite déjà sa réponse
    assert "PR ouverte · retour R-02" in column and "2 relance(s) automatique(s)" in column
    waiting, answered, watched = card(c, "agent", 1).text, card(c, "agent", 3).text, card(c, "suivi", 7).text
    assert 'href="/agents/1#repondre">Répondre' in waiting and "Je garde les examens sans date" in waiting
    assert 'href="/agents/3">Ouvrir' in answered and "#repondre" not in answered
    assert "dag_7" in watched and 'href="/agents/suivis/7"' in watched and "Relances automatiques" in watched
    history = card(c, "etape", "recette").text
    assert "Agent #1 · retour R-01" in history and "DAG dag_7" in history and "DAG lancés" in history and "Agents lancés" in history
    assert {f"{FICHE}/carte/agent/1", f"{FICHE}/carte/suivi/7", f"{FICHE}/carte/jalon/recette_1"} <= assert_cards_open(c, history)  # l'historique ouvre ses cartes
    assert card(c, "agent", 1, slug="client-exemple").status_code == 404  # l'agent d'un autre client


def test_stage_report_says_when_the_notion_journal_starts_after_the_stage():
    d = project(kickoff=TODAY - timedelta(days=200), reception_donnees=TODAY - timedelta(days=150), recette_1=TODAY - timedelta(days=20))
    assert cockpit.stage_report(d, 1, TODAY, journal_days=60).notion_since == TODAY - timedelta(days=60)
    assert cockpit.stage_report(d, 2, TODAY, journal_days=60).notion_since is None  # étape commencée il y a 20 jours : tout y est
    assert cockpit.stage_report(d, 1, TODAY).notion_since is None


def test_cadrage_without_kickoff_covers_everything_before_the_next_stage():
    d = project(reception_donnees=TODAY - timedelta(days=30), recette_1=TODAY + timedelta(days=5))
    report = cockpit.stage_report(d, 0, TODAY, watches=[watch(1, 45)])
    assert (report.start, report.end) == (None, TODAY - timedelta(days=30)) and [e.kind for e in report.events] == ["dag"]
    assert "Durée" not in dict(report.figures) and dict(report.figures)["DAG lancés"] == "1"


def test_milestones_out_of_order_show_no_duration():
    d = project(kickoff=TODAY - timedelta(days=60), reception_donnees=TODAY - timedelta(days=50), recette_1=TODAY - timedelta(days=20), freeze=TODAY - timedelta(days=30))
    assert "Durée" not in dict(cockpit.stage_report(d, 2, TODAY).figures)


def test_stage_without_its_opening_date_has_nothing_attached():
    d = project(kickoff=TODAY - timedelta(days=30), freeze=TODAY + timedelta(days=10))
    report = cockpit.stage_report(d, 2, TODAY, watches=[watch(1, 0)])
    assert report.start is None and not report.events and not report.figures


def test_history_is_capped_and_says_how_many_are_hidden():
    d = project(kickoff=TODAY - timedelta(days=100), reception_donnees=TODAY + timedelta(days=5))
    report = cockpit.stage_report(d, 0, TODAY, watches=[watch(i, i % 90 + 1) for i in range(cockpit.HISTORY_SHOWN + 12)])
    assert len(report.events) == cockpit.HISTORY_SHOWN and report.hidden == 13  # 12 runs et le kick-off, plus anciens
