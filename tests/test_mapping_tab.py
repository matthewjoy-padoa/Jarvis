"""Onglet Mapping : DAGs de mapping du client (sans ressource), lancés comme les injections."""

import json

import pytest
from fastapi.testclient import TestClient

from jarvis import main
from jarvis.models import Deployment
from jarvis.sources import dags as dag_catalogue
from jarvis.sources.airflow import AirflowSource

CATALOGUE = {"clients": {
    "acme-uegar": {"logiciel": "uegar", "dags": {"acme-uegar-etl-firm": {"type": "etl", "ressources": ["firm"]}}, "mappings": {
        "acme-uegar-reverse-mappings": "reverse-mappings",
        "acme-uegar-mapping-tracking": "mapping-tracking",
        "acme-uegar-mapping-standard": "mapping-standard",
        "acme-uegar-mapping-location": "mapping-location",
    }},
}}


@pytest.fixture
def catalogue(tmp_path, monkeypatch):
    path = tmp_path / "catalogue.json"
    path.write_text(json.dumps(CATALOGUE))
    monkeypatch.setattr(dag_catalogue, "CATALOGUE", path)
    return path


@pytest.fixture
def app(catalogue, monkeypatch):
    d = Deployment(slug="acme", client="Acme", software="Uegar", orchestrator=["acme-uegar"])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d if slug == "acme" else None)
    monkeypatch.setattr(main.fiches, "list_deployments", lambda: [d])
    monkeypatch.setattr(main, "airflow", AirflowSource(""))
    return TestClient(main.app)


def test_mappings_in_a_fixed_order_with_what_jarvis_can_launch(catalogue):
    maps = dag_catalogue.mappings_for(["acme-uegar"])
    assert [m.type for m in maps] == ["mapping-location", "mapping-standard", "reverse-mappings", "mapping-tracking"]
    assert [m.kind.launch for m in maps] == ["stack", "stack", "sans stack", "airflow"]
    assert maps[0].kind.label == "Lieux" and dag_catalogue.mappings_for(["autre"]) == []


def test_launchable_mappings_are_known_dags_but_not_tracking(catalogue):
    assert dag_catalogue.known_dag(["acme-uegar"], "acme-uegar-mapping-standard")
    assert dag_catalogue.known_dag(["acme-uegar"], "acme-uegar-reverse-mappings")
    assert not dag_catalogue.known_dag(["acme-uegar"], "acme-uegar-mapping-tracking")  # paramètres à fournir dans Airflow


def test_mapping_tab_lists_the_dags_with_their_launch_forms(app):
    html = app.get("/deploiements/acme/mapping").text
    assert 'href="/deploiements/acme/mapping"' in html  # l'onglet existe dans la fiche
    for dag_id in ("acme-uegar-mapping-location", "acme-uegar-mapping-standard", "acme-uegar-reverse-mappings"):
        assert f'name="dag_id" value="{dag_id}"' in html
    assert 'value="acme-uegar-mapping-tracking"' not in html and "à lancer depuis Airflow" in html
    assert "sans stack" in html and '<option value="snap">' in html


def test_a_mapping_dag_launches_through_the_injection_route(app, fake_airflow):
    r = app.post("/actions/injection/acme", data={"dag_id": "acme-uegar-mapping-standard", "padoa_env": "snap", "card": "Mapping Standard"})
    assert "acme-uegar-mapping-standard lancé sur snap" in r.text
    assert main.dag_watch.watches[0].customer == "acme-uegar"  # suivi rattaché au client du catalogue
    refused = app.post("/actions/injection/acme", data={"dag_id": "acme-uegar-mapping-tracking", "padoa_env": "snap"})
    assert "pas un DAG de Acme" in refused.text


def test_without_mapping_the_tab_says_why(app, monkeypatch, tmp_path):
    empty = tmp_path / "vide.json"
    empty.write_text(json.dumps({"clients": {}}))
    monkeypatch.setattr(dag_catalogue, "CATALOGUE", empty)
    assert "Aucun DAG de mapping pour Acme" in app.get("/deploiements/acme/mapping").text
