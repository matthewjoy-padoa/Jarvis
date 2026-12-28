"""« Airflow ne charge pas mes DAGs » : les erreurs d'import regroupées par cause, et l'encart du cockpit qui les montre."""
import httpx
import pytest

from jarvis import main
from jarvis.sources import import_errors
from jarvis.sources.airflow import AirflowSource
from jarvis.sources.import_errors import Cause, Trouble
from test_next_steps import client  # noqa: F401  (la fiche Acme, ses six DAGs)

REPO = "/opt/airflow/dags/repo"
MESSAGE = "AttributeError: type object 'RESOURCE_TYPE' has no attribute 'NOTE_X'"
CATALOGUE = ["etl-contract", "etl-employee", "etl-firm", "etl-vaccine", "etl-visit_histo", "tl-employee"]


def error(name: str, message: str = MESSAGE, last: str = f"{REPO}/dags/config_deployment.py", line: int = 2486) -> dict:
    trace = (f'Traceback (most recent call last):\n  File "{REPO}/dags/{name}", line 3, in <module>\n    from config_deployment import X\n'
             f'  File "{last}", line {line}, in <module>\n    RESOURCE_TYPE.NOTE_X,\n    ^^^^^^^^^^^^^^\n{message}\n')
    return {"filename": f"dags/{name}", "stack_trace": trace}


def test_one_wrong_line_is_one_cause_whatever_the_number_of_files():
    found = import_errors.causes([error("b.py"), error("a.py"), error("c.py", "KeyError: 'x'", f"{REPO}/src/shared/x.py", 7)])
    assert found == (Cause(MESSAGE, "dags/config_deployment.py:2486", ("dags/a.py", "dags/b.py")),
                     Cause("KeyError: 'x'", "src/shared/x.py:7", ("dags/c.py",)))


@pytest.mark.parametrize("e, cause", [
    # l'erreur éclate dans une bibliothèque : l'endroit montré est la dernière ligne du dépôt
    (error("a.py", "TypeError: non", "/usr/lib/python3/site-packages/airflow/x.py", 9), Cause("TypeError: non", "dags/a.py:3", ("dags/a.py",))),
    (error("a.py", "ValueError: un\ndeux"), Cause("ValueError: un", "dags/config_deployment.py:2486", ("dags/a.py",))),
    ({"filename": f"{REPO}/dags/a.py", "stack_trace": f'  File "{REPO}/dags/a.py", line 4\n    x = (\n        ^\nSyntaxError: jamais fermée'},
     Cause("SyntaxError: jamais fermée", "a.py:4", ("a.py",))),
    ({"filename": "dags/a.py", "stack_trace": "REDACTED - pas le droit"}, Cause("REDACTED - pas le droit", "", ("dags/a.py",))),
    ({"filename": "dags/a.py", "stack_trace": None}, Cause("erreur sans message", "", ("dags/a.py",)))])
def test_the_cause_is_the_message_and_the_line_of_the_repository(e, cause):
    assert import_errors.causes([e]) == (cause,)


def source(loaded=(), errors=(), clients="['acme']", processor="healthy", health=200, asked=None):
    """Un Airflow qui a chargé ces DAGs (nom, ou fiche complète)."""
    def answer(request):
        path = request.url.path.removeprefix("/api/v2")
        if asked is not None:
            asked.append(path)
        if path == "/dags":
            start = int(request.url.params["offset"])
            return httpx.Response(200, json={"dags": [x if isinstance(x, dict) else {"dag_id": x} for x in loaded][start:start + 100]})
        return httpx.Response(health if path == "/monitor/health" else 200, json={
            "/auth/token": {"access_token": "jeton"}, "/importErrors": {"import_errors": list(errors)},
            "/variables/active_clients": {"value": clients}, "/monitor/health": {"dag_processor": {"status": processor}}}[path])
    return AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(answer))


def test_nothing_is_said_when_every_dag_of_the_client_is_loaded():
    assert source(["a", "b", "autre"], [error("ailleurs.py")]).trouble(["acme"], ["a", "b"]) is None
    many = [f"d{n}" for n in range(150)]  # deux pages de DAGs
    assert source(many).trouble(["acme"], many) is None


def test_the_missing_dags_come_with_what_prevents_them():
    stale, broken = {"dag_id": "b", "is_stale": True}, {"dag_id": "c", "has_import_errors": True}
    found = source(["a", stale, broken], [error("x.py")]).trouble(["acme"], ["a", "b", "c"])
    assert (found.missing, found.total, found.causes[0].files, found.causes[0].where) == (("b", "c"), 3, ("dags/x.py",), "dags/config_deployment.py:2486")
    # client inactif : cela suffit, l'erreur d'un autre fichier n'est pas donnée comme cause
    assert source(errors=[error("x.py")], clients="['autre']").trouble(["acme"], ["a"]) == Trouble(missing=("a",), total=1, inactive=("acme",))
    assert source(processor="unhealthy").trouble(["acme"], ["a"]).stopped
    silent = source(errors=[error("x.py")], health=500).trouble(["acme"], ["a"])  # l'état d'Airflow ne se lit pas : l'erreur est dite quand même
    assert silent.causes and not silent.stopped


def test_airflow_is_read_once_for_several_pages_and_never_insisted_upon():
    asked = []
    airflow = source([], [error("x.py")], asked=asked)
    first = airflow.trouble(["acme"], ["a"])
    assert airflow.trouble(["acme"], ["a"]) is first and asked.count("/importErrors") == 1
    down = AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(lambda r: asked.append("coupé") or httpx.Response(500)))
    asked.clear()
    assert down.trouble(["acme"], ["a"]) is None and len(asked) == 2  # le jeton, puis les DAGs : rien de plus
    assert AirflowSource("").trouble(["acme"], ["a"]) is None


def shown(client, monkeypatch, trouble, **status) -> str:  # noqa: F811
    monkeypatch.setattr(main.airflow, "trouble", lambda customers, dag_ids: trouble if (customers, sorted(dag_ids)) == (["acme"], CATALOGUE) else None)
    monkeypatch.setattr(main.dag_source, "status", lambda *a, **k: {"local": True, "label": "b", "commit": "abc", "repo": "", **status})
    return client.get("/deploiements/acme/airflow/chargement").text


def test_the_page_says_which_line_stops_airflow(client, monkeypatch):  # noqa: F811
    cause = Cause("AttributeError: <b>", "dags/config_deployment.py:2486", ("dags/a.py", "dags/b.py"))
    html = shown(client, monkeypatch, Trouble((cause,), tuple(CATALOGUE), 6))
    assert "Airflow n'a chargé aucun des 6 DAGs de ce client" in html and "<code>dags/config_deployment.py:2486</code>" in html
    assert "AttributeError: &lt;b&gt;" in html and "2 fichiers de DAG" in html and "dags/a.py, dags/b.py" in html
    html = shown(client, monkeypatch, Trouble((), ("etl-firm",), 6))
    assert "Airflow n'a pas chargé 1 des 6 DAGs de ce client" in html and "is-calm" in html and "en train de relire" in html
    html = shown(client, monkeypatch, Trouble((), ("etl-firm",), 6, ("acme",)))
    assert "clients actifs" in html and "is-calm" in html
    html = shown(client, monkeypatch, Trouble((), ("etl-firm",), 6, (), True))
    assert "dag-processor" in html and "is-calm" not in html


def test_the_notice_leaves_when_all_is_loaded_but_keeps_watching(client, monkeypatch):  # noqa: F811
    html = shown(client, monkeypatch, None)
    assert "ck-trouble\"" not in html and 'hx-trigger="every 10s [!document.hidden]"' in html
    assert "Jarvis n'a pas pu relire" in shown(client, monkeypatch, None, error="b : AttributeError")


@pytest.mark.parametrize("page", ["", "/dags"])
def test_both_screens_ask_for_it_once_displayed(client, monkeypatch, page):  # noqa: F811
    monkeypatch.setattr(main.airflow, "trouble", lambda *a: pytest.fail("Airflow lu pendant l'affichage"))
    assert client.get(f"/deploiements/acme{page}").text.count('hx-get="/deploiements/acme/airflow/chargement" hx-trigger="load"') == 1
