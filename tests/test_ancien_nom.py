"""Ancien nom du paquet (deploy_hub) : les commandes déjà en place (services, tâches planifiées, Jarvis lancés avant le
renommage) continuent de marcher et mènent au paquet jarvis."""
import subprocess
import sys

import pytest


def test_the_old_app_address_serves_the_same_app():
    import deploy_hub.main
    import jarvis.main

    assert deploy_hub.main.app is jarvis.main.app


@pytest.mark.parametrize("module", ["air", "air_jarvis"])
def test_the_old_command_line_names_still_run(module):
    old = subprocess.run([sys.executable, "-m", f"deploy_hub.{module}", "--help"], capture_output=True, text=True)
    new = subprocess.run([sys.executable, "-m", f"jarvis.{module}", "--help"], capture_output=True, text=True)
    assert old.returncode == new.returncode == 0
    body = lambda run: [line.strip() for line in run.stdout.splitlines()[1:]]  # la première ligne porte le nom appelé
    assert body(old) == body(new)
