"""Bouton « Base » de la fiche d'un client : tunnel vers sa base, ouvert par le script de connexion de l'équipe."""

import re
import socket
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from jarvis import client_config, main
from jarvis.client_config import ClientConfig, ConfigError, from_form
from jarvis.sources import client_db
from jarvis.sources.client_db import ClientDatabases, State

PAGE = "0123456789abcdef0123456789abcdef"
# Faux script de connexion : dit ce que dit le vrai (connexion à Vault attendue, identifiants affichés, fin), selon FAKE_DB.
SCRIPT = r'''
echo "args=$1 container=$CHISEL_CONTAINER_NAME port=$LOCAL_PORT" > "$FAKE_OUT"
if [ "$FAKE_DB" = refus ]; then echo "Error making API request. Code: 403. * permission denied"; return 1; fi
if [ "$FAKE_DB" = pris ]; then echo "docker: Error response from daemon: Bind for 0.0.0.0 failed: port is already allocated."; return 125; fi
if [ "$FAKE_DB" = vault ]; then
  printf 'Complete the login via your OIDC provider. Launching browser to:\n\n    https://coffre.test/auth?state=abc\n\n\nWaiting for OIDC authentication to complete...\n'
  while [ ! -e "$FAKE_OUT.connecte" ]; do sleep 0.05; done
fi
echo 'Creating chisel VPN'
echo "+ export PGPASSWORD=motdepasse-secret"
if [ "$FAKE_DB" = muette ]; then echo '[!] Something went wrong!'; else echo '[+] You are all set!'; fi
'''


@pytest.fixture
def builder(tmp_path, monkeypatch):
    (tmp_path / "builder" / "tools").mkdir(parents=True)
    (tmp_path / "builder" / "tools" / "connect_db.sh").write_text(SCRIPT)
    monkeypatch.setenv("DB_BUILDER_DIR", str(tmp_path / "builder"))
    monkeypatch.setenv("FAKE_OUT", str(tmp_path / "vu"))
    return tmp_path


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _config(port: int | None = None) -> ClientConfig:
    return ClientConfig(slug="acme-sst", client="Acme", page_id=PAGE, db_name="base-acme-1", db_port=port or _free_port())


def _until(databases, config, *statuses) -> State:
    end = time.time() + 10
    while (state := databases.state(config)).status not in statuses and time.time() < end:
        time.sleep(0.05)
    return state


def test_the_base_of_a_client_is_set_in_its_configuration(tmp_path):
    cfg = from_form({"client": "Acme", "page_id": PAGE, "db_name": " base-acme-1 ", "db_port": "15432"})
    assert (cfg.db_name, cfg.db_port) == ("base-acme-1", 15432)
    path = client_config.save(cfg, tmp_path, new=True)
    assert "db_name: base-acme-1" in path.read_text() and client_config.load("acme", tmp_path).db_port == 15432
    assert "db_" not in ClientConfig(slug="b", client="B", page_id=PAGE).to_yaml()  # sans base : aucune clé dans le yaml
    for form in ({"db_name": "base; rm -rf /", "db_port": "15432"}, {"db_name": "base", "db_port": "80"}, {"db_name": "base"}):
        with pytest.raises(ConfigError, match="Base de données"):
            from_form({"client": "Acme", "page_id": PAGE, **form})


def test_what_prevents_opening_a_base(builder, monkeypatch):
    databases = ClientDatabases()
    assert databases.problem(_config()) == "" and client_db.container("acme-sst") == "chisel_acme_sst"
    assert "non renseignée" in databases.problem(ClientConfig(slug="a", client="A", page_id=PAGE))
    assert "invalide" in databases.problem(ClientConfig(slug="a", client="A", page_id=PAGE, db_name="x; y", db_port=15432))
    monkeypatch.setenv("DB_BUILDER_DIR", str(builder / "ailleurs"))
    state = databases.open(_config())
    assert state.status == "erreur" and "DB_BUILDER_DIR" in state.error


def test_opening_asks_for_the_vault_login_then_goes_on_alone(builder, monkeypatch):
    """Jeton Vault absent : le lien de connexion est proposé ; la connexion faite, le script reprend et le tunnel s'ouvre.
    Rien de la sortie du script n'est gardé, surtout pas les identifiants de la base."""
    monkeypatch.setenv("FAKE_DB", "vault")
    databases, config = ClientDatabases(), _config()
    assert databases.state(config).status == "fermé"
    assert databases.open(config).status == "ouverture"
    waiting = _until(databases, config, "vault")
    assert (waiting.status, waiting.login_url) == ("vault", "https://coffre.test/auth?state=abc")
    assert databases.open(config) is waiting  # second clic pendant l'attente : pas de second script
    assert (builder / "vu").read_text().strip() == f"args=base-acme-1 container=chisel_acme_sst port={config.db_port}"
    with socket.socket() as tunnel:  # le tunnel du script : ici, un port qui écoute
        tunnel.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        tunnel.bind(("127.0.0.1", config.db_port))
        tunnel.listen()
        (builder / "vu.connecte").touch()
        opened = _until(databases, config, "ouvert")
        assert opened == State("ouvert") and not databases._runs and not databases._procs
    assert databases.state(config).status == "fermé"  # tunnel disparu : l'état se lit sur le port
    assert "secret" not in repr(waiting) + repr(opened)


@pytest.mark.parametrize(("mode", "said"), [("refus", "Vault refuse"), ("muette", "la base ne répond pas")])
def test_a_failed_opening_says_why_without_showing_the_output(builder, monkeypatch, mode, said):
    monkeypatch.setenv("FAKE_DB", mode)
    databases, config = ClientDatabases(), _config()
    databases.open(config)
    failed = _until(databases, config, "erreur")
    assert failed.status == "erreur" and said in failed.error and "secret" not in failed.error and "403" not in failed.error
    assert databases.state(config) is failed  # l'erreur reste affichée jusqu'au prochain essai


def test_closing_removes_the_container_and_cancels_a_pending_login(builder, monkeypatch):
    monkeypatch.setenv("FAKE_DB", "vault")
    databases, config, removed = ClientDatabases(), _config(), []
    databases.open(config)
    _until(databases, config, "vault")
    proc = databases._procs[config.slug]
    real = subprocess.run
    monkeypatch.setattr(client_db.subprocess, "run", lambda cmd, **kw: removed.append(cmd) or real(["true"], **kw))
    assert databases.close(config).status == "fermé" and removed == [["docker", "rm", "-f", "chisel_acme_sst"]]
    assert proc.wait(timeout=5) < 0  # le script en attente de Vault est arrêté


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(main.fiches, "clients_dir", tmp_path / "config" / "clients")
    return TestClient(main.app)


def test_the_base_button_of_a_client_page(app, builder, monkeypatch):
    app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE}, follow_redirects=False)
    assert 'hx-get="/clients/acme/base"' in app.get("/deploiements/acme/synthese").text
    assert "Base : à renseigner" in app.get("/clients/inconnu/base").text  # client sans configuration : rien à ouvrir
    form = app.get("/clients/acme/configuration").text
    assert 'name="db_name"' in form and 'name="db_port"' in form
    assert app.get("/jarvis/ports").text == ""  # aucun client n'a encore de port : rien à transférer pour Jarvis.app
    port = _free_port()
    app.post("/clients/enregistrer", data={"existing_slug": "acme", "client": "Acme", "page_id": PAGE, "db_name": "base-acme-1", "db_port": str(port)}, follow_redirects=False)
    assert "Ouvrir la base" in app.get("/clients/acme/base").text
    assert app.get("/jarvis/ports").text == str(port)  # le port saisi : Jarvis.app l'ajoute à son tunnel
    monkeypatch.setenv("FAKE_DB", "vault")
    monkeypatch.setattr(main, "databases", ClientDatabases())
    assert "Ouverture de la base" in app.post("/clients/acme/base", data={"action": "ouvrir"}).text
    _until(main.databases, client_config.load("acme"), "vault")
    asked = app.get("/clients/acme/base").text
    assert 'href="https://coffre.test/auth?state=abc"' in asked and 'hx-trigger="every 2s, jarvis-base from:body"' in asked and "Se connecter à Vault" in asked
    monkeypatch.setattr(client_db.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""))
    assert "Ouvrir la base" in app.post("/clients/acme/base", data={"action": "couper"}).text
    assert app.post("/clients/inconnu/base", data={"action": "ouvrir"}).status_code == 404
    assert 'name="DB_BUILDER_DIR"' in app.get("/reglages").text


def test_the_first_click_asks_for_the_base_then_remembers_it(app, builder, monkeypatch):
    """La base d'un client n'est écrite nulle part : au premier « Ouvrir la base », une fenêtre demande son nom et un port
    (proposé : le premier libre), les garde dans la configuration du client, puis le tunnel s'ouvre. Ensuite, la roue
    dentée rouvre la même fenêtre pour les modifier."""
    monkeypatch.setenv("FAKE_DB", "vault")
    monkeypatch.setattr(main, "databases", ClientDatabases())
    monkeypatch.setattr(client_db, "listening", lambda port: False)  # un vrai tunnel de cette machine peut tenir le premier port
    removed = []
    monkeypatch.setattr(client_db.subprocess, "run", lambda cmd, **kw: removed.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    for name, end in (("Acme", "a"), ("Autre", "b")):
        app.post("/clients/enregistrer", data={"client": name, "page_id": PAGE[:-1] + end}, follow_redirects=False)
    first = app.get("/clients/acme/base").text
    assert "Ouvrir la base" in first and "showModal()" in first and "hx-post" not in first.split("<dialog")[0]  # le clic ouvre la fenêtre
    assert "Enregistrer et ouvrir" in first and f'value="{client_config.DB_FIRST_PORT}"' in first and "client-db-edit" not in first
    assert 'hx-on::load=' not in first  # fermée tant qu'on ne clique pas
    assert 'name="db_name" value="integration-db-acme-cnpg"' in first and "vérifie-le" in first  # nom habituel proposé, pas imposé
    refused = app.post("/clients/acme/base", data={"action": "ouvrir", "db_name": "Base Acme", "db_port": "15440"}).text
    assert "un nom en minuscules" in refused and 'value="Base Acme"' in refused and re.search(r'<span class="client-db"[^>]* hx-on::load="this.querySelector\(\'dialog\'\).showModal\(\)"', refused)
    assert not main.databases._runs and client_config.load("acme").db_name == ""  # rien de lancé, rien d'écrit
    port = _free_port()
    assert "Ouverture de la base" in app.post("/clients/acme/base", data={"action": "ouvrir", "db_name": " base-acme-1 ", "db_port": str(port)}).text
    saved = client_config.load("acme")
    assert (saved.db_name, saved.db_port) == ("base-acme-1", port)
    _until(main.databases, saved, "vault")
    assert (builder / "vu").read_text().strip() == f"args=base-acme-1 container=chisel_acme port={port}"
    assert "<dialog" not in app.get("/clients/acme/base").text  # pas de modification pendant une ouverture
    closed = app.post("/clients/acme/base", data={"action": "couper"}).text
    assert "client-db-edit" in closed and 'value="base-acme-1"' in closed and ">Enregistrer<" in closed
    assert "integration-db-acme-cnpg" not in closed  # une fois la base connue, plus de proposition
    twin = app.post("/clients/autre/base", data={"action": "ouvrir", "db_name": "base-autre", "db_port": str(port)}).text
    assert f"le port {port} est déjà celui de Acme" in twin and client_config.load("autre").db_name == ""
    assert client_config.free_db_port() == client_config.DB_FIRST_PORT  # le port d'Acme n'est pas le premier proposé
    removed.clear()
    other = _free_port()
    edited = app.post("/clients/acme/base", data={"action": "enregistrer", "db_name": "base-acme-2", "db_port": str(other)}).text
    saved = client_config.load("acme")
    assert (saved.db_name, saved.db_port) == ("base-acme-2", other) and "Ouvrir la base" in edited and not main.databases._runs
    assert removed == [["docker", "rm", "-f", "chisel_acme"]]  # le tunnel de l'ancien réglage est coupé
    app.post("/clients/acme/base", data={"action": "enregistrer", "db_name": "base-acme-2", "db_port": str(other)})
    assert len(removed) == 1  # rien de changé : rien de coupé
    assert "indique le nom" in app.post("/clients/acme/base", data={"action": "enregistrer", "db_name": "", "db_port": str(other)}).text


@pytest.fixture
def tunnel():
    """Un port de cette machine qui répond, comme celui d'un tunnel ouvert."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(20)
        yield s.getsockname()[1]


@pytest.fixture
def cut(monkeypatch):
    """Les bases dont le tunnel est coupé (aucun docker)."""
    closed = []
    monkeypatch.setattr(main, "databases", ClientDatabases())
    monkeypatch.setattr(main.databases, "close", lambda config: closed.append((config.slug, config.db_name, config.db_port)) or State())
    return closed


def _saved(app, **form):
    return app.post("/clients/enregistrer", data={"client": "Acme", "page_id": PAGE, **form}, follow_redirects=False)


def test_retiring_a_client_cuts_its_tunnel(app, cut):
    _saved(app, db_name="base-acme", db_port="15440")
    app.post("/clients/acme/retirer", follow_redirects=False)
    assert cut == [("acme", "base-acme", 15440)]  # sinon le prochain client sur ce port lirait la base d'Acme
    _saved(app, client="Autre")
    app.post("/clients/autre/retirer", follow_redirects=False)
    assert len(cut) == 1  # sans base : rien à couper


def test_changing_the_base_in_the_configuration_cuts_the_old_tunnel_only_then(app, cut):
    _saved(app, db_name="base-acme", db_port="15440")
    _saved(app, existing_slug="acme", db_name="base-acme", db_port="15440", software="Pulse")
    assert cut == []  # ni le nom ni le port ne changent
    _saved(app, existing_slug="acme", db_name="base-neuve", db_port="15440")
    _saved(app, existing_slug="acme", db_name="base-neuve", db_port="15441")
    _saved(app, existing_slug="acme")  # base effacée
    assert cut == [("acme", "base-acme", 15440), ("acme", "base-neuve", 15440), ("acme", "base-neuve", 15441)]


def test_the_base_does_not_change_while_a_dag_of_the_client_runs(app, cut, monkeypatch):
    """Couper le tunnel sous un DAG le ferait échouer : ni « Configurer » ni la fenêtre du bouton « Base » ne le font."""
    from types import SimpleNamespace
    _saved(app, db_name="base-acme", db_port="15440")
    window = {"action": "enregistrer", "db_name": "base-acme", "db_port": "15441"}
    running = SimpleNamespace(running=True, slug="acme")
    for watches, chains in (([running], []), ([], [running])):  # entre deux DAGs d'un enchaînement, aucun run ne tourne
        with monkeypatch.context() as during:
            during.setattr(main, "dag_watch", SimpleNamespace(watches=watches))
            during.setattr(main.dag_chains, "chains", chains)
            refused = _saved(app, existing_slug="acme", db_name="base-acme", db_port="15441")
            assert refused.status_code == 200 and "Un DAG de Acme tourne encore" in refused.text
            assert "Un DAG de Acme tourne encore" in app.post("/clients/acme/base", data=window).text
            assert _saved(app, existing_slug="acme", db_name="base-acme", db_port="15440", software="Pulse").status_code == 303  # base inchangée
    monkeypatch.setattr(main, "_departures", [main._Departure("acme", "acme-etl-firm", "snap")])  # il part : pas encore de suivi
    assert "Un DAG de Acme tourne encore" in app.post("/clients/acme/base", data=window).text and main._branch_busy()
    monkeypatch.setattr(main, "_departures", [])
    assert cut == [] and client_config.load("acme").db_port == 15440
    app.post("/clients/acme/base", data=window)
    assert cut == [("acme", "base-acme", 15440)] and client_config.load("acme").db_port == 15441


def test_the_proposed_port_is_not_one_that_already_answers(app, monkeypatch, tunnel):
    monkeypatch.setattr(client_config, "DB_FIRST_PORT", tunnel)
    _saved(app)
    page = app.get("/clients/acme/base").text
    assert "Ouvrir la base" in page and f'name="db_port" type="number" min="1024" max="65535" value="{tunnel}"' not in page


def test_a_failed_opening_is_not_hidden_by_a_port_that_answers(app, builder, monkeypatch, tunnel):
    """Port déjà pris par un autre tunnel, ou tunnel lancé sans base au bout : le port répond, la base n'est pas ouverte."""
    monkeypatch.setenv("FAKE_DB", "pris")
    databases, config = ClientDatabases(), _config(tunnel)
    assert databases.state(config).status == "ouvert"  # ouvert à la main, sans essai raté : reste admis
    databases.open(config)
    failed = _until(databases, config, "erreur", "ouvert")
    assert failed.status == "erreur" and "déjà pris" in failed.error
    monkeypatch.setattr(main, "databases", databases)
    _saved(app, slug="acme-sst", db_name=config.db_name, db_port=str(tunnel))
    page = app.get("/clients/acme-sst/base").text
    assert "déjà pris" in page and "Réessayer" in page and '{"action": "couper"}' in page  # « Couper » oublie l'erreur
    monkeypatch.setattr(client_db.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""))
    assert databases.close(config).status == "ouvert"


def test_stopping_jarvis_stops_a_script_waiting_for_vault(builder, monkeypatch):
    monkeypatch.setenv("FAKE_DB", "vault")
    databases, config = ClientDatabases(), _config()
    databases.open(config)
    _until(databases, config, "vault")
    proc = databases._procs[config.slug]
    databases.shutdown()
    assert proc.wait(timeout=5) < 0


# --- vérification SQL du rapport des réparations

ENV_SCRIPT = r'''
echo "+ export PGPASSWORD=motdepasse-secret"; set -x
if [ "$FAKE_DB" = expire ]; then vault login -method=oidc; fi
docker rm -f tunnel
export PGUSER=lecteur PGPORT="$LOCAL_PORT" PGPASSWORD=motdepasse-secret
set +x
'''
PSQL = r'''#!/bin/bash
printf '%s\n' "$PGDATABASE|$PGPORT|$PGUSER|$PGOPTIONS" "${@: -1}" > "$FAKE_OUT.psql"
if [ "$FAKE_DB" = refus ]; then echo 'ERROR:  relation "x" does not exist' >&2; exit 1; fi
printf 'total,"avec virgule"\n'; for i in $(seq 60); do echo "$i,\"a,b\""; done
'''


@pytest.fixture
def asked(builder, monkeypatch):
    (builder / "builder" / "tools" / "connect_db.sh").write_text(ENV_SCRIPT)
    (builder / "bin").mkdir()
    for name, text in {"psql": PSQL, "docker": '#!/bin/bash\ntouch "$FAKE_OUT.docker"\n', "vault": '#!/bin/bash\ntouch "$FAKE_OUT.vault"\n'}.items():
        (builder / "bin" / name).write_text(text)
        (builder / "bin" / name).chmod(0o755)
    import os
    monkeypatch.setenv("PATH", f"{builder / 'bin'}:{os.environ['PATH']}")
    monkeypatch.setattr(ClientDatabases, "state", lambda self, config: State("ouvert"))
    return builder


def test_a_check_reads_through_the_open_tunnel_and_nothing_else(asked):
    config = _config(15432)
    answer = ClientDatabases().ask(config, lambda: "acme_2026", "SELECT count(*) AS total FROM t -- note\n;")
    assert (answer.error, answer.columns, len(answer.rows), answer.more) == ("", ("total", "avec virgule"), 50, True) and answer.rows[0] == ("1", "a,b")
    seen = (asked / "vu.psql").read_text()
    assert seen.startswith("acme_2026|15432|lecteur|-c default_transaction_read_only=on") and "SELECT * FROM (\nSELECT count(*)" in seen and "LIMIT 51" in seen
    assert not (asked / "vu.docker").exists()  # le tunnel ouvert n'est pas relancé


def test_a_check_that_cannot_run_says_why(asked, monkeypatch):
    config, bases = _config(15432), ClientDatabases()
    for sql in ("DELETE FROM t", "SELECT 1; DROP TABLE t", "", r"\! ls"):
        assert "requête" in bases.ask(config, lambda: "b", sql).error
    assert not (asked / "vu.psql").exists()
    monkeypatch.setenv("FAKE_DB", "refus")
    assert "does not exist" in bases.ask(config, lambda: "b", "WITH a AS (SELECT 1) SELECT * FROM a").error
    monkeypatch.setenv("FAKE_DB", "expire")
    assert "Vault" in bases.ask(config, lambda: "b", "SELECT 1").error and not (asked / "vu.vault").exists()
    monkeypatch.setattr(ClientDatabases, "state", lambda self, config: State("fermé"))
    assert "pas ouverte" in bases.ask(config, lambda: "b", "SELECT 1").error
