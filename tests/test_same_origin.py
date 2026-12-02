"""Une page d'un autre site ne peut rien faire faire à Jarvis : toute requête qui modifie est refusée si elle vient d'ailleurs."""

import pytest
from fastapi.testclient import TestClient

from deploy_hub import main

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
