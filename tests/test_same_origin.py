"""Une page d'un autre site ne peut rien faire faire à Jarvis : toute requête qui modifie est refusée si elle vient d'ailleurs."""

import subprocess
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jarvis import main
from jarvis.models import Remontee

HOSTILE = {"origin": "https://site-hostile.example"}
SAME = {"origin": "http://testserver"}
WRITES = sorted({(method, route.path) for route in main.app.routes for method in getattr(route, "methods", None) or ()
                 if method not in {"GET", "HEAD", "OPTIONS"}})


def url(path: str) -> str:
    """L'adresse d'une route, ses paramètres remplis par une valeur quelconque : la requête est refusée avant d'y arriver."""
    return "/".join("x" if part.startswith("{") else part for part in path.split("/"))


@pytest.mark.parametrize("method,path", WRITES)
def test_no_write_is_accepted_from_another_site(method, path):
    assert TestClient(main.app).request(method, url(path), headers=HOSTILE).status_code == 403


def test_a_dag_cannot_be_launched_from_another_site(monkeypatch):
    launched = []
    monkeypatch.setattr(main, "_launch", lambda *args, **kwargs: launched.append(args))
    form = TestClient(main.app).post("/actions/dag/demo_firm", data={"padoa_env": "snap"}, headers=HOSTILE)
    assert form.status_code == 403 and not launched
    for trick in ({"origin": "null"}, {"referer": "https://site-hostile.example/page"}, {"sec-fetch-site": "cross-site"}):
        assert TestClient(main.app).post("/actions/dag/demo_firm", data={"padoa_env": "snap"}, headers=trick).status_code == 403
    assert not launched


def test_jarvis_own_pages_and_scripts_still_write():
    client = TestClient(main.app)
    assert client.post("/notifications/lu", headers=SAME).status_code != 403
    assert client.post("/notifications/lu", headers={"referer": "http://testserver/agents"}).status_code != 403
    assert client.post("/notifications/lu").status_code != 403  # ni Origin ni Referer : un script, pas un navigateur


def test_reading_is_never_refused():
    assert TestClient(main.app).get("/", headers=HOSTILE).status_code == 200


REBOUND = "site-hostile.example:8765"  # le nom d'un site hostile, qu'il fait pointer vers 127.0.0.1 (DNS rebinding)


@pytest.mark.parametrize("path", ["/", "/reglages", "/jarvis/demarrage", "/static/style.css"])
def test_a_page_asked_under_another_host_name_is_refused(path):
    r = TestClient(main.app, base_url=f"http://{REBOUND}").get(path)
    assert r.status_code == 403 and "Ouvre http://localhost:8765" in r.text


def test_a_rebound_site_cannot_write_settings_even_with_its_own_origin(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("# vide\n")
    monkeypatch.setenv("JARVIS_ENV_FILE", str(env))
    monkeypatch.setattr(main.shell, "LOCAL_HOSTS", {"testclient"})
    rebound = TestClient(main.app, base_url=f"http://{REBOUND}")
    r = rebound.post("/reglages", data={"AIRFLOW_START": "touch pirate"}, headers={"origin": f"http://{REBOUND}"})
    assert r.status_code == 403 and env.read_text() == "# vide\n"


@pytest.mark.parametrize(("host", "status"), [
    ("localhost:8765", 200), ("127.0.0.1:8765", 200), ("[::1]:8765", 200), ("LOCALHOST", 200),  # Jarvis.app, ses sondes, le tunnel
    ("", 403), ("[", 403), ("localhost.site-hostile.example", 403), ("127.0.0.1.site-hostile.example:8765", 403), ("localhost:x", 200)])
def test_only_local_names_open_jarvis(host, status):
    assert TestClient(main.app).get("/jarvis/demarrage", headers={"host": host}).status_code == status


def test_the_test_host_name_is_not_accepted_by_the_shipped_code():
    code = "from jarvis import shell; print(sorted(shell.LOCAL_NAMES))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "['127.0.0.1', '::1', 'localhost']"


def test_no_other_site_can_show_jarvis_in_a_frame():
    for path in ("/", "/reglages", "/jarvis/demarrage"):
        assert TestClient(main.app).get(path).headers["x-frame-options"] == "SAMEORIGIN"


@pytest.mark.parametrize("headers", [
    {"sec-fetch-site": "cross-site"}, {"sec-fetch-site": "same-site"}, {"referer": "https://site-hostile.example/page"}])
def test_another_site_cannot_make_claude_read_a_bau_request(headers, monkeypatch):
    read = []
    monkeypatch.setattr(main, "_demande", lambda ref: SimpleNamespace(ref=ref, notion_url=""))
    monkeypatch.setattr(main, "descriptions", SimpleNamespace(
        ensure=lambda x, again: read.append(x.ref), saved=lambda ref: {}, is_fresh=lambda x: True, reading=lambda ref: False,
        problem=lambda: ""))
    client = TestClient(main.app)
    assert client.get("/bau/demande/T1/description?relire=1", headers=headers).status_code == 200 and read == []
    client.get("/bau/demande/T1/description?relire=1", headers={"sec-fetch-site": "same-origin", "referer": "http://testserver/bau"})
    assert read == ["T1"]


@pytest.mark.parametrize(("url", "linked"), [("https://slack.example/m1", True), ("javascript:alert(1)", False), ("http://slack.example/m1", False)])
def test_a_slack_message_is_a_link_only_with_an_https_address(url, linked):
    page = main.templates.env.get_template("_accompagnement.html").render(
        deployments=[SimpleNamespace(remontees=[Remontee(title="Une remontée", slack_url=url)])])
    assert (f'href="{url}"' in page) is linked
