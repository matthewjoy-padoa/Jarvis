"""Jarvis.app (deploy/mac) : scripts shell valides, et chaque champ du modèle AppleScript rempli par jarvis-app.sh."""
import re
import subprocess

from deploy_hub.config import PROJECT_ROOT

MAC = PROJECT_ROOT / "deploy" / "mac"


def test_the_mac_scripts_are_valid_shell():
    for script in ("jarvis-app.sh", "jarvis-tunnel.sh"):
        subprocess.run(["sh", "-n", str(MAC / script)], check=True)


def test_every_field_of_the_applescript_is_filled_by_the_build_script():
    fields = set(re.findall(r"__[A-Z]+__", (MAC / "Jarvis.applescript").read_text(encoding="utf-8")))
    filled = set(re.findall(r"s\|(__[A-Z]+__)\|", (MAC / "jarvis-app.sh").read_text(encoding="utf-8")))
    assert fields and fields == filled
