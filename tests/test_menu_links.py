"""Barre des liens du client et menu de gauche du cockpit (_client_links.html, POST /clients/<client>/menu-liens)."""

import re
from dataclasses import replace
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape

from jarvis import client_config, main, rail
from jarvis.models import Action, Deployment, Link
from jarvis.search import Index

DRIVE, NOTION = "https://drive.google.com/drive/folders/a1", "https://app.notion.com/p/00000000000000000000000000000001"


@pytest.fixture
def saved(monkeypatch):
    """La configuration du client de démonstration, enregistrée en mémoire."""
    kept = {"cfg": client_config.ClientConfig(slug="client-demo", client="Client Démo", page_id="", notion_url=NOTION, stacks=[{"env": "prod", "label": "Production", "url": "https://exemple.fr/prod"}])}
    monkeypatch.setattr(main.client_config, "load", lambda slug: kept["cfg"] if slug == "client-demo" else None)
    monkeypatch.setattr(main.client_config, "save", lambda cfg, **_: kept.update(cfg=cfg))
    return kept


def post(*rows):
    data = {k: [row.get(k, "") for row in rows] for k in main.LINK_FIELDS}
    return TestClient(main.app, cookies={main.INTERFACE_COOKIE: "cockpit"}).post("/clients/client-demo/menu-liens", data=data)


def test_a_link_is_sorted_by_its_address(saved):
    answer = post({"role": "integration", "label": "Dashboard intégration", "url": NOTION}, {"label": "Dossier", "url": DRIVE},
                  {"label": "Formation", "url": NOTION[:-1] + "2"}, {"label": "Bac à sable", "url": "https://exemple.fr/essai"},
                  {"env": "prod", "kept": "Production", "label": "prod", "url": "https://exemple.fr/prod"}, {})
    cfg = saved["cfg"]
    assert answer.status_code == 200 and "showModal()\"" not in answer.text.split("<button")[0]
    assert cfg.notion_url == NOTION and cfg.notion_label == "" and cfg.drive == [{"label": "Dossier", "url": DRIVE}]
    assert [x["label"] for x in cfg.dashboards] == ["Formation"]
    assert cfg.stacks == [{"env": "", "label": "Bac à sable", "url": "https://exemple.fr/essai"}, {"env": "prod", "label": "Production", "url": "https://exemple.fr/prod"}]


def test_a_removed_link_goes_and_a_wrong_one_keeps_what_was_typed(saved):
    before = saved["cfg"]
    answer = post({"label": "Sans adresse", "url": ""}, {"label": "Dossier", "url": DRIVE})
    assert saved["cfg"] is before and "« Sans adresse » : il manque son adresse" in answer.text and 'value="Sans adresse"' in answer.text and DRIVE in answer.text
    assert "hx-on::load" in answer.text  # la fenêtre se rouvre
    post({"label": "Dossier", "url": DRIVE})
    assert saved["cfg"].notion_url == "" and saved["cfg"].stacks == [] and len(saved["cfg"].drive) == 1
    assert TestClient(main.app).post("/clients/inconnu/menu-liens", data={}).status_code == 404


def test_the_menu_keeps_few_pages_and_the_others_stay_open():
    c = TestClient(main.app, cookies={main.INTERFACE_COOKIE: "cockpit"})
    page = c.get("/deploiements/client-demo").text
    menu = " ".join(re.findall(r'<nav class="ck-nav".*?</nav>', page, re.S))
    assert re.findall(r"</svg><span>([^<]+)</span>", menu) == ["Cockpit", "Actions", "Injections", "DAGs", "PR", "Agents", "Échéances", "Clients"]
    for path in ("recette", "synthese", "regles", "accompagnement"):
        assert c.get(f"/deploiements/client-demo/{path}").status_code == 200


@pytest.mark.parametrize("key", ["client", *(page[0] for page in (*rail.CLIENT_PAGES, *rail.TEAM_PAGES))])
def test_each_icon_of_the_closed_menu_has_something_to_say(key):
    answer = TestClient(main.app).get(f"/menu/apercu/{key}?client=client-demo")
    assert answer.status_code == 200 and "<p>" in answer.text
    assert TestClient(main.app).get(f"/menu/apercu/{key}").status_code == 200  # sans client suivi


def test_the_peek_says_what_is_late_and_what_waits(monkeypatch):
    d = Deployment(slug="c", client="C", software="Preventiel", actions=[Action(title="Plus tard", due=date.today() + timedelta(days=9)), Action(title="Hier", due=date.today() - timedelta(days=1)), Action(title="Finie", status="Terminé")])
    lead, rows = main._menu_peek("actions", d, [d])
    assert lead == "2 actions ouvertes, 1 en retard" and [r[0] for r in rows] == ["Hier", "Plus tard"]
    assert main._menu_peek("dags", d, [d])[0] == "Rien ne tourne" and main._menu_peek("inconnu", d, [d]) == ("", [])


def test_links_are_one_click_away_on_every_page_and_in_the_search():
    c = TestClient(main.app, cookies={main.INTERFACE_COOKIE: "cockpit"})
    d = main.fiches.get_deployment("client-demo")
    wanted = main._all_links(d)
    assert wanted
    for path in ("/deploiements/client-demo", "/agents", "/deadlines"):
        page = c.get(path).text
        bar = page[page.index('<nav class="ck-lnk"'):page.index("<main>")]
        assert all(f'href="{escape(url)}"' in bar for _, url in wanted), path  # avant le contenu, sans rien ouvrir
    found = c.get("/palette", params={"q": f"{d.client} {wanted[0][0]}"}).text
    assert 'data-pal-kind="lien"' in found and 'target="_blank"' in found
    assert 'id="ck-lnk"' not in TestClient(main.app, cookies={main.INTERFACE_COOKIE: "classique"}).get("/deploiements/client-demo/synthese").text


def test_a_refused_entry_does_not_replace_what_is_saved(saved):
    page = post({"label": "Sans adresse", "url": ""}).text
    kept = page.split("<template data-saved>", 1)[1].split("</template>", 1)[0]
    assert "Sans adresse" in page and "Sans adresse" not in kept  # « Annuler » repart de là


def test_a_badly_written_address_does_not_break_the_search_and_a_page_comes_before_a_link():
    d = Deployment(slug="acme", client="Acme", software="Preventiel")
    links = lambda d: [("recette", "https://[stack].exemple/x"), ("Dossier", DRIVE)]
    index = Index([d], [], date.today(), [], [("recette", "Recette")], lambda *a: "", links)
    first = index.search("acme recette").groups
    assert [label for label, _, _ in first][:2] == ["Pages", "Liens"]


def test_an_archived_client_keeps_its_links_and_one_without_dates_its_progress(monkeypatch):
    c = TestClient(main.app, cookies={main.INTERFACE_COOKIE: "cockpit"})
    d = replace(main.fiches.get_deployment("client-demo"), drive=[Link("Dossier", DRIVE)], milestones={})
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    assert f"<b>{d.progress} %</b> intégré" in c.get("/deploiements/client-demo").text
    d = replace(d, archived=True)
    menu = c.get("/deploiements/client-demo").text.split('<header class="ck-rail"', 1)[1].split("</header>", 1)[0]
    assert DRIVE in menu
