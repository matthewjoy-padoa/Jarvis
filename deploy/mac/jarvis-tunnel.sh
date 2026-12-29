#!/bin/sh
# Tunnel SSH vers la VM de Jarvis, tenu tant que l'app est ouverte : jarvis-tunnel.sh <hôte ssh> <port>...
# Chaque port local est transféré vers le même port de la VM. Un port déjà servi sur le poste (transfert de VS Code,
# autre tunnel) est laissé tel quel, et repris dès qu'il se libère. Lancé par Jarvis.app (deploy/mac/Jarvis.swift),
# arrêté quand on la quitte.
# Port de Jarvis déjà servi par autre chose que Jarvis (l'aperçu d'un autre projet sur le même port) : l'écran nomme le
# programme, et l'app n'ouvre pas sa page (Jarvis.swift attend la réponse de Jarvis, pas une réponse quelconque).
# Bases des clients : en plus des ports donnés, le tunnel transfère ceux que Jarvis annonce (/jarvis/ports : le port
# saisi pour la base de chaque client). Relus toutes les 5 s et ajoutés à la connexion ouverte, sans la couper.
# Reprise : à chaque connexion (ouverture de l'app, coupure, veille, VM éteinte puis rallumée), la même séquence est
# rejouée : joindre la VM, y lancer Jarvis s'il ne tourne pas, ouvrir le tunnel. VM injoignable : nouvel essai toutes les
# $retry_every secondes, sans fin, et tout de suite quand l'app le demande (fichier $retry_file).
# JARVIS_VM_DIR (dossier de Jarvis sur la VM) : si Jarvis n'y tourne pas, il est lancé avant d'ouvrir le tunnel.
# Agent SSH : la connexion du tunnel transfère l'agent du poste, et tient à jour sur la VM le lien ~/.ssh/jarvis-agent.sock
# vers lui. Jarvis, lancé avec ce lien comme SSH_AUTH_SOCK, joint GitHub (git fetch, git push des agents) tant que l'app
# est ouverte, quelle que soit la session ssh qui l'a démarré : l'agent d'une session terminée, lui, ne répond plus.
#
# Ce que l'app lit dans la sortie (le reste ne va qu'au journal, ~/Library/Logs/jarvis-tunnel.log) :
#   « »» texte » : première étape d'une séquence, l'écran de chargement repart de là ;
#   « » texte »  : étape suivante ; son premier caractère dit son état : ✓ faite, ✗ en échec, … en cours,
#                  ↻ attente avant un nouvel essai (« … dans N s » : l'écran fait le décompte).
host=$1
shift
pidfile="$HOME/Library/Caches/jarvis-tunnel.pid"
retry_file=${JARVIS_RETRY_FILE:-$HOME/Library/Caches/jarvis-tunnel.retry}
retry_every=5
sock="$HOME/Library/Caches/jarvis-tunnel.sock"  # prise de commande de la connexion du tunnel : y ajouter un port sans la couper
fixed=" $* "  # les ports donnés au lancement
old=$(cat "$pidfile" 2>/dev/null)  # tunnel resté d'un lancement précédent (et pas un autre processus au même PID)
[ -n "$old" ] && ps -p "$old" -o command= 2>/dev/null | grep -q jarvis-tunnel.sh && kill "$old"
echo $$ > "$pidfile"
rm -f "$retry_file"
err=$(mktemp)  # dernier message d'erreur de ssh : la raison donnée à l'écran quand la VM est injoignable
child=
# Remplacé par un nouveau lancement, le fichier de PID est déjà le sien, et la prise de commande aussi : on ne les efface
# que s'ils sont encore les nôtres (ce script peut finir bien après, retenu par un ssh qui attend).
trap '[ -n "$child" ] && kill "$child" 2>/dev/null; [ "$(cat "$pidfile" 2>/dev/null)" = $$ ] && rm -f "$pidfile" "$sock"; rm -f "$err"; exit 0' TERM INT HUP

# Attend $1 secondes ; s'arrête avant (code 1) si l'app demande un essai tout de suite : bouton « Réessayer maintenant »,
# réveil du Mac, retour sur l'app (Jarvis.swift pose alors le fichier).
pause() {
    left=$1
    while [ "$left" -gt 0 ]; do
        [ -e "$retry_file" ] && { rm -f "$retry_file"; return 1; }
        sleep 1
        left=$((left - 1))
    done
}

# Pourquoi la VM est injoignable, d'après le dernier message de ssh.
why() {
    case $(tail -n 1 "$err" 2>/dev/null) in
        *"timed out"* | *"not responding"*) echo "La VM ne répond pas (éteinte, ou VPN non connecté ?)" ;;
        *refused*) echo "La VM refuse encore la connexion (elle démarre ?)" ;;
        *unreachable* | *"not resolve"*) echo "Pas de réseau vers la VM" ;;
        *"Permission denied"* | *"verification failed"*) echo "La VM refuse la connexion SSH (clé, hôte connu)" ;;
        *) echo "VM injoignable" ;;
    esac
}

# Joint la VM et y lance Jarvis s'il est arrêté : son service s'il est installé, sinon une session tmux « jarvis »
# (« tmux attach -t jarvis » pour voir sa sortie). Sans effet s'il répond déjà. Ses options (JARVIS_SHELL=1…) se mettent
# dans son .env. Les étapes affichées : la connexion, puis les vérifications que Jarvis écrit à son démarrage
# (« Jarvis · Claude Code : ✓ connecté »…), relues dans sa sortie.
# Code 255 (celui de ssh) : VM injoignable.
connect() {
    ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
        "$host" sh -s -- "$1" "${JARVIS_VM_DIR:-}" 2>"$err" <<'REMOTE'
port=$1 folder=$2
up() { ss -ltn 2>/dev/null | grep -q ":$port "; }
echo "» ✓ Connecté à la VM"
[ -n "$folder" ] || exit 0
see="tmux attach -t jarvis"
if up; then echo "» ✓ Jarvis tourne déjà"; exit 0; fi
if systemctl --user is-enabled jarvis >/dev/null 2>&1; then
    systemctl --user start jarvis
    see="journalctl --user -u jarvis"
    output() { journalctl --user -u jarvis -o cat --since "-1min" 2>/dev/null; }
elif tmux has-session -t jarvis 2>/dev/null; then
    output() { tmux capture-pane -p -J -t jarvis -S -200 2>/dev/null; }
else
    cd "$folder" || { echo "» ✗ Dossier de Jarvis introuvable : $folder"; exit 1; }
    PATH=$HOME/.local/bin:$PATH tmux new-session -d -s jarvis \
        "SSH_AUTH_SOCK=$HOME/.ssh/jarvis-agent.sock uv run uvicorn jarvis.main:app --host 127.0.0.1 --port $port" ||
        { echo "» ✗ Lancement impossible (tmux)"; exit 1; }
    output() { tmux capture-pane -p -J -t jarvis -S -200 2>/dev/null; }
fi
echo "» … Lancement de Jarvis"
seen=0 tries=0
while [ $tries -lt 80 ]; do  # 40 s au plus
    checks=$(output | grep -o "Jarvis · .* : .*" | sed -E 's/^Jarvis · (.*) : (✓|✗) (.*)$/\2 \1 : \3/; s/^/» /')
    count=$(printf '%s\n' "$checks" | grep -c .)
    [ "$count" -gt "$seen" ] && printf '%s\n' "$checks" | sed -n "$((seen + 1)),\$p" && seen=$count
    if up; then echo "» ✓ Jarvis est lancé"; exit 0; fi
    sleep 0.5
    tries=$((tries + 1))
done
echo "» ✗ Jarvis ne répond pas : regarde sa sortie sur la VM ($see)"
exit 1
REMOTE
    code=$?
    # Le message de ssh va au journal, sauf quand il répète celui de l'essai d'avant (VM éteinte toute la nuit).
    { [ $code -eq 255 ] && [ "$down" -gt 0 ]; } || cat "$err" >&2
    return $code
}
jarvis_port=$1
boot() { curl -s --max-time 2 "http://127.0.0.1:$jarvis_port/jarvis/demarrage"; }  # ce qui répond sur son port
answers() { boot >/dev/null; }  # toute réponse HTTP
# Une réponse qui n'est pas celle de Jarvis. Pas de réponse du tout (un transfert vers un Jarvis qui redémarre) : rien à dire.
not_jarvis() { body=$(boot) && case $body in *'"boot"'*) false ;; esac; }

free() { ! lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }  # sans s'y connecter
# Le programme qui sert le port $1 du poste : « Python (PID 4242) », ou « un autre programme » si lsof ne le dit pas.
holder() {
    lsof -nP -iTCP:"$1" -sTCP:LISTEN -Fpc 2>/dev/null |
        awk '/^p/ { pid = substr($0, 2) } /^c/ { print substr($0, 2) " (PID " pid ")"; found = 1; exit }
             END { if (!found) print "un autre programme" }'
}

# Ports des bases des clients, annoncés par Jarvis : chacun est ajouté à la connexion ouverte dès qu'un client le reçoit,
# et retiré quand plus aucun ne l'a. Comme pour les autres, un port déjà servi sur le poste est laissé, puis pris quand
# il se libère. Jarvis ne répond pas, ou ne connaît pas encore cette adresse (version d'avant) : rien ne bouge.
client_ports() {
    list=$(curl -fs --max-time 2 "http://127.0.0.1:$jarvis_port/jarvis/ports") || return 0
    wanted=" $(printf '%s' "$list" | tr -cs '0-9' ' ') "
    for port in $wanted; do
        case "$fixed$opened " in *" $port "*) continue ;; esac
        [ "$port" -ge 1024 ] && [ "$port" -le 65535 ] && free "$port" || continue
        ssh -S "$sock" -O forward -L "127.0.0.1:$port:localhost:$port" "$host" 2>/dev/null || continue
        opened="$opened $port"
        echo "$(date '+%F %T') port $port ajouté au tunnel (base d'un client)"
    done
    kept=
    for port in $opened; do
        case "$wanted" in *" $port "*) kept="$kept $port"; continue ;; esac
        ssh -S "$sock" -O cancel -L "127.0.0.1:$port:localhost:$port" "$host" 2>/dev/null
        echo "$(date '+%F %T') port $port retiré du tunnel (plus la base d'aucun client)"
    done
    opened=$kept
}

# Lancé sur la VM par la connexion du tunnel, à la place de « ssh -N » (sans commande, ssh n'ouvre pas de session, donc
# pas d'agent) : pointe le lien vers l'agent de cette connexion, puis attend sans rien faire. La connexion coupée, son
# sshd disparaît et la boucle finit d'elle-même ; la connexion suivante repointe le lien.
keep_agent='[ -S "$SSH_AUTH_SOCK" ] && mkdir -p "$HOME/.ssh" && ln -sfn "$SSH_AUTH_SOCK" "$HOME/.ssh/jarvis-agent.sock"
while kill -0 $PPID 2>/dev/null; do sleep 5; done'

down=0 since=  # essais de connexion manqués d'affilée, et depuis quelle heure
while :; do
    [ $down -eq 0 ] && echo "»» … Connexion à $host"
    connect "$jarvis_port"
    if [ $? -eq 255 ]; then  # VM éteinte, réseau coupé : on réessaie jusqu'à ce qu'elle revienne
        [ $down -eq 0 ] && since=$(date '+%H:%M') && echo "$(date '+%F %T') $host injoignable, nouvel essai toutes les $retry_every s"
        down=$((down + 1))
        echo "» ↻ $(why) depuis $since, essai n° $down : nouvel essai dans $retry_every s"
        pause $retry_every
        continue
    fi
    [ $down -gt 0 ] && echo "$(date '+%F %T') $host de nouveau joignable (injoignable depuis $since, $down essais)"
    down=0

    forwards= taken=
    for port in "$@"; do
        if free "$port"; then forwards="$forwards -L 127.0.0.1:$port:localhost:$port"; else taken="$taken $port"; fi
    done
    # Tous les ports déjà servis : la connexion reste utile, elle porte l'agent SSH.
    echo "$(date '+%F %T') connexion à $host :${forwards:- aucun port à transférer}${taken:+ (déjà servis :$taken)}"
    echo "» … Ouverture du tunnel"
    other=  # le programme qui sert le port de Jarvis à sa place, s'il y en a un (voir l'en-tête)
    case " $taken " in *" $jarvis_port "*) not_jarvis && other=$(holder "$jarvis_port") ;; esac
    if [ -n "$other" ]; then
        echo "$(date '+%F %T') port $jarvis_port du poste servi par $other, pas par Jarvis"
        echo "» ✗ Port $jarvis_port de ce Mac : c'est $other qui y répond, pas Jarvis. Arrête ce programme, Jarvis s'ouvrira tout seul"
    fi
    rm -f "$sock"
    opened=  # ports de bases ajoutés à cette connexion
    # shellcheck disable=SC2086  # $forwards : une option -L par port, à découper
    ssh -T -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
        -o ExitOnForwardFailure=yes -o ControlMaster=yes -o ControlPath="$sock" -o ControlPersist=no \
        -o ForwardAgent=yes $forwards "$host" "$keep_agent" </dev/null &
    child=$!
    silent=0
    while kill -0 "$child" 2>/dev/null; do  # un port laissé à un autre se libère : on reconnecte pour le prendre
        # Jarvis ne répond plus depuis 15 s (arrêté, planté, tunnel figé après une veille) : on ferme ce tunnel et la
        # séquence repart du début, sans toucher à un Jarvis en train de redémarrer. L'app demande un essai (réveil du
        # Mac) : un contrôle manqué de moins suffit. Sans JARVIS_VM_DIR, rien ne serait relancé : le tunnel reste.
        pause 5 || { [ $silent -lt 1 ] && silent=1; }
        # Les ports des bases ne sont pas lus sur le serveur d'un autre programme : les nombres de sa page seraient pris pour des ports.
        if answers; then silent=0; [ -n "$other" ] || client_ports; else silent=$((silent + 1)); fi
        [ $silent -ge 3 ] && [ -n "${JARVIS_VM_DIR:-}" ] && kill "$child" 2>/dev/null
        for port in $taken; do
            free "$port" && { kill "$child" 2>/dev/null; break; }
        done
    done
    wait "$child"
    code=$?
    echo "$(date '+%F %T') tunnel coupé (code $code), nouvelle connexion dans 3 s"
    echo "» ✗ Connexion à Jarvis perdue"
    child=
    pause 3
done
