"""Plaquettes de prévention : dépôt (zip ou dossier), rapprochement CSV / fichiers, injection dans un faux Portal, garde-fous."""

import dataclasses
import io
import json
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis import main, shell
from jarvis.sources import brochures

SLUG = "client-demo"
SAME = {"origin": "http://testserver"}
HTMX = {"HX-Request": "true"}  # le bloc est chargé par la fenêtre (htmx) ; ouvert seul, on est renvoyé à l'onglet Injections
TOKEN = "eyJhbGciOiJIUzI1NiJ9.faux.jeton"
# Script de l'orchestrator, en miniature et avec de faux noms : Jarvis y lit la route et les en-têtes (jamais écrits dans ce dépôt).
SCRIPT = """TOKEN = 'TO FILL'
ENVIRONMENT = 'TO FILL'
BASE_ROUTE = 'api/faux/plaquettes'
HEADERS = {
    'env': ENVIRONMENT,
    'Cookie': f'jeton_demo=Bearer%{TOKEN}',
    'x-app': 'demo',
}
"""
CSV = "file_name,title,date,owner\nRisque Chimique.PDF,Risque chimique,2026-01-01,INRS\nl'été,Travail à la chaleur,,\nabsente.pdf,Plaquette absente,,\n"


def orchestrator(tmp_path, script=SCRIPT):
    """Clone de l'orchestrator réduit à son script d'injection."""
    (tmp_path / "orchestrator" / "scripts").mkdir(parents=True, exist_ok=True)
    (tmp_path / "orchestrator" / brochures.SCRIPT).write_text(script, encoding="utf-8")
    return tmp_path / "orchestrator"


@pytest.fixture
def api(tmp_path):
    return brochures.portal_api(orchestrator(tmp_path))


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    """Rien de déposé avant ni après ; requêtes du client de test vues comme locales ; prod non proposée ; l'app lit le
    faux script de l'orchestrator."""
    monkeypatch.setattr(shell, "LOCAL_HOSTS", shell.LOCAL_HOSTS | {"testclient"})
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, orchestrator_dir=orchestrator(tmp_path)))
    monkeypatch.delenv(brochures.PROD_SETTING, raising=False)
    brochures.forget(SLUG)
    yield
    brochures.forget(SLUG)


def folder(tmp_path, sheet=CSV):
    """Dossier d'un client : son CSV, deux fichiers attendus (casse, accent et apostrophe différents du CSV) et un en trop."""
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "plaquettes.csv").write_text(sheet, encoding="utf-8")
    (tmp_path / "risque chimique.pdf").write_bytes(b"%PDF chimie")
    (tmp_path / "L_Été.pdf").write_bytes(b"%PDF chaleur")
    (tmp_path / "en-trop.pdf").write_bytes(b"%PDF en trop")
    return tmp_path


def archive(files: dict[str, bytes]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return data.getvalue()


def test_the_csv_is_matched_with_the_files_whatever_their_case_accents_or_apostrophes(tmp_path):
    brochures.use_folder(SLUG, str(folder(tmp_path)))
    found = brochures.source(SLUG)
    assert found.kind == "dossier" and not found.problem
    assert [(b.title, b.file_name, b.mimetype) for b in found.ready] == [
        ("Risque chimique", "risque chimique.pdf", "application/pdf"), ("Travail à la chaleur", brochures.normalized("l_été.pdf"), "application/pdf")]
    assert found.ready[0].meta == {"title": "Risque chimique", "date": "2026-01-01", "owner": "INRS"} and found.ready[1].meta == {"title": "Travail à la chaleur"}
    assert [b.title for b in found.missing] == ["Plaquette absente"] and found.extra == ["en-trop.pdf"]
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["L_Été.pdf", "en-trop.pdf", "plaquettes.csv", "risque chimique.pdf"]  # dossier jamais modifié


@pytest.mark.parametrize(("sheets", "why"), [
    ({}, "Aucun fichier CSV"),
    ({"a.csv": "file_name,title\nx,y\n", "b.csv": "file_name,title\nx,y\n"}, "2 fichiers CSV"),
    ({"a.csv": "nom,titre\nx,y\n"}, "sans colonne"),
])
def test_a_folder_without_a_usable_csv_says_why(tmp_path, sheets, why):
    for name, text in sheets.items():
        (tmp_path / name).write_text(text)
    brochures.use_folder(SLUG, str(tmp_path))
    found = brochures.source(SLUG)
    assert why in found.problem and not found.ready


def test_a_csv_exported_with_semicolons_is_read_too(tmp_path):
    brochures.use_folder(SLUG, str(folder(tmp_path, CSV.replace(",", ";"))))
    assert [b.title for b in brochures.source(SLUG).ready] == ["Risque chimique", "Travail à la chaleur"]


def test_a_folder_must_exist_and_be_given_in_full(tmp_path):
    for wrong in ("", "plaquettes", str(tmp_path / "absent")):
        with pytest.raises(brochures.BrochureError, match="introuvable"):
            brochures.use_folder(SLUG, wrong)
    assert brochures.source(SLUG) is None


def test_a_zip_is_flattened_into_the_client_store_and_nothing_else_is_written(tmp_path):
    data = archive({"lot/plaquettes.csv": CSV, "lot/pdf/risque chimique.pdf": b"%PDF chimie", "../../hors.pdf": b"%PDF hors",
                    "__MACOSX/lot/._x.pdf": b"mac", "lot/notes.txt": b"non", "lot/.cache.pdf": b"non"})
    brochures.save_zip(SLUG, "plaquettes du client.zip", data)
    files = brochures.store(SLUG) / brochures.FILES
    assert sorted(p.name for p in files.iterdir()) == ["hors.pdf", "plaquettes.csv", "risque chimique.pdf"]  # à plat, dans le dossier du client
    assert not (brochures.store(SLUG).parent.parent / "hors.pdf").exists()
    found = brochures.source(SLUG)
    assert (found.kind, found.label) == ("zip", "plaquettes du client.zip") and [b.title for b in found.ready] == ["Risque chimique"]
    brochures.forget(SLUG)
    assert brochures.source(SLUG) is None and not brochures.store(SLUG).exists()


def corrupted() -> bytes:
    """Zip dont le dernier fichier est abîmé : l'erreur n'apparaît qu'en cours d'extraction."""
    data = bytearray(archive({"plaquettes.csv": CSV, "a.pdf": b"%PDF " + b"x" * 400}))
    spot = data.index(b"%PDF x")
    data[spot + 10:spot + 20] = b"y" * 10  # contenu modifié sans toucher à la somme de contrôle
    return bytes(data)


@pytest.mark.parametrize(("data", "why"), [
    (b"pas un zip", "pas un zip"), (archive({"a.pdf": b"%PDF"}), "pas de fichier CSV"), (corrupted(), "pas un zip lisible"),
    (archive({"plaquettes.csv": CSV, "a/Risque.pdf": b"1", "b/risque.PDF": b"2"}), "deux fichiers nommés"),
])
def test_a_bad_zip_is_refused_and_keeps_what_was_there(tmp_path, data, why):
    brochures.use_folder(SLUG, str(folder(tmp_path)))
    with pytest.raises(brochures.BrochureError, match=why):
        brochures.save_zip(SLUG, "lot.zip", data)
    assert brochures.source(SLUG).kind == "dossier" and not list(brochures.store(SLUG).parent.glob(".*.depot"))  # rien de partiel ne reste


def test_a_link_to_another_place_is_never_taken_from_a_folder(tmp_path):
    secret = tmp_path / "ailleurs.pdf"
    secret.write_bytes(b"%PDF ailleurs")
    inside = folder(tmp_path / "lot")
    (inside / "risque chimique.pdf").unlink()
    (inside / "risque chimique.pdf").symlink_to(secret)
    brochures.use_folder(SLUG, str(inside))
    assert [b.title for b in brochures.source(SLUG).missing] == ["Risque chimique", "Plaquette absente"]


@pytest.mark.parametrize("pasted", [TOKEN, f"Bearer%20{TOKEN}", f"jeton_demo=Bearer%20{TOKEN}", f"20{TOKEN}", f' "{TOKEN}" ', "20jeton-opaque"])
def test_the_headers_come_from_the_orchestrator_script_and_the_token_from_whatever_was_pasted(api, pasted):
    token = "jeton-opaque" if "opaque" in pasted else TOKEN
    assert api.headers("snap-recette", pasted) == {"x-app": "demo", "env": "snap", "Cookie": f"jeton_demo=Bearer%20{token}"}  # snap-recette : environnement de snap
    assert (api.route, api.cookie_name) == ("api/faux/plaquettes", "jeton_demo")


@pytest.mark.parametrize(("script", "why"), [
    (None, "introuvable ou illisible"), ("def (", "introuvable ou illisible"), ("BASE_ROUTE = 'x'\n", "plus la forme attendue"),
    (SCRIPT.replace("f'jeton_demo=Bearer%{TOKEN}'", "f'{AUTRE}'"), "plus la forme attendue"),
])
def test_without_a_usable_orchestrator_script_the_page_says_so_and_offers_no_injection(tmp_path, script, why):
    folder_ = orchestrator(tmp_path, script or "")
    if script is None:
        (folder_ / brochures.SCRIPT).unlink()
    with pytest.raises(brochures.BrochureError, match=why):
        brochures.portal_api(folder_)
    brochures.use_folder(SLUG, str(folder(tmp_path / "lot")))
    page = TestClient(main.app).get(f"/deploiements/{SLUG}/plaquettes", headers=HTMX).text
    assert why in page and 'name="token"' not in page
    assert why in TestClient(main.app).post(f"/deploiements/{SLUG}/plaquettes/injecter", data={"env": "snap", "client": "demo", "token": TOKEN, "partiel": "1"}, headers=SAME).text


def test_prod_has_its_own_address():
    assert brochures.portal_url("demo", "prod", "api/faux/plaquettes") == "https://demo.padoa.fr/api/faux/plaquettes"


def test_only_the_brochures_missing_from_the_portal_are_sent_and_the_token_stays_out_of_the_report(tmp_path, api):
    brochures.use_folder(SLUG, str(folder(tmp_path)))
    seen = []

    def portal(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"attachments": [{"title": "Risque chimique"}]})
        return httpx.Response(200, json={})
    report = brochures.inject(brochures.source(SLUG), api, "demo", "snap-recette", f"Bearer%20{TOKEN}", transport=httpx.MockTransport(portal))
    assert report.ok and report.sent == ["Travail à la chaleur"] and report.already == ["Risque chimique"] and report.missing == ["Plaquette absente"]
    assert [r.method for r in seen] == ["GET", "POST"] and {str(r.url) for r in seen} == {"https://snap-recette-demo.aodap-staging.fr/api/faux/plaquettes"}
    for request in seen:
        assert request.headers["cookie"] == f"jeton_demo=Bearer%20{TOKEN}" and request.headers["env"] == "snap" and request.headers["x-app"] == "demo"
    body = seen[1].read()
    assert json.dumps({"title": "Travail à la chaleur"}).encode() in body and b"%PDF chaleur" in body and b"application/pdf" in body
    assert TOKEN not in repr(report)


def test_a_title_listed_twice_goes_once_and_a_strange_answer_is_not_an_error_page(tmp_path, api):
    brochures.use_folder(SLUG, str(folder(tmp_path, "file_name,title\nrisque chimique.pdf,Même titre\nl_été.pdf,Même titre\n")))
    posts = []

    def portal(request: httpx.Request) -> httpx.Response:
        posts.append(request.method)
        return httpx.Response(200, json={"attachments": None})
    report = brochures.inject(brochures.source(SLUG), api, "demo", "snap", TOKEN, transport=httpx.MockTransport(portal))
    assert report.sent == ["Même titre"] and report.already == ["Même titre"] and posts == ["GET", "POST"]
    strange = brochures.inject(brochures.source(SLUG), api, "demo", "snap", TOKEN, transport=httpx.MockTransport(lambda r: httpx.Response(200, json=["pas", "un", "objet"])))
    assert not strange.ok and "interrompue" in strange.problem and not strange.sent


def test_only_one_injection_at_a_time_for_a_client(tmp_path):
    with brochures.injecting(SLUG):
        with pytest.raises(brochures.BrochureError, match="tourne déjà"):
            with brochures.injecting(SLUG):
                pass
        with brochures.injecting("autre-client"):  # un autre client n'attend pas
            pass
    with brochures.injecting(SLUG):  # libéré une fois la première finie
        pass


def test_a_refused_token_sends_nothing(tmp_path, api):
    brochures.use_folder(SLUG, str(folder(tmp_path)))
    seen = []

    def portal(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        return httpx.Response(403, json={"error": "REFUS_DU_COMPTE"})
    report = brochures.inject(brochures.source(SLUG), api, "demo", "snap", TOKEN, transport=httpx.MockTransport(portal))
    assert not report.ok and "403" in report.problem and "REFUS_DU_COMPTE" in report.problem and "pas le droit" in report.problem
    assert seen == ["GET"] and not report.sent and TOKEN not in report.problem


def test_a_file_the_portal_refuses_is_reported_and_the_others_still_go(tmp_path, api):
    brochures.use_folder(SLUG, str(folder(tmp_path)))

    def portal(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"attachments": []})
        return httpx.Response(500, text="boum") if b"chimie" in request.read() else httpx.Response(200, json={})
    report = brochures.inject(brochures.source(SLUG), api, "demo", "snap", TOKEN, transport=httpx.MockTransport(portal))
    assert not report.ok and report.sent == ["Travail à la chaleur"] and report.failed == [("Risque chimique", "500 : boum")]


# ---- Depuis la fiche du client ---------------------------------------------------------------------------------------

def test_the_client_page_drops_a_zip_then_injects_without_keeping_the_token(tmp_path, monkeypatch):
    client = TestClient(main.app)
    tab = client.get(f"/deploiements/{SLUG}/injections").text  # un petit bouton discret, qui ouvre le bloc en fenêtre
    assert f'<a href="/deploiements/{SLUG}/plaquettes" data-ticket class="btn-link brochures-open"' in tab and 'id="plaquettes"' not in tab
    alone = client.get(f"/deploiements/{SLUG}/plaquettes", follow_redirects=False)  # ouvert seul : retour à l'onglet Injections
    assert (alone.status_code, alone.headers["location"]) == (303, f"/deploiements/{SLUG}/injections")
    assert "brochures-open" not in client.get("/injections").text  # pas sur la page de tous les clients
    assert "Glisse ici le CSV et les PDF" in client.get(f"/deploiements/{SLUG}/plaquettes", headers=HTMX).text
    data = archive({"plaquettes.csv": CSV, "risque chimique.pdf": b"%PDF chimie"})
    page = client.post(f"/deploiements/{SLUG}/plaquettes/fichiers", files={"fichiers": ("lot.zip", data, "application/zip")}, headers=SAME).text
    assert "<strong>3</strong> lignes dans le CSV" in page and "<strong>1</strong> avec leur fichier" in page and "Glisse d'autres fichiers ici" in page
    assert 'name="env" value="prod"' not in page and 'name="token"' in page and 'type="password"' in page and 'name="cookie" value="jeton_demo"' in page
    calls = []
    monkeypatch.setattr(brochures, "inject", lambda found, api, key, env, token: calls.append((key, env, token)) or brochures.Report(
        brochures.portal_url(key, env, api.route), sent=["Risque chimique"], env=env, at="2026-12-01T10:00"))
    out = client.post(f"/deploiements/{SLUG}/plaquettes/injecter", data={"env": "snap", "client": "Demo ", "token": TOKEN, "partiel": "1"}, headers=SAME).text
    assert calls == [("demo", "snap", TOKEN)] and "<strong>1</strong> plaquette envoyée en snap" in out and TOKEN not in out
    assert TOKEN not in "".join(p.read_text(errors="ignore") for p in brochures.store(SLUG).rglob("*") if p.is_file())  # rien d'écrit
    again = client.get(f"/deploiements/{SLUG}/plaquettes", headers=HTMX).text  # réponse perdue (requête coupée) : le compte rendu se relit dans le bloc
    assert "Dernière injection" in again and "<strong>1</strong> plaquette envoyée en snap" in again and TOKEN not in again
    assert "Glisse ici le CSV et les PDF" in client.post(f"/deploiements/{SLUG}/plaquettes/supprimer", headers=SAME).text


def test_files_dragged_onto_the_page_are_kept_and_a_later_drop_without_csv_completes_them():
    """Glisser-déposer : le CSV et ses fichiers d'un coup ; plus tard, le PDF qui manquait s'ajoute sans rien redéposer ;
    un nouveau CSV remplace tout. Un zip mêlé à d'autres fichiers, ou des PDF sans aucun CSV, sont refusés."""
    client, url = TestClient(main.app), f"/deploiements/{SLUG}/plaquettes/fichiers"

    def drop(*files):
        return client.post(url, files=[("fichiers", (name, content, "application/octet-stream")) for name, content in files], headers=SAME).text
    assert "Il manque le fichier CSV" in drop(("risque chimique.pdf", b"%PDF chimie")) and brochures.source(SLUG) is None
    page = drop(("plaquettes.csv", CSV.encode()), ("Risque Chimique.pdf", b"%PDF chimie"), ("notes.txt", b"non"), (".DS_Store", b"non"))
    found = brochures.source(SLUG)
    assert (found.kind, found.label) == ("fichiers", "2 fichiers") and [b.title for b in found.ready] == ["Risque chimique"]
    assert "<strong>2 fichiers</strong> déposés" in page and "<strong>2</strong> sans fichier" in page
    drop(("absente.pdf", b"%PDF retrouvee"), ("RISQUE CHIMIQUE.PDF", b"%PDF chimie v2"))  # sans CSV : s'ajoute, et remplace le fichier de même nom
    found = brochures.source(SLUG)
    assert [b.title for b in found.ready] == ["Risque chimique", "Plaquette absente"] and found.ready[0].path.read_bytes() == b"%PDF chimie v2"
    assert len(list((brochures.store(SLUG) / brochures.FILES).iterdir())) == 3
    assert "soit un zip seul" in drop(("lot.zip", archive({"plaquettes.csv": CSV})), ("a.pdf", b"%PDF"))
    drop(("autre.csv", b"file_name,title\nx.pdf,Autre\n"))  # un CSV : tout est remplacé
    assert [b.title for b in brochures.source(SLUG).brochures] == ["Autre"] and not brochures.source(SLUG).ready


@pytest.mark.parametrize(("form", "why"), [
    ({"env": "snap", "client": "demo", "token": "", "partiel": "1"}, "Colle le token"),
    ({"env": "ailleurs", "client": "demo", "token": TOKEN, "partiel": "1"}, "Environnement inconnu"),
    ({"env": "prod", "client": "demo", "token": TOKEN, "partiel": "1"}, "Environnement inconnu ou non autorisé"),  # prod : pas sans le réglage
    ({"env": "snap", "client": "demo.exemple.org/x", "token": TOKEN, "partiel": "1"}, "Nom du client dans l&#39;adresse"),
])
def test_an_injection_that_cannot_start_says_why_and_calls_nothing(tmp_path, monkeypatch, form, why):
    brochures.use_folder(SLUG, str(folder(tmp_path)))
    monkeypatch.setattr(brochures, "inject", lambda *a: pytest.fail("rien ne doit partir"))
    assert why in TestClient(main.app).post(f"/deploiements/{SLUG}/plaquettes/injecter", data=form, headers=SAME).text


def test_a_csv_line_without_its_file_blocks_the_injection_until_it_is_accepted_or_completed(tmp_path, monkeypatch):
    """Vérification du dépôt : la page dit s'il est complet ; incomplet, rien ne part sans la case « injecter quand même »."""
    brochures.use_folder(SLUG, str(folder(tmp_path)))
    calls = []
    monkeypatch.setattr(brochures, "inject", lambda found, api, key, env, token: calls.append(env) or brochures.Report(brochures.portal_url(key, env, api.route), env=env))
    client, form = TestClient(main.app), {"env": "snap", "client": "demo", "token": TOKEN}
    page = client.get(f"/deploiements/{SLUG}/plaquettes", headers=HTMX).text
    assert "Dépôt incomplet :" in page and "Plaquette absente" in page and 'name="partiel"' in page
    assert "Il manque 1 fichier(s) du CSV" in client.post(f"/deploiements/{SLUG}/plaquettes/injecter", data=form, headers=SAME).text and not calls
    client.post(f"/deploiements/{SLUG}/plaquettes/injecter", data={**form, "partiel": "1"}, headers=SAME)
    assert calls == ["snap"]
    (tmp_path / "absente.pdf").write_bytes(b"%PDF la voila")  # dépôt complété : plus de case, plus de refus
    page = client.get(f"/deploiements/{SLUG}/plaquettes", headers=HTMX).text
    assert "Dépôt complet :" in page and "les 3 fichiers du CSV sont là" in page and 'name="partiel"' not in page
    client.post(f"/deploiements/{SLUG}/plaquettes/injecter", data=form, headers=SAME)
    assert calls == ["snap", "snap"]


def test_the_cookie_name_can_be_changed_and_the_header_naming_its_application_follows(api):
    other = api.with_cookie(" autre_demo ")
    assert other.cookie_name == "autre_demo" and other.headers("snap", TOKEN) == {"x-app": "demo", "env": "snap", "Cookie": f"autre_demo=Bearer%20{TOKEN}"}
    assert api.with_cookie("") is api and api.with_cookie("jeton_demo") is api
    with pytest.raises(brochures.BrochureError, match="Nom du cookie"):
        api.with_cookie("mauvais; nom")
    # « x-app: demo » ne nomme pas l'application du cookie « jeton_demo » : il ne bouge pas. Quand il la nomme, il suit.
    named = brochures.PortalApi("r", {"x-app": "appli", "autre": "fixe"}, "env", "Cookie", f"appli_jeton=Bearer%{brochures.TOKEN_MARK}")
    assert named.with_cookie("nouvelle_jeton").fixed == {"x-app": "nouvelle", "autre": "fixe"}
    assert named.with_cookie("sans-rapport").fixed == {"x-app": "appli", "autre": "fixe"}


def test_the_next_injection_starts_from_the_choices_and_files_of_the_last_one(tmp_path, monkeypatch, api):
    """Après une injection, les fichiers restent et le formulaire reprend l'environnement, le nom du client et le nom du
    cookie de la dernière fois, même après un nouveau dépôt. Jamais le token."""
    brochures.use_folder(SLUG, str(folder(tmp_path)))
    monkeypatch.setenv(brochures.PROD_SETTING, "oui")
    seen = []
    monkeypatch.setattr(brochures, "inject", lambda found, api, key, env, token: seen.append(api.cookie_name) or brochures.Report(
        brochures.portal_url(key, env, api.route), env=env, at="2026-12-01T10:00", client=key, cookie=api.cookie_name))
    client = TestClient(main.app)
    first = client.get(f"/deploiements/{SLUG}/plaquettes", headers=HTMX).text
    assert 'name="env" value="snap" checked' in first and 'name="cookie" value="jeton_demo"' in first and "repris de la dernière injection" not in first
    form = {"env": "snap-recette", "client": "autre-nom", "cookie": "autre_demo", "token": TOKEN, "partiel": "1"}
    client.post(f"/deploiements/{SLUG}/plaquettes/injecter", data=form, headers=SAME)
    assert seen == ["autre_demo"]
    again = client.get(f"/deploiements/{SLUG}/plaquettes", headers=HTMX).text
    assert 'name="env" value="snap-recette" checked' in again and 'name="client" value="autre-nom"' in again and 'name="cookie" value="autre_demo"' in again
    assert "repris de la dernière injection (snap-recette" in again and "<code>jeton_demo</code>" in again and TOKEN not in again
    client.post(f"/deploiements/{SLUG}/plaquettes/fichiers", files=[("fichiers", ("p.csv", CSV.encode(), "text/csv")), ("fichiers", ("risque chimique.pdf", b"%PDF", "application/pdf"))], headers=SAME)
    assert 'name="cookie" value="autre_demo"' in client.get(f"/deploiements/{SLUG}/plaquettes", headers=HTMX).text  # gardé après un nouveau dépôt
    assert "Nom du cookie" in client.post(f"/deploiements/{SLUG}/plaquettes/injecter", data={**form, "cookie": "a b"}, headers=SAME).text


def test_prod_needs_the_setting_and_the_client_name_typed_again(tmp_path, monkeypatch):
    brochures.use_folder(SLUG, str(folder(tmp_path)))
    monkeypatch.setenv(brochures.PROD_SETTING, "oui")
    calls = []
    monkeypatch.setattr(brochures, "inject", lambda found, api, key, env, token: calls.append((key, env)) or brochures.Report(brochures.portal_url(key, env, api.route)))
    client = TestClient(main.app)
    assert 'name="env" value="prod"' in client.get(f"/deploiements/{SLUG}/plaquettes", headers=HTMX).text
    form = {"env": "prod", "client": "demo", "token": TOKEN, "partiel": "1"}
    assert "Injection en prod annulée" in client.post(f"/deploiements/{SLUG}/plaquettes/injecter", data=form, headers=SAME).text and not calls
    client.post(f"/deploiements/{SLUG}/plaquettes/injecter", data={**form, "confirmation": "demo"}, headers=SAME)
    assert calls == [("demo", "prod")]


@pytest.mark.parametrize("path", ["fichiers", "supprimer", "injecter"])
def test_another_site_or_another_machine_cannot_drop_or_inject(tmp_path, monkeypatch, path):
    brochures.use_folder(SLUG, str(folder(tmp_path)))
    monkeypatch.setattr(brochures, "inject", lambda *a: pytest.fail("rien ne doit partir"))
    client, form = TestClient(main.app), {"env": "snap", "client": "demo", "token": TOKEN, "dossier": str(tmp_path)}
    assert client.post(f"/deploiements/{SLUG}/plaquettes/{path}", data=form).status_code == 403
    assert client.post(f"/deploiements/{SLUG}/plaquettes/{path}", data=form, headers={"origin": "https://site-hostile.example"}).status_code == 403
    monkeypatch.setattr(shell, "LOCAL_HOSTS", set())
    assert client.post(f"/deploiements/{SLUG}/plaquettes/{path}", data=form, headers=SAME).status_code == 403
    assert brochures.source(SLUG).kind == "dossier"


def test_an_upload_too_big_is_refused_before_it_is_read():
    big = {**SAME, "content-length": str(brochures.MAX_BYTES + 1), "content-type": "multipart/form-data; boundary=x"}
    page = TestClient(main.app).post(f"/deploiements/{SLUG}/plaquettes/fichiers", content=b"", headers=big).text
    assert "Envoi trop gros" in page and brochures.source(SLUG) is None


def test_a_zip_made_on_a_mac_keeps_its_accents(tmp_path):
    """macOS écrit les noms en UTF-8 sans le dire dans le zip : zipfile les lisait en cp437."""
    name = "Été.pdf"
    data = archive({"liste.csv": "file_name,title\nÉté.pdf,Chaleur\n".encode(), name: b"%PDF"})
    raw = bytearray(data)
    for mark, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):  # drapeau « nom en UTF-8 » (bit 11) retiré des deux en-têtes
        at = raw.find(mark)
        while at >= 0:
            raw[at + offset + 1] &= ~0x08
            at = raw.find(mark, at + 4)
    assert name not in zipfile.ZipFile(io.BytesIO(bytes(raw))).namelist()
    brochures.save_zip(SLUG, "mac.zip", bytes(raw))
    found = brochures.source(SLUG)
    assert [b.title for b in found.ready] == ["Chaleur"] and not found.missing and not found.extra


def test_accents_and_apostrophes_do_not_count_but_the_sent_name_stays_the_one_of_the_script(tmp_path):
    (tmp_path / "liste.csv").write_text("file_name,title\nL'été.pdf,Chaleur\n", encoding="utf-8")
    (tmp_path / "l’ete.pdf").write_bytes(b"%PDF")
    brochures.use_folder(SLUG, str(tmp_path))
    found = brochures.source(SLUG)
    assert [b.file_name for b in found.ready] == [brochures.normalized("L'été.pdf")] and not found.missing and not found.extra


def test_choosing_a_folder_keeps_the_choices_of_the_last_injection(tmp_path):
    lot = str(folder(tmp_path / "lot"))
    brochures.save_files(SLUG, [("liste.csv", 1, io.BytesIO(CSV.encode()))])
    brochures.keep_report(SLUG, brochures.Report("https://x", env="integration", client="autre", cookie="autre_demo"))
    brochures.use_folder(SLUG, lot)
    assert (last := brochures.last_report(SLUG)) and (last.env, last.client, last.cookie) == ("integration", "autre", "autre_demo")
    assert brochures.source(SLUG).kind == "dossier" and not (brochures.store(SLUG) / brochures.FILES).exists()


def test_a_folder_that_cannot_be_read_says_so_and_can_still_be_forgotten(tmp_path, monkeypatch):
    lot = folder(tmp_path / "lot")
    brochures.use_folder(SLUG, str(lot))
    real = brochures.Path.iterdir

    def iterdir(path):
        if path == lot:
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(brochures.Path, "iterdir", iterdir)
    client = TestClient(main.app, raise_server_exceptions=False)
    page = client.get(f"/deploiements/{SLUG}/plaquettes", headers=HTMX)
    assert page.status_code == 200 and "illisible" in page.text and "Tout oublier" in page.text
    for path in (str(lot), "~personne-de-ce-nom/lot"):
        said = client.post(f"/deploiements/{SLUG}/plaquettes/fichiers", data={"dossier": path}, headers=SAME)
        assert said.status_code == 200 and path in said.text and "Fichiers pris en compte" not in said.text
