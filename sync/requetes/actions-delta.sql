SELECT
  url,
  "Intitulé" AS intitule,
  "Statut" AS statut,
  "Statut intégration - Injections" AS statut_injection,
  "date:Deadline:start" AS deadline,
  "Point de vigilance" AS vigilance,
  "Événement" AS evenement,
  -- retour inté ↔ delivery : une carte créée depuis un ticket (boutons « Créer un retour inté / delivery »), rattachée à lui
  "Type de retour - inté" AS type_retour_inte,
  "Parent item" AS parent,
  "Responsable" AS responsables,
  "Dernière modification le" AS modifie,
  -- carte d'injection : « INTE Injection » dans Actions à mener (manuel) ou dans la carte Bible liée
  CASE WHEN COALESCE(a."Actions à mener (manuel)", '') LIKE '%INTE Injection%'
         OR EXISTS (SELECT 1 FROM json_each(a."Carte Bible déploiement") j
                    JOIN "collection://0cdf1861-fb15-4fee-b792-e8dfd7f0491f" b ON b.url = j.value
                    WHERE b."Actions à mener" LIKE '%INTE Injection%')
       THEN 1 ELSE 0 END AS injection,
  -- ressources liées (noms orchestrator) : celles de la carte, sinon celles de sa carte Bible
  (SELECT group_concat(r."Integration name", ',')
     FROM json_each(CASE WHEN a."Ressources liées - Manuel" IS NOT NULL AND a."Ressources liées - Manuel" <> '[]'
                         THEN a."Ressources liées - Manuel"
                         ELSE COALESCE((SELECT b."ressources liées" FROM json_each(a."Carte Bible déploiement") jb
                                        JOIN "collection://0cdf1861-fb15-4fee-b792-e8dfd7f0491f" b ON b.url = jb.value), '[]') END) jr
     JOIN "collection://3274976c-dfac-808c-bb6c-000bc601f8c4" r ON r.url = jr.value) AS ressources,
  -- types d'action (« INTE Injection », « OPS Paramétrage »…) : ceux de la carte et ceux de sa carte Bible ; l'équipe en est le préfixe
  TRIM(COALESCE(a."Actions à mener (manuel)", '') || ' ' ||
       COALESCE((SELECT group_concat(b."Actions à mener", ' ') FROM json_each(a."Carte Bible déploiement") jt
                 JOIN "collection://0cdf1861-fb15-4fee-b792-e8dfd7f0491f" b ON b.url = jt.value), '')) AS types_action,
  -- jalon inté de la carte (colonne « Jalon » du dashboard) : celui de sa carte Bible (« Jalon inté lié », base des jalons) ;
  -- une carte Bible en porte parfois deux, sync_notion garde alors celui du plus petit numéro
  (SELECT group_concat(jl."Nom du sprint", '|')
     FROM json_each(a."Carte Bible déploiement") jc
     JOIN "collection://0cdf1861-fb15-4fee-b792-e8dfd7f0491f" b ON b.url = jc.value
     JOIN json_each(COALESCE(b."Jalon inté lié", '[]')) jj
     JOIN "collection://3424976c-dfac-8182-8152-000bc6a48577" jl ON jl.url = jj.value) AS jalon
FROM "collection://5055cf48-4d55-4606-8c83-92ae3dfaa8a2" a
WHERE "Client" LIKE '%{{page_id}}%'
  AND "Dernière modification le" >= ?
ORDER BY url
