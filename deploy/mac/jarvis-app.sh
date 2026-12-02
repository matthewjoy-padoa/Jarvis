#!/bin/sh
# Fabrique Jarvis.app sur un Mac : à l'ouverture, tunnel SSH vers la VM (relancé après chaque coupure), puis la page.
#   sh deploy/mac/jarvis-app.sh <hôte ssh> [port...]
# <hôte ssh> : le nom de la VM dans ~/.ssh/config (celui de VS Code Remote-SSH), connexion sans mot de passe.
# Ports : 8765 (Jarvis), 8888 (Airflow), 4004 (Flow Digger) par défaut ; le premier est la page ouverte.
# L'app va dans ~/Applications (ou JARVIS_APP=<chemin>.app) ; la relancer remplace l'app existante.
set -eu
host=${1:-}
[ -n "$host" ] || { echo "usage : sh $0 <hôte ssh> [port...]" >&2; exit 2; }
shift
ports=${*:-8765 8888 4004}
case "$host" in *[!A-Za-z0-9._@-]*) echo "hôte ssh invalide : $host" >&2; exit 2 ;; esac
for port in $ports; do
    case "$port" in '' | *[!0-9]*) echo "port invalide : $port" >&2; exit 2 ;; esac
done
here=$(cd "$(dirname "$0")" && pwd)
app=${JARVIS_APP:-$HOME/Applications/Jarvis.app}
url="http://localhost:${ports%% *}"

echo "Essai de connexion à $host…"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" true || {
    echo "Connexion à $host impossible sans mot de passe : vérifie ~/.ssh/config (la même entrée que VS Code)." >&2
    exit 1
}

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
sed -e "s|__HOST__|$host|" -e "s|__PORTS__|$ports|" -e "s|__URL__|$url|" "$here/Jarvis.applescript" > "$work/Jarvis.applescript"
mkdir -p "$(dirname "$app")"
rm -rf "$app"
osacompile -s -o "$app" "$work/Jarvis.applescript"  # -s : reste ouverte (le tunnel vit avec elle)
cp "$here/jarvis-tunnel.sh" "$app/Contents/Resources/"

# Icône : le logo de Jarvis
mkdir "$work/Jarvis.iconset"
for size in 16 32 128 256 512; do
    sips -z $size $size "$here/../../src/deploy_hub/static/jarvis-512.png" --out "$work/Jarvis.iconset/icon_${size}x${size}.png" >/dev/null
done
iconutil -c icns -o "$app/Contents/Resources/applet.icns" "$work/Jarvis.iconset"
rm -f "$app/Contents/Resources/Assets.car"  # icône par défaut d'osacompile, prioritaire sur applet.icns
/usr/libexec/PlistBuddy -c "Delete :CFBundleIconName" "$app/Contents/Info.plist" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier fr.jarvis.tunnel" "$app/Contents/Info.plist" 2>/dev/null ||
    /usr/libexec/PlistBuddy -c "Add :CFBundleIdentifier string fr.jarvis.tunnel" "$app/Contents/Info.plist"
codesign --force --deep -s - "$app" >/dev/null 2>&1 || true  # signature locale, refaite après ces changements
touch "$app"

echo "Prête : $app (tunnel vers $host, ports $ports)."
echo "Glisse-la dans le Dock. Journal du tunnel : ~/Library/Logs/jarvis-tunnel.log"
