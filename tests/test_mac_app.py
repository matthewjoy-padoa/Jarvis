"""Jarvis.app (deploy/mac) : scripts shell valides, réglages lus par Jarvis.swift écrits dans Info.plist par jarvis-app.sh,
et reprise de la connexion par jarvis-tunnel.sh (VM éteinte puis rallumée), joué pour de bon avec un faux ssh."""
import os
import queue
import re
import shutil
import subprocess
import threading
import time

import pytest

from jarvis.config import PROJECT_ROOT

MAC = PROJECT_ROOT / "deploy" / "mac"

# Faux programmes mis devant le PATH de jarvis-tunnel.sh. L'état de la « VM » tient en fichiers dans $FAKE : vm_up (elle
# répond), jarvis_up (Jarvis y tourne), ssh_error (le message de ssh quand elle ne répond pas), ports (ce que Jarvis
# annonce sur /jarvis/ports : les ports des bases des clients), taken_<port> (port déjà servi sur le poste), other_server
# (ce qui répond sur le port de Jarvis du poste n'est pas Jarvis : le serveur d'un autre programme).
FAKES = {
    "ssh": """#!/bin/sh
echo "ssh $*" >> "$FAKE/calls"
if [ ! -e "$FAKE/vm_up" ]; then
    cat "$FAKE/ssh_error" >&2 2>/dev/null || echo "ssh: connect to host 203.0.113.7 port 22: Operation timed out" >&2
    exit 255
fi
case " $* " in
    *" -O "*) exit 0 ;;  # un port ajouté à la connexion ouverte, ou retiré : fait
    *" sh -s "*)  # la séquence de connexion : joindre la VM, y lancer Jarvis s'il ne tourne pas
        echo "» ✓ Connecté à la VM"
        if rm "$FAKE/slow" 2>/dev/null; then touch "$FAKE/waiting"; /bin/sleep 1; exit 255; fi  # réseau figé : ssh attend
        if [ -e "$FAKE/jarvis_up" ]; then echo "» ✓ Jarvis tourne déjà"; exit 0; fi
        echo "» … Lancement de Jarvis"
        touch "$FAKE/jarvis_up"
        echo "» ✓ Jarvis est lancé" ;;
    *)  # le tunnel : pose sa prise de commande, et tient tant que la VM répond
        for arg; do case $arg in ControlPath=*) touch "${arg#ControlPath=}" ;; esac; done
        while [ -e "$FAKE/vm_up" ]; do /bin/sleep 0.05; done
        echo "Timeout, server 203.0.113.7 not responding." >&2
        exit 255 ;;
esac
""",
    "curl": """#!/bin/sh
echo "curl $*" >> "$FAKE/calls"
# Le serveur d'un autre programme : il répond à tout, VM allumée ou non, par sa page (une page qui contient des nombres).
if [ -e "$FAKE/other_server" ]; then
    case " $* " in *" -o /dev/null "*) ;; *) echo "<h1>Error response</h1><p>Error code: 404, port 15555</p>" ;; esac
    exit 0
fi
[ -e "$FAKE/vm_up" ] && [ -e "$FAKE/jarvis_up" ] || exit 7  # Jarvis répond par le tunnel
case "$*" in
    */jarvis/ports*) cat "$FAKE/ports" 2>/dev/null || exit 22 ;;  # sans le fichier : un Jarvis d'avant (404)
    */jarvis/demarrage*) echo '{"boot":"1"}' ;;
esac
exit 0
""",
    "lsof": """#!/bin/sh
for arg; do
    case $arg in -iTCP:*) [ -e "$FAKE/taken_${arg#-iTCP:}" ] && { case " $* " in *" -Fpc "*) printf 'p4242\ncPython\nf7\n' ;; esac; exit 0; } ;; esac
done
exit 1
""",
    "sleep": '#!/bin/sh\nexec /bin/sleep "${FAKE_SLEEP:-0.02}"\n',  # les attentes du script, en accéléré
}


class Tunnel:
    """jarvis-tunnel.sh lancé avec les faux programmes ; `until(texte)` lit sa sortie jusqu'à la ligne attendue."""

    def __init__(self, tmp_path, second="0.02", error=""):
        self.state = tmp_path / "vm"
        bin_ = tmp_path / "bin"
        for folder in (self.state, bin_, tmp_path / "Library" / "Caches"):
            folder.mkdir(parents=True)
        for name, body in FAKES.items():
            (bin_ / name).write_text(body, encoding="utf-8")
            (bin_ / name).chmod(0o755)
        if error:
            (self.state / "ssh_error").write_text(error + "\n", encoding="utf-8")
        self.retry = tmp_path / "retry"
        env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "HOME": str(tmp_path), "FAKE": str(self.state),
               "FAKE_SLEEP": second, "JARVIS_VM_DIR": "/home/moi/Jarvis", "JARVIS_RETRY_FILE": str(self.retry)}
        self.env = env
        self.process = subprocess.Popen(["sh", str(MAC / "jarvis-tunnel.sh"), "ma-vm", "8765", "8080"], env=env,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        self.lines: queue.Queue = queue.Queue()
        self.seen: list[str] = []
        threading.Thread(target=lambda: [self.lines.put(line.rstrip("\n")) for line in self.process.stdout], daemon=True).start()

    def vm(self, up: bool, jarvis: bool = False):
        for name, there in (("vm_up", up), ("jarvis_up", up and jarvis)):
            (self.state / name).touch() if there else (self.state / name).unlink(missing_ok=True)

    def until(self, text: str, timeout: float = 10) -> list[str]:
        """Les lignes lues depuis le dernier appel, jusqu'à celle qui contient `text` (comprise)."""
        read, end = [], time.monotonic() + timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0.01, end - time.monotonic()))
            except queue.Empty:
                raise AssertionError(f"« {text} » jamais écrit ; lu : {read}") from None
            read.append(line)
            self.seen.append(line)
            if text in line:
                return read

    def calls(self, text: str) -> list[str]:
        """Les appels à ssh qui contiennent `text`."""
        made = (self.state / "calls").read_text(encoding="utf-8").splitlines() if (self.state / "calls").exists() else []
        return [call for call in made if text in call]

    def wait_for_call(self, text: str, timeout: float = 10) -> str:
        end = time.monotonic() + timeout
        while not (found := self.calls(text)):
            assert time.monotonic() < end, f"ssh jamais appelé avec « {text} » ; appels : {self.calls('')}"
            time.sleep(0.02)
        return found[-1]

    def stop(self):
        self.process.terminate()
        self.process.wait(timeout=10)


@pytest.fixture
def tunnel(tmp_path):
    started: list[Tunnel] = []

    def start(**options) -> Tunnel:
        started.append(Tunnel(tmp_path, **options))
        return started[-1]

    yield start
    for one in started:
        one.stop()


def steps(lines: list[str]) -> list[str]:
    """Ce que l'écran de chargement reçoit : les lignes « » … » et « »» … », sans le journal."""
    return [line for line in lines if line.startswith("»")]


def test_a_vm_that_is_off_is_retried_until_it_is_back_then_the_launch_sequence_is_replayed(tunnel):
    """Le cas de la nuit : VM éteinte, l'app reste ouverte. Le script dit ce qu'il attend, réessaie sans fin, et rejoue la
    séquence d'ouverture (connexion, Jarvis lancé, tunnel) dès que la VM répond, sans qu'on relance l'app."""
    run = tunnel()
    waiting = steps(run.until("essai n° 3"))
    assert waiting[0] == "»» … Connexion à ma-vm"  # une seule fois : l'écran ne se remplit pas d'essais
    assert waiting[1:] == [f"» ↻ La VM ne répond pas (éteinte, ou VPN non connecté ?) depuis {waiting[1].split('depuis ')[1][:5]}, essai n° {n} : "
                           "nouvel essai dans 5 s" for n in (1, 2, 3)]
    assert not any("✓" in line or "Ouverture du tunnel" in line for line in waiting)  # un essai manqué n'est pas coché

    run.vm(up=True)  # la VM vient de redémarrer : Jarvis n'y tourne pas
    back = steps(run.until("Ouverture du tunnel"))
    assert [line for line in back if "↻" not in line] == [
        "» ✓ Connecté à la VM", "» … Lancement de Jarvis", "» ✓ Jarvis est lancé", "» … Ouverture du tunnel"]
    journal = "\n".join(run.seen)
    assert "ma-vm injoignable, nouvel essai toutes les 5 s" in journal and "ma-vm de nouveau joignable" in journal
    assert journal.count("Operation timed out") == 1  # le message de ssh n'est pas répété à chaque essai


def test_a_vm_that_stops_while_the_tunnel_is_open_is_waited_for_and_jarvis_is_started_again(tunnel):
    run = tunnel()
    run.vm(up=True, jarvis=True)
    assert steps(run.until("Ouverture du tunnel"))[-3:] == ["» ✓ Connecté à la VM", "» ✓ Jarvis tourne déjà", "» … Ouverture du tunnel"]

    run.vm(up=False)  # extinction de la nuit : le tunnel tombe, Jarvis avec
    off = steps(run.until("essai n° 2"))
    assert "» ✗ Connexion à Jarvis perdue" in off and "»» … Connexion à ma-vm" in off
    assert off.index("» ✗ Connexion à Jarvis perdue") < off.index("»» … Connexion à ma-vm")  # une nouvelle séquence repart

    run.vm(up=True)
    assert [line for line in steps(run.until("Ouverture du tunnel")) if "↻" not in line] == [
        "» ✓ Connecté à la VM", "» … Lancement de Jarvis", "» ✓ Jarvis est lancé", "» … Ouverture du tunnel"]


def test_jarvis_stopped_on_a_reachable_vm_is_started_again(tunnel):
    run = tunnel()
    run.vm(up=True, jarvis=True)
    run.until("Ouverture du tunnel")
    (run.state / "jarvis_up").unlink()  # Jarvis arrêté ou planté, la VM répond toujours : la séquence repart du début
    assert steps(run.until("Ouverture du tunnel")) == [
        "» ✗ Connexion à Jarvis perdue", "»» … Connexion à ma-vm", "» ✓ Connecté à la VM", "» … Lancement de Jarvis",
        "» ✓ Jarvis est lancé", "» … Ouverture du tunnel"]


@pytest.mark.parametrize("message, shown", [
    ("ssh: connect to host 203.0.113.7 port 22: Connection refused", "La VM refuse encore la connexion (elle démarre ?)"),
    ("ssh: connect to host 203.0.113.7 port 22: Network is unreachable", "Pas de réseau vers la VM"),
    ("ssh: Could not resolve hostname ma-vm: nodename nor servname provided", "Pas de réseau vers la VM"),
    ("moi@203.0.113.7: Permission denied (publickey).", "La VM refuse la connexion SSH (clé, hôte connu)"),
    ("kex_exchange_identification: read: Connection reset by peer", "VM injoignable"),
])
def test_the_wait_says_why_the_vm_cannot_be_reached(tunnel, message, shown):
    assert f"» ↻ {shown} depuis " in tunnel(error=message).until("essai n° 1")[-1]


def test_the_app_can_ask_for_a_try_right_away(tunnel):
    """Bouton « Réessayer maintenant », réveil du Mac : Jarvis.swift pose le fichier, l'attente en cours s'arrête."""
    run = tunnel(second="1")  # attentes en temps réel : 5 s entre deux essais
    run.until("essai n° 1")
    asked = time.monotonic()
    run.retry.touch()
    run.until("essai n° 2")
    assert time.monotonic() - asked < 3 and not run.retry.exists()


def test_the_port_of_each_client_database_is_added_to_the_open_tunnel_without_cutting_it(tunnel):
    """Jarvis annonce les ports des bases de ses clients : le tunnel les ajoute à la connexion ouverte (aucune
    reconnexion), laisse à VS Code celui qu'il sert déjà puis le prend, et retire celui qui n'est plus à personne."""
    t = tunnel()
    t.vm(up=True, jarvis=True)
    (t.state / "taken_15441").touch()  # déjà transféré par VS Code
    (t.state / "ports").write_text("15439\n15441\n8765\n80\n", encoding="utf-8")
    t.until("Ouverture du tunnel")
    added = t.wait_for_call("-O forward")
    assert "-L 127.0.0.1:15439:localhost:15439 ma-vm" in added and "jarvis-tunnel.sock" in added
    assert "ControlMaster=yes" in t.calls("ForwardAgent=yes")[0] and "15439" not in t.calls("ForwardAgent=yes")[0]
    time.sleep(0.5)  # plusieurs relectures : ni le port tenu par VS Code, ni celui de Jarvis, ni un port réservé au système
    assert [call.split("-L ")[1] for call in t.calls("-O forward")] == ["127.0.0.1:15439:localhost:15439 ma-vm"]

    (t.state / "taken_15441").unlink()  # VS Code le lâche : pris sans reconnexion
    assert "15441:localhost:15441" in t.wait_for_call("-O forward -L 127.0.0.1:15441")
    (t.state / "ports").write_text("15441\n", encoding="utf-8")  # le client du 15439 a changé de port
    assert "15439:localhost:15439" in t.wait_for_call("-O cancel")
    (t.state / "ports").unlink()  # Jarvis ne répond plus à cette adresse : rien n'est retiré
    time.sleep(0.3)
    assert len(t.calls("-O cancel")) == 1 and len(t.calls("ForwardAgent=yes")) == 1  # et la connexion n'a jamais été refaite


def test_a_tunnel_replaced_while_connecting_leaves_the_socket_of_the_new_one(tunnel, tmp_path):
    """App quittée pendant une connexion figée puis relancée : l'ancien script finit après le nouveau. Il effaçait sa prise
    de commande, et plus aucun port de base ne s'ajoutait au tunnel."""
    old = tunnel()
    (old.state / "slow").touch()
    old.vm(up=True, jarvis=True)
    end = time.monotonic() + 10
    while not (old.state / "waiting").exists():
        assert time.monotonic() < end
        time.sleep(0.02)
    new = subprocess.Popen(old.process.args, env=old.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # arrête l'ancien
    try:
        old.wait_for_call("ForwardAgent=yes")
        old.process.wait(timeout=10)
        assert new.poll() is None and (tmp_path / "Library" / "Caches" / "jarvis-tunnel.sock").exists()
    finally:
        new.terminate()
        new.wait(timeout=10)
    assert not (tmp_path / "Library" / "Caches" / "jarvis-tunnel.sock").exists()  # le sien, il le range


def test_a_jarvis_port_held_by_another_program_is_named_and_taken_back_when_it_is_freed(tunnel):
    """Le port de Jarvis du poste est déjà servi, et ce n'est pas Jarvis qui y répond (l'aperçu d'un autre projet,
    « python -m http.server 8765 ») : l'écran nomme le programme au lieu d'ouvrir sa page, rien de ce qu'il répond n'est
    pris pour les ports des bases, et le port est repris dès qu'il se libère."""
    t = tunnel()
    t.vm(up=True, jarvis=True)
    (t.state / "taken_8765").touch()
    (t.state / "other_server").touch()
    shown = steps(t.until("pas Jarvis"))
    assert shown[-2:] == ["» … Ouverture du tunnel", "» ✗ Port 8765 de ce Mac : c'est Python (PID 4242) qui y répond, pas Jarvis. "
                          "Arrête ce programme, Jarvis s'ouvrira tout seul"]
    opened = t.wait_for_call("ForwardAgent=yes")
    assert "8765" not in opened and "-L 127.0.0.1:8080:localhost:8080" in opened  # les autres ports sont ouverts
    time.sleep(0.5)  # plusieurs tours de surveillance : la page de l'autre serveur n'est pas lue comme une liste de ports
    assert not t.calls("-O forward") and not t.calls("/jarvis/ports")

    (t.state / "other_server").unlink()  # le programme est arrêté : son port se libère
    (t.state / "taken_8765").unlink()
    again = steps(t.until("Ouverture du tunnel"))
    assert again[-4:] == ["»» … Connexion à ma-vm", "» ✓ Connecté à la VM", "» ✓ Jarvis tourne déjà", "» … Ouverture du tunnel"]
    assert "ForwardAgent=yes" in t.wait_for_call("-L 127.0.0.1:8765:localhost:8765")  # le tunnel le transfère de nouveau


def test_a_jarvis_port_forwarded_by_something_else_is_left_alone_when_jarvis_answers_there(tunnel):
    """Le port de Jarvis déjà transféré par VS Code : c'est bien Jarvis qui y répond, rien n'est signalé."""
    t = tunnel()
    t.vm(up=True, jarvis=True)
    (t.state / "taken_8765").touch()
    (t.state / "ports").write_text("15439\n", encoding="utf-8")
    assert not any("pas Jarvis" in line for line in t.until("Ouverture du tunnel"))
    assert "15439:localhost:15439" in t.wait_for_call("-O forward")  # et les ports des bases suivent, comme d'habitude
    assert not any("pas Jarvis" in line for line in t.seen)


def test_the_waiting_screen_and_the_app_follow_what_the_tunnel_script_writes():
    """Les trois fichiers se tiennent : marques des étapes, fichier de l'essai immédiat, écran copié dans l'app."""
    script, swift, page = ((MAC / name).read_text(encoding="utf-8") for name in ("jarvis-tunnel.sh", "Jarvis.swift", "jarvis-attente.html"))
    assert '"$here/jarvis-attente.html"' in (MAC / "jarvis-app.sh").read_text(encoding="utf-8")
    assert 'forResource: "jarvis-attente", withExtension: "html"' in swift
    assert page.count("__HOST__") == 1 and '"__HOST__"' in swift  # ce que Jarvis.swift remplace dans la page
    assert "function show(steps)" in page and 'evaluateJavaScript("show(' in swift
    assert '"JARVIS_RETRY_FILE"' in swift and "${JARVIS_RETRY_FILE:-" in script  # l'essai tout de suite
    assert "Library/Caches/jarvis-tunnel.retry" in swift and "Library/Caches/jarvis-tunnel.retry" in script  # même défaut
    assert 'type == "retry"' in swift and 'type: "retry"' in page  # le bouton « Réessayer maintenant »
    assert 'hasPrefix("»» ")' in swift and 'hasPrefix("↻")' in swift and '=== "↻"' in page  # marques écrites par le script
    assert re.search(r"nouvel essai dans \$retry_every s\"", script) and r"dans (\d+) s$" in page  # le décompte de l'écran


def test_the_app_compiles():
    # Sur un Mac sans les outils d'Apple, /usr/bin/swiftc existe mais ne compile rien : xcrun le dit.
    if not (shutil.which("swiftc") and shutil.which("xcrun")) or subprocess.run(["xcrun", "--find", "swiftc"], capture_output=True).returncode:
        pytest.skip("swiftc absent (hors Mac, ou outils d'Apple non installés)")
    subprocess.run(["swiftc", "-typecheck", "-swift-version", "5", str(MAC / "Jarvis.swift")], check=True)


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
