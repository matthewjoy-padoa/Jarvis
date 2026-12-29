# Guide de Jarvis

Tout ce que fait Jarvis, fonction par fonction. Pour installer et démarrer : le [README](../README.md). Les réglages : [reglages.md](reglages.md).

- [Ajouter un client](#ajouter-un-client)
- [Fiche client](#fiche-client)
- [Cockpit](#cockpit)
- [Ouvrir la base d'un client](#ouvrir-la-base-dun-client)
- [Lancer Airflow](#lancer-airflow)
- [Synchroniser avec Notion](#synchroniser-avec-notion)
- [Demandes BAU](#demandes-bau)
- [Lancer des DAGs](#lancer-des-dags)
- [Lancer des agents Claude](#lancer-des-agents-claude)
- [Suivre les PR (GitHub)](#suivre-les-pr-github)
- [Notifications](#notifications)
- [Perso](#perso)
- [Flow Digger](#flow-digger)
- [InteCG](#intecg)
- [Mises à jour](#mises-à-jour)
- [Données et confidentialité](#données-et-confidentialité)
- [Limites connues](#limites-connues)

## Ajouter un client

**Clients → Ajouter un client**, et choisis le client dans la liste : son identifiant (lettres et chiffres, comme dans l'orchestrator : « APST 26-07 » → `apst2607`), ses clés orchestrator, son logiciel (celui de ces clés dans le catalogue des DAGs), sa fiche « Clients en déploiement », son dashboard intégration et ses autres dashboards (déploiement, formation, gestion financière) se remplissent ; tu relis, puis tu ajoutes. Cette liste est l'annuaire des clients, que Jarvis fait relire en fond, à son démarrage puis chaque jour, par Claude Code (connecteur Notion, lecture seule, une vingtaine de secondes) : elle est prête quand tu ouvres la page. Il la lit depuis la page « Liste des dashboards pour le déploiement des nouveaux clients » et la base « Clients en déploiement » ; « Relire maintenant » le relit à la demande. L'emoji affiché devant le nom d'un client est l'icône de son dashboard intégration : sans `NOTION_TOKEN` (la routine de synchro ne voit pas les icônes), une petite lecture à part (Haiku, une dizaine de secondes ; une image mal relue est reprise avec le modèle par défaut), en parallèle de l'annuaire, la récupère une fois pour chaque client qui n'en a pas encore (à son ajout, par exemple). Sans Claude Code, « Ou remplir à la main » : le lien de sa fiche (••• → Copier le lien), et au besoin son dashboard intégration. Les réglages facultatifs (identifiant, statut, autres dashboards, valeurs « Client » de la recette, stacks, liens Drive) sont repliés sous « Autres réglages », modifiables ensuite. Un client pas encore créé dans l'orchestrator s'ajoute sans clés : à son prochain rafraîchissement après leur arrivée dans le catalogue des DAGs, Jarvis les met dans sa configuration (avec son logiciel s'il est vide) et te prévient par une notification. Autre liste de dashboards : `JARVIS_NOTION_DASHBOARDS` (id de la page). La configuration va dans `config/clients/<slug>.yaml` (modèle : [`config.example/clients/exemple.yaml`](../config.example/clients/exemple.yaml)).

Le client s'ouvre aussitôt, et sa première synchro Notion part toute seule (par l'API avec un jeton, sinon par la routine) ; sa fiche en montre l'avancement.

## Fiche client

Synthèse et jalons, injections par ressource (une liste : l'état de chaque ressource, ce qui bloque en haut, la stack choisie une fois et un bouton « Lancer » par ligne, pour chaque ressource et chaque groupe de ressources ; ouvrir une ligne montre ses cartes et ses derniers DAG lancés, qui mènent à leur suivi), actions par équipe, retours de recette (avec brief pour un agent Claude), règles de reprise, CED.

**Raccourcis à droite** : les liens du client (Google Drive, dashboards Notion, stacks), ouverts dans ton navigateur. Le « + » en bas ouvre la page « Liens » : un groupe par sorte de lien, un lien par ligne avec ↗ pour l'ouvrir et ✕ pour le retirer (« Remettre » tant que rien n'est enregistré), « + Ajouter » pour une nouvelle ligne, puis « Enregistrer ». Les liens lus dans la fiche Notion du client y sont listés à part : ceux-là se retirent dans Notion, puis « Rafraîchir ».

Une carte passée au statut **« Non concerné »** dans Notion n'est montrée nulle part dans Jarvis, et ne compte pas dans l'avancement.

## Cockpit

Une autre interface, à essayer : **« Essayer le cockpit »** en pied de page. Le choix vaut pour ton navigateur ; l'icône à deux flèches de la barre du haut ramène à l'ancienne version.

- **Barre du haut** : le client, la recherche (⌘K), puis notes, console, retour à l'ancienne version, notifications et **« ⋯ »**, le menu de tout Jarvis.
- **Écran d'un client** : son nom, ses environnements Padoa et sa base, ses jalons, le compte à rebours ; dessous, des colonnes de même hauteur qui changent avec l'**étape du projet**.
- **Étape** : le cadrage dure tant que le client n'est pas mis en place (configuré dans Jarvis, relié à Notion et synchronisé, client de l'orchestrator renseigné ; les liens sont facultatifs). La construction commence aussitôt après, sans attendre de date. Les suivantes suivent les jalons de Notion : recette dès la recette 1, mise en production dès le freeze, puis après le déploiement. « Autre étape » montre l'écran d'une autre étape.
- **Actions à faire** et **Injections** (Construction et Recette) : ce qui attend, trié, un bouton par ligne ; pour les injections, le jalon en cours (le menu « Jalon » en montre un autre, ou tous) : ses DAGs en échec en tête, puis ceux que tu as lancés, avec leur état (« En cours » ouvre le suivi), puis ses ressources qui restent à injecter, avec « Lancer », ses cartes sans ressource liée (aucun DAG ne les traite : « Ouvrir » mène à leur ticket, dans la vue « Groupes » aussi), ses DAGs verts, et « Créer le DAG » quand il manque sur la branche du clone (la liste défile). **« Lancer »** est aussi au bout de la ligne de tout DAG déjà passé, vert ou en échec, sauf s'il tourne ou attend son tour dans un enchaînement ; dessous, « déjà passés » déplie tous les autres DAGs du client, injections terminées et autres jalons compris. Un clic lance le DAG tout de suite, sur l'environnement de l'écran. Une carte Notion qui porte un retour inté ↔ delivery ouvert vient en premier, avec ses retours dessous (« Répondre »), carte d'injection comprise ; un retour sans carte est montré aussi. « Affichage d'avant », dessous, ramène l'ancien écran.
- **Groupes** : en haut de la colonne « Injections », « Ressources / Groupes » change de vue, et le choix est gardé. La vue « Ressources » ne montre que des ressources ; si c'est son groupe qui vient de tourner, la ligne d'une ressource le dit. La vue « Groupes » liste tous les groupes applicables au client (ceux que l'orchestrator définit pour lui ou son logiciel), ceux du jalon affiché d'abord. Déplié, un groupe montre ses ressources dans l'ordre, chacune avec son état dans le dernier run : verte, en cours, en échec (avec la tâche en cause), arrêtée par un échec avant elle, en attente. « Lancer » lance le DAG du groupe. S'il n'en a pas, « Créer le DAG » le crée comme celui d'une ressource (voir plus bas), et son détail permet de lancer à la suite les DAGs de ses ressources, dans l'ordre de leurs dépendances.
- **Airflow ne charge pas tes DAGs** : un encart le dit en haut d'« Injections » et de « Tous les DAGs », avec la ligne de code et l'erreur en cause ; « Voir le détail » liste les fichiers et les DAGs touchés. Il se relit seul et disparaît quand tout est chargé. Rien ne s'affiche pour une erreur qui ne touche aucun DAG de ce client.
- **Lancer le jalon** : en haut de la colonne « Injections », ouvre les DAGs à lancer du jalon dans l'ordre conseillé et vérifie chacun (Airflow, runs en cours, ressources nécessaires, dernier run, mappings). Une remarque ne retient aucun DAG : il reste « Prêt » et coché. Une ressource nécessaire prévue à un jalon suivant est seulement signalée. Chaque problème a son bouton pour le régler ; un run en cours est attendu, puis l'enchaînement continue. Seul un DAG qu'Airflow ne connaît pas ne se coche pas : les autres se lancent quand même si tu les coches.
- **Tout se clique** : une ligne, un jalon ou l'étape ouvrent leur carte par-dessus l'écran ; « Tout voir » ouvre la vue complète (les onglets de la fiche).
- **Lancer un DAG** : « Lancer », au bout d'une ligne d'injection, le lance tout de suite sur l'environnement de l'écran, sans confirmation (s'il y a plusieurs DAGs possibles, la carte de la ressource s'ouvre pour choisir). Le bouton dit alors « En cours » et ouvre le suivi ; un texte ne s'affiche que si le lancement est refusé. Un DAG dont un run est en cours n'est pas lancé une seconde fois, ni un DAG qui traite une ressource déjà en cours de chargement sur le même environnement ; cela vaut aussi pour chaque étape d'un enchaînement et pour la relance d'une réparation. Le nom de la ressource ouvre sa carte, pour choisir un autre DAG ou une autre stack de test. La prod se lance de l'onglet Injections.
- **En cours** : la colonne se relit seule toutes les 5 secondes. Dessous, un historique : les six derniers DAGs et enchaînements finis, avec leur issue. Un enchaînement arrêté sur un DAG vert dont une tâche a échoué reste en tête, avec **« Continuer »** : les DAGs restants partent, sans relancer celui-là ; ou **« Ne pas continuer »** : la suite ne part pas et il passe dans l'historique. Le bouton au bout d'une ligne d'injection suit cette relecture : « En cours » tant qu'un DAG de la ressource tourne, « Lancer » dès qu'il finit. Un enchaînement y tient en une ligne (son étape en cours, puis la suite), suivi des DAGs lancés seuls, de ceux lancés hors de Jarvis, puis des agents.
- **Tous les DAGs** : le lien en bas de la colonne « Injections » (ou « ⋯ » → Tous les DAGs) ouvre une page avec tous les DAGs du client au catalogue : ressources, groupes et CED. À gauche, des filtres (type, dernier run, jalon) et une recherche ; au milieu, la liste sur deux colonnes ; à droite, le panneau. La stack se choisit une fois en haut, pour toute la page (jamais la prod). Le triangle d'une ligne lance son DAG seul, tout de suite ; un clic sur son nom montre ses derniers runs. Pour **enchaîner**, coche les DAGs dans l'ordre voulu : « Lancer les n à la suite » les fait partir l'un après l'autre, chacun seulement si le précédent finit vert. L'état de chaque DAG (pastille) est celui de son dernier run dans Airflow, qu'il ait été lancé d'ici ou non ; il se met à jour seul toutes les dix secondes : en cours (la pastille bat), OK, en échec, ou « vert, incomplet » quand Airflow dit le run vert mais que des tâches y ont échoué. Dès deux DAGs cochés, le panneau dit l'**ordre conseillé** (une ressource après celles dont elle a besoin, d'après les dépendances déclarées dans l'orchestrator) et propose de s'y remettre.
- **Créer le DAG** : quand aucun DAG ne traite une ressource, sa ligne propose « Créer le DAG » au lieu de « Lancer ». La carte rappelle la branche où se trouve ton clone orchestrator et te demande sur quelle branche créer le DAG : par défaut celle du clone, et rien ne bouge. Écris un autre nom (un exemple est suggéré) pour que Jarvis crée cette branche à partir de celle du clone (tes modifications en cours suivent), ou s'y place si elle existe déjà. Si le clone est sur `main` ou `master`, c'est un nouveau nom qui est prérempli. Une discussion Claude y ajoute ensuite le DAG : ce que tu lui autorises une fois reste permis, pour la discussion et pour les créations suivantes (la carte le rappelle, avec « Oublier »). À la fin, le DAG et ses mappings partent sur la PR de la branche (voir **Branche**). Une fois le fichier changé, Jarvis régénère la liste des DAGs et « Lancer » revient. **Plusieurs d'un coup** : dès que deux ressources n'ont pas de DAG, « Créer des DAGs » en haut de la colonne ouvre une carte où les cocher (avec un jalon choisi, ses ressources à faire le sont déjà ; sinon rien n'est coché) ; une seule discussion les ajoute, sur une seule branche. **Mappings** : sous chaque ressource cochée, la carte liste les mappings que lit son transform, tels que ton clone les résout : « prêt » (un onglet rempli de la feuille inversée du client, avec son nombre de lignes et le fichier où il ira), « déjà dans le code », « hérité du logiciel » ou « sans onglet » (écrit vide, sinon le transform planterait). Avec « Écrire aussi les mappings cochés », Jarvis les copie lui-même de la feuille inversée dans le dossier du client, sur la même branche, avant d'ouvrir la discussion ; Claude ne les lit pas et n'y touche pas. La feuille inversée est celle que le DAG `<client>-reverse_mappings` écrit dans ton clone quand il est lancé avec `storage_strategy = full_local`. Une ressource qui a déjà son DAG a la même liste dans sa carte, avec « Écrire les mappings cochés » (refusé si le clone est sur `main` ou `master`). **Autorisations** : ce que Claude demande s'affiche sur l'écran du client et dans la carte, avec « Autoriser » et « Refuser », et la règle exacte qu'« Autoriser » retient pour la suite (souvent plus large que la commande demandée), puis l'avancement de Claude (durée, nombre d'actions, la dernière) ; une fois fini, le bandeau l'annonce un instant et s'efface ; plus besoin d'aller sur la page Claude, où ces créations n'apparaissent d'ailleurs pas. Pendant une création, Jarvis relit le clone toutes les 3 secondes au lieu d'une fois par minute : dès que le DAG est dans le fichier, la liste est régénérée et l'écran se recharge avec « Lancer ».
- **Suivi d'un run** : « Voir le suivi », « Voir l'erreur » ou « En cours » ouvre une carte qui le résume, relue toutes les 5 secondes tant qu'il tourne : où il en est, la tâche en échec avec sa cause, l'état de chaque étape. « Voir le suivi complet » mène à la page qui a tout. Son déroulé : préparation, extraction, transformation, nettoyage, comparaison, injection, fin (ressource par ressource pour un groupe), avec l'état et la durée de chaque étape, dépliable jusqu'à ses tâches. En tête, l'avancement, la durée du dernier run vert, et la tâche en échec avec sa cause. À la fin, le rapport complet, partie par partie. Dessous, le journal du suivi en clair (relances, alertes), avec son texte brut à déplier. L'état des tâches vient de l'API d'Airflow, jamais de leurs logs.
- **Rapport des DAGs** : au pied de la colonne « Injections », le lien du même nom montre, pour l'environnement de l'écran, le dernier run suivi par Jarvis de chaque DAG du client et ce qu'il faut y regarder (tâches en échec, mappings à compléter, lignes non liées), en comptes seulement. Un run lancé ailleurs que dans Jarvis n'y figure pas. De là, **« Lancer un agent »** ouvre une discussion Claude dans le clone de l'orchestrator : elle lit les rapports de fin masqués de ces runs et le code, puis propose une cause et une solution pour chacun, sans rien modifier ni lancer.
- **Réparer seul** : dans « Tous les DAGs », la case du même nom lance l'enchaînement avec réparation automatique. Quand un DAG échoue, Jarvis écrit sa fiche d'erreur masquée, puis un agent la lit avec le code, corrige dans les fichiers du client, lance les tests et committe sur la branche de ton clone ; Jarvis relance alors le DAG et l'enchaînement continue. Deux tentatives par DAG. Un DAG vert dont le compte rendu relève des lignes non liées par un lien obligatoire passe aussi par l'agent ; s'il ne peut rien corriger, l'enchaînement continue. L'enchaînement s'arrête et te le dit dans « En cours » (« Relancer et continuer » ou « Passer outre ») si le correctif touche du code partagé, si c'est une question métier, ou si rien n'a été commité. Un correctif réussi part sur la PR de la branche. Jamais sur `main`, jamais en prod.
- **Rapport des réparations** : au pied d'« Injections » et dans « En cours », pour chaque DAG confié à un agent : l'erreur de départ, d'où elle vient (dans le code, **pas dans le code**, un choix à faire), les fichiers changés, ce que montre le dernier run parti après, et ce qu'il te reste à faire. Si tu réponds à l'agent d'appliquer sa proposition et qu'il la committe, Jarvis l'envoie sur la PR de la branche et relance le DAG ; « Lancer le DAG » le fait à la main, une fois la cause réglée ailleurs. Jamais sur la prod. Avant de trancher, **« Vérifier »** propose les requêtes SQL de l'agent, écrites d'avance quand il en faut (sinon, il dit pourquoi aucune n'est utile), à lancer sur la base source du client (tunnel ouvert, lecture seule, 50 lignes et 30 secondes au plus) : toi seul les lances et vois leur résultat, qui n'est gardé nulle part. Puis deux choix : **« Valider la correction »**, ou **« Remonter dans Notion »**, qui écrit ton texte en commentaire sur la carte d'injection (par Claude Code et ton connecteur Notion), puis retire la correction du clone par un commit inverse.
- **Branche** : le bouton du même nom, à côté d'« Environnement », montre la branche du clone de l'orchestrator et permet d'en changer ou d'en créer une. Les DAGs créés et les correctifs de la réparation automatique vont sur cette branche ; le changement est refusé tant qu'un DAG, un enchaînement ou un agent se sert du clone. **Une seule PR par branche** : après chaque réparation réussie et chaque DAG créé, Jarvis committe ce qui vient de lui, pousse la branche et ouvre sa PR en brouillon si elle n'en a pas ; « En cours » la montre. Pousser la branche envoie aussi les commits que tu y as faits. Tes modifications non commitées restent chez toi : le menu les liste, et « Mettre à jour la PR » envoie celles que tu coches. Si un ajout de Jarvis touche les mêmes lignes que les tiennes, il n'est pas commité et c'est dit : à toi de l'envoyer par ce bouton. Jamais sur `main`, jamais de push forcé.
- **Ce qu'un agent lit d'un run** : jamais un log d'Airflow ni un rapport de fin brut, seulement des fichiers masqués (`data/airflow/masque/`). Le masquage ne laisse passer que les mots du code de l'orchestrator (identifiants, texte de ses messages) ; toute autre valeur devient une étiquette comme `⟨texte#3·9⟩`, la même pour une même valeur. Limite : un mot d'une donnée qui est aussi un mot du code passe. La lecture du dossier `logs/` est refusée à toutes les discussions Claude.
- **Ce que tu as déjà autorisé** à une sorte d'agent (création, rapport, réparation, déblocage d'un DAG) se lit dans la carte qui le lance (« Rapport des réparations » pour une réparation) et dans celle de l'agent, avec « Oublier » pour qu'il redemande.
- **Choisir son jalon** : dans la colonne « Injections », le bouton **Jalon** ouvre la liste des jalons inté du client (ceux de la colonne « Jalon » du dashboard Notion), avec ce qu'il reste à faire dans chacun. En choisir un ne garde que ses injections à faire, ce qui coince d'abord ; « Tous les jalons » revient à la liste par ressource. Le choix est gardé d'un client à l'autre. « Tout le jalon » ouvre sa carte (toutes ses ressources et ses cartes), et la carte d'une ressource range ses cartes par jalon.
- **À traiter** : les cartes de l'équipe inté seulement (type d'action « INTE … »), plus tout ticket qui porte un retour inté ↔ delivery ouvert ; « Toutes les équipes » ouvre la liste complète.
- **Retours inté ↔ delivery** : les cartes créées dans Notion depuis un ticket du projet (« Créer un retour inté », « Créer un retour delivery ») s'affichent sous leur ticket, avec leur type et qui s'en occupe ; la fenêtre du ticket les liste tous. Jarvis les lit, il ne les crée pas.
- **Moi / Tous** : « Moi » ne garde que ce qui t'attend (tes retours et actions, et les retours inté ↔ delivery que personne n'a pris). Il faut ton nom dans **Réglages → Mon nom dans Notion**.
- **Ma todo** : l'icône à liste de la barre (touche `t`) ouvre un volet avec les trois blocs de la page Notion du même nom (retours inté ↔ delivery, actions client, actions BAU inté), pour ce client ou pour tous, et ta to-do perso.
- **Résumé et historique d'une étape** : « Étape N sur 5 », ou le menu du nom de l'étape, ouvre ce que Jarvis a noté entre les deux dates de l'étape : jalons, runs de DAG suivis, agents lancés, changements de statut vus dans Notion (60 jours gardés).

## Ouvrir la base d'un client

Sur la fiche d'un client, **« Ouvrir la base »** ouvre le tunnel vers sa base de données d'intégration, comme le fait le script de connexion de l'équipe dans un terminal.

- **Premier clic** : une fenêtre demande le nom de la base (celui que tu passes au script) et un port local. Les deux sont proposés : le nom d'après celui du client, à vérifier, et le premier port où rien ne répond. Jarvis les retient pour ce client ; la roue dentée à côté du bouton les modifie, la page de configuration du client aussi. Un port par client.
- **Vault** : si ta connexion à Vault a expiré, le bouton affiche « Se connecter à Vault ↗ ». Le lien s'ouvre dans ton navigateur ; la connexion faite, le tunnel s'ouvre seul. Sans connexion au bout de dix minutes, l'ouverture est abandonnée.
- **Ouverte** : le bouton affiche le nom de la base et son port, sur la machine de Jarvis. Avec Jarvis.app, ce port est aussi transféré sur ton Mac, tout seul : ton outil SQL s'y connecte sur `localhost`, sans passer par VS Code. « Relancer » relit les identifiants et relance le tunnel, « Couper » le retire.
- **En échec** : la raison reste affichée jusqu'au prochain essai, même si le port répond (il peut mener ailleurs) ; « Couper » retire ce qui reste de l'essai et l'oublie.
- **Base ou port modifiés, client retiré** : le tunnel que Jarvis avait ouvert est coupé, pour qu'il ne passe pas pour celui d'une autre base. Un client dont un DAG tourne ne se retire qu'une fois ce DAG fini, ou son suivi arrêté.

Jarvis ne réécrit pas le script : il lance `tools/connect_db.sh` du clone `integration-db-builder` (`DB_BUILDER_DIR`, cherché sur la machine au premier lancement). Il faut donc ce clone, `vault` et `docker` sur la machine de Jarvis. Rien de la sortie du script n'est gardé : les identifiants de la base ne passent ni par la page ni par un fichier. « Ouverte » se lit sur le port : un tunnel ouvert à la main sur le même port s'affiche de la même façon.

**Avant chaque lancement de DAG**, Jarvis vérifie que cette base répond. Fermée, rien ne part et il propose :

- **« Ouvrir la base et lancer »** : ouvre le tunnel, te donne le lien Vault si besoin, puis lance le DAG dès que la base répond. Garde la page ouverte jusque-là ; « Annuler » renonce à ce lancement, pas à l'ouverture.
- **« Lancer quand même »** : pour un DAG qui n'en a pas besoin. Un enchaînement lancé ainsi ne la vérifie plus en route.

Un enchaînement vérifie la base avant chacun de ses DAGs : si elle s'est fermée, il s'arrête sur « base fermée » et « Relancer et continuer » le reprend. En prod, rien ne part tout seul : ouvre la base, puis relance. Un client sans base renseignée le dit aussi.

## Lancer Airflow

Sur l'écran d'un client (cockpit), dans la barre de l'étape, **« Lancer Airflow »** démarre l'Airflow local de l'orchestrator, comme tu le ferais dans un terminal.

- **Arrêté** : un clic lance la commande de démarrage de l'équipe dans le clone de l'orchestrator (`docker compose -f docker/docker-compose.local.yaml up -d --build`, avec `docker-compose.linux.yaml` sous Linux). Une autre commande se donne dans **Réglages → Airflow** (`AIRFLOW_START`). Le bouton affiche « Airflow démarre… » ; la première construction de l'image peut prendre plusieurs minutes.
- **Lancé** : le bouton devient un lien, « ● Airflow · 8080 ↗ », qui ouvre son interface. Rien n'est relancé s'il répond déjà, et Jarvis ne l'arrête jamais : des DAGs peuvent y tourner.
- **Port** : celui de l'adresse d'Airflow des Réglages. Jarvis.app le transfère sur ton Mac (8080 est dans ses ports ; un autre port est ajouté tout seul).
- Si le démarrage échoue, le bouton en donne la dernière ligne ; Jarvis ne garde pas le reste et ne lit jamais les logs d'Airflow.

## Synchroniser avec Notion

Synchro incrémentale : une requête d'empreinte pour tous les clients, puis seulement ce qui a changé. **Clients synchronisés : ceux configurés dans ton Jarvis** (`config/clients/`, ou `JARVIS_CONFIG_DIR`) ; un client ajouté est pris au passage suivant, un client archivé ou retiré ne l'est plus. **Archiver** un client (sa carte de la page Clients, ou Configurer) quand on ne travaille plus dessus : il sort du menu, de l'accueil, des notifications et de la synchro ; sa fiche reste consultable dans « Archivés », en bas de la page Clients, et « Désarchiver » le remet dans le suivi (clé `archived` de son yaml).

Un fichier illisible (fiche ou configuration abîmée, ou mal retouchée à la main) ne touche que son client : « À réparer », en haut de la page Clients, dit lequel et pourquoi. « Rafraîchir depuis Notion » réécrit une fiche ; une configuration se corrige dans `config/clients/`.

Deux façons de lire Notion, au choix :

| | Sans jeton : routine Claude Code (recommandé) | Avec jeton : API Notion |
|---|---|---|
| Comment | Claude exécute les requêtes avec son connecteur Notion, en suivant [`sync/routine.md`](../sync/routine.md) | Jarvis appelle l'API avec une intégration Notion interne en lecture seule |
| Prérequis | Connecteur Notion activé dans Claude, avec accès aux bases Notion du déploiement | `NOTION_TOKEN` dans `.env`, intégration connectée aux bases Clients en déploiement, Actions de déploiement, Retours Recette, Catalogue RDD, Bible déploiement et Resources |
| Bouton « Rafraîchir depuis Notion » | Lance la routine en arrière-plan (`claude -p`) ; il faut aussi Claude Code en ligne de commande (`claude` dans le PATH, ou `CLAUDE_BIN`) | Appelle l'API directement |

### Mettre en place la routine

1. **Connecteur Notion** : dans Claude (claude.ai → Réglages → Connecteurs), active Notion et donne-lui accès aux bases du déploiement.
2. **Première synchro, à la main** : ouvre le dossier de Jarvis dans Claude Code (app ou terminal) et tape `/jarvis-sync`. Le compte rendu donne une ligne par client ; les fiches apparaissent dans Jarvis.
3. **Synchro automatique** (conseillé) : dans Claude Code, **Scheduled tasks → nouvelle tâche** :
   - nom : `jarvis-sync` ; horaire : toutes les 2 h de 8 h à 18 h en semaine (`0 8-18/2 * * 1-5`) ;
   - consigne (remplace le dossier, et le canal ou « aucun ») :
     ```text
     Tu mets à jour l'app Jarvis à partir de Notion. Dossier de Jarvis : ~/Documents/Jarvis. Réponds en français.
     1. Lis ~/Documents/Jarvis/sync/routine.md et suis sa consigne à la lettre. Lance chaque commande depuis le dossier de Jarvis : préfixe-la par « cd ~/Documents/Jarvis && ».
     2. Canal Slack où signaler un échec : #mon-canal (id), ou aucun. Rien sur Slack en cas de succès.
     ```
   - active le connecteur Notion pour la tâche et autorise le dossier de Jarvis ; lance-la une fois (« Run now ») pour vérifier.
4. **Bouton dans Jarvis** (facultatif) : avec Claude Code en ligne de commande installé et connecté, « Rafraîchir depuis Notion » (fiche) et « Tout rafraîchir » (Clients) lancent la routine sans jeton ; l'état s'affiche sous le bouton et la page se recharge à la fin. Sans jeton ni `claude`, il est grisé et son infobulle dit pourquoi.

La consigne vit dans le dépôt : un `git pull` met à jour la tâche planifiée, la commande et le bouton. Détails (déroulé d'un passage, outils permis, journal) : [`docs/routine-synchro.md`](routine-synchro.md).

## Demandes BAU

Pour l'équipe qui traite des demandes plutôt qu'un déploiement : la page **BAU** affiche les actions de la base Notion « Equipes OPS - Actions internes » liées à une page projet ou BAU, par exemple « BAU équipe intégration - TECHNIQUE ».
- **Mise en place** : rien à régler. « BAU » est dans la barre du haut et suit « BAU équipe intégration - TECHNIQUE », la même page pour toute l'équipe ; « Rafraîchir depuis Notion » charge les demandes (une minute environ la première fois). Aucun client n'est nécessaire. Pour suivre une autre page projet ou BAU : son lien dans **Réglages → Notion** → `JARVIS_NOTION_BAU` (••• → Copier le lien, celui de la page elle-même, pas d'une vue).
- **Liens de l'équipe** : l'équipe n'a pas de client pour porter ses liens ; « + Ajouter des liens » (page BAU, ou le « + » des raccourcis à droite) enregistre ses dossiers Google Drive, ses pages Notion et tout autre lien (outils, canaux Slack, dépôts…). Ils s'affichent sous le titre de la page BAU et dans les raccourcis à droite, sur les pages BAU et partout quand aucun client n'est suivi. Gardés dans `config/bau.yaml`, sur ta machine ; jamais lus par Jarvis, seulement ouverts.
- **Une vue par squad, comme dans Notion** : « Toute l'équipe », « Squad SPSTA », « Squad Plateform ». Chaque squad montre exactement les demandes de sa vue « Action squad » dans Notion (ses membres, demandes à faire ou en cours), relue à chaque synchro : si la vue change dans Notion, Jarvis suit. Le choix est gardé d'une visite à l'autre. Autres vues : `JARVIS_BAU_SQUADS` (« nom | lien de la vue », séparées par « ; »).
- **Ce qu'on y voit** : les demandes en liste ou en kanban (une colonne par statut Notion), ouvertes ou toutes, les plus prioritaires d'abord (P0, P1, P2), puis les échéances les plus proches. Filtres : statut, priorité, responsable, référent inté ; la recherche trouve aussi un client lié ou une ressource ; tout est gardé d'une visite à l'autre. Une demande s'ouvre en panneau : responsables, référents, clients liés (avec le lien vers leur fiche s'ils sont suivis dans Jarvis), ressources, échéance, lien Notion. L'accueil résume où en est l'équipe (demandes ouvertes, en retard).
- **Comme un retour de recette** : « Lancer un agent » sur une demande ouverte (liste ou panneau) prépare un brief pour Claude Code, sur une branche `bau-<client>-<premiers mots de l'intitulé>` ; l'agent se suit dans **Agents** (journal, questions, PR) et apparaît dans le panneau de sa demande. Le brief reprend la description de la demande ; une carte sans description laisse « À COMPLÉTER », et l'agent ne part pas tant que tu ne l'as pas remplacé. Une demande s'épingle (page BAU et accueil) et se rappelle comme un ticket.
- **Synchro auto** : bouton « Synchro auto » de la page BAU, comme sur la fiche d'un client (non par défaut) : Jarvis relit les demandes tout seul, toutes les heures (`JARVIS_SYNC_EVERY_MIN`), et ne relit que ce qui a changé. Mesuré sur la VM le 2026-11-24 : premier passage 58 s (531 demandes lues entières et les 2 vues de squad).
- **Synchro** : par la routine Claude Code seulement (connecteur Notion, lecture seule), même avec un `NOTION_TOKEN` : le bouton de la page BAU ne relit que les demandes ; « Tout rafraîchir », `/jarvis-sync` et la tâche planifiée les relisent avec les clients. Une requête d'empreinte, puis seulement les demandes modifiées ; tout est relu quand des demandes ont disparu de la page, et tous les 7 jours.
- **Description d'une demande** : le corps de sa page Notion, que la synchro ne voit pas (elle ne lit que les colonnes). La synchro charge d'abord les demandes ; les descriptions se lisent ensuite en fond, par lots de 15 enchaînés, les demandes ouvertes les plus récemment modifiées d'abord, jusqu'à ce que toutes soient à jour ; ensuite, seules les demandes modifiées sont relues. Mesuré sur la VM le 2026-11-24 : 12 à 15 s par lot, les 249 demandes ouvertes en 4 minutes environ. La page BAU dit où en est la lecture (« Descriptions : 120 / 249 »), et une demande qu'on ouvre avant fait lire la sienne tout de suite (une dizaine de secondes). Elle s'affiche dans le panneau ; elle est gardée sur ta machine (`data/notion/_bau/descriptions/`) et relue quand la demande change dans Notion, ou sur « Relire dans Notion ». Les images ne sont pas reprises : la description renvoie à la page. Rien n'est écrit dans Notion ; les demandes restent sur ta machine (`data/notion/_bau/`).

## Lancer des DAGs

L'onglet Injections propose les DAGs de l'orchestrator qui traitent chaque ressource, sur integration, snap ou recette (la prod est désactivée).
- Réglages Airflow (page **Réglages** ou `.env`) : `AIRFLOW_BASE_URL`, `AIRFLOW_USER`, `AIRFLOW_PASSWORD` ; sans eux, aucun DAG n'est lancé et Jarvis dit quoi régler. **Sources** dit si Airflow est connecté.
- **Lancer** passe par [`air.py`](../src/jarvis/air.py), comme `/air` : hors du cockpit et pour la prod, la confirmation montre son aperçu (DAG, stack, ressources, « ⚠️ run déjà en cours ») ; un DAG plus chargé par Airflow est refusé, un DAG en pause en est sorti, puis le run part avec `padoa_env`. Un aperçu en échec (Airflow injoignable, DAG absent, accès refusé) s'affiche et rien ne part.
- Après chaque lancement réel, `air.py` suit aussi le run : il relance les échecs passagers (3 fois au plus), envoie une seule notification à la fin (l'issue du run, et le nombre d'alertes relevées en route) et fait un rapport (**Agents → DAG** : une carte par run, rangée par état (en cours, en échec ou arrêtés, terminés), avec son état, sa durée, ses relances automatiques et sa dernière nouvelle). Suivis, rapports et journal sont gardés au redémarrage, et un suivi en cours reprend là où il en était ; relances au plus et intervalle de vérification dans **Réglages** (`JARVIS_DAG_MAX_CLEARS`, `JARVIS_DAG_INTERVAL_S`). Comme `/air`, il ne passe que par l'API REST d'Airflow : rien à régler en plus de `AIRFLOW_BASE_URL`, `AIRFLOW_USER` et `AIRFLOW_PASSWORD` (aucun accès aux fichiers de logs). Ce qu'il écrit reste dans `data/airflow/`. Une coupure ou une panne d'Airflow ne finit pas le suivi : il réessaie (12 h au plus sans réponse). Un run supprimé d'Airflow le finit. Un suivi arrêté avant la fin du run se dit « Suivi interrompu », pas « En échec » : l'issue du run n'est pas connue.
- **Enchaînement** : plusieurs DAG cochés partent dans l'ordre ; le suivant ne part que si le suivi du précédent finit vert, sinon la chaîne s'arrête et le dit en notification (**Agents → DAG** : une seule carte pour la chaîne, avec ses étapes et le bouton « Arrêter la chaîne »). Jamais en prod. Un DAG déjà prévu dans un enchaînement en cours n'est pas pris dans un second sur le même environnement.
- **Depuis Claude Code** : ouvre le dossier de Jarvis dans Claude Code et tape `/air` (skill [`.claude/skills/air/SKILL.md`](../.claude/skills/air/SKILL.md)) : client par défaut, liste des DAGs et des runs, lancement après confirmation, suivi et rapport, avec les mêmes réglages Airflow que l'app (`uv run python -m jarvis.air_jarvis <commande>`). Ces runs n'apparaissent pas dans **Agents → Suivis de DAG** ; rapports et journal vont aussi dans `data/airflow/`.
- **DAGs proposés : ceux de ton clone local**, tel qu'il est sur le disque, comme le lit l'Airflow local (branche extraite dans `ORCHESTRATOR_DIR`, modifications non commitées comprises ; ce réglage est lu au démarrage ; vide au premier lancement, Jarvis cherche le clone sous ton dossier personnel et le note dans `.env`). Pour changer de DAGs, change de branche dans le clone : Jarvis suit. [`sync/dags/generer_catalogue.py`](../sync/dags/generer_catalogue.py) lit le clone sans le modifier et écrit le catalogue dans `data/dags/` (quelques secondes ; le premier passage télécharge Python 3.12 et les paquets du générateur). Régénéré au démarrage, quand le clone change (vérifié chaque minute) et sur « Régénérer » (onglet Injections). Sans clone : le catalogue versionné `sync/dags/catalogue.json` (copie figée de `main`), et le bandeau de l'onglet Injections le dit.


## Injecter les plaquettes de prévention

Dans l'onglet **Injections** de la fiche d'un client, le petit bouton **Plaquettes** (à droite des vues ; l'opération est rare) ouvre une fenêtre qui remplace le script `scripts/inject_brochures.py` de l'orchestrator, sans constante à remplir.

1. **Glisser les fichiers** sur la zone de dépôt, une fois par client (ou cliquer dessus pour les choisir) : le CSV (`file_name,title,date,owner` ; les deux premières colonnes sont obligatoires) et un fichier par ligne (PDF ou image), ou le dossier qui les contient, ou un zip. Ils partent du Mac vers la machine de Jarvis, avec une barre d'avancement, et sont gardés dans `<données>/plaquettes/<client>/`, hors git. Glisser ensuite des fichiers sans CSV les ajoute à ceux déjà là (le PDF qui manquait) ; avec un CSV, tout est remplacé. Si les fichiers sont déjà sur la machine de Jarvis, on peut à la place donner le chemin de leur dossier : il est lu sur place, jamais copié ni modifié. Jarvis vérifie le dépôt : « complet » si chaque ligne du CSV a son fichier, sinon « incomplet » avec la liste de ceux qui manquent ; il signale aussi les fichiers qui ne sont pas dans le CSV (casse, accents et apostrophes des noms ne comptent pas).
2. **Injecter** : choisis l'environnement (snap, snap-recette, integration), vérifie le nom du client dans l'adresse de sa stack, vérifie le nom du cookie du token (il dépend de l'application où tu es connecté ; pré-rempli depuis le script de l'orchestrator, modifiable), colle sa valeur et lance. Si le dépôt est incomplet, il faut cocher « injecter quand même » pour partir sans les lignes dont le fichier manque. Jarvis interroge d'abord le Portal : s'il refuse le token, rien n'est envoyé ; sinon seules les plaquettes dont le titre n'y est pas encore partent. Le compte rendu liste ce qui est parti, ce qui y était déjà et ce qui a échoué ; il reste affiché dans le bloc (dernière injection), même si la page a perdu la réponse. Une seule injection à la fois par client ; relancer n'envoie que ce qui manque.

- **Repris de la dernière injection** : les fichiers restent, et le formulaire reprend l'environnement, le nom du client et le nom du cookie de la dernière injection de ce client, même après un nouveau dépôt.
- **Le token n'est jamais gardé** : il ne sert qu'aux requêtes de cette injection, n'est ni écrit ni journalisé, et le champ est vidé après l'envoi. Les fichiers, eux, restent : pas besoin de les redéposer pour l'environnement suivant.
- **Prod** : proposée seulement si le réglage `JARVIS_PLAQUETTES_PROD` vaut `oui` ; il faut alors retaper le nom du client pour lancer.
- **403** : le compte du token n'a pas le droit d'utiliser cette route du Portal ; ce n'est pas un problème de format du token.
- Dépôt et injection ne sont possibles qu'en local (transfert de port), comme les Réglages.
- La route du Portal et le nom de son cookie ne sont pas dans Jarvis (dépôt public) : il les lit dans `scripts/inject_brochures.py` du clone local de l'orchestrator (`ORCHESTRATOR_DIR`). Sans ce script, le bloc le dit et n'injecte rien.

## Repérer les doublons de retours

Sur l'onglet **Recette** d'une fiche, « Doublons possibles » liste les retours ouverts qui se ressemblent : même type de données, et au moins la moitié des mots utiles en commun entre leurs commentaires et leurs titres. C'est une proposition, pas un verdict : deux retours aux mots proches peuvent décrire deux problèmes différents, et deux doublons écrits avec d'autres mots ne seront pas vus. Jarvis ne modifie rien ; à toi de vérifier, puis de rapprocher les retours dans Notion.

## Imprimer l'état des lieux et le bilan final

En haut de la fiche d'un client, **État des lieux** ouvre une page à part, faite pour être imprimée ou enregistrée en PDF (bouton « Imprimer », ou ⌘P) : chiffres clés, jalons, où ça coince, injections par ressource, recette par type de données, qui a la balle, échéances proches et runs de DAG suivis.

Le **bilan final** résume tout le projet : durée, déroulé des jalons, injections, recette, runs de DAG, règles, remontées et ce qui reste ouvert. Il est proposé sur la fiche (bouton et bandeau « Déploiement terminé ») dès le lendemain de la dernière date de déploiement, ou quand le client est archivé. Avant, il reste joignable par l'onglet « Bilan final » de l'état des lieux, et s'annonce provisoire.

Les deux pages ne relisent rien dans Notion : elles montrent la fiche telle que synchronisée (la date de lecture est rappelée en tête) et seulement les runs de DAG lancés ou suivis depuis Jarvis.

**La frise des runs.** Dans le bloc « Runs de DAG », une ligne par carte d'injection et un repère par run suivi, placé à sa date : on y lit quand chaque carte a tourné, combien de fois, et où ça a échoué (losange) avant de passer (rond).

**L'évolution.** À chaque synchro qui réécrit la fiche, Jarvis garde les chiffres du jour (retours et injections par statut, actions ouvertes, points de vigilance : des nombres, rien d'autre). L'état des lieux s'en sert pour dire ce qui a bougé en une semaine, le bilan pour retrouver le plus haut du projet, et les deux tracent la courbe des retours ouverts. Un jour sans ligne est un jour où Jarvis n'a rien vu changer. L'historique commence à la première synchro qui suit la mise à jour de Jarvis : il ne se reconstitue pas pour les semaines d'avant.

## Lancer des agents Claude

Sur un retour de recette, « Lancer un agent » envoie le brief à Claude Code (`claude -p`) :
- dans un **worktree** de l'orchestrator, sur la branche `fix-<client>-<retour>` : ton clone de travail n'est jamais modifié ;
- outils limités à `JARVIS_AGENT_ALLOWED_TOOLS` (lire, modifier, `uv run`, git sans reset, `gh pr create`), lecture hors worktree limitée à `JARVIS_AGENT_ADD_DIRS`, sans les jetons de Jarvis ;
- suivi dans **Agents** (journal, compte rendu, PR, bouton « Arrêter », qui coupe aussi ce que l'agent a lancé) ; un agent s'arrête avec Jarvis et se retrouve « interrompu », à relancer ;
- **questions** : un agent qui finit son compte rendu par des questions passe en « question en attente » ; « Répondre et relancer » reprend sa session Claude Code avec ta réponse ;
- **relecture guidée** sur la page d'un agent terminé : fichiers changés, tests lancés et leur résultat, appels d'outils refusés, contrôles (pas de PR, pas de test, étape commune touchée, fichiers non commités) ;
- **coût et durée** par agent et par type de ticket, en bas de la page Agents.

**Sans retour ni demande : le champ « Demande à Claude… ».** C'est le bouton rond en bas au centre de chaque page, qui se déplie en champ au survol (touche `c`). Il ouvre une discussion avec Claude Code dans un panneau : écris ce que tu veux (une question sur le code, une analyse, un correctif) et envoie par Entrée. Claude est lancé dans le dossier choisi sous le champ (l'orchestrator par défaut, ou un autre clone git de ta machine), tel qu'il est, comme dans un terminal ou l'extension d'un éditeur : ni worktree, ni branche, ni PR d'office. Le fil montre ce qu'il fait pendant qu'il travaille, puis sa réponse, et tu lui écris la suite en bas ; chaque message reprend la même session. Il lit librement ; ce qu'il veut modifier ou lancer t'est demandé dans le fil, avec ce qu'il ferait : « Autoriser », « Toujours autoriser… » (pour la suite de cette discussion seulement) ou « Refuser ». Quand une session travaille ou demande une autorisation, le champ le dit et s'ouvre sur elle. Le panneau reste ouvert quand tu changes de page ; « Ouvrir en grand » montre la même conversation en pleine page, avec tes sessions rangées à gauche (les épinglées, tes dossiers, puis par date ; le menu « ⋯ » d'une session la renomme, l'épingle, la range dans un dossier ou l'archive), et « Détail de l'agent » mène à sa page habituelle (journal, tokens, archivage).

**Continuer.** Sur la page d'un agent fini, quel qu'il soit, « Continuer » lui envoie un message de plus : il repart sur la même fiche et la même branche, en reprenant sa session Claude Code s'il retrouve son worktree.

Prérequis : Claude Code et `gh` connectés, et le dossier `.claude` de l'orchestrator à ton utilisateur (sinon : `sudo chown -R $USER:$USER <ORCHESTRATOR_DIR>/.claude`, voir [`docs/vm.md`](vm.md)). Les worktrees restent après la PR : `git worktree remove <chemin>`.

## Suivre les PR (GitHub)

L'onglet **PR** d'une fiche liste les PR ouvertes de l'orchestrator qui concernent le client, avec CI, relecture, jours depuis l'ouverture et jours sans mouvement.
- **Sans IA et sans jeton** : Jarvis lance la commande `gh` dans le clone de l'orchestrator (`ORCHESTRATOR_DIR`), avec la session `gh auth login` de la machine. Prérequis : `gh` installé et connecté, sur le Mac comme sur la VM.
- **En deux temps** : `gh pr list` pour toutes les PR ouvertes, puis `gh pr view` (CI et relecture) pour les seules PR du client. Tout lire d'un coup prenait 18 s sur 165 PR.
- **Rattachement au client** : scope du titre (`[FIX](client) …`), PR ouverte par un de ses agents, ou scope égal à son logiciel.
- **Lecture seule**, réponses gardées 5 minutes, bouton « Actualiser ». Code : [`sources/pulls.py`](../src/jarvis/sources/pulls.py).


## Notifications

agent terminé, changements urgents, échéances, avancement qui se dégrade, rappels arrivés à échéance. Une fois « Activer les notifications du Mac » cliqué (**Réglages → Notifications du Mac**), elles arrivent sur le Mac même onglet fermé (Web Push, [`sources/web_push.py`](../src/jarvis/sources/web_push.py)) : le navigateur doit rester lancé ; le contenu part chiffré de bout en bout vers le service de push du navigateur ; clé et abonnements dans `data/push/`. « Désactiver sur ce navigateur », au même endroit, retire l'abonnement de ce navigateur et y coupe les notifications.

## Perso

Tout est dans `data/perso.json`, sur ta machine ; rien n'est écrit dans Notion.
- **Brief du matin** : bouton « Brief » de l'accueil, texte prêt à coller (retards, échéances, injections KO, jalons, rappels).
- **Épingles** : bouton « Épingler » d'un ticket ; il remonte sur l'accueil et sur la synthèse de la fiche de son client.
- **Notes** : bouton rond « Notes » en bas à droite (touche `n`) : une note par client, la même que « Mes notes » de sa fiche, et une note générale.
- **Rappels** : sur un ticket ou libres (demain, lundi, dans une semaine, une date) ; ils reviennent en notification et dans le brief.


## Flow Digger

Le bouton **Flow Digger ↗** de la barre ouvre [integration-flow-digger](https://github.com/padoa/integration-flow-digger) dans sa propre fenêtre, et le démarre d'abord sur la VM s'il ne tourne pas (`uv run main.py --start --no-browser`). À chaque clic, Jarvis regarde si sa branche a des commits que le dossier n'a pas (`git fetch`) : arrêté, il ne le met à jour (avance rapide, jamais de fusion) que s'il y en a ; déjà lancé, il propose « Mettre à jour et relancer » (seulement un Flow Digger qu'il a lui-même lancé) ou « Ouvrir la version actuelle ». Son installation (outils, 1Password, Google Drive, configs client) se fait une fois, selon son README.

## InteCG

InteCG est le jeu de cartes à collectionner de l'équipe, dans son propre dépôt (`intecg`). Il n'y a rien à régler dans Jarvis, et Jarvis n'a besoin ni du dépôt du jeu ni d'un droit dessus :
- **Une chance de booster à chaque lancement** : un DAG ou un agent lancé dans Jarvis a 5 % de chances de rapporter un booster bonus, 2 par jour au plus. Jarvis tire au sort lui-même, tout de suite.
- **Booster gagné** : un sachet tombe au milieu de l'écran, avec un bouton « Récupérer dans InteCG », et une notification reste dans la cloche.
- **Lien « InteCG ↗ » en pied de page** : ouvre le jeu dans sa propre fenêtre et lui porte les boosters gagnés (le lien dit combien attendent). C'est le jeu qui les encaisse : il refait le tirage, ne compte un lancement qu'une fois et applique son maximum du jour. Un booster gagné reste récupérable une semaine.
- **Où tourne le jeu** : par défaut sur ton poste (`http://localhost:5173`, après `npm run dev` dans le dépôt du jeu). Autre adresse : `INTECG_URL` dans Réglages.
- **Dépôt du jeu sur la machine de Jarvis** (par exemple `~/Dev/Apps/intecg` sur la VM) : le lien démarre alors le jeu s'il ne tourne pas. Jarvis met d'abord son dépôt à jour (avance rapide seulement), installe les paquets npm s'ils manquent ou ont changé, puis lance `npm run dev`. Prérequis : Node, npm et `gh` connecté, comme le demande le README du jeu. Jarvis trouve npm même s'il n'est pas dans son PATH (Jarvis démarré par Jarvis.app ou par son service) : il regarde aussi dans nvm (`~/.nvm`, la version de Node la plus récente), `/opt/homebrew/bin` et `/usr/local/bin`.

`INTECG_URL=aucun` : ni lien ni booster. Code : [`sources/intecg.py`](../src/jarvis/sources/intecg.py), [`static/booster.js`](../src/jarvis/static/booster.js).


## Mises à jour

rien à faire à la main. Toutes les dix minutes, Jarvis regarde sur GitHub (`git fetch`) si sa branche a du code qu'il n'a pas : bandeau « Nouvelle version de Jarvis disponible » en haut de chaque page, et notification. Son bouton **Mettre à jour et redémarrer** fait lui-même le `git pull` (avance rapide seulement, jamais de fusion), synchronise les dépendances (`uv sync`) puis redémarre Jarvis, dans le même terminal (ou le même service), et la page se recharge sur la nouvelle version. C'est refusé tant qu'un agent Claude, une synchro Notion ou la lecture de l'annuaire tourne, puisque le redémarrage les couperait. Seul cas à part : si le dossier a été mis à jour en dehors de Jarvis (`git pull` dans un terminal, sans relancer), le bandeau dit « Jarvis est à relancer » et son bouton **Redémarrer** suffit.

## Données et confidentialité

- `data/` et `config/` sont hors de git : rien de ce qui vient de Notion n'est versionné.
- La synchro de la recette n'accepte qu'une liste fixe de colonnes ; le contenu des retours est rangé à part (`data/notion/<client>/contenu-recette.json`).
- Le brief d'agent interdit toute donnée client dans le code, les tests ou la PR.


## Limites connues

- Demandes BAU : la description n'est pas affichée dans la liste ni cherchable, et ne se lit qu'avec Claude Code en ligne de commande ; pas de synchro par jeton Notion ; elles ne sont pas dans la recherche ⌘K, la commande `>agent` ni « Quoi de neuf ».
- Après un changement du clone orchestrator, la liste des DAGs est à jour au plus une minute plus tard (ou tout de suite avec « Régénérer ») ; une page Injections déjà ouverte ne se recharge pas seule.
- Les runs lancés par `/air` n'apparaissent pas dans **Agents → DAG** (leurs rapports sont dans `data/airflow/`).
- Un changement fait seulement sur une carte Bible n'est vu qu'à la synchro complète suivante (7 jours au plus).
