# Faire tourner Jarvis sur une VM

Jarvis tourne sur la VM, les agents travaillent sans ton poste. Tu l'ouvres sur ton Mac avec **Jarvis.app**.

## 1. Installer sur la VM

```bash
# cloner
gh repo clone <organisation>/Jarvis && cd Jarvis && uv sync

# installer le service
mkdir -p ~/.config/systemd/user/jarvis.service.d && cp deploy/jarvis.service ~/.config/systemd/user/
printf '[Service]\nWorkingDirectory=%s\n' "$PWD" > ~/.config/systemd/user/jarvis.service.d/vm.conf
systemctl --user daemon-reload && systemctl --user enable --now jarvis
loginctl enable-linger $USER   # le service continue après la déconnexion SSH
```

- **Réglages** : tout le reste se règle dans l'app, page **Réglages** (Airflow, jeton Notion, orchestrator, Claude).
- **Reprendre tes données** de ton poste : `rsync -a --exclude agents/ config data <vm>:<dossier de Jarvis>/`.
- **« Lancer un agent » refuse** : le `.claude` de l'orchestrator appartient à `root`. Jarvis affiche la commande `chown` à lancer.
- **Suivi** : `systemctl --user status jarvis`, `journalctl --user -u jarvis -f`.
- **Mises à jour** : le bouton **Mettre à jour et redémarrer** du bandeau. À la main : `git pull && uv sync && systemctl --user restart jarvis`.

## 2. Ouvrir Jarvis sur ton Mac

Une seule fois, remplis la première ligne et colle les deux :

```bash
vm=<vm> dossier=<dossier de Jarvis sur la VM>
d=$(mktemp -d) && ssh $vm "tar -C $dossier -c deploy/mac src/jarvis/static/jarvis-512.png pyproject.toml" | tar -x -C "$d" && sh "$d/deploy/mac/jarvis-app.sh" $vm $dossier
```

`<vm>` est le nom SSH de ta VM, `<dossier de Jarvis sur la VM>` son chemin complet (par exemple `/home/padoa/Jarvis`). Il te faut `swiftc` : `xcode-select --install`.

L'app arrive dans `~/Applications/Jarvis.app` : glisse-la dans le Dock.

| | |
|---|---|
| Jarvis arrêté sur la VM | L'app le lance à l'ouverture : par son service s'il est installé (`journalctl --user -u jarvis` pour voir sa sortie), sinon dans une session `tmux` (`tmux attach -t jarvis`). Ses options, comme `JARVIS_SHELL=1`, vont dans son `.env`. |
| Connexion | Elle se refait seule après une coupure ou la veille. VM éteinte (la nuit) ou VPN non connecté : laisse l'app ouverte, l'écran de chargement dit ce qu'il attend et Jarvis revient dès que la VM répond. |
| GitHub depuis la VM | L'app transfère l'agent SSH de ton Mac tant qu'elle est ouverte : Jarvis et ses agents font leurs `git fetch` et `git push` avec tes clés, sans clé posée sur la VM. App fermée, il faut une clé sur la VM. |
| Fermer la fenêtre | Elle est cachée, les notifications continuent. `Cmd+Q` arrête tout. |
| Ports ouverts | 8765 Jarvis, 8080 Airflow, 4004 Flow Digger, 5173 InteCG, 8250 connexion à Vault, et, ajoutés tout seuls, le port de la base de chaque client (celui saisi sur sa fiche) et celui d'Airflow s'il n'est pas le 8080. |
| Un souci | `~/Library/Logs/jarvis-tunnel.log` |

## Bon à savoir

- **Claude** : sans Claude Code installé sur la VM, indique `deploy/claude-vscode.sh` comme programme claude dans **Réglages** : il prend celui de l'extension VS Code.
- **Synchro Notion** : sur la VM, utilise « Rafraîchir depuis Notion » (jeton). La routine de ton poste n'écrit que sur ton poste.
- **Shell VM** (onglet de la console) : désactivé par défaut. Ajoute `Environment=JARVIS_SHELL=1` dans `vm.conf`, puis relance le service.
