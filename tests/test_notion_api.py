"""Synchro directe par l'API Notion, contre un faux Notion (httpx.MockTransport) : aucun appel réseau, aucun jeton réel."""

import json
import re
from pathlib import Path

import httpx
import pytest

from jarvis.sources import notion_api
from jarvis.sources.notion_api import NotionClient, refresh
from jarvis.sources.fiches import parse_deployment
from jarvis.sync_notion import SyncError, plan_client

ROOT = Path(__file__).resolve().parents[1]
PAGE = "0123456789abcdef0123456789abcdef"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
CARD = "c" * 32  # dashboard d'intégration du client
CARD_UUID = f"{CARD[:8]}-{CARD[8:12]}-{CARD[12:16]}-{CARD[16:20]}-{CARD[20:]}"


def prop(pid, kind, v):
    return {"id": pid, "type": kind, kind: v}


SCHEMAS = {
    notion_api.CLIENTS_DS: {"Nom": ("t", "title"), "Date de Kick-off": ("k", "date"), "Date réception des données": ("r", "date"),
                            "Date recette 1": ("r1", "date"), "Date recette 2": ("r2", "date"), "Date recette 3": ("r3", "date"),
                            "Date du Freeze": ("f", "date"), "Date formation": ("fo", "date"), "Date déploiement": ("d", "date"),
                            "Date déploiement Lot 2": ("d2", "date")},
    notion_api.ACTIONS_DS: {"Intitulé": ("ti", "title"), "Statut": ("st", "status"), "Statut intégration - Injections": ("si", "select"),
                            "Deadline": ("dl", "date"), "Point de vigilance": ("pv", "checkbox"), "Événement": ("ev", "checkbox"),
                            "Client": ("cl", "relation"), "Actions à mener (manuel)": ("am", "multi_select"),
                            "Actions à mener - Bible": ("ab", "rollup"), "Ressources liées - Manuel": ("rm", "relation"),
                            "Ressources liées - Bible": ("rb", "rollup"), "Type de retour - inté": ("tr", "select"),
                            "Parent item": ("pa", "relation"), "Responsable": ("re", "people"), "Jalon bible lié": ("jb", "rollup")},
    notion_api.RESOURCES_DS: {"Integration name": ("rn", "title")},
    notion_api.JALONS_DS: {"Nom du sprint": ("jn", "title")},
    notion_api.RECETTE_DS: {"Statut": ("rs", "status"), "Type de données": ("rt", "rich_text"), "Logiciel": ("rl", "select"),
                            "Deadline": ("rd", "date"), "🏕️ Clients en déploiement": ("rc", "relation"), "Client": ("rcl", "select"),
                            "Commentaire client (NE PAS MODIFIER)": ("cc", "rich_text"), "Ligne du cahier de recette": ("rtitle", "title"),
                            "Type de retour": ("tr", "select"), "Exemple Salarié / adhérents (NE PAS MODIFIER)": ("ex", "rich_text"),
                            "Analyse padoa": ("an", "rich_text"), "Solutions possibles": ("so", "rich_text"),
                            "Discussion INTE/OPS": ("di", "rich_text"), "Échanges / Suivi Déploiement-Inté": ("ec", "rich_text"),
                            "Raison d'abandon": ("ra", "rich_text"), "Responsable": ("re", "people")},
    notion_api.REGLES_DS: {"Intitulé de la règle": ("gi", "title"), "Type de règle": ("gt", "select"),
                           "Application de la règle": ("ga", "select"), "Statut de la règle": ("gs", "status"),
                           "Clients padoa ayant la règle": ("gc", "relation")},
}


def actions_pages(n):
    return [{"id": f"{i:032x}", "url": f"https://www.notion.so/Carte-{i}-{i:032x}", "created_time": "2026-10-01T08:00:00.000Z",
             "last_edited_time": "2026-11-05T10:00:00.000Z",
             "properties": {"Intitulé": prop("ti", "title", [{"plain_text": f"Carte {i}"}]), "Statut": prop("st", "status", {"name": "En cours" if i == 3 else "À faire"}),
                            "Statut intégration - Injections": prop("si", "select", {"name": "KO" if i == 0 else "A faire"}),
                            "Deadline": prop("dl", "date", {"start": "2026-11-20"}), "Point de vigilance": prop("pv", "checkbox", i == 1),
                            "Événement": prop("ev", "checkbox", False),
                            # la carte 2 est un retour inté ↔ delivery créé depuis la carte 1, pris par une personne
                            "Type de retour - inté": prop("tr", "select", {"name": "Retour CDP"} if i == 2 else None),
                            "Parent item": prop("pa", "relation", [{"id": f"{1:032x}"}] if i == 2 else []),
                            "Responsable": prop("re", "people", [{"id": "u-alex"}] if i == 2 else []),
                            # une carte sur trois est une injection par le champ manuel, une sur trois par la carte Bible
                            "Actions à mener (manuel)": prop("am", "multi_select", [{"name": "INTE Injection"}] if i % 3 == 0 else [{"name": "OPS Paramétrage"}]),
                            "Actions à mener - Bible": prop("ab", "rollup", {"type": "array", "array": [prop("x", "multi_select", [{"name": "INTE Injection" if i % 3 == 1 else "INTE Requête"}])]}),
                            # ressource liée sur la carte (i pair), sinon via la carte Bible
                            "Ressources liées - Manuel": prop("rm", "relation", [{"id": "f" * 32}] if i % 2 == 0 else []),
                            "Ressources liées - Bible": prop("rb", "rollup", {"type": "array", "array": [prop("y", "relation", [{"id": "e" * 32}])]}),
                            # jalon de la carte Bible : aucun (i multiple de 3), un seul, ou deux pour la carte 4 (le plus petit numéro gagne)
                            "Jalon bible lié": prop("jb", "rollup", {"type": "array", "array": [prop("z", "relation", [] if i % 3 == 0 else [{"id": "c" * 32}] + ([{"id": "d" * 32}] if i == 4 else []))]})}}
            for i in range(n)]


RECETTE_PAGES = [
    {"id": "a" * 32, "url": "https://www.notion.so/Titre-avec-une-donnee-de-sante-" + "a" * 32, "created_time": "2026-10-02T08:00:00.000Z",
     "last_edited_time": "2026-11-05T09:00:00.000Z", "icon": {"emoji": "🩺"},
     "properties": {"Statut": prop("rs", "status", {"name": "OPS - Vérifié en SNAP"}), "Type de données": prop("rt", "rich_text", [{"plain_text": "AMT"}]),
                    "Logiciel": prop("rl", "select", {"name": "Pulse"}), "Deadline": prop("rd", "date", None),
                    "Commentaire client (NE PAS MODIFIER)": prop("cc", "rich_text", [{"plain_text": "Le commentaire du client"}]),
                    # renvoyé par erreur malgré filter_properties : doit être ignoré
                    "Raison d'abandon": prop("ra", "rich_text", [{"plain_text": "colonne non demandée"}])}},
    {"id": "b" * 32, "url": "https://www.notion.so/" + "b" * 32, "created_time": "2026-10-03T08:00:00.000Z", "last_edited_time": "2026-11-05T09:30:00.000Z",
     "properties": {"Statut": prop("rs", "status", {"name": "texte libre saisi à la main"}),
                    "Type de données": prop("rt", "rich_text", [{"plain_text": "x" * 41}]), "Logiciel": prop("rl", "select", None),
                    "Deadline": prop("rd", "date", {"start": "2026-11-10"})}},
]


class FakeNotion:
    def __init__(self, n_actions=150):
        self.requests: list[httpx.Request] = []
        self.actions = actions_pages(n_actions)
        self.card_icon = {"type": "emoji", "emoji": "🦖"}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "images.test":  # hébergeur de l'image d'icône (S3 de Notion ou site externe)
            kind, body = {"/logo.png": ("image/png", PNG), "/geant.png": ("image/png", b"x" * (notion_api.ICON_MAX + 1)),
                          "/page.html": ("text/html", b"<script>")}.get(request.url.path, ("text/plain", b""))
            return httpx.Response(200, headers={"content-type": kind}, content=body)
        path = request.url.path.removeprefix("/v1")
        if m := re.fullmatch(r"/data_sources/([0-9a-f-]+)", path):
            props = {name: {"id": i, "type": t, "name": name} for name, (i, t) in SCHEMAS[m.group(1)].items()}
            return httpx.Response(200, json={"properties": props})
        if path == f"/pages/{CARD_UUID}":  # dashboard d'intégration : seule l'icône compte
            return httpx.Response(200, json={"id": CARD, "icon": self.card_icon, "properties": {}})
        if path.startswith("/pages/"):
            return httpx.Response(200, json={"id": PAGE, "icon": {"type": "emoji", "emoji": "🚀"}, "properties": {
                "Nom": prop("t", "title", [{"plain_text": "Acme"}]), "Date de Kick-off": prop("k", "date", {"start": "2026-04-16"}),
                "Date déploiement": prop("d", "date", {"start": "2026-11-17"}), "Date du Freeze": prop("f", "date", None)}})
        if m := re.fullmatch(r"/data_sources/([0-9a-f-]+)/query", path):
            ds, body = m.group(1), json.loads(request.content)
            resources = [{"id": "f" * 32, "properties": {"Integration name": prop("rn", "title", [{"plain_text": "firm"}])}},
                         {"id": "e" * 32, "properties": {"Integration name": prop("rn", "title", [{"plain_text": "visit_histo"}])}}]
            jalons = [{"id": "c" * 32, "properties": {"Nom du sprint": prop("jn", "title", [{"plain_text": "Jalon 12 : Prépa recette"}])}},
                      {"id": "d" * 32, "properties": {"Nom du sprint": prop("jn", "title", [{"plain_text": "Jalon 2 : Salariés"}])}}]
            pages = {notion_api.ACTIONS_DS: self.actions, notion_api.RECETTE_DS: RECETTE_PAGES, notion_api.RESOURCES_DS: resources,
                     notion_api.JALONS_DS: jalons}.get(ds, [])
            start = int(body.get("start_cursor") or 0)
            chunk = pages[start:start + 100]
            more = start + 100 < len(pages)
            return httpx.Response(200, json={"results": chunk, "has_more": more, "next_cursor": str(start + 100) if more else None})
        return httpx.Response(404, json={})


@pytest.fixture
def root(tmp_path):
    (tmp_path / "config" / "clients").mkdir(parents=True)
    (tmp_path / "config" / "clients" / "acme.yaml").write_text(
        f"slug: acme\nclient: Acme\nsoftware: Pulse\npage_id: {PAGE}\nnotion_url: https://app.notion.com/p/padoa/Dashboard-Acme-{CARD}\nrecette_clients: [acme_pulse, acme-uegar]\n")
    return tmp_path


def client_for(fake):
    return NotionClient("jeton-de-test", transport=httpx.MockTransport(fake), pause=0)


def test_refresh_writes_the_fiche_from_notion(root):
    fake = FakeNotion()
    result = refresh("acme", client_for(fake), root)
    assert result["cartes"] == 150 and result["retours"] == 2 and result["mode"] == "api"  # 2 pages d'actions lues
    d = parse_deployment(root / "data" / "deploiements" / "acme.md")
    assert sum(a.injection for a in d.actions) == 100  # i % 3 in (0, 1) sur 150 cartes
    assert d.injection_counts == {"En cours": 1, "À faire": 99}  # par « Statut » ; le « KO » de la colonne d'injection ne compte pas
    assert {a.title: a.resources for a in d.actions}["Carte 0"] == ["firm"] and {a.title: a.resources for a in d.actions}["Carte 1"] == ["visit_histo"]
    assert len(d.vigilance) == 1 and str(d.go_live) == "2026-11-17"
    assert [(x.title, x.retour_type, x.parent_ref) for x in d.exchanges] == [("Carte 2", "Retour CDP", "000001")]  # son ticket : la page liée
    milestones = {a.title: a.milestone for a in d.actions}  # le jalon de la carte Bible ; de deux, celui du plus petit numéro
    assert (milestones["Carte 0"], milestones["Carte 1"], milestones["Carte 4"]) == ("", "Jalon 12 : Prépa recette", "Jalon 2 : Salariés")


@pytest.mark.parametrize(("icon", "emoji"), [
    ({"type": "emoji", "emoji": "🦖"}, "🦖"),                                  # emoji du dashboard, pas le 🚀 de la page de déploiement
    (None, ""),                                                                # fiche sans icône
    ({"type": "external", "external": {"url": "https://exemple.test/logo.png"}}, ""),  # image : pas un emoji
])
def test_the_client_emoji_comes_from_the_integration_dashboard(root, icon, emoji):
    fake = FakeNotion()
    fake.card_icon = icon
    refresh("acme", client_for(fake), root)
    assert parse_deployment(root / "data" / "deploiements" / "acme.md").emoji == emoji
    card = [r for r in fake.requests if r.url.path.endswith(CARD_UUID)]
    assert card and all(r.url.params.get_list("filter_properties[]") == ["title"] for r in card)  # aucune propriété du dashboard lue


def test_an_unshared_dashboard_leaves_no_emoji_but_the_sync_goes_on(root):
    def unshared(request):
        return httpx.Response(404, json={}) if request.url.path.endswith(CARD_UUID) else FakeNotion()(request)
    assert refresh("acme", client_for(unshared), root)["cartes"] == 150
    assert parse_deployment(root / "data" / "deploiements" / "acme.md").emoji == ""


def image(name):
    return {"type": "file", "file": {"url": f"https://images.test/{name}?X-Amz-Signature=signe", "expiry_time": "2026-11-12T17:00:00Z"}}


def test_an_image_icon_is_downloaded_without_the_notion_token_and_served(root, monkeypatch):
    fake = FakeNotion()
    fake.card_icon = image("logo.png")
    refresh("acme", client_for(fake), root)
    d = parse_deployment(root / "data" / "deploiements" / "acme.md")
    assert (d.emoji, d.icone) == ("", "icone.png")
    assert (root / "data" / "notion" / "acme" / "icone.png").read_bytes() == PNG
    download = [r for r in fake.requests if r.url.host == "images.test"]
    assert download and "authorization" not in download[0].headers  # le jeton Notion reste chez Notion
    assert "Signature" not in (root / "data" / "deploiements" / "acme.md").read_text()  # l'adresse signée n'est pas gardée

    from fastapi.testclient import TestClient
    from jarvis import main
    from jarvis.sources.fiches import FicheSource
    monkeypatch.setattr(main, "fiches", FicheSource(root / "data" / "deploiements"))
    r = TestClient(main.app).get("/icones/acme")
    assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png"
    assert TestClient(main.app).get("/icones/inconnu").status_code == 404


@pytest.mark.parametrize("name", ["geant.png", "page.html"])
def test_a_too_big_or_non_image_icon_is_refused(root, name):
    fake = FakeNotion()
    fake.card_icon = image(name)
    refresh("acme", client_for(fake), root)
    assert parse_deployment(root / "data" / "deploiements" / "acme.md").icone == ""
    assert not list((root / "data" / "notion" / "acme").glob("icone.*"))


def test_an_emoji_replaces_an_old_image(root):
    fake = FakeNotion()
    fake.card_icon = image("logo.png")
    refresh("acme", client_for(fake), root)
    fake.card_icon = {"type": "emoji", "emoji": "🦖"}
    refresh("acme", client_for(fake), root)
    d = parse_deployment(root / "data" / "deploiements" / "acme.md")
    assert (d.emoji, d.icone) == ("🦖", "")
    assert not list((root / "data" / "notion" / "acme").glob("icone.*"))


def test_no_dashboard_no_emoji_and_no_extra_call(root):
    cfg = root / "config" / "clients" / "acme.yaml"
    cfg.write_text("\n".join(l for l in cfg.read_text().splitlines() if not l.startswith("notion_url")) + "\n")
    fake = FakeNotion()
    refresh("acme", client_for(fake), root)
    assert parse_deployment(root / "data" / "deploiements" / "acme.md").emoji == ""
    assert not [r for r in fake.requests if r.url.path.endswith(CARD_UUID)]


def test_recette_asks_only_the_listed_properties(root):
    fake = FakeNotion()
    refresh("acme", client_for(fake), root)
    recette_queries = [r for r in fake.requests if r.url.path.endswith(f"{notion_api.RECETTE_DS}/query")]
    asked = set(recette_queries[0].url.params.get_list("filter_properties[]"))
    assert asked == {"rs", "rt", "rl", "re", "rd", "rtitle", "tr", "cc", "ex", "an", "so", "di", "ec"}  # responsable oui, raison d'abandon non
    assert not any("/blocks" in r.url.path for r in fake.requests)  # corps des pages jamais lu
    body = json.loads(recette_queries[0].content)
    assert {"property": "Client", "select": {"equals": "acme-uegar"}} in body["filter"]["or"]


def test_recette_content_goes_to_the_local_file_only(root):
    refresh("acme", client_for(FakeNotion()), root)
    raw_dir = root / "data" / "notion" / "acme"
    assert json.loads((raw_dir / "contenu-recette.json").read_text())["https://app.notion.com/" + "a" * 32] == {"commentaire_client": "Le commentaire du client"}
    versioned = "".join(p.read_text() for p in root.rglob("*") if p.is_file() and p.name != "contenu-recette.json")
    assert "Le commentaire du client" not in versioned and "colonne non demandée" not in versioned
    assert "donnee-de-sante" not in versioned and "🩺" not in versioned
    cache = json.loads((root / "data" / "notion" / "acme" / "cache-recette.json").read_text())
    rows = sorted(cache.values(), key=lambda r: r["cree_le"])
    assert rows[0]["url"] == "https://app.notion.com/" + "a" * 32  # adresse reconstruite sans le titre
    assert rows[1]["statut"] == "Autre" and rows[1]["type_donnees"] == "Autre"
    assert set(rows[0]) <= {"url", "statut", "type_donnees", "logiciel", "responsables", "deadline", "cree_le", "modifie"}
    assert (root / "data" / "recette-pages.txt").read_text().split() == ["a" * 32, "b" * 32]


def test_routine_after_a_direct_refresh_reads_only_what_changed(root):
    refresh("acme", client_for(FakeNotion()), root)
    raw = root / "data" / "notion" / "acme"
    cache = json.loads((raw / "cache-actions.json").read_text())
    n = len(cache)
    last = max(r["modifie"] for r in cache.values() if r.get("modifie"))
    p = plan_client("acme", {"actions": f"{n}|{last}", "recette": "0|"}, root)
    assert ("actions", "actions", []) not in p["requetes"]  # colonnes et date de relecture notées par le rafraîchissement


def test_missing_property_or_access_stops_before_writing(root):
    def no_access(request):
        return httpx.Response(404, json={}) if "/query" in request.url.path else FakeNotion()(request)
    with pytest.raises(SyncError, match="partagée avec l'intégration"):
        refresh("acme", client_for(no_access), root)
    assert not (root / "data" / "deploiements" / "acme.md").exists()


def test_milestones_that_do_not_answer_stop_the_sync_and_keep_the_fiche(root):
    fake, fiche = FakeNotion(5), root / "data" / "deploiements" / "acme.md"
    refresh("acme", client_for(fake), root)
    before = fiche.read_text(encoding="utf-8")
    assert "Jalon 12 : Prépa recette" in before

    def milestones(status):
        return lambda request: httpx.Response(status, json={}) if notion_api.JALONS_DS in request.url.path else fake(request)
    with pytest.raises(SyncError, match="indisponible"):  # en panne : ses jalons ne sont pas effacés
        refresh("acme", client_for(milestones(503)), root)
    assert fiche.read_text(encoding="utf-8") == before
    for status in (403, 404):  # base non partagée avec l'intégration : le reste de la fiche se lit quand même
        refresh("acme", client_for(milestones(status)), root)
        assert "Jalon 12" not in fiche.read_text(encoding="utf-8")


def test_both_ways_of_reading_the_actions_give_the_same_columns():
    aliases = lambda name: set(re.findall(r"\bAS ([a-z_]+),?$", (ROOT / "sync" / "requetes" / name).read_text(), re.M))
    by_sql = aliases("actions.sql")
    assert by_sql == aliases("actions-delta.sql")
    direct = {key for key in notion_api.ACTIONS_PROPERTIES if not key.endswith(("_manuel", "_bible"))}  # ces quatre-là donnent ressources et types
    assert direct <= by_sql and {"type_retour_inte", "parent", "responsables"} <= direct
    assert "jalon" in by_sql and "jalons_bible" in notion_api.ACTIONS_PROPERTIES  # le jalon : par la carte Bible, des deux côtés


def test_recette_statuses_match_the_sql_allowlist():
    sql = (ROOT / "sync" / "requetes" / "recette.sql").read_text()
    listed = re.search(r'"Statut" IN \((.*?)\) THEN', sql, re.S).group(1)
    statuts = tuple(v.replace("''", "'") for v in re.findall(r"'((?:[^']|'')*)'", listed))
    assert statuts == notion_api.RECETTE_STATUTS


def test_token_comes_from_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    assert notion_api.load_token(tmp_path) is None
    (tmp_path / ".env").write_text('NOTION_TOKEN="ntn_test"\n')
    assert notion_api.load_token(tmp_path) == "ntn_test"
    (tmp_path / ".env").write_text("NOTION_TOKEN='ntn_\"x'  # jeton\n", encoding="utf-8")  # lu comme la page Réglages l'a écrit
    assert notion_api.load_token(tmp_path) == 'ntn_"x'


def test_people_column_keeps_notion_ids():
    assert notion_api.value({"type": "people", "people": [{"id": "u-1", "name": "X"}, {"id": "u-2"}]}) == '["user://u-1", "user://u-2"]'
    assert notion_api.value({"type": "people", "people": []}) is None


def test_a_deleted_notion_user_is_noted_and_not_asked_again(tmp_path):
    """GET /v1/users/<id> en 404 (compte supprimé) : l'identifiant est noté introuvable, pas redemandé à chaque synchro."""
    from jarvis.sync_notion import unknown_users
    cache = tmp_path / "data" / "notion" / "acme" / "cache-recette.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"u": {"url": "u", "responsables": '["user://a-1"]'}}))
    assert unknown_users(tmp_path) == ["a-1"]
    NotionClient("jeton-de-test", transport=httpx.MockTransport(lambda request: httpx.Response(404, json={})), pause=0).name_users(tmp_path)
    assert unknown_users(tmp_path) == []


def test_a_direct_refresh_after_the_routine_raises_no_false_vigilance_alert(root):
    """Cache laissé par la routine (case cochée : « __YES__ »), puis rafraîchissement par l'API (True) : la carte n'a pas
    changé, donc ni changement compté ni notification urgente « point de vigilance levé »."""
    refresh("acme", client_for(FakeNotion(3)), root)
    cache_file = root / "data" / "notion" / "acme" / "cache-actions.json"
    cache = json.loads(cache_file.read_text())
    for row in cache.values():
        row["vigilance"], row["evenement"] = ("__YES__" if row["vigilance"] else "__NO__"), "__NO__"
    cache_file.write_text(json.dumps(cache))
    notes = root / "data" / "notifications.json"
    notes.unlink(missing_ok=True)
    assert refresh("acme", client_for(FakeNotion(3)), root)["changements"] == 0
    assert not notes.is_file()


def test_resources_of_every_linked_bible_card_are_kept(root):
    fake = FakeNotion(2)
    fake.actions[1]["properties"]["Ressources liées - Bible"] = prop("rb", "rollup", {"type": "array", "array": [
        prop("y", "relation", [{"id": "e" * 32}]), prop("y", "relation", [{"id": "f" * 32}])]})
    refresh("acme", client_for(fake), root)
    cards = {a.title: a.resources for a in parse_deployment(root / "data" / "deploiements" / "acme.md").actions}
    assert cards["Carte 1"] == ["firm", "visit_histo"]


def test_a_direct_refresh_counts_as_a_check(root):
    """La synchro automatique repart de la dernière vérification : une synchro faite à la main la repousse."""
    from datetime import datetime, timedelta
    from jarvis.sync_notion import next_check
    refresh("acme", client_for(FakeNotion(1)), root)
    assert next_check(60, ["acme"], root) > datetime.now() + timedelta(minutes=50)


def test_a_client_removed_or_moved_during_the_read_is_not_written(root):
    config = root / "config" / "clients" / "acme.yaml"
    text = config.read_text()

    def changing(change):
        fake = FakeNotion(1)

        def answer(request):
            if request.url.path.endswith(f"{notion_api.REGLES_DS}/query"):  # la dernière base lue
                change()
            return fake(request)
        return answer
    for change, why in ((config.unlink, "n'est plus suivi"), (lambda: config.write_text(text.replace(PAGE, "9" * 32)), "a changé pendant la synchro")):
        config.write_text(text)
        with pytest.raises(SyncError, match=why):
            refresh("acme", client_for(changing(change)), root)
        assert not (root / "data" / "deploiements" / "acme.md").exists()


def test_a_dashboard_that_does_not_answer_keeps_the_icon(root):
    fake = FakeNotion(1)
    fake.card_icon = image("logo.png")
    refresh("acme", client_for(fake), root)

    def down(request):
        return httpx.Response(503) if request.url.path.endswith(CARD_UUID) else fake(request)
    refresh("acme", client_for(down), root)
    assert parse_deployment(root / "data" / "deploiements" / "acme.md").icone == "icone.png"
    assert (root / "data" / "notion" / "acme" / "icone.png").read_bytes() == PNG


def test_the_icon_read_by_the_directory_is_updated_never_taken_for_an_image(root):
    """icone.json (icône lue par l'annuaire) est à côté des images : l'effacer la ferait relire par Claude à chaque synchro."""
    saved = root / "data" / "notion" / "acme" / "icone.json"
    saved.parent.mkdir(parents=True)
    saved.write_text('{"emoji": "🐢", "icone": ""}', encoding="utf-8")
    fake = FakeNotion(1)
    refresh("acme", client_for(fake), root)
    assert json.loads(saved.read_text(encoding="utf-8")) == {"emoji": "🦖", "icone": ""}
    fake.card_icon = image("geant.png")  # refusée : pas d'image, et surtout pas « icone.json »
    refresh("acme", client_for(fake), root)
    assert parse_deployment(root / "data" / "deploiements" / "acme.md").icone == ""


def test_a_network_failure_on_names_does_not_fail_a_written_sync(root):
    fake = FakeNotion(3)

    def cut(request):
        if "/users/" in request.url.path:
            raise httpx.ConnectTimeout("délai dépassé")
        return fake(request)
    assert refresh("acme", client_for(cut), root)["cartes"] == 3
    assert (root / "data" / "notion" / "acme" / "etat-synchro.json").is_file()


def test_a_renamed_filter_property_is_named_in_the_error(root):
    fake = FakeNotion(1)

    def renamed(request):
        response = fake(request)
        if request.url.path.endswith(f"/data_sources/{notion_api.ACTIONS_DS}"):
            props = response.json()["properties"]
            return httpx.Response(200, json={"properties": {k: v for k, v in props.items() if k != "Client"}})
        return response
    with pytest.raises(SyncError, match="Propriétés absentes de la base .*Client"):
        refresh("acme", client_for(renamed), root)
