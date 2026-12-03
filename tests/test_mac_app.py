"""Jarvis.app (deploy/mac) : scripts shell valides, et les réglages lus par Jarvis.swift écrits dans Info.plist par jarvis-app.sh."""
import re
import subprocess

from jarvis.config import PROJECT_ROOT

MAC = PROJECT_ROOT / "deploy" / "mac"


def test_the_mac_scripts_are_valid_shell():
    for script in ("jarvis-app.sh", "jarvis-tunnel.sh"):
        subprocess.run(["sh", "-n", str(MAC / script)], check=True)


def test_the_tunnel_forwards_the_ssh_agent_and_jarvis_reads_it_through_a_stable_link():
    """Jarvis lancé par l'app gardait l'agent SSH de la session qui l'avait démarré : cette session finie, plus de git fetch
    ni de git push. La connexion du tunnel, elle, dure : elle transfère l'agent et tient un lien à jour, que Jarvis lit.
    Le comportement est essayé pour de bon sur une VM au moment de la PR ; ici, les pièces sont en place."""
    script = (MAC / "jarvis-tunnel.sh").read_text(encoding="utf-8")
    link = "$HOME/.ssh/jarvis-agent.sock"
    assert f'ln -sfn "$SSH_AUTH_SOCK" "{link}"' in script and "while kill -0 $PPID" in script  # sur la VM, sans orphelin
    assert '-o ForwardAgent=yes $forwards "$host" "$keep_agent"' in script and "ssh -N -o" not in script  # -N : pas d'agent
    assert f'"SSH_AUTH_SOCK={link} uv run uvicorn' in script  # Jarvis lancé par l'app
    assert "sleep 10\n        continue" not in script  # ports tous déjà servis : la connexion porte quand même l'agent
    service = (PROJECT_ROOT / "deploy" / "jarvis.service").read_text(encoding="utf-8")
    assert "Environment=SSH_AUTH_SOCK=%h/.ssh/jarvis-agent.sock" in service  # Jarvis lancé par son service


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
