# Faire tourner Jarvis sur une VM

Jarvis tourne en service systemd utilisateur sur la VM (les agents travaillent sans ton poste) ; tu l'ouvres depuis ton poste par un transfert de port, par l'app Jarvis.app, un réglage VS Code ou `ssh -L` ([Ouvrir Jarvis depuis ton poste](#ouvrir-jarvis-depuis-ton-poste)).

## Installation

1. **Cloner**, sur la VM, dans le dossier de ton choix :
   ```bash
   gh repo clone <organisation>/Jarvis && cd Jarvis && uv sync
   ```
2. **Copier ta configuration et tes données**, depuis ton poste (l'historique des agents reste propre à chaque machine) :
   ```bash
   rsync -a --exclude agents/ config data <vm>:<dossier de Jarvis sur la VM>/
   ```
3. **Installer le service**, sur la VM, depuis le dossier de Jarvis ; remplace les `<…>` (`JARVIS_AGENT_ADD_DIRS` est facultatif) :
   ```bash
   mkdir -p ~/.config/systemd/user/jarvis.service.d && cp deploy/jarvis.service ~/.config/systemd/user/
   printf '[Service]\nWorkingDirectory=%s\nEnvironment=ORCHESTRATOR_DIR=<dossier de integration-orchestrator>\nEnvironment=CLAUDE_BIN=%s/deploy/claude-vscode.sh\nEnvironment=JARVIS_AGENT_ADD_DIRS=<dossier de notes>\nEnvironment=AIRFLOW_BASE_URL=http://localhost:8888\n' "$PWD" "$PWD" > ~/.config/systemd/user/jarvis.service.d/vm.conf
   systemctl --user daemon-reload && systemctl --user enable --now jarvis
   loginctl enable-linger $USER   # le service continue après la déconnexion SSH
   ```
4. **Droits sur le `.claude` de l'orchestrator** : les agents créent leurs worktrees dans `<dossier de integration-orchestrator>/.claude/worktrees/jarvis`. Si ce `.claude` appartient à `root` (créé par un `sudo` ou un conteneur), rends-le à ton utilisateur, par exemple :
   ```bash
   sudo chown -R padoa:padoa /home/padoa/integration-orchestrator/.claude
   ```
   Sans cela, « Lancer un agent » refuse et affiche cette commande.
5. **Secrets** : `AIRFLOW_USER`, `AIRFLOW_PASSWORD` et, si besoin, `NOTION_TOKEN` dans le `.env` du dossier de Jarvis, puis `systemctl --user restart jarvis`.
6. **Ouvrir**, depuis ton poste : Jarvis reste une page web (http://localhost:8765), ouverte par un transfert de port : trois façons au choix dans [Ouvrir Jarvis depuis ton poste](#ouvrir-jarvis-depuis-ton-poste).

Suivi : `systemctl --user status jarvis`, `journalctl --user -u jarvis -f`. Mise à jour : depuis l'app, rien à taper. Le bandeau « Nouvelle version de Jarvis disponible » (vérifié toutes les dix minutes par `git fetch`) et son bouton **Mettre à jour et redémarrer** font le `git pull`, le `uv sync` et le redémarrage ; le service garde son PID (le processus se relance lui-même). À la main, si besoin : `git pull && uv sync && systemctl --user restart jarvis`. Un `git pull` fait dans un terminal sans relancer, Jarvis le voit en une minute : bandeau « Jarvis est à relancer » sur toutes les pages, avec un bouton **Redémarrer**, et notification.

## Ouvrir Jarvis depuis ton poste

**Jarvis.app (Mac)** : Jarvis dans sa propre fenêtre, avec son icône dans le Dock. Jarvis tourne toujours sur la VM : l'app ouvre le tunnel SSH, puis affiche la page. À fabriquer une fois, sur ton poste :
```bash
vm=<vm> dossier=<dossier de Jarvis sur la VM>
d=$(mktemp -d) && ssh $vm "tar -C $dossier -c deploy/mac src/deploy_hub/static/jarvis-512.png pyproject.toml" | tar -x -C "$d" && sh "$d/deploy/mac/jarvis-app.sh" $vm
```
- Rien à cloner sur ton poste : la commande prend sur la VM les fichiers qui fabriquent l'app (`deploy/mac/`). `<dossier de Jarvis sur la VM>` : son chemin complet (par exemple `/home/padoa/Jarvis`). Depuis un clone sur ton poste : `sh deploy/mac/jarvis-app.sh <vm>`.
- `<vm>` : le nom de la VM dans `~/.ssh/config`, celui de VS Code Remote-SSH. La connexion doit marcher sans mot de passe (clé SSH, trousseau).
- Il faut `swiftc` (outils d'Apple : `xcode-select --install`). L'app arrive dans `~/Applications/Jarvis.app` : glisse-la dans le Dock.
- Ports 8765 (Jarvis), 8888 (Airflow), 4004 (Flow Digger) et 5173 (InteCG) ; d'autres en arguments après `<vm>`.
- Le tunnel se reconnecte seul après une coupure ou la veille ; tant que Jarvis ne répond pas, la fenêtre attend, puis reprend la page. Un port déjà transféré par VS Code lui est laissé, puis repris dès qu'il se libère.
- Mêmes fonctions que dans le navigateur : liens externes (Notion, Drive, Airflow) dans ton navigateur par défaut, Flow Digger et InteCG dans une fenêtre à part, dépôt de fichiers, Shell VM, notifications du Mac (à activer dans **Réglages**, comme dans le navigateur).
- Fermer la fenêtre la cache : les notifications continuent, un clic sur l'icône la rouvre. **Quitter** (`Cmd+Q`) arrête le tunnel et les notifications.
- Journal du tunnel : `~/Library/Logs/jarvis-tunnel.log`. Après une mise à jour de Jarvis qui touche `deploy/mac/`, refais la commande.

**Réglage VS Code** : une fois pour toutes, dans les réglages de VS Code de ton poste (`Cmd+Shift+P` → « Preferences: Open User Settings (JSON) »), ajoute :
```jsonc
"remote.SSH.defaultForwardedPorts": [
    {"name": "Jarvis", "localPort": 8765, "remotePort": 8765},
    {"name": "Airflow", "localPort": 8888, "remotePort": 8888},
    {"name": "Flow Digger", "localPort": 4004, "remotePort": 4004},
    {"name": "InteCG", "localPort": 5173, "remotePort": 5173}
],
"remote.portsAttributes": {
    "8765": {"label": "Jarvis", "requireLocalPort": true},
    "8888": {"label": "Airflow", "requireLocalPort": true},
    "4004": {"label": "Flow Digger", "requireLocalPort": true},
    "5173": {"label": "InteCG", "requireLocalPort": true}
}
```
- Remote-SSH ouvre ces ports à chaque connexion à la VM, quel que soit le dossier ouvert : plus rien à refaire dans l'onglet **Ports**. Retire de cet onglet les transferts faits à la main.
- `requireLocalPort` : si un port est déjà pris sur ton poste, VS Code le dit au lieu de passer en silence sur un autre (8766…).
- Après une coupure, si les pages ne répondent plus : `Cmd+Shift+P` → « Developer: Reload Window ».
- Avec Jarvis.app, ce réglage est inutile : garde l'un ou l'autre.

**Sans rien installer** : `ssh -N -L 8765:localhost:8765 -L 8888:localhost:8888 <vm>`, puis http://localhost:8765.

## Bon à savoir

- **Claude** : sans Claude Code installé sur la VM, `deploy/claude-vscode.sh` prend le binaire le plus récent de l'extension VS Code Remote-SSH. Claude doit être connecté sur la VM. L'agent charge le `CLAUDE.md` et les hooks de la VM, hook de fin de session compris.
- **Synchro Notion** : la routine Claude Code de ton poste écrit dans le `data/` de ton poste. Sur la VM, utilise « Rafraîchir depuis Notion » (jeton) ou recopie `data/` (étape 2).

## Shell de la VM dans la console (`JARVIS_SHELL=1`)

Onglet **Shell VM** de la console : un vrai terminal (xterm.js, chargé depuis `cdn.jsdelivr.net`) sur le shell de connexion de l'utilisateur du service.

- **Désactivé par défaut.** Sur la VM seulement : `Environment=JARVIS_SHELL=1` dans `vm.conf`, puis `systemctl --user restart jarvis`.
- **Garde-fous** ([`src/deploy_hub/shell.py`](../src/deploy_hub/shell.py)) : connexions locales seulement, page venant de Jarvis (origine vérifiée), jeton renouvelé à chaque démarrage, secrets de Jarvis absents de l'environnement.
- La session dure tant que la page est ouverte : pour un travail long, `tmux`.
- **Oh My Zsh** (comme sur le Mac, thème `robbyrussell`, plugin `git`) :
  ```bash
  sudo apt install -y zsh git
  # installe Oh My Zsh (https://ohmyz.sh), puis dans ~/.zshrc : ZSH_THEME="robbyrussell" et plugins=(git)
  chsh -s "$(command -v zsh)" && systemctl --user restart jarvis
  ```
  Pour un thème à glyphes (agnoster, powerlevel10k), installe une police Nerd Font sur ton poste (`MesloLGS NF`, `JetBrainsMono Nerd Font`, `Hack Nerd Font`).
