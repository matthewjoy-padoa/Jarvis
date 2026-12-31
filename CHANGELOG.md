# Historique des versions

Jarvis est numéroté `0.X.Y` et ne passe jamais en v1 : le premier chiffre reste 0. Chaque PR monte le numéro selon l'ampleur du changement, sauf une correction ou un détail :
- **changement majeur** → chiffre du milieu, le dernier revient à 0 (0.2.4 → 0.3.0) : une nouvelle fonctionnalité, une nouvelle page, un changement visible de comportement ;
- **changement mineur** → dernier chiffre (0.3.0 → 0.3.1) : une amélioration ou un ajout dans une fonctionnalité existante ;
- **correction ou changement trop petit** (un bug corrigé, un texte, un style, un détail) → **pas de nouveau numéro** : la ligne de la PR s'ajoute à la section de la version en cours, en tête de cet historique.

Pour une PR qui monte le numéro :
1. `version` dans `pyproject.toml`, puis `uv lock` (le numéro est aussi dans `uv.lock`) ;
2. une section `## [0.x.y] · AAAA-MM-JJ` en tête de cet historique, avec la ligne de la PR.

La version affichée en bas de chaque page change donc avec chaque fonctionnalité ; après une simple correction, le bandeau « Jarvis est à relancer » compare les commits. Deux PR ouvertes en même temps : la seconde fusionnée prend le numéro suivant (conflit à résoudre dans ces trois fichiers). Un test vérifie que les trois numéros concordent et que le premier chiffre reste 0 (`tests/test_versions.py`). Le tag `v0.x.y` sur `main` reste facultatif.

## [0.32.0] · 2026-12-30

- Réglages : une adresse d'Airflow illisible (port mal tapé, par exemple `http://localhost:808O`) est refusée avec un message. Elle était enregistrée, puis Jarvis ne démarrait plus.
- « En cours » : un agent fini n'en disparaît plus aussitôt. Il y reste un jour (« à lire », avec son état et sa PR), puis descend dans l'historique, qui montre maintenant les agents avec les DAGs et les enchaînements (les 10 derniers).
- Historique : une petite croix au bout de chaque ligne (et sur les agents finis de « En cours ») la met dans la corbeille du client. Rien n'est effacé : la corbeille (lien « Corbeille (n) » au-dessus de l'historique) rouvre chaque élément et le remet d'un clic.

## [0.31.1] · 2026-12-30

- **Notifications immédiates** : chaque page ouverte et le Mac reçoivent une notification dès qu'elle est écrite, au lieu d'attendre jusqu'à une minute. La fin d'un DAG et une tâche en échec se voient en quelques secondes, sans attendre la vérification suivante du suivi
- **Rien sur le Mac quand Jarvis est à l'écran** : page visible et fenêtre active, la cloche suffit. Dès que tu passes à une autre application, à un autre onglet, ou que tu fermes Jarvis, les notifications reviennent

## [0.31.0] · 2026-12-30

- **La carte d'un agent est une conversation**, comme dans Claude : tout l'échange défile, du premier message au dernier, avec ses actions, et le champ d'écriture reste en bas
- **Réponse en direct** : ton message s'ajoute à la suite, puis ce que l'agent fait et écrit, et sa réponse. Plus besoin de fermer la carte et de la rouvrir
- **Requêtes à lancer en base** : celles qu'un agent propose se relisent, se corrigent et se lancent d'un clic sur la base source du client, en lecture seule. Le résultat n'est affiché qu'à toi : ni enregistré, ni journalisé, ni donné à un agent. « Demander une requête » en fait écrire une. Tous les agents qui travaillent sur un client ont désormais l'interdiction de lancer `psql`, `vault`, `curl` et `wget`, même si on les y autorise
- **Code comme sur GitHub** : les modifications d'un agent, les changements qu'il propose et ceux qu'il demande à faire se lisent par fichier, lignes en vert et en rouge, avec leurs numéros

## [0.30.0] · 2026-12-30

- **Relancer sans rien recréer** : un DAG ou un enchaînement en échec se relance dans sa propre ligne. Dans Airflow, c'est le même run qui repart ; dans Jarvis, le même suivi et le même enchaînement, qui lance ensuite ses DAGs restants. « Relancer » refait tout le DAG, « Reprendre » seulement ses tâches en échec. Un nouveau run ne part que si Airflow n'a plus l'ancien, ou si le DAG n'était jamais parti
- **« En erreur »**, dans la colonne « En cours » : ce qui s'est arrêté sur un échec, à relancer ici même, sept jours au plus. Une ligne en sort dès que son DAG est relancé, d'ici ou d'ailleurs dans Jarvis. La carte d'un suivi a les mêmes boutons, et « Nouveau run » pour en lancer un autre

## [0.29.2] · 2026-12-30

- **Vue « Groupes »** : les « Autres groupes », hors du jalon affiché, sont repliés. Un clic sur leur titre les ouvre ou les ferme ; il dit combien ils sont, combien tournent et combien ont échoué

## [0.29.1] · 2026-12-29

- **Lancer le jalon** ne trie plus selon le résultat des derniers runs : les DAGs déjà verts sont cochés comme les autres, et « Créer les DAGs manquants » crée aussi ceux des groupes dont tout est déjà vert. Les ressources terminées dans Notion restent hors de la carte. Seul ce qui tourne en ce moment dans un groupe, ou ne peut pas partir, reste décoché

## [0.29.0] · 2026-12-29

- DAGs en erreur : « Proposer une solution » lance un agent qui lit la fiche d'erreur et le rapport de fin masqués de chaque run en échec, puis le code de l'orchestrator, et propose une cause et une solution (diff ou lignes de mapping), sans rien modifier ni lancer. Le bouton est sur le suivi d'un run en échec, sur un groupe dont des DAGs ont échoué (vue « Groupes ») et sur un enchaînement arrêté : plusieurs runs ou plusieurs tâches d'un même run vont à un seul agent, qui cherche d'abord une cause commune. Seuls les runs suivis par Jarvis sont repris.

## [0.28.0] · 2026-12-29

- **Menu à gauche** dans le cockpit, à la place de la barre du haut, du bandeau du client et des onglets : le client, sa base, la recherche, Claude, les pages avec leurs compteurs, et les jalons jusqu'au déploiement. Il se ferme (bouton, ou touche `m`) : il reste une bande d'icônes, et chacune dit au survol où en est sa page. Sur téléphone, les pages utiles sont en bas de l'écran
- **Liens du client en haut de chaque page**, à un clic : ses environnements Padoa, ses stacks, Google Drive et Notion. Pour en ajouter un, colle son adresse : Jarvis reconnaît sa sorte. ⌘K les trouve aussi
- Recette, Synthèse, Règles, Accompagnement et BAU ne sont plus dans le menu : ils s'ouvrent par la recherche (⌘K)

## [0.27.3] · 2026-12-29

- **Lancer le jalon** : la carte se ferme dès le clic sur « Lancer », et le résultat se lit en tête de « En cours ». Elle revient seulement si rien n'est parti (refus, base du client à ouvrir, réseau coupé), avec la raison

## [0.27.2] · 2026-12-29

- **Lancer le jalon, vue « Groupes » : rien que des groupes.** Plus aucun DAG de ressource n'y est proposé, ni à lancer, ni à créer. Les ressources du jalon qui ne sont dans aucun groupe sont seulement nommées : elles se lancent depuis la vue « Ressources ». Les groupes sans DAG dont tout est déjà vert sont dits, pas recréés

## [0.27.1] · 2026-12-29

- **Bandeau « Nouvelle version de Jarvis disponible »** : il arrive maintenant dans la minute sur toutes les pages déjà ouvertes, sans les recharger. Il pouvait aussi manquer dix minutes après chaque redémarrage, quand GitHub n'était pas encore joignable : Jarvis réessaie au bout d'une minute, garde la version déjà annoncée, et « État des systèmes » dit « non vérifié » au lieu de « à jour »

## [0.27.0] · 2026-12-29

- **Lancer le jalon crée les DAGs qui manquent** : une case « Créer les DAGs manquants », cochée d'avance, dans la carte. Au clic sur « Lancer », Claude les ajoute d'abord sur la branche du clone, avec leurs mappings prêts ; une fois créés et chargés par Airflow, tout part dans l'ordre. Depuis la vue « Groupes », ce sont les DAGs des groupes, à la place de ceux de leurs ressources. Ce qui est déjà vert n'est pas recréé. « En cours » montre où en est la création ; si elle échoue, rien ne part et « Lancer le reste » permet de continuer sans

## [0.26.2] · 2026-12-29

- **Un groupe lancé met à jour chacune de ses ressources** dans la vue « Ressources » de la colonne « Injections », quel que soit leur jalon : verte, en échec (avec la tâche), arrêtée, en cours ou en attente, d'après ses propres tâches dans le run du groupe et non l'issue du groupe entier. Le run le plus récent l'emporte, entre le groupe et le DAG de la ressource : un vieil échec ne reste plus affiché après un groupe vert. Les ressources d'un autre jalon, ou déjà terminées dans Notion, sont à jour sous « déjà passés ». Le résultat reste affiché quand le clone de l'orchestrator passe sur une branche qui n'a plus le DAG du groupe
- **Lancer le jalon**, depuis la vue « Ressources », tient compte des groupes : une ressource que son groupe vient de passer au vert est « Déjà vert », donc pas cochée ; en échec dans le groupe, elle est cochée même si son propre DAG était vert avant. Quand le groupe la traite encore, elle est « En cours » et pas cochée. Une remarque dit quel groupe et quel résultat

## [0.26.1] · 2026-12-29

- **Moi / Tous** : « Moi » ne renvoie plus aux Réglages, Jarvis te reconnaît à l'adresse git de la machine (« Ma todo » aussi). Il ne réduit plus que les actions : tes cartes avec toutes leurs sous-tâches, même celles des autres, et tes sous-tâches sous les cartes des autres. Les injections restent toutes affichées

## [0.26.0] · 2026-12-29

- **Lancer le jalon** : depuis la vue « Groupes », ce sont les DAGs des groupes du jalon qui partent, plus ceux des ressources. Chacun passe après les groupes dont il a besoin ; quand deux groupes ont besoin l'un de l'autre, le premier est celui à qui il manque le moins. Un groupe déjà compris dans un autre n'est pas lancé en plus, et une ressource sans DAG de groupe garde le sien. La carte dit, pour chaque groupe, ce qu'il injecte en plus du jalon. La vue « Ressources » ne lance toujours que les DAGs des ressources

## [0.25.1] · 2026-12-29

- **Créer un DAG** : plus de suivi d'agent. Le bouton « Créer le DAG » se remplit pendant la création, sur la ligne de la ressource comme dans sa carte, puis devient « Lancer ». L'écran ne se recharge plus. L'agent n'apparaît que s'il a besoin de toi : une autorisation à donner (le bouton dit « Autoriser »), une question, ou une création finie sans DAG (« À revoir », avec la raison). Une création déjà en cours ne peut plus être demandée deux fois

## [0.25.0] · 2026-12-29

- **Arrêter un DAG en cours** : un bouton dans « En cours », sur la carte et la page de son suivi, et dans Agents → DAG, avec confirmation. Le run s'arrête dans Airflow : ses tâches en cours sont interrompues, les suivantes ne partent pas, et ce qui est déjà injecté reste dans la base. Son enchaînement s'arrête avec lui, sans réparation automatique. Marche aussi pour un DAG lancé hors de Jarvis ; jamais sur la prod. « Arrêter seulement le suivi » laisse, lui, le run continuer
- **« Lancer » sur une ressource ne lance plus jamais son groupe** : sans DAG à elle, sa ligne propose « Créer le DAG », et une ressource déjà verte, en échec ou en cours par son groupe le dit sans bouton « Lancer ». Le groupe se lance de la vue « Groupes », ou de la carte de la ressource par « Lancer tout le groupe », qui nomme d'abord tout ce qu'il injecte. Même règle dans l'onglet Injections et pour « Lancer le jalon »

## [0.24.0] · 2026-12-29

- **Jarvis s'ouvre sur le cockpit** du client en cours, au lancement de l'app comme d'un clic sur le logo. Le **bouton du client** y ramène de toutes les pages : un clic sur le nom ouvre son cockpit, un clic sur la flèche change de client. ⌘K le trouve aussi (« Cockpit »). L'accueil (retards, échéances, brief, « Quoi de neuf ») a son adresse, `/accueil`, dans le menu « ⋯ »
- Le cockpit devient l'interface de tout navigateur qui n'a rien choisi. « Revenir à l'ancienne version » reste dans la barre du haut, et ce choix est maintenant gardé
- Ancienne interface : « Vue cockpit » mène toujours à l'écran du client, d'où qu'on vienne ; avant, on restait sur la même page

## [0.23.0] · 2026-12-29

- **Un vrai suivi de run** : « Voir le suivi » ouvre une carte qui résume le run (avancement, échec et sa cause, état de chaque étape), et « Voir le suivi complet » la page qui a tout : le déroulé du DAG étape par étape (préparation, extraction, transformation, nettoyage, comparaison, injection, fin ; ressource par ressource pour un groupe), en direct, chaque étape dépliable jusqu'à ses tâches, avec état et durée. En tête : l'avancement, ce qui tourne maintenant, la durée du dernier run vert, et la tâche en échec avec sa cause et son lien Airflow. À la fin : le rapport complet, partie par partie. Dessous : carte, heures de départ et de fin, relances, identifiant du run et journal du suivi, en clair. Les runs d'« Agents → DAG » et de « Tous les DAGs », et les notifications d'un DAG, ouvrent la même carte
- Corrections issues d'un audit de toute l'app :
  - **Lancer un DAG** : « Lancer » part sur l'environnement affiché ; un double clic ne lance plus deux fois ; un DAG qui part, tourne déjà ou traite la même ressource qu'un autre est refusé, avec la raison.
  - **Suivi d'un run** : un run supprimé d'Airflow arrête son suivi, un suivi interrompu ne se dit plus « en échec », et une relance refusée par Airflow est signalée.
  - **Enchaînements et réparations** : aucun commit sur la branche principale, un seul agent de réparation à la fois dans le clone, masquage des dates écrites en morceaux dans les logs, historique gardé si son fichier est abîmé.
  - **Agents Claude** : un numéro n'est jamais réutilisé, « Arrêter » arrête aussi ce que l'agent a lancé, la règle exacte retenue par « Autoriser » s'affiche, et aucun agent ne lit les logs d'Airflow.
  - **Bases des clients** : changer la base ou le port, ou retirer un client, coupe son tunnel ; c'est refusé tant qu'un de ses DAGs tourne. Une configuration illisible est signalée au lieu de bloquer l'app.
  - **Synchro Notion** : deux synchros ne se mélangent plus, et une fiche illisible n'empêche plus de voir les autres.
  - **Cockpit et listes** : cartes à plusieurs responsables, cartes sans ressource, compteurs et pourcentages justes ; « Ouvertes » montre exactement ce qu'elle compte.
  - **Notes et notifications** : une note écrite dans deux pages garde les deux textes ; un fichier de notes abîmé est mis de côté et signalé.
  - **Sécurité locale** : Jarvis ne répond qu'aux adresses de cette machine, et une valeur avec des guillemets ne casse plus le `.env`.
  - **Affichage** : plus de débordement sur téléphone, menus toujours dans l'écran, repère du clavier visible, contrastes relevés.

## [0.22.0] · 2026-12-29

- Cockpit, colonne « Injections » : une vue **« Groupes »** à côté de « Ressources ». Elle liste **tous** les groupes applicables au client, ceux que l'orchestrator définit pour lui ou son logiciel (`administratif`, `firm_base`, `ressource_a_1`…), ceux du jalon affiché d'abord, avec « Lancer » au bout. Déplié, un groupe montre ses ressources dans l'ordre, comme les étapes d'un enchaînement : verte, en cours (quelle tâche), en échec (quelle tâche), arrêtée par un échec avant elle. Le choix de la vue est gardé
- La vue « Ressources » ne montre plus les DAGs de groupe, qui ont la leur. Une ressource à faire garde son état quand c'est son groupe qui a tourné (« en cours » ou « en échec », avec le nom du groupe), et « Lancer » y lance son propre DAG ; si elle n'en a pas, il lance tout le groupe et la ligne le dit
- Un groupe sans DAG à lui propose **« Créer le DAG »**, comme une ressource : la branche se choisit dans sa carte, Claude ajoute la déclaration, et elle part sur la PR de la branche. En attendant, son détail permet de lancer à la suite les DAGs de ses ressources, dans l'ordre de leurs dépendances (un enchaînement va maintenant jusqu'à 30 DAGs)

## [0.21.0] · 2026-12-28

- Avant de lancer un DAG, Jarvis vérifie que **la base du client répond**. Sinon rien ne part, et il propose **« Ouvrir la base et lancer »** : le tunnel s'ouvre (avec le lien Vault si besoin), puis le DAG part tout seul. « Lancer quand même » reste possible. Vaut pour un DAG seul, un groupe, un jalon, un enchaînement et la relance d'une réparation. Base ouverte : un clic lance, comme avant
- Un enchaînement dont la base se ferme en route s'arrête sur « base fermée », avec « Relancer et continuer »

## [0.20.2] · 2026-12-28

- Cockpit : quand des DAGs du client manquent dans Airflow, un encart en haut d'« Injections » et de « Tous les DAGs » dit **pourquoi** : combien de DAGs manquent, la ligne de code et l'erreur en cause (une seule fois, même si elle bloque trente fichiers), un client absent des clients actifs, ou le programme d'Airflow qui lit les DAGs arrêté. Il apparaît et disparaît seul. Il dit aussi quand Jarvis n'a pas pu relire les DAGs du clone et garde l'ancienne liste
- Correction : la liste des clients actifs d'Airflow est lue comme le fait l'orchestrator ; écrite sans guillemets ou vide, elle passait pour illisible ou sans client

## [0.20.1] · 2026-12-24
- Correction : le volet **« Branche »** ne reste plus bloqué sur « Pas de changement maintenant : un agent travaille dans le clone » une fois l'agent fini. Chargé avec l'écran, il se relit seul toutes les 5 s tant que le clone sert, puis rallume ses boutons, sans se fermer ni recharger la page
- Correction : **Jarvis.app** n'ouvre plus la page d'un autre programme qui occupe le port de Jarvis sur le Mac (l'aperçu d'un autre projet sur le même port, qui répondait « Error code: 404 » à toutes les pages). L'écran de chargement nomme ce programme (« c'est Python (PID …) qui y répond, pas Jarvis ») et Jarvis s'ouvre tout seul dès qu'il est arrêté. Le tunnel ne lit plus la page de ce programme comme la liste des ports des bases. Il faut refabriquer l'app (`deploy/mac/jarvis-app.sh`).

- Cockpit : **« Lancer » lance, tout de suite**. Plus de fenêtre de confirmation ni de carte à ouvrir : un clic au bout d'une ligne fait partir le DAG sur l'environnement de l'écran, déjà passé ou non. De même sur la carte d'une ressource, d'un suivi, pour un groupe, dans le rapport d'une réparation et pour un enchaînement de « Tous les DAGs ». La prod demande toujours de taper PROD
- **« Lancer le jalon »** : le bouton de la carte n'est plus jamais inerte. Quand tous les DAGs du jalon sont déjà verts, ils sont cochés d'avance, et le bouton les relance
- Un DAG dont un run est en cours n'est pas lancé une seconde fois : Jarvis le dit
- Après « Lancer », le bouton dit **« En cours »**, sans le texte qui donnait le run et le numéro de suivi ; un refus s'affiche toujours

## [0.20.0] · 2026-12-24

- « Injections » (cockpit) : **« Relancer » au bout de la ligne de tout DAG déjà passé**, vert ou en échec, sur l'environnement de l'écran, après l'aperçu et la confirmation. Le lien vers l'erreur ou le suivi passe sous le nom. Seul un DAG qui tourne, ou qui attend son tour dans un enchaînement, n'a que « Suivre »
- Sous ces lignes, **« déjà passés »** déplie tous les autres DAGs du client, injections terminées dans Notion et autres jalons compris, chacun avec « Relancer ». « Relancer » aussi sur la carte d'un suivi, et sur toute réparation finie
- **Plus d'état « à vérifier »** : un DAG vert reste vert, avec ce que relève son compte rendu à côté. Dans « Lancer le jalon », une remarque ne change plus le verdict : le DAG est « Prêt ». « Pas coché » dit ceux que Jarvis ne coche pas d'avance, parce qu'une ressource nécessaire est bloquée ou qu'un run lui échappe ; ils se cochent à la main
- Correction : **le bouton d'une ligne s'appelle « Lancer » partout**, que le DAG soit déjà passé ou non ; de même sur la carte d'un suivi et sur une réparation finie
- Correction : une page ouverte avant une mise à jour de Jarvis recevait des boutons qui ne faisaient rien. **Elle se recharge maintenant seule**, sans couper une saisie ni fermer une carte ; un clic qui ne peut pas partir le dit

## [0.19.1] · 2026-12-23

- **Requêtes de vérification écrites d'avance** : une cause à vérifier arrive avec ses requêtes, ou avec la raison de s'en passer. S'il en manque, Jarvis les demande aussitôt à l'agent, une seule fois ; pareil au démarrage pour les réparations des sept derniers jours. Une notification dit quand elles sont prêtes
- **Le rapport se met à jour seul** pendant qu'un agent travaille : ses requêtes, ou la suite de ta décision, s'affichent sans le rouvrir. Les autorisations qu'il attend s'y montrent aussi
- Écrire des requêtes ne change plus la conclusion de l'agent ni le compte rendu qui montre sa correction

## [0.19.0] · 2026-12-23

- **Rapport des réparations : vérifier, puis trancher**. L'agent joint à sa conclusion des requêtes SQL qui prouvent ou écartent sa cause ; pour une réparation déjà faite, « Demander les requêtes à l'agent ». Tu les lances d'un clic sur la base source du client, en lecture seule. **Toi seul les lances et vois leur résultat** : il n'est ni enregistré, ni journalisé, ni donné à un agent. `psql`, `vault` et `curl` sont refusés aux agents de réparation ; n'autorise pas à un agent un script qui interrogerait la base ou Jarvis
- **« Valider la correction »** : l'agent l'applique et la committe si ce n'est pas fait, puis Jarvis l'envoie sur la PR de la branche et relance le DAG
- **« Remonter dans Notion »** : ton texte part en commentaire sur la carte d'injection, en ton nom, puis les commits que tu laisses cochés sont retirés du clone par des commits inverses. Rien n'est retiré tant que Notion n'a pas confirmé

## [0.18.0] · 2026-12-23

- « Injections » (cockpit) : **un DAG lancé garde sa ligne**, avec son état : en cours (tâches finies), en attente et son étape dans l'enchaînement, en réparation, pas lancé parce que l'enchaînement s'est arrêté. « Suivre » ouvre son suivi ou son agent. Avant, la ligne disparaissait dès le lancement
- **Rapport des réparations** (au pied d'« Injections », et dans « En cours ») : pour chaque DAG confié à un agent, d'où venait l'erreur, ce qui a changé, ce que montre la relance et ce qu'il te reste à faire
- Un agent de réparation peut conclure que **le problème ne vient pas du code** (donnée source, autre DAG à relancer, environnement) : il ne modifie rien, dit où est la cause, et Jarvis te prévient
- Quand tu réponds à un agent d'appliquer sa correction et qu'il la committe, Jarvis l'envoie sur la PR de la branche et **relance le DAG** pour vérifier, puis annonce le résultat. Jamais sur la prod

## [0.17.0] · 2026-12-23

- **Une seule PR par branche de travail** de l'orchestrator : chaque réparation réussie et chaque DAG créé y arrive en commit, poussé par Jarvis, qui ouvre la PR en brouillon la première fois. « En cours » montre cette PR. Tes modifications en cours dans le clone ne partent jamais avec : le bouton « Branche » les liste, et « Mettre à jour la PR » envoie celles que tu coches
- « PR ouverte » n'est plus annoncé quand un agent a seulement lu ou cité l'adresse d'une PR, et une PR fusionnée ou fermée quitte « En cours »

## [0.16.2] · 2026-12-23

- « Injections » (cockpit) : la liste montre d'office **le jalon en cours**, avec toutes ses ressources qui restent, sans « + autres » à déplier : « Lancer », ou « Créer le DAG » quand il manque. Le menu « Jalon » montre un autre jalon, ou tous. Les DAGs en échec ou à vérifier suivent le même jalon ; « Tous les jalons » les montre tous.
- « Lancer le jalon » : une ressource nécessaire **prévue à un jalon suivant** est seulement signalée, sur une ligne ; elle ne met plus le DAG « À vérifier » et ne propose plus de créer son DAG. Ce qu'il faut à une ressource déjà verte, ou déjà dans le lancement, n'est plus répété sous les DAGs qui la suivent.
- Une carte ou une ligne qui se déplie le montre : **une flèche à droite**, vers le bas, retournée une fois ouverte (enchaînement dans « En cours », lignes d'« Injections »)

## [0.16.1] · 2026-12-23

- « Actions à faire » (cockpit) : les **retours inté ↔ delivery** sont sous la carte Notion où ils ont été faits, carte d'injection comprise, avec leur type, leur état et qui s'en occupe. Les retours sans carte, qui n'apparaissaient pas, y sont aussi. Le titre de la colonne dit combien de retours attendent.

## [0.16.0] · 2026-12-23

- Écran d'un client, étapes Construction et Recette : trois colonnes **triées**, avec un bouton par ligne. « Actions à faire » : retours inté ↔ delivery et tickets, les retards en tête. « Injections » : les DAGs en échec d'abord, puis à lancer, à créer, à vérifier. « En cours » ne change pas. Les deux premières se relisent seules toutes les 10 secondes ; « Affichage d'avant », dessous, ramène l'ancien écran (choix gardé). La mise en production ne change pas.
- Boutons rangés : dans la barre de l'étape, « Résumé et historique », les raccourcis et les autres étapes sont dans le menu du nom de l'étape ; « Créer des DAGs » et « Rapport des DAGs » sont des liens au pied de la colonne « Injections ».
- **« Lancer le jalon »** : tous les DAGs des injections à faire d'un jalon dans une carte, dans l'ordre conseillé, à lancer en un enchaînement (« Réparer seul » compris). À l'ouverture, Jarvis **vérifie chaque DAG** et donne son verdict, avec la raison : « Prêt », « Déjà vert », « En cours », « À vérifier » ou « Bloqué ». Il regarde s'il est présent et chargé dans Airflow, si un run tourne déjà (le sien, ou celui d'un DAG qui traite la même ressource), si les ressources dont il a besoin sont prêtes, son dernier run et ses mappings à compléter. « Revérifier » refait le contrôle. Les ressources sans DAG sont nommées, avec de quoi le créer. Jamais en prod.
- **Chaque problème vient avec de quoi le régler** : un run en cours est attendu par l'enchaînement, qui continue ensuite ; une ressource nécessaire se lance avant, d'un bouton (« Lancer avant »), ou se crée si elle n'a pas de DAG ; un client inactif s'active dans Airflow (« Activer le client », après confirmation) ; un DAG qui ne se charge pas est confié à un agent, qui propose un correctif (« Chercher la cause ») ; un Airflow éteint se démarre depuis la carte. Tout DAG connu d'Airflow peut être coché et lancé quand même.

## [0.15.3] · 2026-12-23

- **Airflow 3** : Jarvis parle à l'Airflow de l'orchestrator depuis sa migration (3.3.1, API v2, port 8080). Lancement, suivi, relances, rapport, dernier état des DAGs et skill `/air` passent tous par la nouvelle API ; Airflow 2 n'est plus pris en charge. À régler : **Réglages → Adresse d'Airflow** → `http://localhost:8080` ; le bouton Airflow suit ce port. L'historique des runs de l'ancien Airflow n'est pas dans le nouveau.

## [0.15.2] · 2026-12-22

- Colonne « Injections » : une partie **« Groupes »** sous la liste des ressources. Une ligne par groupe de ressources de l'orchestrator, comme un DAG : son nom, où en sont ses ressources, et son **« Lancer »** (l'ETL du groupe, sur l'environnement de l'écran, avec l'aperçu et la confirmation habituels). Les lignes des ressources ne changent pas.
- **Avant de lancer un groupe**, Jarvis regarde chacune de ses ressources, y compris celles sans ligne à l'écran, et compte ce qu'il faut vérifier sur sa ligne (détail au survol, et dans la confirmation) : ressource « Non concerné » pour ce client, sans carte d'injection, déjà terminée, d'un jalon plus tardif, ou qui a besoin d'une ressource hors du groupe pas encore terminée ; groupe sans ETL.
- Un lancement est **refusé** si un DAG suivi par Jarvis tourne déjà sur le même environnement et traite une des mêmes ressources (un groupe et l'ETL d'une de ses ressources, deux groupes qui se recouvrent).
- « Tous les DAGs » : si tu coches un DAG de groupe et le DAG d'une ressource qu'il traite déjà, le panneau de l'enchaînement le signale et propose **« Retirer les doublons »**.

## [0.15.1] · 2026-12-22

- Bouton **« Branche »**, à côté d'« Environnement » sur l'écran d'un client et sur « Tous les DAGs » : il affiche la branche où se trouve le clone de l'orchestrator, et son menu permet d'en rejoindre une autre ou d'en créer une (à partir de l'actuelle ; les modifications en cours suivent, rien n'est commité ni poussé). C'est sur cette branche que les DAGs sont créés et que la réparation automatique committe ; c'est elle que l'Airflow local exécute. Une seule branche pour toute la machine, pas un choix par client.
- Barre de l'étape : le bouton « Injections » est retiré (étapes Construction et Mise en production). La colonne « Injections » et la page « Tous les DAGs » font le travail.
- Le menu du bouton « Branche » ne propose que les **5 dernières branches utilisées** (celles où le clone s'est placé en dernier), au lieu de 12 classées par dernier commit.
- Le changement est refusé pendant qu'un DAG suivi, un enchaînement ou un agent se sert du clone, et vers une branche principale. Sur `main`, le bouton passe en rouge.
- Le formulaire d'enchaînement dit, sous « Réparer seul », sur quelle branche iront les correctifs ; sur une branche principale, il prévient qu'aucune réparation ne partira.

## [0.15.0] · 2026-12-22

- **Réparation automatique d'un enchaînement** : case « Réparer seul » dans « Tous les DAGs ». Un DAG en échec n'arrête plus l'enchaînement tout de suite : un agent lit sa fiche d'erreur masquée et le code, corrige dans les fichiers du client, lance les tests et committe sur la branche du clone ; Jarvis relance le DAG et la suite continue. Deux tentatives par DAG.
- Jarvis ne croit pas l'agent sur parole : il ne relance que s'il y a un commit, et seulement dans des fichiers propres au client. Code partagé touché, question métier, rien de commité, agent en erreur : l'enchaînement s'arrête sur « réparation à valider », mis en avant dans « En cours » avec **« Relancer et continuer »** (le DAG arrêté repart, puis la suite) ou « Passer outre ». Jamais sur une branche principale, jamais en prod, rien n'est poussé.
- « Réparer seul » lit aussi le **compte rendu d'un DAG vert** : s'il relève des lignes non liées par un lien obligatoire (erreur non bloquante), le DAG passe par l'agent avant la suite, avec son rapport de fin masqué. Réparé : il est relancé. Rien de réparé et rien de touché : l'enchaînement continue, l'erreur notée sur son étape. Des mappings manquants seuls ne lancent pas d'agent : choisir une valeur reste un choix métier.
- **Masquage des logs** (`log_mask.py`) : ce qu'un agent lit d'un run passe par une liste blanche. Seuls passent les mots du code de l'orchestrator (identifiants, texte de ses messages, clés) et un petit vocabulaire technique ; toute autre valeur devient une étiquette qui n'en garde que la forme (« ⟨texte#3·9⟩ »), la même pour une même valeur. Les secrets (mot de passe, jeton, identifiants d'une adresse) sont toujours masqués. Les libellés des mappings ne passent qu'entiers et entre guillemets ; les chaînes des jeux d'essai du dépôt ne passent pas.
- Les fichiers masqués vont dans `data/airflow/masque/`, seul dossier ouvert aux agents. **L'agent d'analyse du rapport des DAGs** lisait les rapports de fin bruts, qui recopient des morceaux de log (blocs du cleaner, valeurs de mapping) : il n'en lit plus que la version masquée.

## [0.14.13] · 2026-12-22

- Page « Tous les DAGs » : **ordre conseillé** pour un enchaînement. Dès deux DAGs cochés, le panneau « À lancer à la suite » dit si les coches suivent l'ordre conseillé ; sinon il l'affiche (« firm → employee → visit_histo ») avec un bouton **« Remettre dans l'ordre conseillé »**. L'ordre des coches reste libre.
- Cet ordre vient des dépendances entre ressources que l'orchestrator déclare pour construire ses DAGs : un DAG passe après ceux qui traitent une ressource dont les siennes ont besoin, directement ou non ; à besoin égal, l'ordre des jalons. Le catalogue généré depuis le clone les porte désormais (« dependances ») et est refait une fois après la mise à jour. Sans clone, pas d'ordre conseillé.

## [0.14.12] · 2026-12-18

- **Rapport des DAGs** refait à partir des runs suivis par Jarvis : pour l'environnement de l'écran, le dernier run suivi de chaque DAG du client et ce qu'il faut y regarder (tâches en échec, mappings à compléter, lignes non liées, relances), en comptes seulement. Il s'affiche tout de suite, sans discussion Claude ; les pastilles de la carte changent d'environnement. Un run lancé ailleurs que dans Jarvis n'y figure pas.
- **« Lancer un agent »** sur les DAGs à regarder : un agent, dans le clone de l'orchestrator, lit les rapports de fin de ces runs et le code, puis propose une cause et une solution pour chacun. Il ne modifie rien et ne lance rien. Il se suit dans « En cours », pas sur la page Claude, et sa carte montre son compte rendu et de quoi lui écrire.
- Colonne **« En cours »** : un agent qui attend quelque chose de toi passe en tête, en couleur, avec ce qu'il attend en bouton : « Autoriser » (il travaille et demande à faire quelque chose) ou « Répondre » (il a fini sur une question). L'en-tête de la colonne le compte (« 2 agents (1 t'attend) »). Une question d'un agent lancé depuis l'écran reste signalée 24 heures.
- Le rapport ne lit plus Slack : le réglage `SLACK_DAG_CHANNELS` (« Canaux Slack des reportings de DAG ») disparaît de Réglages.

## [0.14.11] · 2026-12-18

- Écran d'un client : bouton **« Environnement »** dans la barre de l'étape. Un seul choix (integration, snap, recette) pour tout l'écran : c'est là que partent les DAGs lancés d'une carte ou de « Tous les DAGs », et c'est le canal de cet environnement que lit le rapport des DAGs. Le choix est gardé d'un client à l'autre ; sans choix, c'est l'environnement de l'étape du projet. La liste « Stack » d'une carte reste, pour un lancement ailleurs : elle règle le même choix.

## [0.14.10] · 2026-12-18

- **L'état d'une carte vient de sa colonne « Statut »** de Notion, partout (cockpit et interface classique) : lignes et cartes d'injection, jalons, avancement, compteurs, recherche. Jusqu'ici une carte d'injection suivait « Statut intégration - Injections », que l'équipe ne remplit pas : une carte passée « En cours » ou « Terminé » restait « A faire » à l'écran.
- « Statut intégration - Injections » reste lu par la synchro et visible sur la fiche d'une carte et dans le journal des changements ; il ne décide plus de rien. « Statut » n'a pas de KO : les blocs « Injections KO » et « Où ça coince » ne reçoivent plus de carte d'injection.
- Page Actions : plus de colonne ni de filtre « Injection ». Onglet Injections : la colonne et le détail replié sont par « Statut ».

## [0.14.9] · 2026-12-18

- Enchaînement arrêté sur un DAG vert dont une tâche a échoué : à côté de « Continuer », **« Ne pas continuer »**. La suite ne part pas et l'enchaînement quitte la tête de « En cours » pour l'historique (« suite non lancée ») ; la carte du suivi du DAG permet encore de le continuer.

## [0.14.8] · 2026-12-18

- Colonne **« En cours »** : sous chaque DAG suivi (et sous l'étape en cours d'un enchaînement), son avancement, relevé à chaque passage du suivi (toutes les minutes par défaut) : une barre et « 14/23 tâches », les tâches en cours et depuis quand, celles en attente, la vague de lots en cours, et les échecs (relancés automatiquement, avec leur nombre de relances, ou « à regarder » quand le suivi ne les relance pas). `air.py` l'envoie sur une ligne `[etat]` (une adaptation « Jarvis » de plus), sans appel de plus à Airflow et sans valeur client ; le dernier relevé reste avec le suivi au redémarrage. Les DAGs lancés hors de Jarvis n'ont pas de suivi, donc pas d'avancement.
- Un **enchaînement** dans « En cours » montre sous son titre l'avancement de son étape en cours, et se déplie au clic sur tous ses DAGs, dans l'ordre : état de chacun (vert, en cours, en attente, en échec…) et lien vers son suivi. Déplié, il le reste malgré la relecture de la liste toutes les 5 secondes.

## [0.14.7] · 2026-12-17

- Enchaînements : **« Continuer »** un enchaînement arrêté. Quand un DAG finit vert dans Airflow mais avec une tâche en échec, l'enchaînement s'arrête dessus et sa ligne, en tête de « En cours », propose de passer outre : les DAGs restants partent dans l'ordre, sans relancer celui-là. La carte du suivi d'un DAG qui a arrêté un enchaînement propose la même reprise, quelle qu'en soit la cause.
- Carte d'une ressource : la partie **« Mappings »** remonte juste sous le lancement du DAG, avant les cartes d'injection et les runs : plus besoin de la chercher en bas de la carte.
- Écran du client : un **historique** sous « En cours », les six derniers DAGs et enchaînements finis (vert, vert incomplet, en échec), relus avec la colonne : un run qui finit y descend sans recharger.
- Accueil du cockpit : un encart en tête, avec un bouton « Ouvrir l'écran de <client> » vers l'écran du client en cours, rangé par étape. Il n'y avait jusque-là que son nom, en lien discret dans sa carte.
- Écran du client : le bouton **« En cours »** d'une ligne d'injection **revient à « Lancer » quand le DAG finit**, sans recharger (et passe à « En cours » quand un DAG part). Il gardait l'état du chargement de l'écran : un DAG fini depuis longtemps restait « En cours ». Il suit maintenant la relecture de la colonne « En cours », toutes les 5 secondes.
- Interface classique : un bouton **« Vue cockpit »** en vue. Sur l'**accueil**, la page qui s'ouvre au lancement de l'app, un encart « Vue cockpit » en tête, avec « Ouvrir le cockpit » (sur l'écran du client en cours s'il y en a un). Sur la fiche d'un client, « Vue cockpit de <client> » ouvre son écran dans le cockpit ; dans la barre du haut, un bouton vert sur toutes les pages (réduit à son icône quand la barre est pleine). Le lien « Essayer le cockpit » du pied de page reste.
- Créer un DAG : la carte liste, sous chaque ressource, **les mappings que lit son transform** (relevés dans ton clone, comme l'orchestrator résout le composant du client) et dit lesquels sont prêts dans la feuille inversée du client, déjà dans le code, hérités du logiciel ou sans onglet. **« Écrire aussi les mappings cochés »** : Jarvis les copie lui-même de la feuille inversée dans le dossier du client (un fichier par domaine, au nom que lui donnent les autres clients du logiciel) et les relie dans son dictionnaire, sur la même branche, avant d'ouvrir la discussion Claude. Claude ne lit pas la feuille et n'écrit aucune valeur. Une ressource qui a déjà son DAG a la même liste dans sa carte, avec son bouton.

## [0.14.6] · 2026-12-17

- « Tous les DAGs » : l'**état du dernier run est lu dans Airflow**, pour tous les DAGs du client, lancés depuis Jarvis ou non (un DAG réussi ailleurs n'est plus « jamais lancé »). Il est **relu toutes les dix secondes** sans recharger, avec un état **« En cours »** dont la pastille bat. Un run vert dont des tâches ont échoué est **« Vert, incomplet »**, plus « En échec ». Sans Airflow, la page le dit et garde les runs suivis par Jarvis.
- Écran du client : une ligne d'injection dont un DAG tourne affiche **« En cours »** à la place de « Lancer », et la colonne « En cours » annonce aussi les DAGs lancés hors de Jarvis.
- Suivi d'un DAG : **une seule notification par DAG**, à la fin du run, avec son issue et le nombre d'alertes relevées en route, au lieu d'une notification par erreur.
- Écran du client : la colonne **« En cours » se relit toutes les 5 secondes**. Un DAG lancé depuis une carte ou depuis « Tous les DAGs » y apparaît sans recharger. Les **enchaînements** y ont leur ligne (étape en cours, la suite), et les DAGs y passent avant les agents.

## [0.14.5] · 2026-12-17

- Cockpit : un bouton **« Lancer Airflow »** sur l'écran d'un client, dans la barre de l'étape. Il démarre l'Airflow local de l'orchestrator avec la commande de l'équipe (`docker compose … up -d --build` dans le clone ; autre commande : réglage `AIRFLOW_START`), suit le démarrage, puis devient un lien vers son interface, avec son port. Rien n'est relancé s'il répond déjà, et Jarvis ne l'arrête jamais. Son port est annoncé à Jarvis.app avec ceux des bases : il est transféré sur le Mac même s'il n'est pas dans la liste fixe de l'app.
- Lancer un DAG depuis une carte : la **stack choisie la dernière fois est reproposée** (« ton dernier choix »), au lieu de revenir à chaque fois à celle de l'étape du projet. Le choix est partagé avec la page « Tous les DAGs » et la carte du rapport des DAGs.
- Bandeau des créations de DAG : il **se relit vraiment** (une condition mal écrite l'en empêchait : il restait figé), montre l'**avancement** de Claude (durée, nombre d'actions, la dernière), annonce la fin 45 secondes avec un lien vers le compte rendu, puis s'efface de lui-même.
- La colonne « Mappings » est retirée des écrans de construction et de recette, pour l'instant.
- Les cartes passées au statut **« Non concerné »** dans Notion ne sont plus montrées nulle part dans Jarvis (actions, colonne Injections, ressources sans DAG, « Ma todo ») et ne comptent plus dans l'avancement : elles sont écartées à la lecture de la fiche.
- Colonne Injections : le bouton « Créer des DAGs » ne se coupe plus sur plusieurs lignes quand un jalon est choisi. Le nom du jalon s'abrège d'abord ; trop à l'étroit, les deux boutons passent ensemble à la ligne.

## [0.14.4] · 2026-12-17

- Cockpit, création de DAG : les **autorisations que Claude demande s'affichent sur l'écran du client** et dans la carte (« Autoriser », « Refuser »), sans passer par la page Claude ; la notification y mène. **Plusieurs DAGs d'un coup** : « Créer n DAGs » dans la colonne Injections ouvre une carte où cocher les ressources sans DAG ; une seule discussion, une seule branche. La consigne donnée à Claude est courte : ajouter la déclaration, sans exploration ni vérification. Pendant une création, le clone est relevé toutes les 3 secondes : dès que le DAG existe, la liste est régénérée et l'écran se recharge avec **« Lancer »**.
- Une création de DAG lancée depuis l'écran d'un client n'ajoute plus de discussion à la page Claude (ni pastille, ni message dans le champ « Demande à Claude… ») : elle se suit sur l'écran du client. Sa discussion reste ouvrable depuis sa carte.
- « Créer des DAGs » : la carte ne coche plus toutes les ressources sans DAG (un client peut en avoir plus de cent). Avec un jalon choisi dans la colonne, ses ressources à faire sont cochées et listées d'abord ; sinon rien n'est coché. « Tout cocher ou décocher » en un clic.

## [0.14.3] · 2026-12-17

- Cockpit, « Créer le DAG » : la carte demande **sur quelle branche** créer le DAG. Un nom est proposé (client, ressource, « dag »), à changer à volonté ; Jarvis crée la branche à partir de celle où se trouve le clone orchestrator, sans rien committer, ou s'y place si elle existe déjà. Écrire le nom de la branche actuelle garde le comportement d'avant ; `main` et `master` sont refusées, comme un nom que git n'accepte pas.
- « Créer le DAG » : le champ de branche est prérempli avec la **branche actuelle du clone** (rien ne bouge sans y toucher) ; le nom d'une nouvelle branche reste suggéré. Clone sur `main` ou `master` : un nouveau nom est prérempli.

## [0.14.2] · 2026-12-16

- Cockpit, écran du client : la **construction commence dès que le client est mis en place** (configuré, relié à Notion et synchronisé, client de l'orchestrator renseigné), sans attendre la date de réception des données ; la case « Dates de réception des données et de freeze » disparaît de « Mise en place » et les liens deviennent facultatifs. Une colonne **Mappings** en construction et en recette : les mappings à compléter d'après le dernier run suivi de chaque DAG (valeurs manquantes, lignes concernées), chaque ligne menant au rapport du run. Au cadrage, « Règles de reprise » laisse la place aux **jalons de la reprise**. Les colonnes ont toutes la même hauteur, leurs lignes aussi, et leur lien du bas est aligné.

## [0.14.1] · 2026-12-16

- Jarvis.app transfère aussi le **port de la base de chaque client** (celui saisi sur sa fiche) : une base ouverte par « Ouvrir la base » répond sur `localhost` du Mac, sans passer par VS Code. Jarvis annonce ces ports (`/jarvis/ports`), le tunnel les relit toutes les 5 secondes et les ajoute à la connexion ouverte, sans la couper ; un port déjà tenu par VS Code lui est laissé, puis pris quand il se libère. L'app est à reconstruire une fois (`deploy/mac/jarvis-app.sh`).

## [0.14.0] · 2026-12-16

- Cockpit : une page **Tous les DAGs** par client. Tous les DAGs du catalogue (ressources, groupes, CED) en liste dense sur deux colonnes, avec l'état de leur dernier run ; des filtres (type, dernier run, jalon) et une recherche ; une stack choisie une fois pour toute la page. Le triangle d'une ligne lance son DAG seul, un clic sur son nom montre ses derniers runs, et les cases cochées font un enchaînement, dans l'ordre des coches. On y arrive par le bas de la colonne « Injections » ou par « ⋯ ».

## [0.13.5] · 2026-12-16

- Cockpit : le bouton « Lancer » d'une ligne d'injection est plein, avec son triangle, pour se voir d'un coup d'œil. Dans la carte d'une ressource, le lancement est dans un encadré : le DAG et la stack sous leur nom, « Lancer le DAG » au bout, et le rappel que rien ne part sans confirmation. Un style : pas de nouveau numéro.
- Cockpit, colonne « Injections » : on **choisit son jalon** au lieu de voir tous les jalons empilés. Un bouton « Jalon » ouvre la liste des jalons inté, avec ce qu'il reste à faire dans chacun ; en choisir un ne garde que ses injections à faire, « Tous les jalons » revient à la liste par ressource. Le choix est gardé d'un client à l'autre. Un ajustement de la 0.13.3 : pas de nouveau numéro.
- Discussions ouvertes par Jarvis (rapport des DAGs, création d'un DAG) : ce que tu autorises une fois vaut pour toute la suite de la discussion et pour les discussions suivantes de la même sorte ; la même autorisation ne se redemande plus. Un seul bouton « Autoriser pour la suite ». La carte qui ouvre ces discussions rappelle ce qui est retenu, avec « Oublier ». Un détail : pas de nouveau numéro.
- Cockpit : **Créer le DAG**. Quand aucun DAG ne traite une ressource, sa ligne d'injection propose de le créer à la place de « Lancer ». La carte rappelle la branche (et le commit) où se trouve le clone de l'orchestrator, puis ouvre une discussion Claude qui ajoute le DAG sur cette branche : chaque modification se demande, rien n'est commité, aucun DAG n'est lancé.

## [0.13.4] · 2026-12-16

- Cockpit : **Rapport des DAGs**. Dans la colonne « Injections », un bouton ouvre une discussion Claude qui lit le canal Slack des reportings de la stack choisie et rend les erreurs et incohérences de toutes les ressources du client, en comptes seulement. Les noms des canaux se règlent (« Canaux Slack des reportings de DAG ») ; seuls les outils de lecture du connecteur Slack sont permis d'avance à la discussion. Le rapport se relit sur la fiche et dans la page Claude.

## [0.13.3] · 2026-12-16

- Cockpit : à l'étape « recette », la carte d'une ressource propose d'abord la stack « recette » pour lancer un DAG (l'environnement snap-recette). Un détail : pas de nouveau numéro.
- Cockpit : sur la frise des jalons, le trait ne touche plus le prochain jalon d'avance. Il s'arrête là où en est le projet (la part des jours écoulés depuis le jalon précédent), avec un repère. Une correction : pas de nouveau numéro.
- Cockpit : « À traiter » ne montre plus que les cartes de l'équipe inté (et les tickets qui portent un retour inté ↔ delivery ouvert) ; les cartes des OPS, de la formation et des autres équipes restent dans « Toutes les équipes ». Un réglage d'affichage : pas de nouveau numéro.
- Cockpit : les injections se rangent par **jalon inté**. La synchro lit le jalon de chaque carte (celui de sa carte Bible, la colonne « Jalon » du dashboard Notion) ; dans la colonne « Injections », « Ressource / Jalon » range les lignes sous leur jalon, dans l'ordre des numéros, les jalons terminés en moins. Un jalon ouvre sa carte (ses ressources, ses cartes) et la carte d'une ressource range ses cartes par jalon. La première synchro après la mise à jour relit toutes les actions (une colonne de plus).

## [0.13.2] · 2026-12-16

- Cockpit : un DAG se lance depuis la colonne « Injections ». « Lancer », au bout d'une ligne, ouvre la carte de la ressource, où se choisissent le DAG et la stack de test (celle de l'étape proposée d'abord quand Airflow la connaît sous ce nom) ; l'aperçu et la confirmation sont ceux de l'onglet Injections. La prod reste à lancer de cet onglet.

## [0.13.1] · 2026-12-16

- Cockpit : le bandeau du client est plus bas (90 px au lieu de 163 sur un écran de 1 440 px de large). Le nom, le logiciel et la base tiennent sur une ligne, les stacks dessous ; les jalons et le compte à rebours restent à côté. La barre du haut et la ligne de l'étape sont un peu resserrées aussi. Un style : pas de nouveau numéro.
- Cockpit : prise en compte du nouveau dashboard Notion. Les **retours inté ↔ delivery** (cartes créées depuis un ticket du projet, de type « Demande inté » ou « Retour CDP ») sont lus par la synchro avec leur ticket et leur responsable ; ils s'affichent sous leur ticket, et la fenêtre du ticket les liste. **Moi / Tous** ne garde que ce qui t'attend. **Ma todo** (icône de la barre, touche `t`) ouvre un volet avec les trois blocs de la page Notion du même nom, pour ce client ou pour tous, et ta to-do perso. Nouveau réglage « Mon nom dans Notion » (`JARVIS_NOTION_ME`). La première synchro après la mise à jour relit toutes les actions (trois colonnes de plus). Les retours de recette ne changent pas.

## [0.13.0] · 2026-12-15

- Nouvelle interface à essayer, le **cockpit** : « Essayer le cockpit » en pied de page, pour ton navigateur seulement ; l'icône à deux flèches de sa barre ramène à l'ancienne version, qui reste celle par défaut. La barre du haut se réduit au client, à la recherche et à cinq icônes (notes, console, ancienne version, notifications, « ⋯ » : le menu de tout Jarvis) ; plus de dock ni de boutons flottants. L'écran d'un client tient sur toute la largeur : son nom, ses environnements Padoa et sa base, ses jalons, le compte à rebours, puis trois colonnes choisies par l'**étape du projet**, déduite des jalons de Notion (cadrage, construction, recette, mise en production, après le déploiement). Tout se clique : une ligne, un jalon ou l'étape ouvrent leur carte par-dessus l'écran (retour, action, ressource d'injection, règle, remontée, agent, suivi de DAG), « Tout voir » ouvre l'onglet de la fiche. La carte d'une **étape** en donne le résumé et l'historique : durée, DAG et agents lancés, changements de statut vus dans Notion, évolution des injections et des retours, puis la suite des événements ; les changements Notion ne remontent qu'à 60 jours, la carte le dit. Les autres pages gardent leur contenu sous la nouvelle barre. Lancer un DAG se fait encore dans la vue Injections.

## [0.12.0] · 2026-12-14

- Au premier « Ouvrir la base », la fenêtre propose aussi le nom de la base, d'après le nom du client (`integration-db-<client>-cnpg`) : il reste à vérifier et se corrige sur place. Un ajout dans une fonctionnalité de la 0.12.0, pas encore déployée : pas de nouveau numéro.
- Nouveau bouton **« Ouvrir la base »** sur la fiche d'un client : il ouvre le tunnel vers sa base de données d'intégration, sans passer par un terminal. Jarvis lance le script de connexion de l'équipe (`tools/connect_db.sh` du clone `integration-db-builder`, trouvé seul sur la machine, réglage `DB_BUILDER_DIR`) : c'est lui qui lit les identifiants dans Vault et lance le conteneur du tunnel, nommé `chisel_<client>`. Au premier clic, une fenêtre demande le nom de la base (celui que tu passes au script : Jarvis ne peut pas le deviner) et un port local, proposé parmi ceux qu'aucun autre client n'utilise ; ils sont retenus dans la configuration du client, et une roue dentée à côté du bouton les modifie. Si Vault demande une connexion, le bouton affiche « Se connecter à Vault ↗ » et reprend seul une fois la connexion faite. Ouverte, la base s'affiche avec son nom et son port, et deux boutons : « Relancer » et « Couper ». Rien de la sortie du script n'est gardé ni affiché, les identifiants de la base non plus : Jarvis n'y lit que le lien de connexion et quelques phrases connues. Un port ne peut servir qu'à un client.
- **Jarvis.app** transfère aussi le port 8250, celui où Vault renvoie la connexion faite dans ton navigateur : reconstruis l'app (`sh deploy/mac/jarvis-app.sh …`) pour que « Se connecter à Vault » aboutisse depuis le Mac.

## [0.11.0] · 2026-12-04

- Correction : dans une discussion avec Claude, le fil ne bouge plus tout seul pendant que tu lis. Tant que Claude travaille, le fil est redessiné toutes les 3 s : si tu étais remonté lire, il repartait tout en haut de la conversation (sur la page et dans le panneau) ; sur une fenêtre étroite, la page redescendait de force en bas. Il garde maintenant ta place, et ne suit la réponse que si tu es en bas. La place est aussi gardée quand la page se recharge à la fin du tour, ou après une action du volet des sessions. En bout de fil ou de liste, la molette ne fait plus défiler la page derrière.
- Correction : six tests échouaient depuis le 7 décembre, jour de la mise en service de la fiche de démonstration (`demo/deploiements/client-demo.md`), parce qu'ils la supposaient à venir. Ils tournent maintenant à une date fixe, le 12 novembre 2026 (fixture `demo_today` de `tests/conftest.py`). Rien ne change dans l'app.
- Une nouvelle discussion avec Claude se lance dans le dossier de ton choix : la pastille du dossier, sous le champ d'écriture, s'ouvre sur les clones git de la machine (l'orchestrator d'abord, puis haw-backend-steroids, keycloak-rights, Jarvis…, trouvés sur cinq niveaux sous ton dossier personnel). Le dernier choix est retenu par ton navigateur, et la session garde son dossier pour la suite. Un ajout dans une fonctionnalité de la 0.11.0, pas encore déployée : pas de nouveau numéro.
- Une discussion avec Claude ne notifie plus à chaque réponse : une pastille sur le bouton Claude compte les réponses pas encore ouvertes, et la session non lue est en gras, avec un point orange, dans le volet. La pastille s'en va quand tu ouvres la session. Seule une autorisation que Claude attend notifie encore. Un détail : pas de nouveau numéro.
- Claude écrit sa réponse en direct, comme dans son app : pendant le tour, son dernier texte s'affiche déjà à la place de la réponse (au rythme du rafraîchissement, toutes les 3 s), au lieu d'apparaître d'abord dans la liste des actions puis une seconde fois en réponse. Ses réponses passent aussi en police d'interface du système, sans empattements. Un détail d'affichage : pas de nouveau numéro.
- La page **Claude** range ses sessions dans un volet à gauche, comme une app de messagerie : les épinglées, tes dossiers, puis le reste par date du dernier message (Aujourd'hui, Hier, 7 derniers jours…). Le menu « ⋯ » de chaque session la renomme, l'épingle, la range dans un dossier (existant ou créé en le nommant) ou l'archive. Un champ cherche une session par son nom, et chaque groupe se replie (retenu par ton navigateur). Sur téléphone, l'accueil montre le volet sous le champ d'écriture et une session ouverte garde un lien « ← Sessions ». Le panneau flottant montre la même liste rangée, sans menu.
- Une session de **Claude** est maintenant une simple discussion, comme Claude Code dans un terminal ou dans l'extension d'un éditeur : elle tourne dans ton clone de l'orchestrator tel qu'il est, sur la branche qui s'y trouve. Plus de worktree, plus de branche `libre-…`, plus de brief ni de PR d'office : ce que tu écris est son message, et chaque message suivant reprend la même session Claude Code. Une question de Claude est une réponse comme une autre, tu lui réponds en écrivant.
- **Autorisations dans la discussion** : Claude lit librement, mais ce qu'il veut modifier ou lancer (un fichier, une commande qui n'est pas de la lecture) s'affiche dans le fil avec ce qu'il ferait, et trois réponses : « Autoriser », « Toujours autoriser… » (pour la suite de cette discussion seulement, par exemple toutes les modifications de fichiers ou `git commit *`) et « Refuser ». Tant que tu n'as pas répondu, rien n'est fait ; le bouton Claude de chaque page dit « Claude demande une autorisation » et une notification part. Rien n'est écrit dans les réglages Claude Code du clone.
- Les agents lancés sur un retour de recette ou une demande BAU ne changent pas : worktree, branche, PR en brouillon. Les sessions ouvertes avant cette version gardent leur branche.

## [0.10.0] · 2026-12-03

- La conversation avec Claude ressemble davantage à son app, dans le panneau comme en grand : fond crème (anthracite en thème nuit), réponses en caractères à empattements, bulle beige pour ce que tu écris, bouton d'envoi orange, étoile de Claude sous sa dernière réponse et animée pendant qu'il travaille, actions repliées en une ligne discrète. Un habillage : pas de nouveau numéro.
- Claude au repos tient dans un bouton rond, en bas au centre de chaque page : il se déplie en champ « Demande à Claude… » au survol (ou au clavier), et reste déplié quand une session travaille ou attend ta réponse. Avant, le champ était toujours ouvert et prenait la largeur en permanence. Un détail d'affichage : pas de nouveau numéro.
- Nouveau champ **« Demande à Claude… »**, posé en bas au centre de chaque page (touche `c`), à part des boutons Notes et Console : tu écris ce que tu veux à Claude Code (une question sur le code, une analyse, un correctif), comme dans une messagerie, sans passer par un retour de recette ni une demande BAU. La conversation s'ouvre à la place du champ, dans un panneau par-dessus la page, et y reste quand tu changes de page ; quand une session travaille ou attend ta réponse, le champ le dit et s'ouvre sur elle ; « Ouvrir en grand » la montre en pleine page (`/claude`), avec tes sessions à gauche. Le fil montre ce que tu as écrit, ce que l'agent a fait (replié) et ce qu'il a répondu ; Entrée envoie, Maj Entrée va à la ligne. Pendant que l'agent travaille, le fil se met à jour tout seul et un bouton l'arrête ; quand il a fini, tu lui écris la suite, ou la réponse à ses questions. Derrière, c'est un agent comme les autres : même worktree de l'orchestrator, mêmes outils, même page de détail (journal, tokens, relecture guidée, PR). Sa branche s'appelle `libre-<nom de la session ou premiers mots>`, sans chiffre ; ton texte est repris tel quel dans le brief, suivi du cadre commun (limites, compte rendu, PR en brouillon s'il change du code).
- Agents : « Continuer », sur la page d'un agent fini (terminé, PR ouverte, en échec ou arrêté), y compris ceux d'un retour ou d'une demande. Un message de plus : l'agent repart sur la même fiche et la même branche, en reprenant sa session Claude Code s'il retrouve son worktree, sinon depuis son brief avec son dernier compte rendu. Un agent qui pose des questions se reprend toujours par « Répondre et relancer ».

## [0.9.4] · 2026-12-02

- Correction : Jarvis.app laissée ouverte pendant que la VM était éteinte (la nuit) restait sur son écran de chargement, qui cochait « ✓ Ouverture du tunnel » à chaque essai manqué sans jamais dire que la VM ne répondait pas ; il fallait quitter l'app et la rouvrir. L'app se remet maintenant seule en état : tant que la VM ne répond pas, l'écran le dit, avec la raison (« La VM ne répond pas (éteinte, ou VPN non connecté ?) », « elle démarre ? », « Pas de réseau vers la VM »), depuis quand, le numéro de l'essai et le décompte avant le suivant (toutes les 5 s, sans fin) ; dès qu'elle répond, la séquence d'ouverture est rejouée (connexion, Jarvis lancé s'il ne tourne pas, tunnel) et la page où tu étais revient. Un essai part tout de suite au réveil du Mac, au retour sur l'app et par le bouton « Réessayer maintenant ». Une page ouverte n'est remplacée par l'écran de chargement qu'après six essais manqués d'affilée : une courte coupure de réseau la laisse en place. Si le script du tunnel s'arrête de façon inattendue, l'app le relance. Jarvis.app est à refabriquer (`deploy/mac/jarvis-app.sh`).
- Correction : une mise à jour qui ne changeait que la consigne de synchro (`sync/routine.md`) n'était pas proposée : le bandeau « Nouvelle version de Jarvis disponible » ne regardait que le code et les dépendances. Il regarde aussi le dossier `sync/`. Après un `git pull` fait à la main, rien ne change : la consigne est relue à chaque synchro, Jarvis n'est pas à relancer pour elle.
- Correction : la synchro Notion s'affichait en échec (« étape 4 (utilisateurs) : `notion-get-users` ne renvoie aucun utilisateur ») alors que tout était fusionné, quand un responsable ou un référent d'une demande n'est plus un utilisateur que Notion sait nommer (compte supprimé, intégration). La consigne ne prévoyait pas ce cas, et l'identifiant revenait à chaque synchro. La routine le transmet maintenant avec un nom vide : Jarvis le note à part (`data/notion/utilisateurs-introuvables.json`), le laisse « Inconnu » dans l'app et ne le redemande qu'une semaine plus tard. Même règle pour la synchro par l'API (réponse 404).
- Correction : Jarvis lancé par Jarvis.app ne joignait plus GitHub (« git fetch a échoué » à la mise à jour de Jarvis, de Flow Digger ou d'InteCG). Il gardait l'agent SSH de la session qui l'avait démarré, disparu avec elle. La connexion du tunnel transfère maintenant l'agent du Mac et tient à jour sur la VM le lien `~/.ssh/jarvis-agent.sock`, que Jarvis utilise (lancé par l'app ou par son service) ; elle s'ouvre même quand tous les ports sont déjà servis. À faire une fois : reconstruire l'app (`deploy/mac/jarvis-app.sh`) et relancer Jarvis sur la VM. Correction : pas de nouveau numéro.
- Correction : le lien InteCG répondait « Impossible de lancer InteCG (No such file or directory) » quand Jarvis avait été démarré par Jarvis.app ou par son service, dont le PATH n'est pas celui d'un terminal : npm, installé par nvm, n'y était pas. Jarvis cherche maintenant npm lui-même, dans son PATH, puis dans nvm (la version de Node la plus récente), puis dans `/opt/homebrew/bin` et `/usr/local/bin`, et le donne au jeu. S'il n'est nulle part, le message dit où il a cherché et comment démarrer le jeu à la main. Correction : pas de nouveau numéro.
- Correction : `deploy/mac/jarvis-app.sh` s'arrêtait dès le début (« root: parameter not set ») depuis l'arrivée de l'icône d'application, qui avait retiré une variable encore lue pour le numéro de version ; Jarvis.app ne pouvait plus être refabriquée. La variable est remise, et un test vérifie que le script définit toutes les variables qu'il lit.
- Icône d'application : Jarvis.app prend une icône au format macOS (carré arrondi bleu nuit avec une marge, l'anneau du logo qui luit), nette dans le Dock en taille simple et double, au lieu du logo rond de l'onglet posé tel quel. L'application installée depuis le navigateur reçoit aussi une icône plein cadre (`purpose: maskable`), que le système découpe à sa forme sans bord blanc. Le dessin du logo ne change pas. Pour la voir dans le Dock, refabriquer l'app avec `deploy/mac/jarvis-app.sh` ; les deux images se redessinent avec `deploy/mac/icone.py`.
- Réglages → Notifications du Mac : bouton « Désactiver sur ce navigateur » (« Désactiver dans Jarvis.app » dans l'app). Il retire l'abonnement Web Push de ce navigateur côté Jarvis et coupe aussi les notifications d'onglet ; le badge passe à « désactivées » et « Activer » les rétablit. Avant, un navigateur abonné continuait de recevoir les notifications sans moyen de l'arrêter depuis Jarvis, y compris après le passage à Jarvis.app. Le choix vaut pour ce navigateur.
- Jarvis.app : Flow Digger et InteCG n'ouvrent plus une fenêtre vide « Jarvis » avant la leur ; ils s'ouvrent dans un onglet de la fenêtre de Jarvis, au nom de leur page, et un second clic sur le même outil remplace son onglet.

## [0.9.3] · 2026-12-02

- Jarvis.app : un écran de chargement pendant le lancement. Il liste les étapes au fil de l'eau : connexion à la VM, lancement de Jarvis, puis les vérifications que Jarvis affiche à son démarrage, relues dans sa sortie sur la VM (« ✓ Claude Code : connecté », « ✗ Airflow : injoignable »…), et l'ouverture du tunnel. Si Jarvis ne démarre pas, l'écran le dit et renvoie vers sa sortie (`tmux attach -t jarvis`). Refaire la commande du README pour l'avoir.

## [0.9.2] · 2026-12-02

- Tailles des boutons et des champs harmonisées, dans les deux vues : trois hauteurs seulement, 34 px pour une action de page ou un champ de formulaire, 28 px dans une barre d'outils (recherche, « Filtres », « Effacer les filtres », listes, bascules de vue, formulaire de rappel), 24 px pour un bouton ou une liste dans une ligne de tableau ; texte des boutons à 13 px partout. Avant, on comptait huit hauteurs de bouton et une barre de filtres mêlait 26, 32 et 34 px. Dans Réglages et « Ajouter un client », champs et listes déroulantes ont la même hauteur (34 px au lieu de 42 et 39). Le titre d'une page commence à la même hauteur avec ou sans onglets à sa droite, et le contenu ne se décale plus entre une page qui défile et une page courte. Les tailles sont réglées à un seul endroit, en fin de `style.css` (`--ctl-lg`, `--ctl-md`, `--ctl-sm`).
- Jarvis.app lance Jarvis sur la VM quand il n'y tourne pas : à l'ouverture, si rien ne répond sur son port, elle démarre le service `jarvis` s'il est installé, sinon `uv run uvicorn jarvis.main:app` dans une session `tmux` nommée `jarvis` (`tmux attach -t jarvis` pour voir sa sortie). Il lui faut le dossier de Jarvis sur la VM, donné à la fabrication (`sh deploy/mac/jarvis-app.sh <vm> <dossier>`, la commande du README le fait) ; une app fabriquée sans dossier se comporte comme avant. Les options de lancement (`JARVIS_SHELL=1`) se mettent dans le `.env` de Jarvis.

## [0.9.1] · 2026-12-02

- Le paquet Python s'appelle `jarvis`, plus `deploy_hub` (l'ancien nom, Deploy Hub) : Jarvis se lance avec `uv run uvicorn jarvis.main:app --port 8765`, et les commandes deviennent `python -m jarvis.sync_notion`, `python -m jarvis.air_jarvis`… Rien à refaire sur une installation existante : les anciennes commandes (`uvicorn deploy_hub.main:app`, `python -m deploy_hub.…`), celles des services et des tâches planifiées en place, continuent de marcher. Aucun changement de comportement ; la routine `deploy-hub-sync` et les préférences du navigateur gardent leur nom.

## [0.9.0] · 2026-12-02

- Jarvis.app pour le Mac (`sh deploy/mac/jarvis-app.sh <vm>`) : Jarvis dans sa propre fenêtre, hors du navigateur. Jarvis tourne toujours sur la VM ; l'app ouvre un tunnel SSH pour Jarvis (8765), Airflow (8888), Flow Digger (4004) et InteCG (5173), puis affiche la page. Le tunnel se reconnecte seul après une coupure ou la veille, laisse à VS Code un port qu'il transfère déjà et le reprend dès qu'il se libère : plus de transfert de port à refaire dans VS Code. Mêmes fonctions que dans le navigateur : liens externes dans le navigateur par défaut, Flow Digger dans une fenêtre à part, confirmations, dépôt de fichiers, Shell VM et notifications du Mac tant que l'app tourne (fermer la fenêtre la cache, Quitter arrête tout). La version web reste, par `ssh -L` (`docs/vm.md`).

## [0.8.15] · 2026-12-02

- Onglet Recette d'une fiche : « Doublons possibles ». Jarvis rapproche les retours ouverts du même type de données (et du même logiciel, quand il est précisé) dont le commentaire du client et le titre partagent au moins la moitié de leurs mots utiles (accents, pluriels, mots vides et nombres mis de côté). Chaque groupe montre ses retours, leur statut, la part de mots communs et ces mots. Ce ne sont que des propositions, repliées par défaut : Jarvis ne ferme, ne fusionne et ne modifie rien, le rapprochement se fait dans Notion. Un retour sans vrai commentaire du client n'est jamais rapproché : le titre seul est la ligne du cahier de recette, que des retours distincts partagent.

## [0.8.14] · 2026-12-02

- État des lieux et bilan final : une frise des runs de DAG, par carte d'injection. Une ligne par carte (ou par DAG, pour un run lancé hors d'une carte), dans l'ordre de leur premier run ; un repère par run, placé à sa date dans la période des runs suivis : rond vert, losange pour un échec ou un arrêt, anneau pour un run en cours (la forme le dit autant que la couleur). Au survol : date, DAG, stack, statut, durée. L'état des lieux garde les 12 cartes qui ont tourné le plus récemment, le bilan les montre toutes.

## [0.8.13] · 2026-12-02

- Thème Noël : il a maintenant une fin. Du 1er janvier 2027, il disparaît : il ne s'impose plus, le bouton de thème et la commande « Changer de thème » de la palette ne le proposent plus, et un navigateur resté en Noël retrouve son thème d'avant (celui qu'il avait quand Noël s'est imposé ; à défaut, Nuit ou Clair selon le Noël affiché). Ses couleurs restent dans la feuille de style, sans effet. Détail : pas de nouveau numéro.
- Sûreté : une page d'un autre site, ouverte dans le même navigateur, ne peut plus rien faire faire à Jarvis. Toute requête qui modifie (lancer un DAG, une chaîne ou un agent, répondre à un agent, enregistrer un client, une note…) est refusée avec un 403 quand elle ne part pas d'une page de Jarvis ; seules la mise à jour, les réglages, les plaquettes et quelques autres routes le vérifiaient jusque-là. Un script lancé sur la machine (sans origine annoncée) continue de passer, sauf sur ces routes-là. Correction : pas de nouveau numéro.
- Page « Actions » (tous les clients, et l'onglet d'un client) plus lisible : le tableau commence par les actions en retard, la plus ancienne en premier, puis suit les échéances ; les actions sans date viennent ensuite, les terminées en dernier. Sous la date, l'écart est écrit en clair (« 12 j de retard », « demain », « dans 3 j ») et une action en retard porte un trait rouge à gauche. Les colonnes Équipe, Injection et Responsable ne s'affichent que si au moins une action les renseigne. La colonne « Deadline » s'appelle « Échéance ». La vue « Actives » ne montre plus aucune action terminée (avant, une action finie restait si elle était un point de vigilance, une date clé ou si son échéance était proche) et garde toute action en retard tant qu'elle n'est pas terminée (avant, elle sortait de la vue après 7 jours de retard).
- État des lieux et bilan final : le rapport montre maintenant une évolution, plus seulement l'état du jour. Jarvis garde les chiffres de chaque client à chaque synchro qui réécrit sa fiche, une ligne par jour (`data/notion/<client>/chiffres.json` : retours et injections par statut, actions ouvertes, points de vigilance ; des nombres seulement, aucun texte de retour). L'état des lieux en tire « Ce qui a bougé » depuis une semaine (retours ouverts, KO, traités, injections terminées, vigilance, avec l'avant et l'après) ; le bilan, le jour où les retours ouverts ont été les plus nombreux. Les deux affichent la courbe des retours ouverts et des KO, jour après jour, et le tableau de ses chiffres. L'historique part de la première synchro après la mise à jour : avant, la page dit simplement qu'il n'y a pas encore d'évolution à montrer.

## [0.8.12] · 2026-12-02

- Page « Liens » (le « + » des raccourcis à droite, pour un client comme pour l'équipe BAU) refaite : un groupe par sorte de lien (Google Drive, Notion, stacks ; pour BAU : Drive, pages Notion, autres), avec son logo ; un lien par ligne (environnement, libellé, adresse) au lieu d'un texte « libellé | adresse » à taper ; ↗ ouvre le lien, ✕ le retire (« Remettre » tant que rien n'est enregistré), « + Ajouter » ajoute une ligne, une ligne laissée vide est ignorée. « Modifications non enregistrées » s'affiche à côté du bouton « Enregistrer », qui reste visible en bas de l'écran. Le dashboard intégration est la première ligne du groupe Notion, un lien comme les autres : son libellé se change (il passe dans la bulle du dock, gardé en `notion_label`), son adresse aussi, et ✕ le retire. Les liens lus dans la fiche Notion du client sont listés à part, avec comment les retirer (dans Notion, puis « Rafraîchir »). Une saisie refusée revient ligne par ligne, telle quelle.

## [0.8.11] · 2026-12-02

- InteCG : les boosters marchent pour tout le monde, sans réglage, sans dépôt du jeu sur la machine de Jarvis et sans droit d'écriture sur le jeu. Jarvis tire au sort lui-même au lancement d'un DAG ou d'un agent (5 %, 2 par jour au plus) et montre le sachet tout de suite ; il garde le booster gagné, et le lien « InteCG ↗ » du pied de page (ou le bouton « Récupérer dans InteCG » du sachet) ouvre le jeu sur ton poste, qui l'encaisse. Le lien dit combien de boosters attendent ; un booster reste récupérable une semaine. Jarvis n'appelle plus le serveur du jeu et n'écrit rien chez lui. `INTECG_URL` vide vaut maintenant `http://localhost:5173` même sans dépôt du jeu ; `INTECG_URL=aucun` coupe le lien et les boosters. Demande la version du jeu qui lit le lien (intecg, « boosters Jarvis par lien »).

## [0.8.10] · 2026-12-02

- « Ajouter un client » allégé : seuls le nom, le logiciel, la fiche « Clients en déploiement », le dashboard intégration et les clés orchestrator restent visibles. L'identifiant, le statut, les autres dashboards, les valeurs « Client » de la recette, les stacks et les liens Drive passent dans « Autres réglages », replié à l'ajout (ouvert en modification, ou si l'enregistrement échoue). Client choisi dans la liste : son logiciel est rempli d'après le catalogue des DAGs (logiciel de ses clés orchestrator, sans la version : « medtra_4 » → Medtra) ; ce logiciel, sa fiche et son dashboard intégration trouvés dans Notion sont repliés aussi. Ce qui n'est pas trouvé reste visible, à compléter. La pastille « obligatoire » reste à côté de son libellé, et le formulaire ne déborde plus dans une fenêtre étroite.
- Un client ajouté dans Jarvis avant d'exister dans l'orchestrator est mis à jour tout seul : dès que le catalogue des DAGs a ses clés (la sienne, ou la sienne suivie de `-`/`_` : `acme`, `acme-uegar`, jamais `acmes`), elles entrent dans sa configuration, avec son logiciel s'il n'en avait pas, et une notification le dit. Vérifié à chaque rafraîchissement du client (bouton, synchro automatique, ajout ; API ou routine), seulement pour un client encore sans clés : un client qui en a déjà n'est jamais touché.

## [0.8.9] · 2026-12-02

- État des lieux et bilan final d'un déploiement, deux pages à imprimer ouvertes depuis la fiche d'un client. **État des lieux** (bouton en haut de la fiche, à tout moment) : chiffres clés, jalons, où ça coince, injections par ressource, recette par type de données, « qui a la balle » (retours ouverts par responsable, avec l'ancienneté du plus ancien), échéances des 30 jours, runs de DAG suivis. **Bilan final** : durée du projet, déroulé des jalons avec les écarts, injections et recette au total, par type et par logiciel, runs de DAG (verts, échecs, relances automatiques, temps cumulé, les plus longs), règles, remontées et ce qui reste ouvert. Une fois la dernière date de déploiement passée (ou le client archivé), la fiche l'annonce par un bandeau « Déploiement terminé » ; avant, le bilan s'ouvre par son adresse et se dit provisoire. Les deux pages sont à part (ni barre ni dock), suivent le thème clair ou nuit et s'impriment en clair, sans boutons, un bloc jamais coupé entre deux pages (« Imprimer », ou ⌘P, puis « Enregistrer au format PDF »). Rien n'est relu dans Notion : la fiche déjà synchronisée et les runs suivis par Jarvis.
- Fiche d'un ticket ou d'une demande (retour de recette, action, BAU) : moins de boutons. Seul « Lancer un agent » garde son texte ; l'épingle, le rappel, Notion et « ouvrir en grand » (l'ancien « Nouvel onglet ») sont des icônes avec leur nom en info-bulle. Les choix du rappel (demain, lundi, dans une semaine, une date) sont dans un menu sous la cloche, qui affiche la date du rappel posé.

## [0.8.8] · 2026-12-01

- Plaquettes de prévention injectées depuis la fiche d'un client (onglet Injections, petit bouton « Plaquettes » qui ouvre une fenêtre), à la place du script `inject_brochures.py` à remplir à la main. On glisse une fois sur la fiche le CSV et les PDF du client (ou leur dossier, ou un zip), du Mac vers la machine de Jarvis, ou on indique un dossier déjà sur la machine ; Jarvis vérifie que chaque ligne du CSV a son fichier (dépôt « complet » ou « incomplet », avec la liste des manquants ; incomplet, rien ne part sans cocher « injecter quand même »). Pour injecter : environnement, nom du client dans l'adresse, nom du cookie du token (modifiable) et sa valeur ; ces choix sont repris de la dernière injection du client. Le Portal est d'abord interrogé (token refusé : rien ne part), puis seules les plaquettes dont le titre n'y est pas encore sont envoyées, avec un compte rendu. Les fichiers sont gardés pour ce client, hors git ; le token n'est jamais gardé. Prod : seulement avec le réglage `JARVIS_PLAQUETTES_PROD`, et en retapant le nom du client. En local seulement, comme les Réglages. Une seule injection à la fois par client, et le dernier compte rendu reste affiché. La route du Portal et le nom de son cookie ne sont pas dans ce dépôt public : Jarvis les lit dans `scripts/inject_brochures.py` du clone local de l'orchestrator.

## [0.8.7] · 2026-11-27

- 1Password retiré de Jarvis, pour l'instant : plus de partie « 1Password » dans Réglages (connexion, déconnexion), plus de lecture des références `op://`. Les identifiants Airflow et le jeton Notion s'enregistrent tels quels dans `.env` (droits 600, hors git) ; la page Réglages ne les réaffiche jamais et les marque « enregistré ». **À faire en mettant à jour** : un secret encore enregistré sous la forme `op://…` n'est plus lu. Il vaut « non renseigné » (rien n'est envoyé à sa place, et la synchro Notion repasse par la routine), et Réglages le marque « à remplacer » : saisis-y la valeur elle-même. Les processus lancés par Jarvis (agents, shell, Flow Digger) ne reçoivent toujours pas une session de gestionnaire de mots de passe héritée du terminal.
- Jarvis s'installe comme application (Chrome : menu ⋮ → « Caster, enregistrer et partager » → « Installer la page en tant qu'application ») : ses notifications portent alors le logo Jarvis à la place de celui de Chrome. Manifeste `static/manifest.json` et logo en PNG (192 et 512 px).
- Tests : celui du calendrier des échéances ne casse plus les 1er et 2 de chaque mois (l'échéance en retard de la fixture tombait dans le mois précédent) ; celui de la reprise d'un agent n'échoue plus par intermittence (il attend la fin du passage en cours, pas celle du précédent).

## [0.8.6] · 2026-11-27

- Plus besoin de régler les dossiers de l'orchestrator, de Flow Digger et d'InteCG : au premier lancement, chaque dossier resté vide (`ORCHESTRATOR_DIR`, `FLOW_DIGGER_DIR`, `INTECG_DIR`) est cherché sur la machine, parmi les dépôts git du dossier personnel (cinq niveaux) dont l'origine nomme ce dépôt, le plus récemment mis à jour s'il y en a plusieurs. Il n'y a plus d'emplacement « habituel » pour Flow Digger et InteCG : chacun range ses dépôts où il veut. Le dossier trouvé est noté dans `.env` : Réglages → Dossiers l'affiche déjà rempli, et le choix, fait une fois, ne change plus tout seul. Un dossier déjà renseigné (dans `.env` ou hors `.env`, comme `vm.conf`) n'est jamais remplacé ; un dossier introuvable reste vide.

## [0.8.5] · 2026-11-27

- README allégé : ce qu'est Jarvis, installer, premiers pas, mises à jour, où lire la suite. Le détail de chaque fonction passe dans [`docs/guide.md`](docs/guide.md), les réglages et les secrets dans [`docs/reglages.md`](docs/reglages.md), sans rien retirer.
- Animations réglables à part, dans les deux vues : Réglages → Affichage → Animations (« Activées » ou « Désactivées »), pour ce navigateur. Désactivées, plus rien ne bouge ni ne glisse (logo, survols, ouvertures, booster InteCG), et la page Agents passe en compteurs et tableau, sans armures, avec les agents en attente de réponse listés en tête, quelle que soit la vue ; restent l'indicateur d'attente et l'avancement d'une synchro. La vue auparavant dite « sobre » ne coupe donc plus les animations d'elle-même : elle les retrouve, booster InteCG compris. Les deux vues changent de nom : « Originale » (ex-« animé ») et « Classique » (ex-« sobre ») ; le lien du pied de page devient « Vue classique » / « Vue originale ».

## [0.8.4] · 2026-11-27

- Affichage sobre, pour qui préfère un outil de travail plus neutre : à choisir dans Réglages → Affichage ou par le lien en pied de page, pour ce navigateur seulement ; l'affichage animé reste celui par défaut. Même menu en haut, même dock des liens et mêmes boutons Notes et Console, mais tout est plus carré : gris neutres et un seul bleu, en clair comme en nuit ; angles peu arrondis, traits fins, pas d'ombre, rien qui bouge (logo fixe, environnements Padoa en liste et non en éventail, libellés Notes et Console toujours écrits) ; onglets soulignés, compteurs en bande, tableaux plus denses. Accueil en « Tableau de bord », sans salutation. Page Agents en compteurs et tableau, sans schéma ni armures (un agent s'archive depuis sa page) ; les agents qui attendent une réponse sont listés en tête, avec leur question et un bouton « Répondre » qui arrive sur le formulaire. Pas de thème Noël, ni au bouton de thème, ni imposé en décembre. Les informations et les fonctions sont les mêmes.
## [0.8.3] · 2026-11-27

- InteCG, le jeu de cartes de l'équipe (dépôt `intecg`, à part), relié à Jarvis dès que son dépôt est sur la machine (`~/Dev/Apps/intecg`, ou `INTECG_DIR`). Lien « InteCG ↗ » en pied de page : met le dépôt du jeu à jour, installe ses paquets au besoin, le démarre s'il ne tourne pas et l'ouvre dans sa propre fenêtre. Un DAG ou un agent lancé dans Jarvis demande un booster bonus au jeu (`POST /api/credits/jarvis`), en tâche de fond : c'est InteCG qui décide, par tirage au sort à chaque lancement (chance faible, réglée dans le jeu), sans compter un lancement deux fois et avec un maximum par jour. Booster gagné : un sachet tombe au milieu de l'écran avec un bouton « Ouvrir InteCG », et une notification reste dans la cloche. Jeu arrêté ou injoignable : le lancement se fait quand même, sans booster. Réglages `INTECG_DIR` et `INTECG_URL` (**Réglages → Dossiers et liens**).

## [0.8.2] · 2026-11-24

- Mises à jour depuis l'app, plus de `git pull` à la main : toutes les dix minutes, Jarvis regarde sur GitHub (`git fetch`) si une nouvelle version est publiée ; bandeau « Nouvelle version de Jarvis disponible » sur toutes les pages, et notification. Le bouton **Mettre à jour et redémarrer** fait lui-même le `git pull` (avance rapide), `uv sync`, puis relance Jarvis (même terminal, même service) ; la page se recharge sur la nouvelle version. Refusé tant qu'un agent, une synchro Notion ou la lecture de l'annuaire tourne.
- Pour passer à cette version-ci, une dernière fois à la main : `git pull`, puis relancer le serveur (le Jarvis d'avant n'a pas encore le bouton). Les versions suivantes passent par le bouton.

## [0.8.1] · 2026-11-24

- Agents : toute la carte d'un agent l'ouvre. Ligne du tableau de la page Agents et des archives, ligne d'un agent sur la page d'un retour : un clic n'importe où (hors autre lien ou bouton) ouvre l'agent, Cmd/Ctrl-clic dans un nouvel onglet. Sur le schéma, la bulle de détail ne disparaît plus quand la souris la rejoint et s'ouvre au clic.
## [0.8.0] · 2026-11-24

- Page BAU sans réglage : « BAU » est toujours dans la barre du haut et suit « BAU équipe intégration - TECHNIQUE », la même page pour toute l'équipe ; `JARVIS_NOTION_BAU` ne sert plus qu'à suivre une autre page. Tout passage complet de la synchro (« Tout rafraîchir », tâche planifiée) relit donc aussi les demandes BAU.
- Page « BAU » : Jarvis suit aussi les demandes d'une page projet ou BAU de Notion (base « Equipes OPS - Actions internes »), pour l'équipe qui les traite. Le lien de la page se colle dans Réglages (`JARVIS_NOTION_BAU`) ; les demandes s'affichent en liste ou en kanban, par priorité puis échéance, avec filtres (statut, priorité, responsable, référent inté) et panneau de détail, et l'accueil dit combien sont ouvertes et en retard. Elles suivent la synchro existante (routine Claude Code, lecture seule) : relues avec les clients par « Tout rafraîchir », seules par le bouton de la page. Aucun client n'est nécessaire pour s'en servir.
- Demande BAU : sa description (corps de la page Notion) est affichée dans le panneau et reprise dans le brief de l'agent. La synchro charge d'abord les demandes ; les descriptions se lisent ensuite en fond (lots de 15 enchaînés), puis seulement celles des demandes modifiées ; une demande pas encore à jour la fait lire à son ouverture.
- Page BAU : bouton « Synchro auto », comme sur la fiche d'un client : les demandes se relisent toutes seules, seulement ce qui a changé.
- Page BAU : liens de l'équipe (Drive, pages Notion, autres adresses) à ajouter soi-même, affichés sous le titre et dans les raccourcis à droite, comme ceux d'un client.
- Page BAU : une vue par squad (« Squad SPSTA », « Squad Plateform »), lue telle quelle dans les vues « Action squad » de Notion à chaque synchro.
- Demandes BAU traitées comme des retours de recette : « Lancer un agent » sur une demande ouverte (brief pré-rempli, à compléter du détail de la demande, que Jarvis ne lit pas dans Notion), suivi dans Agents et dans le panneau de la demande, épingle et rappels.

## [0.7.2] · 2026-11-24

- Page Agents : attraper un agent le fait s'envoler comme une armure d'Iron Man. Il garde son armure et ses couleurs, réacteurs allumés et halo qui pulse, suit la souris (ou le doigt) avec un léger retard, se penche dans le sens du vol et laisse une traînée de fumée. Lâché ailleurs dans sa colonne, il atterrit à la nouvelle place (ses voisins glissent pour lui faire place, ordre gardé) ; lâché sur « Archiver », qui s'éveille pendant le vol, il plonge dedans en vrille ; refusé (agent en cours ou en attente) ou lâché ailleurs, il rentre se poser chez lui et la zone secoue la tête. Échap (ou quitter la fenêtre) le renvoie chez lui ; un nouveau vol peut partir pendant qu'un autre atterrit. Un simple clic ouvre toujours l'agent ; rien ne bouge si le système demande moins d'animations.

## [0.7.1] · 2026-11-24

- Agents : on peut renommer un agent (son sujet « retour 1B7052 » reste en dessous et sert toujours de lien au retour) et l'épingler. Un agent épinglé passe en tête de sa colonne, porte une épingle sur le schéma et n'est jamais archivé par le rangement automatique. Nom et épingle se règlent depuis la page de l'agent, aussi pour un agent archivé.

## [0.7.0] · 2026-11-24

- Agents : le suivi ne grandit plus sans fin. Un rangement automatique, une fois par jour, archive les agents finis depuis plus de 30 jours (leur worktree est retiré s'il est propre, la branche reste) et efface après 90 jours le journal détaillé (la fiche garde compte rendu, coût, tokens et PR). Seuils dans Réglages (JARVIS_AGENT_ARCHIVE_DAYS, JARVIS_AGENT_LOG_DAYS). Un agent qui travaille ou attend ta réponse n'est jamais archivé.
- Page Agents : glisser un agent dans sa colonne change sa place (ordre gardé) ; le déposer sur « Archiver » le range. Bouton « Archiver » sur la page d'un agent fini, page « Archivés » d'où l'on peut le ressortir ; le bilan des tokens compte aussi les archivés.

## [0.6.0] · 2026-11-24

- Agents : répondre aux questions d'un agent ou le relancer après une erreur fait repartir la même fiche, au lieu d'en créer une nouvelle qui laissait la première « en attente ». La fiche garde son numéro, son journal (un repère « réponse » ou « relance » marque chaque reprise), et additionne tours, coût et tokens ; sa durée compte le travail, pas l'attente de ta réponse. Les passages précédents (état, durée, compte rendu, ta réponse) se déplient sur la page de l'agent. Les anciennes fiches (une par réponse) restent lisibles telles quelles.

## [0.5.7] · 2026-11-23

- Thèmes « Noël » : deux choix de plus au bouton de thème (Auto → Nuit → Clair → Noël nuit → Noël clair) et dans la commande « Changer de thème » de la palette. Nuit de sapin à l'accent or, ou matin de neige à l'accent sapin ; statuts gardés lisibles dans les deux (KO en rouge). Neige derrière le contenu, guirlande qui scintille sous la barre, bonnet sur le logo, « Joyeuses fêtes » en pied de page. Décor sans animation si le Mac demande moins de mouvement. À partir du 1er décembre 2026, Noël s'impose une fois à chaque navigateur, quel que soit le thème choisi avant (nuit si on était en Nuit, clair si on était en Clair, selon le Mac en Auto) ; on peut ensuite l'enlever au bouton : tout choix est retenu, Auto compris, et Noël ne revient pas.

## [0.5.6] · 2026-11-23

- Règle de version : une correction ou un changement trop petit ne monte plus le numéro ; sa ligne s'ajoute à la version en cours.
- Flow Digger : à chaque clic, Jarvis regarde s'il y a des commits à récupérer (`git fetch`). Arrêté, il ne met à jour que s'il y a du nouveau (des modifications locales ne bloquent plus le lancement quand rien n'a changé) ; déjà lancé mais en retard, il propose « Mettre à jour et relancer » ou « Ouvrir la version actuelle » au lieu d'ouvrir une vieille version sans rien dire. Il ne coupe jamais un Flow Digger qu'il n'a pas lancé lui-même.
- Page Agents : les armures du schéma portent une tête en photo, détourée, et leur casque en suit le contour dans la couleur de l'état ; en échec, la tête est grise.
- Page Agents : une seconde tête pour les armures. Chaque agent tire la sienne au hasard à partir de son numéro et la garde ; chaque tête a son casque.

## [0.5.5] · 2026-11-23

- Agents sur un retour de recette : la branche dit le sujet au lieu du numéro du retour (`fix-presoa-ced-ged-factures-multi-version` plutôt que `fix-presoa-23aa58`) : client, ressource ou type de données, premiers mots de la ligne du cahier de recette, chiffres retirés. Une reprise ou une relance garde la branche déjà lancée ; le numéro ne s'ajoute que si le retour n'a ni ligne ni type, ou qu'une autre branche d'agent porte déjà ce nom.

## [0.5.4] · 2026-11-23

- Fiche d'un client : plus de rangée de liens en haut (Notion, stacks, Drive, « + Stacks », « + Drive »), en doublon avec le dock à droite de l'écran ; le dock reprend aussi les autres dashboards Notion du client et ses autres liens, qui n'étaient que dans cette rangée. Les liens Google Drive (drive.google.com, docs.google.com) y ont le logo Google Drive, les liens Notion le logo Notion.

## [0.5.3] · 2026-11-23

- Action qui n'a pas abouti (Jarvis injoignable ou en erreur) annoncée partout au lieu d'échouer en silence : note tapée, rappel, épingle, tâche, « Tout marquer comme lu », lancements, agents, Rafraîchir, tests des Réglages. Le message « Non pris en compte : … » s'affiche dans la zone de résultat de l'action, sinon juste après le bouton ou le formulaire, et disparaît au prochain essai (`static/errors.js`). Notes et to-do lists : un seul état d'enregistrement par zone, discret (« Enregistré » en gris qui s'efface ; « Non enregistré » en rouge, la raison au survol), dans la barre du panneau Notes et en bas du bloc « Mes notes » de la fiche, au lieu d'un message sous chaque note.

## [0.5.2] · 2026-11-23

- To-do list dans les notes : sous les notes d'un client (bloc-notes flottant et « Mes notes » de sa fiche, avec le nombre de tâches à faire dans son titre replié) et sous les notes générales ; ajouter, cocher (la tâche faite passe en bas, barrée), supprimer. Gardée dans `data/perso.json` avec les notes, jamais envoyée dans Notion.

## [0.5.1] · 2026-11-23

- Questions d'un agent : l'intitulé ne montre plus le Markdown du compte rendu (« ## 3. Blocage n°2 : quel niveau de correctif ? » s'affiche « Blocage n°2 : quel niveau de correctif ? »). Une question posée en titre emporte sa section comme détail, au lieu de la laisser dans le contexte.

## [0.5.0] · 2026-11-23

- Agents → DAG : une carte par run lancé depuis Jarvis, à la place des trois tableaux (suivis, enchaînements, lancements) qui racontaient le même run trois fois. Les cartes sont rangées par état (en cours, en échec ou arrêtés, terminés, simulations) ; chaque carte donne le client, le DAG en clair (« administratif · ETL groupe »), la stack, l'état et la durée, la dernière nouvelle du suivi, le nombre de relances automatiques et le lien vers le journal ou le rapport de fin. Un enchaînement tient sur une seule carte, avec ses étapes numérotées. Recherche et filtres par client, stack et état.

## [0.4.0] · 2026-11-20

- Onglet Injections : chaque ligne (ressource ou groupe) montre ses derniers DAG lancés depuis Jarvis. Sur la ligne, une pastille donne le dernier (stack et état) ; en ouvrant la ligne, le dernier avec sa date, sa stack, son état, sa durée et la dernière nouvelle d'`air.py`, puis « Voir plus » ajoute les précédents trois par trois. Chacun mène à la page de son suivi (journal, rapport de fin).

## [0.3.0] · 2026-11-20

- Onglet Injections, vue par ressource : une liste simple à la place des blocs à déplier. Une ligne par ressource, avec un point de couleur, l'état de sa carte la plus en retard et le nom de la carte en KO ; ce qui bloque est en haut. La stack se choisit une fois en haut (gardée dans le navigateur, sauf la prod), puis « Lancer » en face de la ressource lance le DAG affiché dans la liste à côté (« ETL » par défaut, « Transform & load » ou le groupe au choix) ; un clic sur la ligne montre ses cartes. Sous les ressources, une ligne par groupe de ressources du catalogue, avec son bouton « Lancer » (l'ETL du groupe) ; une carte liée à plusieurs ressources apparaît sous chacune d'elles, et un groupe ne se lance que depuis sa ligne. Le graphique de répartition reste dans la vue Liste et sur la page de tous les clients.

## [0.2.0] · 2026-11-20

- Fichiers de Jarvis (notifications, annuaire, états et caches des synchros, fiches, configuration des clients, `.env`, agents, suivis et enchaînements de DAG, perso, Web Push) écrits d'un bloc par une seule fonction (`safe_write`) : fichier temporaire forcé sur le disque puis remplacement, un arrêt brutal (Jarvis tué, VM coupée) laisse l'ancien fichier intact au lieu d'un fichier à moitié écrit relu comme vide ; fichiers en 600.
- Onglet PR : historique des PR fusionnées ou fermées du client (scope du titre, ou ouvertes par un de ses agents), et en options d'affichage les PR fusionnées depuis la réception de ses données de son logiciel et celles communes à tous les clients (scope `all`). Historique gardé sur disque (`data/github/`, métadonnées GitHub), affiché aussitôt et complété en arrière-plan par les seules PR fermées depuis la dernière lecture ; chargé en même temps que les PR ouvertes.
- Plus de mode démo : `JARVIS_MODE` disparaît ; agents Claude et synchro Notion toujours réels, DAG lancés seulement avec Airflow configuré ; ce qui manque est dit (Claude Code, orchestrator, Airflow) au lieu d'être simulé ; plus d'agents fictifs sur la page Agents (#51).
- Bouton « Rafraîchir depuis Notion » : la synchro peut enfin écrire ses résultats dans le dossier de données (règle `Edit(…)` au lieu de `Write(…)`, que Claude Code ignore), au lieu de s'arrêter sur « Résultat manquant » (#53).
- Un client ajouté apparaît tout de suite dans le sélecteur, avec une fiche vide et le bouton « Rafraîchir depuis Notion » en attendant sa première synchro (#52).
- Synchro Notion : cercle d'avancement sous le bouton (empreinte, plan, requêtes n / N, fusion) ; le bouton ne bouge plus au clic (#53).
- Dernière synchro d'un client (« aujourd'hui à 14:04 ») à côté du bouton et sur sa carte, juste même quand rien n'a changé ; l'alerte « synchro en retard » suit la même date (#54).
- Suivi des DAG : plus de « dérogation » ni de mention qui laisse croire à un réglage des logs Airflow ; comme `/air`, tout passe par l'API REST avec les trois variables du lancement (page Sources, README, docstrings).
- Skill `/air` dans le dépôt (`.claude/skills/air/`), adapté à Jarvis : réglages Airflow de l'app (`.env`, références 1Password comprises) via `python -m jarvis.air_jarvis`, état, rapports et journal dans `data/airflow/`.
- Bouton « Lancer » (Injections, CED, ressource de la fiche, console, enchaînements) : lancement par `air.py run`, comme `/air`. La confirmation des formulaires montre l'aperçu (ressources, run déjà en cours ; la commande `lancer` du terminal garde sa question) ; un DAG plus chargé par Airflow est refusé ; le message ne dit plus « DAG sorti de pause ». Tests contre un faux Airflow HTTP local que le vrai `air.py` appelle.
- DAGs proposés depuis le clone orchestrator local, tel qu'il est sur le disque (branche extraite, modifications non commitées comprises, comme l'Airflow local) : catalogue dans `data/dags/`, régénéré quand le clone change et sur « Régénérer » (onglet Injections) ; repli sur le catalogue versionné sans clone.
- Page Agents : les petits robots du schéma deviennent des armures, une par état : rouge et or en vol (en cours), argent à l'arrêt (terminé), tout or, répulseur levé (PR ouverte), ferraille grise sur le dos (arrêté ou en échec).
- Page Agents : l'agent qui attend une réponse apparaît dans le schéma (il n'y était pas), parmi les « en cours » : posé au sol, armure bleu et argent, main levée, « ? » au-dessus de la tête.
- README relu et mis à jour : historique des DAGs gardé au redémarrage (la limite annoncée n'existait plus), page Réglages et connexion 1Password, rôle de `ORCHESTRATOR_DIR`, questions des agents, réglages du suivi des runs, adresse du dépôt.
- Heure française partout dans l'app, même sur un serveur en UTC comme la VM ; réglage `JARVIS_TZ` (#59).
- Agents Claude : refus clair avant lancement si le dossier `.claude` de l'orchestrator n'est pas à l'utilisateur (commande `chown` donnée) ou si `ORCHESTRATOR_DIR` ne pointe pas vers un clone de integration-orchestrator ; `ORCHESTRATOR_DIR` vide reprend la valeur par défaut ; page d'un agent sans erreur 500 (#64).
- Agents Claude : état « question en attente » quand l'agent s'arrête sur des questions, « Répondre et relancer » (reprise de sa session Claude dans le même worktree), et « Relancer l'agent » sur tout agent fini en erreur (#66).
- Agents Claude : une carte et un champ de réponse par question, réponses envoyées question par question (#69).
- Agents Claude : le bloc agent d'un retour dit avant le clic pourquoi l'agent ne partirait pas (bouton grisé, lien Réglages) et signale l'agent déjà lancé sur ce retour (#70).
- Filtres : plusieurs valeurs par filtre (cases à cocher), « a|b » dans une ancre ; Échap ou un clic ailleurs ferme le menu (#73).
- Agents Claude : « Ce que l'agent a constaté » au-dessus de ses questions, contexte, options et recommandation par question, texte de l'agent mis en forme (Markdown, HTML jamais interprété) (#74).
- Agents Claude : questions rendues en JSON par l'agent, options à cocher et recommandation pré-cochée : on répond en un clic (#75).
- Ajouter un client : choisi dans une liste, tout se remplit (identifiant comme dans l'orchestrator, « APST 26-07 » → `apst2607`, clés orchestrator, fiche « Clients en déploiement », dashboard intégration et autres dashboards). La liste est l'annuaire des clients, relu chaque jour par Claude Code (lecture seule) depuis la page Notion des dashboards ; réglage `JARVIS_NOTION_DASHBOARDS` ; autres dashboards dans les raccourcis du client (#76).
- Ajouter un client sans attendre : l'annuaire est relu en fond par Jarvis (à son démarrage, puis chaque jour) ; une relecture en cours ne bloque ni ne recharge la page, la liste affichée reste utilisable.
- Ajouter un client : liens complets pré-remplis, comme « Copier le lien » de Notion (`https://app.notion.com/p/padoa/<Titre>-<id>`) pour la fiche, le dashboard intégration et les autres dashboards ; l'annuaire déjà lu est relu aussitôt. Le dashboard d'un client enregistré sans « /p/ » s'ouvre de nouveau (réglage `JARVIS_NOTION_WORKSPACE`).
- Ajouter un client lance aussitôt sa synchro Notion (API avec un jeton, sinon la routine) et ouvre sa fiche, qui en montre l'avancement ; un client pas encore synchronisé s'ouvre depuis la page Clients.
- Un problème de réglage mène au réglage : dans les messages (Sources, onglet PR, lancement d'un DAG ou d'un agent, Tester les connexions, synchro), chaque réglage cité (`ORCHESTRATOR_DIR`, `AIRFLOW_USER`…) est un lien vers son champ dans Réglages, centré et encadré, et « 1Password » mène à sa connexion. L'onglet PR distingue enfin « clone introuvable » (`ORCHESTRATOR_DIR`) de « `gh` introuvable ».
- Onglet PR : toute la ligne d'une PR ouvre la PR dans GitHub (nouvel onglet), plus seulement le petit lien ; le numéro « #123 » s'affiche comme le reste de la ligne.
- Emoji des clients sans jeton Notion : une petite lecture à part, sur Haiku (une dizaine de secondes, l'annuaire n'en est pas ralenti) prend l'icône du dashboard intégration de chaque client suivi qui n'en a pas encore (emoji ou image) ; elle s'affiche aussitôt et la synchro la reporte dans la fiche. Un client ajouté a la sienne dans la minute.
- Archiver un client quand on ne travaille plus dessus (sa carte de la page Clients, ou Configurer) : il sort du menu, de l'accueil, de la recherche, des notifications et de la synchro ; sa fiche reste consultable dans « Archivés », en bas de la page Clients ; « Désarchiver » le remet dans le suivi et relance sa synchro. Rien ne bouge sur le disque : clé `archived` de son yaml.
- Fiche d'un client : bouton « Vue simplifiée » à droite des onglets, qui ne garde que Injections, Recette et PR ; la roue à côté choisit les onglets gardés. Le choix vaut pour tous les clients, dans ce navigateur ; la fiche s'ouvre alors sur le premier onglet gardé, et un onglet masqué reste joignable par la recherche et les liens.
- Filtres mémorisés : la recherche, les filtres et le tri d'une liste (retours, actions, injections, règles, agents…) sont gardés dans le navigateur, page par page, et remis au retour sur la page, tout comme la recherche et l'état choisi (Avec KO, En cours…) de la vue « Par ressource » des injections ; la liste et le kanban d'un même onglet les partagent. Le filtre « Client » continue de suivre le client du menu, un lien venant d'un graphique l'emporte, « Effacer les filtres » vide la mémoire.
- Choix de vue mémorisés : Ouverts / Tous et Liste / Kanban des retours, Actives / Toutes et Tableau / Kanban des actions, vue des injections (Par ressource, Liste, CED), période et Liste / Calendrier des deadlines reviennent tels qu'on les a laissés, pour tous les clients, dans ce navigateur. Un lien direct qui porte un choix de vue (notification, graphique, compteur de l'accueil, bloc de ressource) s'affiche comme il le demande, sans changer le choix gardé ; le graphique des injections de la synthèse ouvre la liste, seule vue qui sait filtrer par groupe.
- Synchro Notion sans jeton beaucoup plus rapide : le bouton d'une fiche ne relit que ce client ; Python récolte lui-même les réponses de Notion dans la session Claude Code (le modèle ne relit plus les requêtes, ne recopie plus les réponses) et refuse une requête modifiée ; modèle rapide (`haiku`, réglages `JARVIS_SYNC_MODEL` et `JARVIS_SYNC_EFFORT`). Sur la VM : petit delta d'un client en 20 à 24 s et rien de neuf en 16 s (109 s avant), lecture complète en 108 s (4 min 02 avant). Les réponses sont rangées à l'octet près : la recopie par le modèle remplaçait par exemple une espace insécable par une espace.
- Synchro Notion automatique, client par client : bouton « Synchro auto » sur la fiche (non par défaut). Jarvis relit Notion tout seul pour les clients qui l'ont activée, dès que l'un d'eux n'a pas été vérifié depuis une heure (réglage `JARVIS_SYNC_EVERY_MIN`, 0 : jamais) : une synchro faite à la main compte, un redémarrage ne remet rien à zéro ; un échec n'est signalé qu'une fois par jour. Bouton « Rafraîchir depuis Notion » : l'avancement monte à chaque réponse de Notion, au lieu de rester à 20 % puis de passer à « terminé ».
- Connexion de Claude Code surveillée : au lancement de Jarvis (ligne « Jarvis · Claude Code » dans son terminal, comme Airflow et Notion), puis toutes les heures. Déconnecté, ou connexion qui expire dans les trois jours : avertissement dans le terminal, notification dans l'app (une par jour) et ligne « Claude Code » sur la page État des systèmes, avec la commande à lancer (`claude auth login`).
- Fiche d'un client en synchro automatique : l'heure prévue de la prochaine synchro (« · prochaine vers 14:15 ») à la suite de « Dernière synchro » ; le lancement et l'affichage partent du même calcul.
- Bandeau « Jarvis est à relancer » sur toutes les pages, avec une notification, quand le dossier a été mis à jour (`git pull`) et que le serveur tourne encore sur l'ancien code, en numéros de version (« la version v0.3.0 est installée, mais c'est encore la v0.2.0 qui tourne ») ; le commit seulement si le numéro n'a pas bougé.
- Version en bas de page lue dans `pyproject.toml` (et non plus dans le paquet installé, figé jusqu'au `uv sync`), montée à chaque PR : elle change à chaque fusion.

## [0.1.0] · 2026-11-17

Première version suivie : tout ce qui a été fusionné jusqu'à la PR #50.

### Suivi des clients
- Fiches de déploiement par client, accueil, synthèse (« Où ça coince »), Deadlines en liste et en calendrier (#1, #10, #11, #27).
- Synchro Notion des retours de recette et des actions, filtres, vue kanban, détail d'un ticket (#3, #5, #6, #41).
- Fiche client : icône, liens Google Drive, dock de raccourcis, tickets épinglés (#16, #28 à #31, #36, #38).
- Graphiques lisibles et cliquables (#25, #39).
- Sans aucun client, bouton « + Ajouter un client » dans la barre du haut et sur l'accueil (#49).

### Synchro Notion
- Routine de synchro embarquée dans le dépôt (`sync/routine.md`) : commande `/jarvis-sync`, bouton « Rafraîchir depuis Notion » sans jeton (`claude -p`), tâche planifiée ; clients pris dans la configuration de l'app (#50).

### Airflow
- Lancement de DAGs, suivi automatique des runs, enchaînement de DAGs (#8, #33).

### Agents Claude
- Lancement d'un agent sur un retour de recette, dans un worktree dédié (#2).
- Coût, durée et relecture guidée ; suivi des PR GitHub par client (#34).
- Réglages des agents depuis l'app ; exemples fictifs en mode démo (#26, #43, #45).

### Perso et notifications
- Brief du matin, notes, épingles, rappels, bouton Notes flottant (#32, #35).
- Notifications du Mac par Web Push, activables dans les Réglages (#40, #42).

### Outils
- Palette ⌘K, console Jarvis et shell de la VM (#7, #12, #13).
- Bouton Flow Digger, mis à jour avant chaque démarrage (#18, #24).

### Réglages et sécurité
- Secrets dans 1Password, données jamais poussables, `.env` en 600 (#20).
- Connexions Airflow et Notion vérifiées au lancement ; page Réglages en parties (#22, #23, #44).

### Interface
- Logo, couleurs, audit du style et des contrastes (#4, #9, #14, #15, #17).
- Pages client plus légères sans rien retirer (contenu secondaire replié, filtres derrière un bouton), typo Inter ; accueil en rangées alignées, « À traiter » par période (#48).

### Corrections
- Agents : un lien de PR injecté par les hooks n'est plus pris pour la PR de l'agent (#46).
- Jauge d'avancement en retard sans pastille isolée ; séparateur en double dans les barres de la vue tous clients ; texte du bouton de lancement en prod lisible (#48).
