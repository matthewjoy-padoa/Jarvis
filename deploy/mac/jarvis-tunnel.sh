#!/bin/sh
# Tunnel SSH vers la VM de Jarvis, relancé après chaque coupure (veille, réseau) : jarvis-tunnel.sh <hôte ssh> <port>...
# Chaque port local est transféré vers le même port de la VM. Un port déjà servi sur le poste (transfert de VS Code,
# autre tunnel) est laissé tel quel, et repris dès qu'il se libère. Lancé par Jarvis.app (deploy/mac/Jarvis.applescript),
# arrêté quand on la quitte.
# JARVIS_VM_DIR (dossier de Jarvis sur la VM) : si Jarvis n'y tourne pas, il est lancé avant d'ouvrir le tunnel.
host=$1
shift
pidfile="$HOME/Library/Caches/jarvis-tunnel.pid"
old=$(cat "$pidfile" 2>/dev/null)  # tunnel resté d'un lancement précédent (et pas un autre processus au même PID)
[ -n "$old" ] && ps -p "$old" -o command= 2>/dev/null | grep -q jarvis-tunnel.sh && kill "$old"
echo $$ > "$pidfile"
child=
trap '[ -n "$child" ] && kill "$child" 2>/dev/null; rm -f "$pidfile"; exit 0' TERM INT HUP

# Jarvis arrêté sur la VM : son service s'il est installé, sinon une session tmux « jarvis » (« tmux attach -t jarvis »
# pour voir sa sortie). Sans effet s'il répond déjà. Ses options (JARVIS_SHELL=1…) se mettent dans son .env.
start_jarvis() {
    [ -n "${JARVIS_VM_DIR:-}" ] || return 0
    # shellcheck disable=SC2029  # le port et le dossier sont bien remplacés ici, avant l'envoi
    ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" "
        ss -ltn 2>/dev/null | grep -q ':$1 ' && exit 0
        if systemctl --user is-enabled jarvis >/dev/null 2>&1; then systemctl --user start jarvis; exit; fi
        tmux has-session -t jarvis 2>/dev/null && exit 0
        cd '$JARVIS_VM_DIR' && PATH=\$HOME/.local/bin:\$PATH tmux new-session -d -s jarvis \
            'uv run uvicorn jarvis.main:app --host 127.0.0.1 --port $1' && echo lancé
    " | grep -q lancé && echo "$(date '+%F %T') Jarvis lancé sur $host (tmux attach -t jarvis)"
    return 0
}
start_jarvis "$1"

free() { ! lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }  # sans s'y connecter

while :; do
    forwards= taken=
    for port in "$@"; do
        if free "$port"; then forwards="$forwards -L 127.0.0.1:$port:localhost:$port"; else taken="$taken $port"; fi
    done
    if [ -z "$forwards" ]; then  # tout est déjà servi : on revérifie plus tard
        sleep 10
        continue
    fi
    echo "$(date '+%F %T') connexion à $host :$forwards${taken:+ (déjà servis :$taken)}"
    # shellcheck disable=SC2086  # $forwards : une option -L par port, à découper
    ssh -N -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
        -o ExitOnForwardFailure=yes $forwards "$host" &
    child=$!
    while kill -0 "$child" 2>/dev/null; do  # un port laissé à un autre se libère : on reconnecte pour le prendre
        sleep 5
        for port in $taken; do
            free "$port" && { kill "$child" 2>/dev/null; break; }
        done
    done
    wait "$child"
    code=$?
    echo "$(date '+%F %T') tunnel coupé (code $code), nouvel essai dans 3 s"
    child=
    sleep 3
done
