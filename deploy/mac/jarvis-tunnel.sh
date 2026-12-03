#!/bin/sh
# Tunnel SSH vers la VM de Jarvis, relancé après chaque coupure (veille, réseau) : jarvis-tunnel.sh <hôte ssh> <port>...
# Chaque port local est transféré vers le même port de la VM. Un port déjà servi sur le poste (transfert de VS Code,
# autre tunnel) est laissé tel quel, et repris dès qu'il se libère. Lancé par Jarvis.app (deploy/mac/Jarvis.applescript),
# arrêté quand on la quitte.
# JARVIS_VM_DIR (dossier de Jarvis sur la VM) : si Jarvis n'y tourne pas, il est lancé avant d'ouvrir le tunnel.
# Agent SSH : la connexion du tunnel transfère l'agent du poste, et tient à jour sur la VM le lien ~/.ssh/jarvis-agent.sock
# vers lui. Jarvis, lancé avec ce lien comme SSH_AUTH_SOCK, joint GitHub (git fetch, git push des agents) tant que l'app
# est ouverte, quelle que soit la session ssh qui l'a démarré : l'agent d'une session terminée, lui, ne répond plus.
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
# Les lignes « » … » sont les étapes de l'écran de chargement de l'app (Jarvis.swift) : la connexion, puis les
# vérifications que Jarvis affiche à son démarrage (« Jarvis · Claude Code : ✓ connecté »…), relues dans sa sortie.
start_jarvis() {
    [ -n "${JARVIS_VM_DIR:-}" ] || return 0
    echo "» … Connexion à $host"
    ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" sh -s -- "$1" "$JARVIS_VM_DIR" <<'REMOTE' | sed 's/^/» /'
port=$1 folder=$2
up() { ss -ltn 2>/dev/null | grep -q ":$port "; }
echo "✓ Connecté à la VM"
if up; then echo "✓ Jarvis tourne déjà"; exit 0; fi
if systemctl --user is-enabled jarvis >/dev/null 2>&1; then
    systemctl --user start jarvis
    output() { journalctl --user -u jarvis -o cat --since "-1min" 2>/dev/null; }
elif tmux has-session -t jarvis 2>/dev/null; then
    output() { tmux capture-pane -p -J -t jarvis -S -200 2>/dev/null; }
else
    cd "$folder" || { echo "✗ Dossier de Jarvis introuvable : $folder"; exit 1; }
    PATH=$HOME/.local/bin:$PATH tmux new-session -d -s jarvis \
        "SSH_AUTH_SOCK=$HOME/.ssh/jarvis-agent.sock uv run uvicorn jarvis.main:app --host 127.0.0.1 --port $port" ||
        { echo "✗ Lancement impossible (tmux)"; exit 1; }
    output() { tmux capture-pane -p -J -t jarvis -S -200 2>/dev/null; }
fi
echo "… Lancement de Jarvis"
seen=0 tries=0
while [ $tries -lt 80 ]; do  # 40 s au plus
    checks=$(output | grep -o "Jarvis · .* : .*" | sed -E 's/^Jarvis · (.*) : (✓|✗) (.*)$/\2 \1 : \3/')
    count=$(printf '%s\n' "$checks" | grep -c .)
    [ "$count" -gt "$seen" ] && printf '%s\n' "$checks" | sed -n "$((seen + 1)),\$p" && seen=$count
    if up; then echo "✓ Jarvis est lancé"; exit 0; fi
    sleep 0.5
    tries=$((tries + 1))
done
echo "✗ Jarvis ne répond pas : regarde sa sortie sur la VM (tmux attach -t jarvis)"
REMOTE
    return 0
}
jarvis_port=$1
start_jarvis "$jarvis_port"

free() { ! lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }  # sans s'y connecter

# Lancé sur la VM par la connexion du tunnel, à la place de « ssh -N » (sans commande, ssh n'ouvre pas de session, donc
# pas d'agent) : pointe le lien vers l'agent de cette connexion, puis attend sans rien faire. La connexion coupée, son
# sshd disparaît et la boucle finit d'elle-même ; la connexion suivante repointe le lien.
keep_agent='[ -S "$SSH_AUTH_SOCK" ] && mkdir -p "$HOME/.ssh" && ln -sfn "$SSH_AUTH_SOCK" "$HOME/.ssh/jarvis-agent.sock"
while kill -0 $PPID 2>/dev/null; do sleep 5; done'

while :; do
    forwards= taken=
    for port in "$@"; do
        if free "$port"; then forwards="$forwards -L 127.0.0.1:$port:localhost:$port"; else taken="$taken $port"; fi
    done
    # Tous les ports déjà servis : la connexion reste utile, elle porte l'agent SSH.
    echo "$(date '+%F %T') connexion à $host :${forwards:- aucun port à transférer}${taken:+ (déjà servis :$taken)}"
    echo "» … Ouverture du tunnel"
    # shellcheck disable=SC2086  # $forwards : une option -L par port, à découper
    ssh -T -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
        -o ExitOnForwardFailure=yes -o ForwardAgent=yes $forwards "$host" "$keep_agent" </dev/null &
    child=$!
    silent=0
    while kill -0 "$child" 2>/dev/null; do  # un port laissé à un autre se libère : on reconnecte pour le prendre
        sleep 5
        # Jarvis ne répond plus depuis 15 s (arrêté, planté) : on le relance, sans toucher à un Jarvis en train de redémarrer.
        if curl -s -o /dev/null --max-time 2 "http://127.0.0.1:$jarvis_port/"; then silent=0; else silent=$((silent + 1)); fi
        [ $silent -ge 3 ] && { silent=0; start_jarvis "$jarvis_port"; }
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
