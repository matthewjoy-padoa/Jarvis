"""Une fiche ou une configuration illisible ne fait tomber que son client : les autres pages s'affichent, et la page Clients
dit laquelle est à réparer."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import jarvis.sync_notion as sync_notion
from jarvis import main
from jarvis.sources.fiches import FicheSource, _split_frontmatter, parse_deployment

CONFIG = "client: {name}\nsoftware: Pulse\nstatus: en cours\npage_id: {page}\n"


@pytest.fixture
def folders(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    """Deux clients, Acme et Bolt, chacun avec sa configuration et sa fiche ; l'app lit ces dossiers-là."""
    clients, fiches = tmp_path / "config" / "clients", tmp_path / "data" / "deploiements"
    clients.mkdir(parents=True)
    fiches.mkdir(parents=True)
    for slug, page in (("acme", "a" * 32), ("bolt", "b" * 32)):
        (clients / f"{slug}.yaml").write_text(CONFIG.format(name=slug.title(), page=page), encoding="utf-8")
        sync_notion.write_fiche({"client": slug.title(), "synced_at": "10/11/2026 09:00", "actions": [{"title": f"Carte {slug}"}]}, fiches / f"{slug}.md")
    monkeypatch.setattr(main, "fiches", FicheSource(fiches, clients))
    monkeypatch.setattr(main.client_config, "clients_dir", lambda *a: clients)
    return clients, fiches


@pytest.mark.parametrize("title", ["Statut A ---> B", "Mapping : A ---> B", "avant\n---\naprès", "--- en tête"])
def test_three_dashes_in_a_notion_text_do_not_cut_the_fiche(tmp_path, title):
    path = tmp_path / "data" / "deploiements" / "acme.md"
    sync_notion.write_fiche({"client": "Acme", "actions": [{"title": title}, {"title": "Suivante"}], "regles": [{"title": "Règle"}]}, path)
    d = parse_deployment(path)
    assert [a.title for a in d.actions] == [title, "Suivante"] and len(d.regles) == 1  # ce qui suit le texte est lu aussi
    assert sync_notion._fiche_icon(path) == {"emoji": "", "icone": ""}


def test_a_fiche_without_its_closing_line_is_refused():
    with pytest.raises(ValueError):
        _split_frontmatter("---\nclient: Acme\n")
    assert _split_frontmatter("---\nclient: Acme\n---") == {"client": "Acme"}  # sans retour à la ligne final
    assert _split_frontmatter("client: Acme\n") == {}


@pytest.mark.parametrize("broken", ["---\nclient: [Acme\n---\n", "---\nclient: Acme\n", "---\nactions: [{colonne: inconnue}]\n---\n", "---\n- une liste\n---\n"])
def test_an_unreadable_fiche_is_shown_as_such_and_the_other_pages_still_work(folders, broken):
    _, fiches = folders
    (fiches / "acme.md").write_text(broken, encoding="utf-8")
    app = TestClient(main.app, raise_server_exceptions=False)
    for page in ("/", "/clients", "/reglages", "/notifications/compte", "/deploiements/bolt/synthese", "/deploiements/acme/synthese"):
        assert app.get(page).status_code == 200, page
    page = app.get("/clients").text
    assert "À réparer" in page and "acme.md" in page and "Acme" in page and "Aucun client suivi" not in page
    assert "acme.md" in app.get("/deploiements/acme/synthese").text  # sa fiche dit aussi pourquoi elle est vide
    assert "En attente de première synchro" not in page  # déjà synchronisé : ce n'est pas un client qui arrive


@pytest.mark.parametrize("broken", ["client: [Acme\n", "- une liste\n"])
def test_an_unreadable_configuration_leaves_the_fiche_readable_and_says_so(folders, broken):
    clients, fiches = folders
    (clients / "acme.yaml").write_text(broken, encoding="utf-8")
    source = FicheSource(fiches, clients)
    acme, bolt = source.list_deployments()
    assert [a.title for a in acme.actions] == ["Carte acme"] and "acme.yaml" in acme.unreadable and not acme.configured
    assert bolt.unreadable == "" and bolt.configured
    (fiches / "acme.md").unlink()  # jamais synchronisé : il ne disparaît pas de la page pour autant
    assert [d.slug for d in source.list_deployments() if d.unreadable] == ["acme"]
    page = TestClient(main.app).get("/clients").text
    assert "À réparer" in page and "acme.yaml" in page


def test_the_configuration_decides_even_when_it_was_emptied(folders):
    """Dashboard ou logiciel effacé dans « Configurer » : la fiche garde l'ancien jusqu'à la synchro suivante, l'app non."""
    clients, fiches = folders
    path = fiches / "acme.md"
    sync_notion.write_fiche({"client": "Acme", "software": "Pulse", "notion_url": "https://app.notion.com/p/" + "c" * 32}, path)
    (clients / "acme.yaml").write_text(f"client: Acme\nsoftware: ''\npage_id: {'a' * 32}\nnotion_url: ''\n", encoding="utf-8")
    d = parse_deployment(path, clients)
    assert (d.software, d.notion_url) == ("?", "")
    alone = parse_deployment(path)  # fiche sans configuration : ce qu'elle dit est tout ce qu'on sait
    assert (alone.software, alone.notion_url) == ("Pulse", "https://app.notion.com/p/" + "c" * 32)
