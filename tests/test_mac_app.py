"""Jarvis.app (deploy/mac) : scripts shell valides, et les réglages lus par Jarvis.swift écrits dans Info.plist par jarvis-app.sh."""
import re
import subprocess

from jarvis.config import PROJECT_ROOT

MAC = PROJECT_ROOT / "deploy" / "mac"


def test_the_mac_scripts_are_valid_shell():
    for script in ("jarvis-app.sh", "jarvis-tunnel.sh"):
        subprocess.run(["sh", "-n", str(MAC / script)], check=True)


def test_the_settings_read_by_the_app_are_written_by_the_build_script():
    read = set(re.findall(r'info\["(\w+)"\]', (MAC / "Jarvis.swift").read_text(encoding="utf-8")))
    written = set(re.findall(r"<key>(\w+)</key>", (MAC / "jarvis-app.sh").read_text(encoding="utf-8")))
    assert read == {"JarvisHost", "JarvisPorts", "JarvisDir"} and read <= written
