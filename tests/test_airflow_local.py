"""Bouton « Airflow » : l'Airflow local de l'orchestrator démarré depuis Jarvis (sources/airflow_local.py), avec une fausse
commande de démarrage et un vrai port à l'écoute."""
import socket
import sys
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jarvis import main
from jarvis.sources import airflow_local
from jarvis.sources.airflow_local import LocalAirflow, State


@pytest.fixture
def served():
    """Un port de la machine où « l'interface d'Airflow » répond."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        yield server.getsockname()[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def settle(airflow: LocalAirflow, url: str, timeout: float = 10) -> State:
    end = time.monotonic() + timeout
    while (state := airflow.state(url)).status == "démarrage" and time.monotonic() < end:
        time.sleep(0.05)
    return state


def test_the_port_is_read_from_the_airflow_address_when_it_is_on_this_machine():
    assert airflow_local.port("http://localhost:8080") == 8080 and airflow_local.port("http://127.0.0.1:9090/home") == 9090
    assert airflow_local.port("https://airflow.exemple.test") is None and airflow_local.port("") is None and airflow_local.port("http://[") is None


def test_the_start_command_is_the_team_one_unless_another_is_set(tmp_path, monkeypatch):
    monkeypatch.delenv("AIRFLOW_START", raising=False)
    assert airflow_local.command(tmp_path) == []  # pas de fichier compose dans le clone : rien à lancer
    (tmp_path / "docker").mkdir()
    (tmp_path / airflow_local.COMPOSE).write_text("services: {}\n")
    (tmp_path / airflow_local.COMPOSE_LINUX).write_text("services: {}\n")
    monkeypatch.setattr(airflow_local.sys, "platform", "darwin")
    assert airflow_local.command(tmp_path) == ["docker", "compose", "-f", "docker/docker-compose.local.yaml", "up", "-d", "--build"]
    monkeypatch.setattr(airflow_local.sys, "platform", "linux")  # sur la VM, l'équipe ajoute le fichier linux
    assert airflow_local.command(tmp_path)[2:6] == ["-f", "docker/docker-compose.local.yaml", "-f", "docker/docker-compose.linux.yaml"]
    monkeypatch.setenv("AIRFLOW_START", "make airflow-up")
    assert airflow_local.command(tmp_path) == ["make", "airflow-up"]


def test_airflow_already_up_is_not_started_again(tmp_path, monkeypatch, served):
    monkeypatch.setenv("AIRFLOW_START", f"{sys.executable} -c \"open('lance', 'w')\"")
    airflow, url = LocalAirflow(), f"http://localhost:{served}"
    assert airflow.state(url).status == "lancé" and airflow.start(tmp_path, url).status == "lancé"
    time.sleep(0.2)
    assert not (tmp_path / "lance").exists()  # la commande n'est pas partie


def test_a_start_runs_the_command_in_the_clone_and_says_how_it_ended(tmp_path, monkeypatch):
    url = f"http://localhost:{free_port()}"
    airflow = LocalAirflow()
    assert "AIRFLOW_BASE_URL" in airflow.start(tmp_path, "").error and "pas sur la machine de Jarvis" in airflow.start(tmp_path, "https://airflow.exemple.test").error
    monkeypatch.delenv("AIRFLOW_START", raising=False)
    assert "introuvable dans le clone" in airflow.start(tmp_path, url).error
    monkeypatch.setenv("AIRFLOW_START", f"{sys.executable} -c \"import sys; print('premier'); sys.exit('image introuvable')\"")
    started = airflow.start(tmp_path, url)
    assert started.status == "démarrage" and started.since and airflow.start(tmp_path, url) is started  # un démarrage à la fois
    failed = settle(airflow, url)
    assert failed.status == "erreur" and failed.error == "Le démarrage a échoué : image introuvable"  # sa dernière ligne, rien d'autre
    monkeypatch.setattr(airflow_local, "UP_TIMEOUT", 0.1)
    monkeypatch.setenv("AIRFLOW_START", f"{sys.executable} -c \"open('lance', 'w')\"")
    airflow.start(tmp_path, url)
    slow = settle(airflow, url)
    assert (tmp_path / "lance").exists() and slow.status == "erreur" and "l'interface ne répond pas encore" in slow.error
    monkeypatch.setenv("AIRFLOW_START", "commande-qui-n-existe-pas")
    airflow.start(tmp_path, url)
    assert "introuvable (commande-qui-n-existe-pas)" in settle(airflow, url).error


def test_a_badly_written_command_is_told_not_a_broken_page(tmp_path, monkeypatch):
    url = f"http://localhost:{free_port()}"
    monkeypatch.setenv("AIRFLOW_START", "docker compose -f 'local.yaml up")
    assert "mal écrite" in LocalAirflow().start(tmp_path, url).error
    monkeypatch.setattr(main, "airflow", SimpleNamespace(base_url=url))
    page = TestClient(main.app).get("/airflow/local")
    assert page.status_code == 200 and "corrige AIRFLOW_START" in page.text


def test_a_start_always_ends_whatever_the_command_prints(tmp_path, monkeypatch):
    url, airflow = f"http://localhost:{free_port()}", LocalAirflow()
    monkeypatch.setenv("AIRFLOW_START", f"{sys.executable} -c \"import os; os.write(2, bytes([233, 10])); os._exit(1)\"")  # pas de l'UTF-8
    airflow.start(tmp_path, url)
    assert settle(airflow, url).status == "erreur"


def test_the_airflow_button_on_the_client_screen(monkeypatch, served):
    c = TestClient(main.app, cookies={main.INTERFACE_COOKIE: "cockpit"})
    assert 'hx-get="/airflow/local"' in c.get("/deploiements/client-demo").text  # dans la barre de l'étape, sur l'écran du client
    monkeypatch.setattr(main, "airflow", SimpleNamespace(base_url=""))
    assert "Airflow : à régler" in c.get("/airflow/local").text and c.get("/jarvis/ports").text == ""
    port = free_port()
    monkeypatch.setattr(main, "airflow", SimpleNamespace(base_url=f"http://localhost:{port}"))
    monkeypatch.setattr(main.local_airflow, "problem", lambda repo, url: "")
    stopped = c.get("/airflow/local").text
    assert "Lancer Airflow" in stopped and 'hx-post="/airflow/local"' in stopped and "every 2s" not in stopped
    assert c.get("/jarvis/ports").text == str(port)  # annoncé à Jarvis.app, qui le transfère sur le poste
    monkeypatch.setattr(main.local_airflow, "start", lambda repo, url: State("démarrage", since=datetime.now()))
    starting = c.post("/airflow/local").text
    assert "Airflow démarre" in starting and 'hx-trigger="every 2s"' in starting and "Lancer Airflow" not in starting
    monkeypatch.setattr(main.local_airflow, "start", lambda repo, url: State("erreur", "Le démarrage a échoué : image introuvable"))
    assert "image introuvable" in c.post("/airflow/local").text and "Réessayer" in c.post("/airflow/local").text
    monkeypatch.setattr(main, "airflow", SimpleNamespace(base_url=f"http://localhost:{served}"))
    up = c.get("/airflow/local").text
    assert f"● Airflow · {served} ↗" in up and f'href="http://localhost:{served}"' in up and "Lancer Airflow" not in up
