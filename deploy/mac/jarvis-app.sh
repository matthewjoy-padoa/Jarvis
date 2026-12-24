#!/bin/sh
# Fabrique Jarvis.app sur un Mac : Jarvis dans sa propre fenêtre (deploy/mac/Jarvis.swift), avec son tunnel SSH vers la VM.
#   sh deploy/mac/jarvis-app.sh <hôte ssh> [dossier de Jarvis sur la VM] [port...]
# Avec le dossier (chemin complet), l'app lance Jarvis sur la VM quand il n'y tourne pas.
# <hôte ssh> : le nom de la VM dans ~/.ssh/config (celui de VS Code Remote-SSH), connexion sans mot de passe.
# Ports : 8765 (Jarvis), 8080 (Airflow), 4004 (Flow Digger), 5173 (InteCG), 8250 (retour de la connexion à Vault, bouton
# « Base » d'un client) par défaut ; le premier est celui de Jarvis.
# L'app va dans ~/Applications (ou JARVIS_APP=<chemin>.app) ; la relancer remplace l'app existante.
set -eu
host=${1:-}
[ -n "$host" ] || { echo "usage : sh $0 <hôte ssh> [dossier de Jarvis sur la VM] [port...]" >&2; exit 2; }
shift
folder=
case "${1:-}" in /*) folder=$1; shift ;; esac
case "$folder" in *[!A-Za-z0-9._/-]*) echo "dossier invalide : $folder" >&2; exit 2 ;; esac
ports=${*:-8765 8080 4004 5173 8250}
case "$host" in *[!A-Za-z0-9._@-]*) echo "hôte ssh invalide : $host" >&2; exit 2 ;; esac
for port in $ports; do
    case "$port" in '' | *[!0-9]*) echo "port invalide : $port" >&2; exit 2 ;; esac
done
command -v swiftc >/dev/null || { echo "swiftc introuvable : installe les outils d'Apple avec « xcode-select --install »." >&2; exit 1; }
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
app=${JARVIS_APP:-$HOME/Applications/Jarvis.app}
version=$(sed -n 's/^version = "\(.*\)"/\1/p' "$root/pyproject.toml" | head -n 1)

echo "Essai de connexion à $host…"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" true || {
    echo "Connexion à $host impossible sans mot de passe : vérifie ~/.ssh/config (la même entrée que VS Code)." >&2
    exit 1
}

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
echo "Compilation…"
mkdir -p "$work/Jarvis.app/Contents/MacOS" "$work/Jarvis.app/Contents/Resources"
swiftc -O -swift-version 5 "$here/Jarvis.swift" -o "$work/Jarvis.app/Contents/MacOS/Jarvis"
cp "$here/jarvis-tunnel.sh" "$here/jarvis-attente.html" "$work/Jarvis.app/Contents/Resources/"

# Icône : le logo de Jarvis au format d'une icône macOS (carré arrondi, marge autour ; dessinée par deploy/mac/icone.py),
# en taille simple et double pour rester nette dans le Dock.
mkdir "$work/Jarvis.iconset"
for size in 16 32 128 256 512; do
    sips -z $size $size "$here/jarvis-icon.png" --out "$work/Jarvis.iconset/icon_${size}x${size}.png" >/dev/null
    sips -z $((size * 2)) $((size * 2)) "$here/jarvis-icon.png" --out "$work/Jarvis.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns -o "$work/Jarvis.app/Contents/Resources/Jarvis.icns" "$work/Jarvis.iconset"

# JarvisHost et JarvisPorts sont lus par Jarvis.swift ; NSAllowsLocalNetworking : la page est en http://localhost.
cat > "$work/Jarvis.app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>Jarvis</string>
    <key>CFBundleDisplayName</key><string>Jarvis</string>
    <key>CFBundleIdentifier</key><string>fr.jarvis.app</string>
    <key>CFBundleExecutable</key><string>Jarvis</string>
    <key>CFBundleIconFile</key><string>Jarvis</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>${version:-0}</string>
    <key>NSHighResolutionCapable</key><true/>
    <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
    <key>JarvisHost</key><string>$host</string>
    <key>JarvisPorts</key><string>$ports</string>
    <key>JarvisDir</key><string>$folder</string>
</dict>
</plist>
PLIST
codesign --force -s - "$work/Jarvis.app" >/dev/null 2>&1  # signature locale : sans elle, pas de notifications macOS

mkdir -p "$(dirname "$app")"
rm -rf "$app"
mv "$work/Jarvis.app" "$app"

echo "Prête : $app (tunnel vers $host, ports $ports${folder:+, Jarvis lancé depuis $folder})."
echo "Glisse-la dans le Dock. Journal du tunnel : ~/Library/Logs/jarvis-tunnel.log"
