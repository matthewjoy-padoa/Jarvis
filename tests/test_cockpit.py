"""Interface « cockpit » : bascule par navigateur (cookie), barre du haut réduite, écran d'un client rangé par étape."""

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from jarvis import cockpit
from jarvis.main import INTERFACE_COOKIE, app
from jarvis.models import Deployment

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
