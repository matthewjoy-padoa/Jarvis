# Faire tourner Jarvis sur une VM

Jarvis tourne sur la VM, les agents travaillent sans ton poste. Tu l'ouvres sur ton Mac avec **Jarvis.app**.

## 1. Installer sur la VM

```bash
# cloner
gh repo clone <organisation>/Jarvis && cd Jarvis && uv sync

# installer le service (remplace les <…> ; JARVIS_AGENT_ADD_DIRS est facultatif)
mkdir -p ~/.config/systemd/user/jarvis.service.d && cp deploy/jarvis.service ~/.config/systemd/user/
printf '[Service]\nWorkingDirectory=%s\nEnvironment=ORCHESTRATOR_DIR=<dossier de integration-orchestrator>\nEnvironment=CLAUDE_BIN=%s/deploy/claude-vscode.sh\nEnvironment=JARVIS_AGENT_ADD_DIRS=<dossier de notes>\nEnvironment=AIRFLOW_BASE_URL=http://localhost:8888\n' "$PWD" "$PWD" > ~/.config/systemd/user/jarvis.service.d/vm.conf
systemctl --user daemon-reload && systemctl --user enable --now jarvis
loginctl enable-linger $USER   # le service continue après la déconnexion SSH
```

- **Secrets** : `AIRFLOW_USER`, `AIRFLOW_PASSWORD` et, si besoin, `NOTION_TOKEN` dans le `.env` de Jarvis, puis `systemctl --user restart jarvis`.
- **Reprendre tes données** de ton poste : `rsync -a --exclude agents/ config data <vm>:<dossier de Jarvis>/`.
- **« Lancer un agent » refuse** : le `.claude` de l'orchestrator appartient à `root`. Jarvis affiche la commande `chown` à lancer.
- **Suivi** : `systemctl --user status jarvis`, `journalctl --user -u jarvis -f`.
- **Mises à jour** : le bouton **Mettre à jour et redémarrer** du bandeau. À la main : `git pull && uv sync && systemctl --user restart jarvis`.

## 2. Ouvrir Jarvis sur ton Mac

Une seule fois, remplis la première ligne et colle les deux :

```bash
vm=<vm> dossier=<dossier de Jarvis sur la VM>
d=$(mktemp -d) && ssh $vm "tar -C $dossier -c deploy/mac src/deploy_hub/static/jarvis-512.png pyproject.toml" | tar -x -C "$d" && sh "$d/deploy/mac/jarvis-app.sh" $vm
```

- `<vm>` : le nom de ta VM dans `~/.ssh/config` (celui de VS Code Remote-SSH).
- `<dossier de Jarvis sur la VM>` : son chemin complet, par exemple `/home/padoa/Jarvis`.
- Il te faut `swiftc` : `xcode-select --install`.

L'app arrive dans `~/Applications/Jarvis.app` : glisse-la dans le Dock.

| | |
|---|---|
| Connexion | Elle se refait seule après une coupure ou la veille. |
| Fermer la fenêtre | Elle est cachée, les notifications continuent. `Cmd+Q` arrête tout. |
| Ports ouverts | 8765 Jarvis, 8888 Airflow, 4004 Flow Digger, 5173 InteCG. |
| Un souci | `~/Library/Logs/jarvis-tunnel.log` |

Sans l'app, dans le navigateur : `ssh -N -L 8765:localhost:8765 <vm>`, puis http://localhost:8765.

## Bon à savoir

- **Claude** : sans Claude Code sur la VM, `deploy/claude-vscode.sh` prend celui de l'extension VS Code. Claude doit être connecté sur la VM.
- **Synchro Notion** : sur la VM, utilise « Rafraîchir depuis Notion » (jeton). La routine de ton poste n'écrit que sur ton poste.
- **Shell VM** (onglet de la console) : désactivé par défaut. Ajoute `Environment=JARVIS_SHELL=1` dans `vm.conf`, puis relance le service. Connexions locales seulement ; pour un travail long, `tmux`.
