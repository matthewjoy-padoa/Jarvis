"""Avant de lancer un DAG, la base du client doit répondre : sinon Jarvis propose de l'ouvrir, puis lance. Aucun vrai tunnel."""

import re
import socket
import threading
from datetime import datetime
from html import unescape

import pytest
from fastapi.testclient import TestClient
from test_next_steps import client  # noqa: F401 : l'écran d'un client fictif
from test_repairs import app as repairs_app  # noqa: F401 : le rapport de ses réparations

from jarvis import main
from jarvis.client_config import ClientConfig
from jarvis.sources import ActionResult
from jarvis.sources.client_db import State, answers
from jarvis.sources.dag_chain import BASE_CLOSED, ChainRunner, DagChain, Step

WIRED = main.dag_chains  # l'enchaînement branché par l'app, avant que la fiche fictive le remplace
INJECTION = "/actions/injection/acme"
FIRM = {"dag_id": "etl-firm", "padoa_env": "snap", "card": "firm", "sur_le_bouton": "1"}
OPEN, CLOSED, OPENING, VAULT = State("ouvert"), State(), State("ouverture"), State("vault", login_url="https://coffre.test/auth")


class FakeBases:
    """La base du client, dans l'état voulu ; « ouvrir » la met en cours d'ouverture."""
    def __init__(self, state: State):
        self.now, self.answering, self.opened = state, True, 0

    def state(self, config):
        return self.now

    def open(self, config):
        self.opened, self.now = self.opened + 1, OPENING
        return self.now


def _with_base(monkeypatch, state: State, **config) -> FakeBases:
    bases = FakeBases(state)
    cfg = ClientConfig(slug="acme", client="Acme", page_id="0" * 32, **({"db_name": "base-acme", "db_port": 15999} | config))
    monkeypatch.setattr(main, "databases", bases)
    monkeypatch.setattr(main.client_db, "answers", lambda port: bases.answering)
    monkeypatch.setattr(main.client_config, "load", lambda slug, *a: cfg)
    monkeypatch.setattr(main.airflow, "live", True)
    return bases


@pytest.fixture
def launched(monkeypatch):
    """Les lancements demandés à Airflow ; chacun part, avec un suivi."""
    gone = []
    monkeypatch.setattr(main.airflow, "preview", lambda dag_id, env: ActionResult(True, ""))
    monkeypatch.setattr(main.airflow, "trigger_dag", lambda dag_id, env, *a, **k: gone.append((dag_id, env)) or ActionResult(True, "parti", simulated=False))
    return gone


def _sent_again(block: str, base: str) -> tuple[str, dict]:
    """Ce qu'enverrait le navigateur en choisissant « base » dans le bloc : son adresse et ses champs."""
    url = re.search(rf"""hx-post="([^"]+)" hx-include="closest .base-first" hx-vals='{{"base": "{base}"}}'""", block)[1]
    fields: dict = {}
    for name, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', block):
        fields.setdefault(name, []).append(unescape(value))
    return url, fields | {"base": base}


def _choose(client, block: str, base: str) -> str:
    url, data = _sent_again(block, base)
    return client.post(url, data=data).text


def test_an_open_base_changes_nothing(client, monkeypatch, launched):
    _with_base(monkeypatch, OPEN)
    assert "base-first" not in client.post(INJECTION, data=FIRM).text and launched == [("etl-firm", "snap")]


def test_a_closed_base_is_opened_then_the_dag_leaves_alone(client, monkeypatch, launched):
    bases = _with_base(monkeypatch, CLOSED)
    block = client.post(INJECTION, data=FIRM).text
    assert "La base de Acme est fermée." in block and "Ouvrir la base et lancer" in block and "Lancer quand même" in block
    assert not launched and not bases.opened  # demander ne fait rien : ni lancement, ni ouverture
    block = _choose(client, block, "ouvrir")
    assert bases.opened == 1 and "Ouverture de la base de Acme" in block and 'hx-trigger="every 2s" hx-sync="this:drop"' in block and not launched
    bases.now = VAULT
    block = _choose(client, block, "attendre")
    assert 'href="https://coffre.test/auth"' in block and "Se connecter à Vault" in block and not launched
    bases.now = OPEN
    assert "base-first" not in _choose(client, block, "attendre")
    assert launched == [("etl-firm", "snap")] and bases.opened == 1


def test_the_dag_can_leave_without_the_base_or_not_at_all(client, monkeypatch, launched):
    bases = _with_base(monkeypatch, CLOSED)
    block = client.post(INJECTION, data=FIRM).text
    assert _choose(client, block, "annuler") == "" and not launched
    waiting = _choose(client, block, "ouvrir")
    assert _choose(client, waiting, "annuler") == "" and bases.now is OPENING and not launched  # un autre DAG peut attendre la même ouverture
    _choose(client, block, "sans")
    assert launched == [("etl-firm", "snap")]


def test_why_the_base_is_not_ready_is_said(client, monkeypatch, launched):
    _with_base(monkeypatch, State("erreur", error="Vault refuse l'accès."))
    assert "ne s&#39;est pas ouverte : Vault refuse l&#39;accès." in client.post(INJECTION, data=FIRM).text
    bases = _with_base(monkeypatch, OPEN)
    bases.answering = False  # docker garde le port ouvert, mais plus rien au bout
    assert "ne répond plus" in client.post(INJECTION, data=FIRM).text
    bases = _with_base(monkeypatch, CLOSED)
    bases.open = lambda config: State("erreur", error="Script de connexion introuvable.")  # refus que state() ne garde pas
    assert "Script de connexion introuvable." in _choose(client, client.post(INJECTION, data=FIRM).text, "ouvrir")
    _with_base(monkeypatch, CLOSED, db_name="", db_port=0)
    block = client.post(INJECTION, data=FIRM).text
    assert "pas renseignée" in block and "/clients/acme/configuration#base" in block and "Ouvrir la base et lancer" not in block
    assert not launched


def test_nothing_is_asked_without_airflow_or_configuration(client, monkeypatch, launched):
    _with_base(monkeypatch, CLOSED)
    monkeypatch.setattr(main.airflow, "live", False)
    assert "base-first" not in client.post(INJECTION, data=FIRM).text
    monkeypatch.setattr(main.airflow, "live", True)
    monkeypatch.setattr(main.client_config, "load", lambda slug, *a: None)
    assert "base-first" not in client.post(INJECTION, data=FIRM).text and len(launched) == 2


def test_the_dag_of_a_resource_asks_too(client, monkeypatch, launched):
    _with_base(monkeypatch, CLOSED)
    block = client.post("/actions/dag/etl-firm", data={"padoa_env": "snap", "slug": "acme"}).text
    assert "La base de Acme est fermée." in block and not launched
    _choose(client, block, "sans")
    assert launched == [("etl-firm", "snap")]


def test_prod_never_leaves_by_itself(client, monkeypatch, launched):
    bases = _with_base(monkeypatch, CLOSED)
    monkeypatch.setattr(main, "PADOA_ENVS", ["snap", "prod"])
    prod = FIRM | {"padoa_env": "prod"}
    block = client.post(INJECTION, data=prod, headers={"HX-Prompt": "PROD"}).text
    assert "est fermée" in block and "Ouvrir la base et lancer" not in block and "hx-prompt=" in block
    bases.now = OPENING
    assert "every 2s" not in client.post(INJECTION, data=prod, headers={"HX-Prompt": "PROD"}).text
    client.post(INJECTION, data=prod | {"base": "ouvrir"}, headers={"HX-Prompt": "PROD"})
    assert not bases.opened and "tape PROD" in _choose(client, block, "sans") and not launched
    url, data = _sent_again(block, "sans")
    client.post(url, data=data, headers={"HX-Prompt": "PROD"})
    assert launched == [("etl-firm", "prod")]


def _chains(monkeypatch, tmp_path) -> ChainRunner:
    runner = ChainRunner(tmp_path / "chaines.json", main.dag_chains.launch)
    runner.refuse = WIRED.refuse
    monkeypatch.setattr(main, "dag_chains", runner)
    return runner


def test_a_chain_keeps_its_dags_and_order_while_the_base_opens(client, monkeypatch, launched, tmp_path):
    bases, chains = _with_base(monkeypatch, CLOSED), _chains(monkeypatch, tmp_path)
    form = {"padoa_env": "snap", "dag_id": ["etl-firm", "etl-employee"], "ordre": "etl-employee,etl-firm", "reparer": "1"}
    block = client.post("/actions/chaine/acme", data=form).text
    assert "La base de Acme est fermée." in block and not chains.chains
    block = _choose(client, block, "ouvrir")
    bases.now = OPEN
    _choose(client, block, "attendre")
    chain = chains.get(1)
    assert [s.dag_id for s in chain.steps] == ["etl-employee", "etl-firm"] and chain.repair and not chain.without_base


def test_a_chain_stops_when_the_base_closes_and_starts_again_once_open(client, monkeypatch, launched, tmp_path):
    bases, chains = _with_base(monkeypatch, OPEN), _chains(monkeypatch, tmp_path)
    monkeypatch.setattr(main.airflow, "trigger_dag",  # après le premier DAG, la base se ferme
                        lambda dag_id, env, *a, **k: launched.append(dag_id) or setattr(bases, "now", CLOSED) or ActionResult(True, "parti", simulated=False))
    chain = chains.start("acme", "Acme", "snap", ["etl-firm", "etl-employee"])
    assert launched == ["etl-firm"] and chain.steps[1].status == BASE_CLOSED and chain.to_validate
    page = client.get("/deploiements/acme").text
    assert "base fermée" in page and "employee sur snap" in page and "Passer outre" not in page
    assert "est fermée." in client.post("/agents/chaines/1/relancer").text and launched == ["etl-firm"]
    bases.now = OPEN
    client.post("/agents/chaines/1/relancer")
    assert launched == ["etl-firm", "etl-employee"] and not chain.running


def test_a_chain_started_without_the_base_is_not_stopped_by_it(client, monkeypatch, launched, tmp_path):
    _with_base(monkeypatch, CLOSED)
    chains = _chains(monkeypatch, tmp_path)
    client.post("/actions/chaine/acme", data={"padoa_env": "snap", "dag_id": ["etl-firm", "etl-employee"], "base": "sans"})
    assert [dag for dag, _ in launched] == ["etl-firm", "etl-employee"]
    assert ChainRunner(tmp_path / "chaines.json", None).get(chains.chains[0].id).without_base  # gardé après un redémarrage


def test_a_repaired_dag_is_asked_inside_its_report(repairs_app, monkeypatch):
    bases, page = _with_base(monkeypatch, CLOSED), TestClient(main.app)
    monkeypatch.setattr(main.airflow, "preview", lambda dag_id, env: ActionResult(True, ""))
    url = "/deploiements/client-demo/reparations/61/relancer"
    section = page.post(url).text
    assert 'id="reparation-61"' in section and "est fermée." in section and "base-first" in section
    ok, said = main._verify_repair(main.repair_log.get(61))  # relance automatique après une correction : rien ne part, et c'est dit
    assert not ok and "est fermée." in said and not repairs_app.launched
    assert "base-first" not in _choose(page, section, "annuler") and not repairs_app.launched
    waiting = _choose(page, section, "ouvrir")
    assert "<section" not in waiting and "Ouverture de la base" in waiting
    bases.now = OPEN
    done = _choose(page, waiting, "attendre")
    assert "<section" not in done and "base-first" not in done and "lancé" in done and len(repairs_app.launched) == 1


def test_a_repair_keeps_the_choice_to_leave_without_the_base(repairs_app, monkeypatch, tmp_path):
    _with_base(monkeypatch, CLOSED)
    chains = _chains(monkeypatch, tmp_path)
    stopped = Step("demo_etl_firm", "réparation à valider", repair_run=61)
    chains.chains = [DagChain(1, "client-demo", "Démo", "snap", [stopped], datetime.now(), status="arrêtée à l'étape 1", without_base=True)]
    reran = []
    monkeypatch.setattr(chains, "rerun", lambda chain_id, without_base: reran.append((chain_id, without_base)) or (True, "reparti"))
    assert main._verify_repair(main.repair_log.get(61)) == (True, "reparti") and reran == [(1, True)]


def test_the_state_is_read_once_so_a_waiting_launch_is_never_lost(client, monkeypatch, launched):
    """Le tunnel finit de s'ouvrir pendant la vérification : le bloc attend encore, il ne repasse pas en question."""
    bases = _with_base(monkeypatch, OPENING)
    states = iter([OPENING, OPEN, OPEN, OPEN])
    bases.state = lambda config: next(states)
    block = client.post(INJECTION, data=FIRM).text
    assert "is-opening" in block and "Ouverture de la base" in block
    _choose(client, block, "attendre")
    assert launched == [("etl-firm", "snap")]


def test_only_a_real_answer_counts():
    """Un port ouvert dont personne ne répond (tunnel mort) n'est pas une base ouverte."""
    def serve(server, reply):
        with server, server.accept()[0] as conn:
            assert conn.recv(8) == bytes.fromhex("0000000804d2162f")  # ni identifiant, ni requête
            if reply:
                conn.sendall(reply)

    for reply in (b"N", b""):
        server = socket.create_server(("127.0.0.1", 0))
        port = server.getsockname()[1]
        thread = threading.Thread(target=serve, args=(server, reply))
        thread.start()
        assert answers(port) is bool(reply)
        thread.join()
        assert not answers(port)  # port fermé


def test_an_unreadable_configuration_stops_the_launch_and_says_so(client, monkeypatch, launched):
    """Un yaml client mal retouché : le DAG ne part pas, et un enchaînement s'arrête en le disant au lieu de planter."""
    _with_base(monkeypatch, OPEN)

    def broken(slug, *a):
        raise main.client_config.UnreadableConfig("Configuration illisible : corrige config/clients/acme.yaml, ligne 2.")
    monkeypatch.setattr(main.client_config, "load", broken)
    answer = client.post(INJECTION, data=FIRM, headers={"HX-Request": "true"})
    assert answer.status_code == 200 and "acme.yaml, ligne 2" in answer.text and launched == []
    assert "acme.yaml, ligne 2" in main._base_check(main.fiches.get_deployment("acme"))[0]
