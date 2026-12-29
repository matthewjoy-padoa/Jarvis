"""Configuration des clients par l'utilisateur : formulaire, fichier yaml local, requêtes générées, retrait sans perte."""

import pytest
import yaml
from fastapi.testclient import TestClient

from jarvis import client_config, main
from jarvis.client_config import ClientConfig, ConfigError, from_form, parse_stacks, slugify

PAGE = "0123456789abcdef0123456789abcdef"


def test_slugify():
    assert slugify("Acme Santé au Travail") == "acme-sante-au-travail"


def test_from_form_reads_ids_lists_and_stacks():
    cfg = from_form({"client": "Acme", "page_id": f"https://app.notion.com/p/padoa/Deploiement-Acme-{PAGE}",
                     "recette_clients": "acme_pulse, acme-uegar", "orchestrator": "acme-uegar\nacme-pulse",
                     "stacks": "prod | Production | https://acme.padoa.fr\nhttps://acme-recette.padoa.fr"})
    assert (cfg.slug, cfg.page_id) == ("acme", PAGE)
    assert cfg.recette_clients == ["acme_pulse", "acme-uegar"] and cfg.orchestrator == ["acme-uegar", "acme-pulse"]
    assert cfg.stacks == [{"env": "prod", "label": "Production", "url": "https://acme.padoa.fr"},
                          {"env": "", "label": "acme-recette.padoa.fr", "url": "https://acme-recette.padoa.fr"}]


@pytest.mark.parametrize(("form", "message"), [
    ({"page_id": PAGE}, "nom du client"),
    ({"client": "Acme", "page_id": "rien"}, "32 caractères"),
    ({"client": "Acme", "page_id": PAGE, "slug": "Pas Valide"}, "Identifiant invalide"),
    ({"client": "Acme", "page_id": PAGE, "stacks": "prod | Prod | acme.fr"}, "https://"),
])
def test_form_errors(form, message):
    with pytest.raises(ConfigError, match=message):
        from_form(form)


def test_save_writes_yaml_and_queries_and_refuses_duplicates(tmp_path):
    cfg = ClientConfig(slug="acme", client="Acme", page_id=PAGE, recette_clients=["acme_pulse"])
    path = client_config.save(cfg, tmp_path, new=True)
    data = yaml.safe_load(path.read_text())
    assert path == tmp_path / "config" / "clients" / "acme.yaml" and data["page_id"] == PAGE
    assert "acme_pulse" in (tmp_path / "data" / "notion" / "acme" / "requetes" / "recette.sql").read_text()
    with pytest.raises(ConfigError, match="existe déjà"):
        client_config.save(cfg, tmp_path, new=True)
    assert client_config.load("acme", tmp_path).stacks_text == ""


def test_retire_keeps_the_file(tmp_path):
    client_config.save(ClientConfig(slug="acme", client="Acme", page_id=PAGE), tmp_path, new=True)
    moved = client_config.retire("acme", tmp_path)
    assert moved.parent == tmp_path / "config" / "clients" / "retires" and moved.is_file()
    assert client_config.all_configs(tmp_path) == []


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(main.fiches, "clients_dir", tmp_path / "config" / "clients")  # lu au démarrage par l'app
    return TestClient(main.app)


def test_add_edit_and_retire_a_client_from_the_app(app, tmp_path):
    assert "Ajouter un client" in app.get("/clients/nouveau").text
    r = app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE, "software": "Pulse"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/deploiements/acme/synthese"  # sa fiche, synchro lancée
    assert (tmp_path / "config" / "clients" / "acme.yaml").is_file()
    clients_page = app.get("/clients").text
    assert "En attente de première synchro" in clients_page and "Acme" in clients_page
    edit = app.get("/clients/acme/configuration").text
    assert f'value="{PAGE}"' in edit and "readonly" in edit
    r = app.post("/clients/enregistrer", data={"existing_slug": "acme", "client": "Acme SST", "page_id": PAGE}, follow_redirects=False)
    assert r.status_code == 303 and client_config.load("acme").client == "Acme SST"
    assert r.headers["location"].startswith("/deploiements/acme") and "Acme SST : configuration enregistrée." in app.get(r.headers["location"]).text  # retour chez le client
    assert app.post("/clients/acme/retirer", follow_redirects=False).status_code == 303
    assert app.get("/clients/acme/configuration").status_code == 404


def test_form_shows_errors_and_keeps_values(app):
    r = app.post("/clients/enregistrer", data={"client": "Acme", "page_id": "pas un id"})
    assert "32 caractères" in r.text and 'value="Acme"' in r.text


def test_optional_settings_are_folded_when_adding_and_open_when_editing_or_after_an_error(app):
    """À l'ajout, seuls le nom, le logiciel, la fiche, le dashboard et les clés orchestrator sont visibles."""
    fold = '<details class="fold more-settings"'
    add = app.get("/clients/nouveau?client=absent").text
    folded = add.split(fold, 1)[1].split("</details>", 1)[0]
    assert add.count(fold) == 1 and folded.startswith(">")  # replié
    for name in ("slug", "status", "dashboards", "recette_clients", "stacks", "drive"):
        assert f'name="{name}"' in folded, name
    for name in ("client", "software", "page_id", "notion_url", "orchestrator"):
        assert f'name="{name}"' not in folded, name
    error = app.post("/clients/enregistrer", data={"client": "Acme", "slug": "Pas Valide", "page_id": PAGE}).text
    assert "Identifiant invalide" in error and f"{fold} open>" in error  # l'erreur porte sur un champ replié : on le montre
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE})
    assert f"{fold} open>" in app.get("/clients/acme/configuration").text


def test_retire_also_sets_the_fiche_aside(tmp_path):
    client_config.save(ClientConfig(slug="acme", client="Acme", page_id=PAGE), tmp_path, new=True)
    fiche = tmp_path / "data" / "deploiements" / "acme.md"
    fiche.parent.mkdir(parents=True)
    fiche.write_text("---\nclient: Acme\n---\n")
    client_config.retire("acme", tmp_path)
    assert not fiche.exists() and len(list((fiche.parent / "retires").glob("acme-*.md"))) == 1


def test_save_keeps_keys_added_by_hand(tmp_path):
    path = client_config.save(ClientConfig(slug="acme", client="Acme", page_id=PAGE), tmp_path, new=True)
    path.write_text(path.read_text() + "note: client multi-vagues\n")
    client_config.save(ClientConfig(slug="acme", client="Acme SST", page_id=PAGE), tmp_path)
    data = yaml.safe_load(path.read_text())
    assert data["client"] == "Acme SST" and data["note"] == "client multi-vagues"


def test_retire_confirmation_survives_an_apostrophe(app):
    app.post("/clients/enregistrer", data={"client": "L'AIST 22", "slug": "aist22", "page_id": PAGE})
    html = app.get("/clients/aist22/configuration").text
    assert 'confirm(&#34;Retirer L\\u0027AIST 22 du suivi' in html  # chaîne JSON : apostrophe encodée, JS valide


def test_page_id_of_a_titled_notion_url():
    from jarvis.sync_notion import _page_id
    assert _page_id("https://www.notion.so/Retour-Acme-" + PAGE) == PAGE and _page_id("https://example.com") == ""


def test_two_clients_cannot_share_a_notion_page(tmp_path):
    from jarvis.client_config import ClientConfig, save
    save(ClientConfig(slug="acme", client="Acme", page_id="a" * 32), tmp_path, new=True)
    with pytest.raises(ConfigError, match="déjà celle du client « Acme »"):
        save(ClientConfig(slug="acme2", client="Acme bis", page_id="a" * 32), tmp_path, new=True)


DRIVE = "https://drive.google.com/drive/folders/ID-FACTICE-DE-TEST"  # adresse inventée : aucun vrai lien Drive dans les tests
DOC = "https://docs.google.com/spreadsheets/d/ID-FACTICE-DE-TEST/edit"


def test_drive_links_are_read_from_the_form_and_kept_in_the_yaml(tmp_path):
    cfg = from_form({"client": "Acme", "page_id": PAGE, "drive": f"Dossier client | {DRIVE}\n{DOC}"})
    assert cfg.drive == [{"label": "Dossier client", "url": DRIVE}, {"label": "Drive", "url": DOC}]
    client_config.save(cfg, tmp_path, new=True)
    again = client_config.load("acme", tmp_path)
    assert again.drive == cfg.drive and again.drive_text == f"Dossier client | {DRIVE}\nDrive | {DOC}"


@pytest.mark.parametrize("line", ["Dossier | http://drive.google.com/x", "Dossier | https://evil.example/drive.google.com/x",
                                  "https://drive.google.com.evil.example/x"])
def test_only_google_drive_addresses_are_accepted(line):
    with pytest.raises(ConfigError, match="drive.google.com"):
        from_form({"client": "Acme", "page_id": PAGE, "drive": line})


def test_drive_links_are_shown_as_links_and_never_given_to_agents(app):
    from jarvis.models import Deployment, Link, RetourRecette
    from jarvis.sources.claude_runner import retour_prompt
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE, "drive": f"Dossier client | {DRIVE}"})
    fiche = app.get("/deploiements/acme/synthese").text
    assert f'href="{DRIVE}" target="_blank" rel="noopener noreferrer" data-tip="Drive · Dossier client ↗"' in fiche  # dans le dock
    assert fiche.split(f'href="{DRIVE}"')[1].split("</a>")[0].count('class="dock-logo"') == 1  # avec le logo Google Drive
    d = Deployment(slug="acme", client="Acme", software="Pulse", drive=[Link("Dossier client", DRIVE)])
    assert DRIVE not in retour_prompt(d, RetourRecette(id="0001AB", data_type="Adhérents", status="À faire"))


def test_the_form_has_a_drive_field(app):
    page = app.get("/clients/nouveau").text
    assert 'name="drive"' in page and "ne lit jamais leur contenu" in page


def test_without_drive_links_the_fiche_offers_to_add_them(app):
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE})
    fiche = app.get("/deploiements/acme/synthese").text
    assert 'data-tip="Ajouter un lien Drive"' in fiche and 'class="stacks"' not in fiche  # le dock, plus de rangée en doublon


def test_the_links_page_only_changes_the_links(app):
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE, "software": "Pulse", "orchestrator": "acme-pulse"})
    page = app.get("/clients/acme/liens?vers=/deadlines").text
    assert "Liens de Acme" in page and 'name="drive_url"' in page and 'name="stacks_env"' in page
    assert 'name="page_id"' not in page and 'name="orchestrator"' not in page  # rien d'autre que les liens
    r = app.post("/clients/acme/liens", data={"drive_label": "Dossier", "drive_url": DRIVE, "stacks_env": "prod",
                                              "stacks_label": "Production", "stacks_url": "https://acme.padoa.fr",
                                              "vers": "/deadlines"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/deadlines"  # retour à la page d'où l'on vient
    cfg = client_config.load("acme")
    assert cfg.drive == [{"label": "Dossier", "url": DRIVE}] and cfg.stacks[0]["label"] == "Production"
    assert (cfg.software, cfg.orchestrator, cfg.page_id) == ("Pulse", ["acme-pulse"], PAGE)  # le reste est intact


def test_the_links_page_edits_one_link_per_row(app):
    """Un lien par ligne (env, libellé, adresse), gardés tels quels : une ligne absente (retirée) n'est plus là, une ligne vide
    est ignorée, un libellé sans adresse est refusé ; une saisie refusée revient ligne par ligne, rien d'écrit."""
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE, "drive": f"Ancien | {DRIVE}\nAutre | {DRIVE}2"})
    page = app.get("/clients/acme/liens").text
    assert page.count('name="drive_url"') == 3 and 'value="Ancien"' in page  # deux lignes et le modèle de « + Ajouter »
    r = app.post("/clients/acme/liens", data={"drive_label": ["Autre", ""], "drive_url": [f"{DRIVE}2", ""],
                                              "dashboards_label": ["Dé|ploiement"], "dashboards_url": ["https://app.notion.com/p/d"],
                                              "stacks_env": ["recette", ""], "stacks_label": ["", ""],
                                              "stacks_url": ["https://recette.acme.fr", "https://snap.acme.fr"],
                                              "integration_label": "Dashboard intégration", "integration_url": "https://app.notion.com/p/i"},
                 follow_redirects=False)
    assert r.status_code == 303
    cfg = client_config.load("acme")
    assert cfg.drive == [{"label": "Autre", "url": f"{DRIVE}2"}]  # « Ancien », retiré, n'est plus là
    assert cfg.dashboards == [{"label": "Dé|ploiement", "url": "https://app.notion.com/p/d"}]  # libellé gardé tel quel
    assert cfg.stacks == [{"env": "recette", "label": "recette.acme.fr", "url": "https://recette.acme.fr"},
                          {"env": "", "label": "snap.acme.fr", "url": "https://snap.acme.fr"}]
    assert (cfg.notion_url, cfg.notion_label) == ("https://app.notion.com/p/i", "")  # libellé par défaut : rien à garder
    bad = app.post("/clients/acme/liens", data={"drive_label": ["Mauvais"], "drive_url": ["https://ailleurs.example/x"],
                                                "integration_label": "", "integration_url": "https://app.notion.com/p/i"})  # plus de dashboards ni de stacks
    assert "drive.google.com" in bad.text and 'value="Mauvais"' in bad.text and 'value="https://ailleurs.example/x"' in bad.text
    assert 'name="dashboards_url" type="url" value="https://app.notion.com/p/d"' not in bad.text  # retirés : ils ne reviennent pas
    assert client_config.load("acme").drive == [{"label": "Autre", "url": f"{DRIVE}2"}]  # rien d'écrit
    missing = app.post("/clients/acme/liens", data={"drive_label": ["Sans adresse"], "drive_url": [""]})
    assert "il manque son adresse" in missing.text


def test_the_integration_dashboard_is_a_link_like_the_others(app):
    """Le dashboard intégration se renomme et se retire comme les autres liens ; son libellé passe dans le dock, et
    « Configurer » le garde."""
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE, "notion_url": "https://app.notion.com/p/i"})
    page = app.get("/clients/acme/liens").text
    assert 'name="integration_label" value="Dashboard intégration"' in page and 'value="https://app.notion.com/p/i"' in page
    app.post("/clients/acme/liens", data={"integration_label": "Suivi Acme", "integration_url": "https://app.notion.com/p/j"})
    cfg = client_config.load("acme")
    assert (cfg.notion_url, cfg.notion_label) == ("https://app.notion.com/p/j", "Suivi Acme")
    assert 'data-tip="Notion · Suivi Acme ↗"' in app.get("/deploiements/acme/synthese").text
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE, "notion_url": "https://app.notion.com/p/j",
                                           "existing_slug": "acme"})
    assert client_config.load("acme").notion_label == "Suivi Acme"  # le formulaire complet ne le porte pas : gardé
    app.post("/clients/acme/liens", data={})  # ligne retirée : plus de dashboard intégration
    assert (client_config.load("acme").notion_url, client_config.load("acme").notion_label) == ("", "")
    assert 'name="integration_url" type="url" value=""' in app.get("/clients/acme/liens").text  # une ligne vide à remplir


def test_the_links_page_refuses_bad_links_and_foreign_returns(app):
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE})
    bad = app.post("/clients/acme/liens", data={"drive_label": "", "drive_url": "https://ailleurs.example/x"})
    assert "drive.google.com" in bad.text and client_config.load("acme").drive == []
    r = app.post("/clients/acme/liens", data={"vers": "//site-hostile.example/"}, follow_redirects=False)
    assert r.headers["location"] == "/deploiements/acme/synthese"  # jamais de redirection hors de Jarvis
    assert app.get("/clients/inconnu/liens", follow_redirects=False).headers["location"] == "/clients/inconnu/configuration"


def test_a_client_just_added_is_in_the_selector_with_an_empty_fiche(app, tmp_path):
    """Un client ajouté apparaît tout de suite (sélecteur, fiche vide, bouton Rafraîchir), sans attendre la première synchro."""
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE, "software": "Pulse"}, follow_redirects=False)
    home = app.get("/").text
    bar = home.split("<main>", 1)[0]
    assert "Acme" in bar and 'class="client-switch"' in bar  # dans le sélecteur
    fiche = app.get("/deploiements/acme/synthese")
    assert fiche.status_code == 200 and "Pas encore synchronisé" in fiche.text and 'hx-post="/actions/rafraichir/acme"' in fiche.text
    clients_page = app.get("/clients").text
    assert "En attente de première synchro" in clients_page  # carte « en attente », pas une carte vide de client synchronisé
    fiche_file = tmp_path / "data" / "deploiements" / "acme.md"  # après la synchro : la vraie fiche prend le relais
    fiche_file.parent.mkdir(parents=True)
    fiche_file.write_text("---\nclient: Acme\nsynced_at: 17/11 16:00\n---\n")
    monkeypatch_dir = main.fiches.deployments_dir
    try:
        main.fiches.deployments_dir = fiche_file.parent
        assert "Pas encore synchronisé" not in app.get("/deploiements/acme/synthese").text
    finally:
        main.fiches.deployments_dir = monkeypatch_dir


def test_a_new_client_is_synced_at_once_without_a_token_by_the_routine(app, monkeypatch):
    started = []
    monkeypatch.setattr(main.notion_api, "load_token", lambda root=None: None)
    monkeypatch.setattr(main.sync_routine, "start", lambda slug="", client="": started.append(f"routine {slug}".strip()))
    monkeypatch.setattr(main.client_directory, "refresh_icons", lambda: started.append("icones"))  # son emoji, à part
    r = app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE}, follow_redirects=False)
    assert r.headers["location"] == "/deploiements/acme/synthese" and started == ["routine acme", "icones"]
    app.post("/clients/enregistrer", data={"existing_slug": "acme", "client": "Acme SST", "page_id": PAGE})
    assert started == ["routine acme", "icones"]  # une modification ne relance pas de synchro


def test_a_new_client_is_synced_at_once_with_a_token_by_the_api(app, monkeypatch):
    import threading
    done = threading.Event()
    calls = []
    monkeypatch.setattr(main.notion_api, "load_token", lambda root=None: "jeton-fictif")
    monkeypatch.setattr(main, "_refresh", lambda slugs: (calls.append(slugs), done.set()))
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE}, follow_redirects=False)
    assert done.wait(5) and calls == [["acme"]]  # en fond : la page ne l'attend pas


def test_a_client_not_synced_yet_can_be_opened_from_the_clients_page(app, monkeypatch):
    monkeypatch.setattr(main, "_sync_new_client", lambda slug, background: None)
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE})
    page = app.get("/clients").text
    assert "En attente de première synchro" in page and '<a href="/deploiements/acme"><strong>Acme</strong></a>' in page
    assert app.get("/deploiements/acme/synthese").status_code == 200


def test_automatic_sync_is_off_by_default_and_toggled_from_the_fiche(app, tmp_path, monkeypatch):
    """Bouton « Synchro auto » de la fiche : non par défaut ; un clic l'active pour ce client seulement, noté dans son yaml."""
    from jarvis import client_config
    monkeypatch.setattr(main, "_sync_new_client", lambda slug, background: None)
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE})
    yaml_file = tmp_path / "config" / "clients" / "acme.yaml"
    assert client_config.load("acme", tmp_path).auto_sync is False and "auto_sync" not in yaml_file.read_text(encoding="utf-8")
    fiche = app.get("/deploiements/acme/synthese").text
    assert 'class="secondary auto-sync" aria-pressed="false"' in fiche and "Synchro auto : non" in fiche
    assert """hx-post="/clients/acme/synchro-auto" hx-vals='{"actif": "1"}'""" in fiche
    r = app.post("/clients/acme/synchro-auto", data={"actif": "1"})
    assert r.status_code == 200 and 'aria-pressed="true"' in r.text and "Synchro auto : oui" in r.text and '"actif": "0"' in r.text
    assert 'class="auto-sync-box"' in r.text and "· prochaine " in r.text  # l'heure prévue s'affiche dès l'activation
    assert client_config.load("acme", tmp_path).auto_sync is True and "auto_sync: true" in yaml_file.read_text(encoding="utf-8")
    app.post("/clients/enregistrer", data={"existing_slug": "acme", "client": "Acme SST", "page_id": PAGE})  # modifier sa configuration ne la coupe pas
    assert client_config.load("acme", tmp_path).auto_sync is True
    off = app.post("/clients/acme/synchro-auto", data={"actif": "0"}).text
    assert "Synchro auto : non" in off and "· prochaine" not in off
    assert client_config.load("acme", tmp_path).auto_sync is False
    assert app.post("/clients/inconnu/synchro-auto", data={"actif": "1"}).status_code == 404


def test_the_other_notion_dashboards_of_a_client_are_in_the_dock(app):
    """Ils n'étaient que dans la rangée de liens du haut de la fiche, retirée : le dock les reprend."""
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE, "dashboards": f"Formation | https://app.notion.com/p/{PAGE}"})
    fiche = app.get("/deploiements/acme/synthese").text
    assert 'data-tip="Notion · Formation ↗"' in fiche
    assert fiche.split('data-tip="Notion · Formation ↗"')[1].split("</a>")[0].count('class="dock-logo"') == 1  # logo Notion


def test_drive_and_notion_addresses_among_the_other_links_get_their_logo():
    from jarvis.models import Deployment, Link
    d = Deployment(slug="acme", client="Acme", software="Pulse", links=[Link("Drive client", DRIVE), Link("Catalogue", f"https://www.notion.so/{PAGE}"),
                                                                       Link("Wiki", "https://exemple.invalid/wiki")])
    page = main.templates.env.from_string(  # les tests « drive » et « notion » qu'utilise le dock (base.html) pour choisir l'icône
        "{% for l in d.links %}[{{ 'drive' if l.url is drive else ('notion' if l.url is notion else 'link') }}]{% endfor %}").render(d=d)
    assert page == "[drive][notion][link]"


def test_a_client_added_before_the_orchestrator_gets_its_keys_when_the_catalogue_has_them(app, monkeypatch):
    """Client créé dans Jarvis avant de l'être dans l'orchestrator : clés et logiciel arrivent avec le catalogue des DAGs."""
    from jarvis.sources.client_directory import orchestrator_keys_of
    client_config.save(ClientConfig(slug="acme", client="Acme", page_id=PAGE), new=True)
    client_config.save(ClientConfig(slug="bolt", client="Bolt", page_id="b" * 32, orchestrator=["bolt-v2"], software="Pulse"), new=True)
    monkeypatch.setattr(main.dag_catalogue, "catalogue", lambda: {"clients": {}})
    main._complete_orchestrator_keys()
    assert client_config.load("acme").orchestrator == []  # pas encore dans l'orchestrator : rien
    catalogue = {"acme": {"logiciel": "medtra_4"}, "acme-uegar": {"logiciel": "uegar"}, "acmes": {"logiciel": "pulse"},
                 "bolt": {"logiciel": "preventiel"}}
    monkeypatch.setattr(main.dag_catalogue, "catalogue", lambda: {"clients": catalogue})
    main._complete_orchestrator_keys(["bolt"])
    assert client_config.load("acme").orchestrator == []  # seulement les clients rafraîchis
    monkeypatch.setattr(main.notion_api, "load_token", lambda: "")
    started = []
    monkeypatch.setattr(main.sync_routine, "start", lambda *a, **k: started.append(a) or main.ActionResult(True, "", simulated=True))
    app.post("/actions/rafraichir/acme")  # « Rafraîchir » sur sa fiche (routine, sans jeton Notion)
    assert started == [("acme", "Acme")]
    acme = client_config.load("acme")
    assert acme.orchestrator == ["acme", "acme-uegar"] and acme.software == "Medtra + Uegar"  # pas « acmes », un autre client
    bolt = client_config.load("bolt")
    assert bolt.orchestrator == ["bolt-v2"] and bolt.software == "Pulse"  # clés déjà là : jamais touchées
    found = [n for n in main.notifications.all() if n.key == "cles-orchestrator:acme:acme,acme-uegar"]
    assert len(found) == 1 and found[0].link == "/clients/acme/configuration"
    main._complete_orchestrator_keys()
    assert len([n for n in main.notifications.all() if n.key.startswith("cles-orchestrator:acme:")]) == 1
    assert orchestrator_keys_of("acme1234", ["acme12-34", "acme1234_v2", "acme12345", "xacme1234"]) == ["acme12-34", "acme1234_v2"]


# --- yaml retouché à la main, fiche sans configuration, libellés, double envoi

@pytest.mark.parametrize("text", ["client: Theta: lot 2\n", "client: T\nstacks:\n\t- a\n", "- a\n", "client: \"T\n"])
def test_an_unreadable_yaml_only_sets_its_own_client_aside(app, tmp_path, text):
    """Un yaml mal retouché : ce client-là est nommé sur la page Clients, tout le reste marche."""
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE}, follow_redirects=False)
    (tmp_path / "config" / "clients" / "theta.yaml").write_text(text)
    for url in ("/", "/clients/nouveau", "/deploiements/acme/synthese", "/jarvis/ports"):
        assert app.get(url).status_code == 200, url
    page = app.get("/clients")
    assert page.status_code == 200 and "config/clients/theta.yaml" in page.text
    assert client_config.active_slugs() == ["acme"] and list(client_config.unreadable()) == ["theta"]
    with pytest.raises(ConfigError, match="illisible"):
        client_config.load("theta")
    assert "config/clients/theta.yaml" in app.get("/clients/theta/base", headers={"HX-Request": "true"}).text  # dit dans le fragment aussi
    r = app.get("/clients/theta/configuration", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (303, "/clients")
    assert app.post("/clients/theta/retirer", follow_redirects=False).status_code == 303  # il se retire quand même
    assert client_config.unreadable() == {}


def test_a_yaml_edited_by_hand_is_read_without_its_oddities(app, tmp_path):
    folder = tmp_path / "config" / "clients"
    folder.mkdir(parents=True)
    (folder / "theta.yaml").write_text("client: Theta\norchestrator: 1234\ndrive: 5\nstacks:\n"
                                       "  - {url: 'https://theta.test/x'}\n  - {label: Prod, url: 'https://b.test', note: à moi}\n")
    cfg = client_config.load("theta")
    assert cfg.orchestrator == ["1234"] and cfg.drive == []
    assert cfg.stacks == [{"env": "", "label": "theta.test", "url": "https://theta.test/x"}, {"env": "", "label": "Prod", "url": "https://b.test"}]
    assert app.get("/clients").status_code == 200 and app.get("/deploiements/theta/synthese").status_code == 200


def test_a_fiche_without_configuration_can_be_retired(app, tmp_path, monkeypatch):
    fiches = tmp_path / "data" / "deploiements"
    monkeypatch.setenv("JARVIS_DEPLOYMENTS_DIR", str(fiches))  # jamais les fiches de demo/ : celle-ci est déplacée
    fiches.mkdir(parents=True)
    (fiches / "vieux.md").write_text("---\nclient: Vieux\n---\n")
    r = app.post("/clients/vieux/retirer", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (303, "/clients?retire=vieux")
    assert not (fiches / "vieux.md").exists() and len(list((fiches / "retires").glob("vieux-*.md"))) == 1
    again = app.post("/clients/vieux/retirer", follow_redirects=False)  # double clic : la liste, pas une erreur en JSON
    assert (again.status_code, again.headers["location"]) == (303, "/clients")


def test_a_client_whose_dag_runs_is_not_retired(app, monkeypatch):
    """Le tunnel de sa base est coupé au retrait : le DAG en cours échouerait."""
    from types import SimpleNamespace
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE}, follow_redirects=False)
    monkeypatch.setattr(main, "dag_watch", SimpleNamespace(watches=[SimpleNamespace(running=True, slug="acme")]))
    r = app.post("/clients/acme/retirer", follow_redirects=False)
    assert r.status_code == 200 and "Un DAG de Acme tourne encore" in r.text and client_config.exists("acme")
    monkeypatch.setattr(main, "dag_watch", SimpleNamespace(watches=[SimpleNamespace(running=True, slug="autre")]))
    with monkeypatch.context() as between:  # entre deux DAGs d'un enchaînement, aucun run ne tourne
        between.setattr(main.dag_chains, "chains", [SimpleNamespace(running=True, slug="acme")])
        assert "tourne encore" in app.post("/clients/acme/retirer", follow_redirects=False).text
    assert app.post("/clients/acme/retirer", follow_redirects=False).status_code == 303 and not client_config.exists("acme")


def test_a_label_with_a_bar_survives_the_configuration_form(app):
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE}, follow_redirects=False)
    app.post("/clients/acme/liens", data={
        "drive_label": "Lot 1 | Factures", "drive_url": "https://drive.google.com/a", "dashboards_label": "A|B", "dashboards_url": "https://app.notion.com/p/a",
        "stacks_env": ["", "prod", "", "snap"], "stacks_label": ["Prod | Lyon", "Lot 1 | Lyon", "Seul", ""],
        "stacks_url": ["https://a.test", "https://b.test", "https://c.test", "https://d.test"]}, follow_redirects=False)
    before = client_config.load("acme")
    assert before.drive[0]["label"] == "Lot 1 | Factures" and before.stacks[0] == {"env": "", "label": "Prod | Lyon", "url": "https://a.test"}
    app.post("/clients/enregistrer", data={"existing_slug": "acme", "client": "Acme", "page_id": PAGE, "drive": before.drive_text,
                                           "dashboards": before.dashboards_text, "stacks": before.stacks_text}, follow_redirects=False)
    assert client_config.load("acme") == before  # enregistré sans rien toucher : rien ne change


def test_links_refused_for_a_bad_notion_page_are_not_written(app, tmp_path):
    folder = tmp_path / "config" / "clients"
    folder.mkdir(parents=True)
    (folder / "zeta.yaml").write_text("client: Zeta\npage_id: ''\n")
    r = app.post("/clients/zeta/liens", data={"drive_label": "D", "drive_url": "https://drive.google.com/z"})
    assert "Id ou adresse de page Notion" in r.text and client_config.load("zeta").drive == []


def test_adding_twice_the_same_client_opens_it_instead_of_an_error(app, monkeypatch):
    """Double clic sur « Ajouter le client » : le navigateur n'affiche que la seconde réponse."""
    synced = []
    monkeypatch.setattr(main, "_sync_new_client", lambda slug, background: synced.append(slug))
    form = {"client": "Acme", "page_id": PAGE, "software": "Pulse"}
    first, second = (app.post("/clients/enregistrer", data=form, follow_redirects=False) for _ in range(2))
    assert first.headers["location"] == second.headers["location"] == "/deploiements/acme/synthese" and synced == ["acme"]
    assert "existe déjà" in app.post("/clients/enregistrer", data=form | {"software": "Uegar"}).text  # une autre saisie n'est pas perdue sans le dire


def test_the_clients_page_never_redirects_to_itself(app, monkeypatch):
    def broken(request):
        raise client_config.UnreadableConfig("Configuration illisible : corrige config/clients/theta.yaml.")
    monkeypatch.setattr(main, "_deployments", broken)
    r = app.get("/clients", follow_redirects=False)
    assert r.status_code == 500 and "theta.yaml" in r.text
