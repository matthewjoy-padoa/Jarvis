"""Pages d'un client et fenêtre d'un ticket dans le cockpit : tête courte, bandes, ordre d'urgence, boutons d'un agent."""
import re
from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from jarvis import main
from jarvis.models import RetourRecette, retours_by_urgency
from jarvis.sources.claude_runner import AgentRun

FICHE, TODAY = "/deploiements/client-demo", date(2026, 11, 12)
KO, TODO, DONE = "OPS - Vérifié et pas OK", "À faire", "Validé"
TABS = {"recette": "Recette", "actions": "Actions", "injections": "Injections", "pr": "PR", "synthese": "Synthèse", "regles": "Règles", "accompagnement": "Accompagnement"}


@pytest.fixture
def c():
    return TestClient(main.app, cookies={"jarvis_interface": "cockpit"})


def window(c, path):
    return c.get(f"{FICHE}/{path}", headers={"HX-Request": "true"}).text


def retour(n, status=TODO, days=None, **more):
    return RetourRecette(id=f"R-{n:02}", status=status, data_type="Vaccins", due=None if days is None else TODAY + timedelta(days=days), **more)


def with_retours(monkeypatch, *retours):
    d = replace(main.fiches.get_deployment("client-demo"), retours=list(retours))
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    return d


def test_ko_late_and_near_retours_come_first(monkeypatch):
    d = with_retours(monkeypatch, retour(1), retour(2, DONE, -9), retour(3, days=40), retour(4, days=6), retour(5, days=-1), retour(6, days=-8),
                     retour(7, KO), retour(8, KO, 3))
    order = [r.id for _, r in retours_by_urgency([d], TODAY)]
    assert order == ["R-08", "R-07", "R-06", "R-05", "R-04", "R-01", "R-03", "R-02"]  # sans urgence : l'ordre de Notion ; terminés à la fin


@pytest.mark.parametrize("tab, name", TABS.items())
def test_a_page_names_itself_and_leaves_the_client_to_the_menu(c, demo_today, tab, name):
    main_part = c.get(f"{FICHE}/{tab}").text.split("<main>", 1)[1].split("</main>", 1)[0]
    head = main_part.split('<div class="ck-head">', 1)[1].split("</h1>", 1)[0]
    assert f"<h1>{name}" in head and "Client Démo" not in main_part.split("ck-head-end", 1)[0]
    assert "Vue cockpit" not in main_part and 'class="tabs"' not in main_part and "J-25" not in main_part
    assert "/actions/rafraichir/client-demo" in main_part


def test_the_automatic_sync_stays_one_click_away(c, monkeypatch):
    d = replace(main.fiches.get_deployment("client-demo"), configured=True)
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    assert "/clients/client-demo/synchro-auto" in c.get(f"{FICHE}/recette").text.split("<main>", 1)[1]


def test_the_old_interface_keeps_its_tabs_and_cards(demo_today):
    page = TestClient(main.app).get(f"{FICHE}/recette").text
    assert 'class="tabs"' in page and 'class="retour ' in page and "ck-strip" not in page


def test_recette_strips_can_be_filtered_and_open_their_ticket(c, demo_today):
    page = c.get(f"{FICHE}/recette").text
    strips = re.findall(r'<article id="(R-\d+)" class="ck-strip[^"]*"([^>]*)>', page)
    assert len(strips) == len(main.fiches.get_deployment("client-demo").retours) and all("data-ticket-card" in tag for _, tag in strips)
    assert re.search(r'<div class="ck-filters" data-filter-bar[^>]*>.*?</div>\s*</div>\s*<div class="ck-strips" data-filterable', page, re.S)  # la barre juste avant sa liste : filters.js la remplit
    assert 'data-filter-set="groupe=ko"' in page and 'data-sort-default="urgence"' in page
    assert 'class="kb-card"' in c.get(f"{FICHE}/recette?vue=kanban").text


def test_a_retour_offers_what_its_agent_waits_for(c, demo_today, monkeypatch):
    with_retours(monkeypatch, retour(1), retour(2), retour(3), retour(4, DONE))
    run = lambda i, status, ref: AgentRun(id=i, slug="client-demo", client="Client Démo", subject=f"retour {ref}", branch="", prompt="",
                                          started_at=datetime.now(), status=status)
    monkeypatch.setattr(main.claude, "runs", [run(7, "en cours", "R-02"), run(8, "question en attente", "R-01"), run(9, "arrêté", "R-03"), run(5, "question en attente", "R-04")])
    rows = {ref: body for ref, body in re.findall(r'<article id="(R-\d+)"(.*?)</article>', c.get(f"{FICHE}/recette").text, re.S)}
    assert 'href="/agents/8#repondre">Répondre à #8' in rows["R-01"] and 'href="/agents/7">Suivre #7' in rows["R-02"]
    assert "?agent=1" in rows["R-03"] and "Lancer un agent" in rows["R-03"] and "ck-do\"></div>" in rows["R-04"]
    ticket = window(c, "ticket/retour/R-01")
    assert ticket.count("Lancer un agent") == 1 and 'class="btn-primary" href="/agents/8#repondre"' in ticket
    assert "Lancer un agent" not in window(c, "ticket/retour/R-04")


def test_a_ticket_window_hides_what_is_empty(c, demo_today, monkeypatch):
    with_retours(monkeypatch, retour(1))
    ticket = window(c, "ticket/retour/R-01")
    assert "Sans responsable" in ticket and "—" not in ticket
    assert not [label for label in ("Ressource", "Type de retour", "Historique", "Agents", "Créé le", "Déploiement") if label in ticket]


def test_a_window_opened_from_another_client_names_its_own(c, demo_today):
    c.cookies.set(main.CLIENT_COOKIE, "client-demo")
    assert "Client Démo" not in window(c, "ticket/retour/R-02").split("tk-do")[0]
    c.cookies.set(main.CLIENT_COOKIE, "client-exemple")
    assert f'<a href="{FICHE}/recette">Client Démo</a>' in window(c, "ticket/retour/R-02")


def test_the_window_walks_through_the_list_it_comes_from():
    script = (main.HERE / "static" / "drawer.js").read_text(encoding="utf-8")
    assert "a.checkVisibility()" in script  # ni les lignes masquées par un filtre, ni celles d'un bloc replié ne comptent
    assert 'link.closest(".ck-next")' in script  # le cockpit : toutes ses sections à la suite
    assert '{ ArrowLeft: -1, ArrowRight: 1 }[e.key]' in script and 'closest("input, textarea, select, [contenteditable]")' in script


def test_every_resource_strip_opens_its_card(c, demo_today):
    links = set(re.findall(r'<a data-ticket href="([^"]+/carte/ressource/[^"]+)"', c.get(f"{FICHE}/injections").text))
    assert links and all("<article" in c.get(url, headers={"HX-Request": "true"}).text for url in links)


def test_the_state_report_says_first_what_blocks(demo_today):
    page = TestClient(main.app).get(f"{FICHE}/rapport/etat-des-lieux").text
    titles = [t.strip() for t in re.findall(r"<h2>([^<]+)", page)]
    assert titles.index("Où ça coince") < titles.index("Jalons") < titles.index("À venir") < titles.index("Injections") < titles.index("Runs de DAG")
