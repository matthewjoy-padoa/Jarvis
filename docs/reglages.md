# Réglages de Jarvis

Tous facultatifs. La page **Réglages** (accessible seulement en local, par exemple par le transfert de port de la VM) les modifie et les enregistre dans `.env` ; modèle commenté : [`.env.example`](../.env.example). Les réglages lus au démarrage (dossiers, `ORCHESTRATOR_DIR`) s'appliquent au prochain lancement de Jarvis, la page le dit.

Jarvis ne s'ouvre que par `http://localhost:<port>` ou `http://127.0.0.1:<port>`, transfert de port compris : demandé sous un autre nom, il refuse, pour qu'un site hostile ne puisse pas se faire passer pour lui.

Dans `.env`, une valeur peut être entourée de guillemets (`"…"` ou `'…'`) ; ceux qui ne l'entourent pas toute en font partie.

| Variable | Rôle |
|---|---|
| `JARVIS_CONFIG_DIR`, `JARVIS_DATA_DIR` | Emplacement de la configuration et des données |
| `JARVIS_TZ` | Fuseau horaire de Jarvis (vide : `Europe/Paris`, même si le serveur est en UTC) |
| `NOTION_TOKEN` | Synchro par l'API Notion ; vide : le bouton « Rafraîchir depuis Notion » lance la routine Claude Code |
| `CLAUDE_BIN`, `JARVIS_SYNC_ALLOWED_TOOLS` | Routine lancée par le bouton : binaire `claude`, outils permis (vide : liste par défaut) |
| `JARVIS_SYNC_MODEL`, `JARVIS_SYNC_EFFORT` | Modèle et effort de la routine de synchro (vides : `haiku`, `low`) |
| `JARVIS_SYNC_EVERY_MIN` | Intervalle de la synchro Notion automatique, en minutes (vide : 60 ; 0 : jamais). Elle ne concerne que les clients dont le bouton « Synchro auto » de la fiche est activé |
| `JARVIS_NOTION_WORKSPACE` | Espace de travail Notion des liens complets que l'annuaire pré-remplit (`https://app.notion.com/p/<espace>/<Titre>-<id>`, vide : `padoa`) |
| `JARVIS_NOTION_DASHBOARDS` | Page Notion qui liste les dashboards des clients, lue chaque jour pour l'annuaire de « Ajouter un client » (vide : « Liste des dashboards pour le déploiement des nouveaux clients ») |
| `JARVIS_BAU_SQUADS` | Vues Notion des squads de la page BAU, « nom | lien de la vue » séparées par « ; » (vide : SPSTA et Plateform) |
| `JARVIS_NOTION_ME` | Ton nom tel que Notion l'affiche dans « Responsable » : sert à **Ma todo** et au filtre **Moi** du cockpit (vide : retrouvé d'après l'adresse git de la machine) |
| `JARVIS_NOTION_BAU` | Lien (ou id) de la page projet ou BAU dont Jarvis suit les demandes, page **BAU** (vide : « BAU équipe intégration - TECHNIQUE ») |
| `AIRFLOW_BASE_URL`, `AIRFLOW_USER`, `AIRFLOW_PASSWORD` | Lancement réel des DAGs |
| `AIRFLOW_START` | Commande du bouton « Lancer Airflow » (vide : celle de l'équipe, voir [Lancer Airflow](guide.md#lancer-airflow)) |
| `JARVIS_DAG_MAX_CLEARS`, `JARVIS_DAG_INTERVAL_S` | Suivi des runs : relances automatiques au plus (0 : aucune), secondes entre deux vérifications complètes (la fin du run et une tâche en échec sont vues en quelques secondes) |
| `ORCHESTRATOR_DIR` | Clone local de l'orchestrator : DAGs proposés, agents Claude, PR (vide au premier lancement : cherché sous le dossier personnel, puis noté dans `.env`) |
| `CLAUDE_BIN`, `JARVIS_AGENT_*` | Agents Claude |
| `DB_BUILDER_DIR` | Clone local de `integration-db-builder` : son script de connexion ouvre la base d'un client depuis sa fiche (vide au premier lancement : cherché sur la machine, puis noté dans `.env`). Voir [Ouvrir la base d'un client](guide.md#ouvrir-la-base-dun-client) |
| `FLOW_DIGGER_DIR`, `FLOW_DIGGER_PORT`, `FLOW_DIGGER_URL` | Bouton Flow Digger (dossier, vide au premier lancement : cherché sur la machine, puis noté dans `.env` ; port 4004 ; adresse si le transfert de port en change) |
| `INTECG_DIR`, `INTECG_URL` | InteCG, le jeu de cartes de l'équipe : dossier de son dépôt (vide au premier lancement : cherché sur la machine, puis noté dans `.env`) s'il est sur la machine de Jarvis, facultatif, et adresse du jeu vue depuis ton navigateur (vide : `http://localhost:5173`, le jeu sur ton poste ; `aucun` : ni lien ni booster). Voir [InteCG](guide.md#intecg) |
| `PADOA_ENV_URL` | Bouton Environnements du dock (snap, snap-recette, integration) : modèle d'adresse avec `[stack]` et `[client]`, vide : `https://[stack]-[client].aodap-staging.fr/support` ; `[client]` = nom du client dans Jarvis (son slug) |
| `JARVIS_PLAQUETTES_PROD` | Plaquettes de prévention : vide, la fiche d'un client ne propose pas la prod pour les injecter ; `oui`, elle la propose et demande de retaper le nom du client |

**Secrets** (`NOTION_TOKEN`, `AIRFLOW_USER`, `AIRFLOW_PASSWORD`) : enregistrés dans `.env`, et jamais réaffichés par la page Réglages (le champ arrive vide : vide veut dire « inchangé »). `.env` est ramené à `600`, et Jarvis refuse de démarrer si ses données ou sa configuration sont dans un dépôt git sans y être ignorées.
