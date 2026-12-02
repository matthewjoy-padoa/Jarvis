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


def test_the_app_icon_is_a_full_size_mac_icon_read_by_the_build_script():
    """Jarvis.app prend une icône au format macOS (1024 px, marge transparente), pas le logo rond du navigateur."""
    from jarvis.config import PROJECT_ROOT
    mac = PROJECT_ROOT / "deploy" / "mac"
    png = (mac / "jarvis-icon.png").read_bytes()
    assert png.startswith(b"\x89PNG") and int.from_bytes(png[16:20], "big") == int.from_bytes(png[20:24], "big") == 1024
    script = (mac / "jarvis-app.sh").read_text()
    assert '"$here/jarvis-icon.png"' in script and "@2x.png" in script


def test_the_build_script_defines_every_variable_it_reads():
    """Le script tourne en « set -u » : une variable lue sans être définie l'arrête avant la compilation."""
    script = (MAC / "jarvis-app.sh").read_text()
    read = set(re.findall(r"\$\{?([a-z_]+)", script))
    defined = set(re.findall(r"^\s*(?:for )?([a-z_]+)(?:=| in )", script, re.M))
    assert read - defined == set()
