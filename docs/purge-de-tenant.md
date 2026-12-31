---
title: Purge d'un tenant parti sur sa propre instance
type: procédure
description: >-
  Effacer de l'instance partagée un tenant tiers dont le périmètre a été transféré sur
  sa propre instance (`docs/export-perimetre.md`) : la base, le journal, les archives
  froides du journal et les objets du stockage (versions comprises), en un seul
  passage, sur un seul go, avec un constat final par élément. Plus les gestes hors
  script : l'annuaire du tenant, les sauvegardes, les sièges de messagerie, les bacs à
  sable, et la destruction du dossier du passage. Commande `scripts/purger_tenant.py`.
---

# Purge d'un tenant parti sur sa propre instance

C'est l'export par périmètre (`docs/export-perimetre.md`) joué à l'envers. Il reprend
le même classement (`export_perimetre/classement.py`, une règle par table) et le même
périmètre (`perimetre.resoudre` sur les orgs du tenant, avec ses refus). Les comptes du
tenant sans appartenance (`<slug>:x` d'anciens membres) en font partie ; s'ils sont
membres d'une org hors périmètre, la purge refuse (`ComptesHorsTenant`). Le code vit
dans `oto_mcp/export_perimetre/` :

- `purge.py` : le périmètre figé, la base, le journal, la règle du journal ;
- `purge_archives.py` : les archives du journal ;
- `purge_objets.py` : le stockage ;
- `purge_remise.py` : la remise au titulaire.

La commande est `scripts/purger_tenant.py`. Seul `tout` écrit ; `base`, `objets` et
`archives` ne font que compter, et `extraire` prépare la remise.

## Ce qui part, ce qui reste

| élément | ce qui part | ce qui reste, et pourquoi |
|---|---|---|
| 1. base | Les lignes du périmètre dans toute table `possedee`, `indirecte` ou `exclue`, avec les dérivés du journal par org (`journal_totaux_jour`, `journal_jobs_jour`), la ligne du tenant et ses comptes. | **Conservées** (`purge.CONSERVEES`) : nos pièces, c'est-à-dire les acceptations de nos documents légaux et les tables de commerce et de facturation (voir plus bas) ; le journal des lectures sensibles et sa durée ; les preuves d'effacement d'org terminées. **Non touchées** : les tables `instance` sans propriétaire, dont le budget d'unités (`credit_balances`, `credit_movements`, `credit_holds`). |
| 2. journal | Les appels du périmètre (`tool_calls`), selon `purge.JOURNAL_REGLE` : une org du périmètre, ou un compte du tenant sans org. Les appels de nos administrateurs dans une org du tenant partent avec elle (leurs arguments portent des données du tenant) ; ils sont comptés à part (« dont N appels de support »). | Les appels d'un compte du tenant dans une org voisine, et ceux d'un voisin dont le compte effectif est du tenant : ils sont au voisin. |
| 3. archives du journal | Dans chaque mois inscrit au registre `journal_archives`, quelle que soit sa date, EXACTEMENT les enregistrements que la règle du journal désigne (la même règle, compilée en Python). L'archive est réécrite sous la même clé ; la nouvelle version est relue par son versionId et comparée à ce qu'on garde de l'ancienne, puis l'ancienne est supprimée par le sien. | Les enregistrements des autres, octet pour octet. Un mois où la part du tenant vaut 0 n'est pas réécrit. |
| 4. objets | Toutes les versions (et marqueurs de suppression) sous les préfixes de ses propriétaires, chacune supprimée par son versionId, `null` compris : `avatars/<sub>/`, `images/<sub>/`, `copilot-attachments/<sub>/`, `org-logos/<org>/`, `project-files/<projet>/`, `transcription-jobs/<projet>/`, `app-files/<app>/`. Le `/` final est exigé. Et, clé par clé, les fichiers joints aux lignes de ses tableaux (`app_row_files`), dont l'app d'arrivée a pu être supprimée. | Les fichiers joints à une ligne d'un tableau HORS du périmètre, même rangés sous une app du tenant : ils suivent leur tableau (voir plus bas). Les clés que la base désigne HORS de ces préfixes : comptées, jamais supprimées, à examiner. Les dépôts de transit (`tmp/`) expirent seuls en un jour. |
| 5. annuaire | **Hors script** : la base de comptes de connexion du tenant, avec d'autres identifiants et une autre base. | — |
| 6. sauvegardes | **Hors script** : les sauvegardes de la base antérieures au passage gardent tout, jusqu'à leur expiration. | jusqu'à leur échéance |
| 7. sièges de messagerie | **Hors script** : les comptes Unipile du tenant sur la clé plateforme. La purge efface les lignes qui les désignent ; le compte à blanc relève donc leurs identifiants (`etat.json`, `hors_base.sieges_unipile`), et le constat les nomme. | ouverts et facturés, tant qu'ils ne sont pas rendus |
| 8. bacs à sable | **Hors script** : ceux de ses abonnements de modèle (`user_model_subscriptions.sandbox_id`), relevés de même (`hors_base.bacs_a_sable`). | en place, tant qu'ils ne sont pas détruits |
| 9. dossier du passage | **Hors script** : `P`, et `R` s'il y a eu une remise. Ils portent les identifiants du tenant et du contenu (voir « Détruire le dossier »). | — |

Les tables partagées par plusieurs propriétaires, comme le journal `tool_calls`, les
disponibilités de connecteurs, ou les nœuds et guides de plateforme, ne sont **jamais
vidées**. Chaque `DELETE` porte le prédicat de la ligne. Il n'y a jamais de `TRUNCATE`.

**La facturation.** La conserver est impossible quand elle existe : les tables de
facturation désignent `orgs` en `ON DELETE CASCADE` (par exemple `spend_blocks`,
`oto_mcp/db/schema/credits.py:122`), et supprimer l'org les emporterait. La purge
refuse donc (`reference_entrante`) un tenant qui a de la facturation : c'est attendu.
Le budget d'unités (`credit_balances`, `credit_movements`, `credit_holds`, payeur
`org:<id>` ou `user:<compte>` en texte, sans clé) est classé `instance` et reste, comme à
l'effacement d'une org. L'effacement d'une org, lui, n'a pas ce refus : il garde la ligne
`orgs` (pierre tombale), que la facturation conservée désigne. Conserver la facturation d'un tenant qui en a est un
sujet à part, à trancher avant sa purge.

**Le journal des lectures sensibles.** `lectures_sensibles` est en ajout seul : la base
refuse son `DELETE` au service, et seule sa purge datée la vide
(`docs/lectures-sensibles.md`). La purge la garde donc, avec sa durée
(`lectures_sensibles_conservation`), comme l'effacement d'une org. Ses lignes partent à
leur échéance.

**Les demandes d'effacement d'org** (`org_erasures`). Une demande terminée (`done`) est la
preuve de l'effacement et ne porte plus rien de personnel : elle reste
(`purge.CONSERVEES_SI`). Toute autre demande porte une adresse, un nom ou des comptes :
elle part.

**Les fichiers joints aux lignes** (`app_row_files`). Ils suivent leur TABLEAU, pas l'app
par laquelle ils sont arrivés, dont leur clé porte pourtant le numéro
(`app-files/<app>/…`). Tableau du tenant : ils partent, sous quelque app qu'ils soient
rangés. Tableau cédé hors du tenant : ils restent, lisibles, et la base vide leur
provenance (`app_id`, `uploaded_by` : `purge.DETACHEES`, qui ne fait donc pas refuser).
Leurs clés sont relevées au compte à blanc, relevées à nouveau juste avant la purge de la
base (`etat.json`, `cles_d_autrui`), puis relues en base juste avant de retirer les objets :
une clé qu'une ligne désigne encore n'est pas retirée. Le constat les compte
(`fichiers_d_autrui_gardes`).

**Les lignes sans org.** Une ligne dont `org_id` est vide est à son compte, et part avec
lui (`ParSubSansOrg`) : appels, droits, conversations et pièces jointes de l'agent
intégré, suivis de clé plateforme.

**Le rôle.** Le passage tourne sous le rôle applicatif (`docs/role-applicatif.md`), sans
droit de plus : il lit le schéma dans `pg_catalog`, où une table sans droits se voit et
reste refusée si personne ne l'a classée. Ses tests se jouent sous ce rôle.

## Les refus (code 2, rien d'écrit)

- **Les refus du périmètre de l'export** :
  - un compte du tenant est aussi membre d'une org hors périmètre ;
  - un membre d'une org du tenant n'est pas un compte du tenant ;
  - le tenant héberge aussi d'autres orgs.
- `tenant_primaire` : le tenant est la ligne 1 de l'instance.
- `releve_perime` : le périmètre a changé depuis le compte à blanc (une org, une équipe ou un compte en plus ou en moins).
- `partage_vers_tiers` :
  - une ressource du tenant est partagée à une org, une équipe ou un compte hors du tenant, ou à un destinataire sans type ;
  - un compte de messagerie du tenant est prêté à un compte ou une équipe hors du tenant (`connector_account_grants`, `connector_account_group_grants`).

  Un partage reçu d'un tiers part avec son destinataire.
- `copie_par_un_tiers` : une entrée de la bibliothèque publique a été écrite par une autre org à partir d'une org du tenant.
- `reference_entrante` : une ligne qui reste désigne par clé étrangère une ligne supprimée (la facturation, ci-dessus).
- `EtapeEchouee` : un autre passage tourne sur le même dossier, ou l'archivage quotidien
  tient son verrou.
- `ArchiveDiscordante` :
  - une archive ne se relit pas au compte inscrit au registre ;
  - une archive touchée n'a pas de filet : version courante `null`, gestion de versions jamais activée, plusieurs versions ou un marqueur de suppression ;
  - la nouvelle version d'une archive ne porte pas exactement ce qu'on garde de l'ancienne
    (l'ancienne est gardée) ;
  - une reprise ne peut pas refaire cette comparaison (rien n'est supprimé, le registre ne
    bouge pas) ;
  - une extraction déjà là est incomplète.
- `ObjetsHorsRegistre` : le préfixe des archives porte un objet que le registre ne cite pas,
  nommé par sa clé. Il peut porter des lignes du tenant, et ne serait ni compté ni réécrit. À
  traiter d'abord (`docs/effacement-d-org.md`, « un objet d'archive hors registre »), puis
  rejouer sur le même dossier. Le compte à blanc joue le même relevé et nomme ces clés, sans
  s'arrêter : les traiter avant le passage, qui ne les rencontre qu'une fois la base purgée.
  Il compte aussi les archives inscrites qui ont plus d'une version (0 attendu) : celle d'une
  purge arrêtée avant son dernier retrait se finit en rejouant cette purge sur son dossier ;
  toute autre est à faire examiner.

## Le passage, dans l'ordre

| # | geste | qui | commande |
|---|---|---|---|
| 0 | **Prérequis** : l'accord écrit du titulaire, la comparaison des comptes des deux instances (« tout a été copié »), et le go. | l'opérateur | — |
| 1 | Remise au titulaire, **s'il la demande** : son journal et les lignes écrites après le transfert. Elle lit du contenu, donc demande une décision. Jamais un secret, même chiffré ou haché. | le lanceur de prod | `purger_tenant.py extraire --tenant <slug> --dossier R --depuis <instant du transfert>` |
| 2 | Le compte à blanc. Il **fige le périmètre** dans `P/etat.json` : journal par mois, part du tenant dans chaque archive, objets. | le lanceur de prod | `purger_tenant.py tout --tenant <slug> --dossier P` |
| 3 | Le passage, sur le **même** dossier. | le lanceur de prod | `purger_tenant.py tout --tenant <slug> --dossier P --appliquer [--extraction-faite E]` |
| 4 | L'annuaire du tenant : supprimer sa base, dans le même créneau. | l'infrastructure | — |
| 5 | Vérifier que les sauvegardes antérieures expirent, et retirer tout dump manuel qui contient la base. | l'infrastructure | — |
| 6 | Les sièges de messagerie et les bacs à sable que nomme `P/etat.json` (`hors_base`) : décider de leur sort, puis les rendre ou les détruire. | l'opérateur | — |
| 7 | Le constat (`P/constat.json`) remis au titulaire, avec les étapes 4 à 6 faites. | l'opérateur | — |
| 8 | **Détruire le dossier** `P`, et `R` s'il y a eu une remise, sur la machine et partout où ils ont été copiés. | le lanceur de prod | `find P R -type f -exec shred -u {} +`, puis `rm -r P R` |

**Détruire le dossier.** Le dossier du passage garde ce que la purge vient de retirer :
`etat.json` porte les identifiants des orgs, des équipes et des comptes du tenant, et ceux
de ses sièges et bacs à sable ; `journal-archive/` porte ses lignes du journal, arguments
d'appel compris ; `R` porte son journal et ses lignes tardives. Tant qu'il existe, la purge
n'est pas finie. Il ne se détruit qu'après :

- un constat COMPLET : la reprise d'un passage interrompu a besoin de `etat.json` et de
  l'extraction ;
- l'étape 6 : après la purge, seul `etat.json` désigne encore les sièges et les bacs ;
- la remise du constat, et de `R` s'il est demandé, au titulaire.

On garde du passage le constat remis, sans les listes d'identifiants, dans le dossier de la
demande. Une extraction prise ailleurs (`--extraction-faite E`) se détruit avec le reste.

Le compte à blanc tourne dans une transaction `READ ONLY` explicite, et ne prend pas le
verrou de l'archivage quotidien : son relevé des objets hors registre, donné après les comptes,
est « fait hors verrou, un archivage en cours peut y paraître » (le rejouer si une clé du jour y
figure). Le passage enchaîne :

1. **Vérification du relevé** : tant que le tenant existe, son périmètre frais doit
   égaler le périmètre figé, sinon `releve_perime`.
2. **Base** (`purge.appliquer`), une transaction `REPEATABLE READ`, tout SAUF le journal.
   - Le relevé est revérifié, puis les refus et les comptes sont rejoués dans
     l'instantané qui écrit.
   - Les tables sont vidées enfants d'abord, et chaque suppression doit égaler son compte.
     Supprimer une règle d'accès ou une ligne de tableau écrit une ligne de journal, par
     déclencheur : ces journaux (`classement.NOURRIES_PAR_DECLENCHEUR`) sont vidés après
     leur source, et recomptés juste avant.
   - Le résidu, recompté, doit valoir 0. Alors seulement, le COMMIT.

   **Un refus ici laisse TOUT intact**, journal, archives et objets compris : rien n'a
   encore été écrit.
3. **Journal** (`purge.vider_journal`), depuis le périmètre figé, par tranches de 50 000
   ids, une courte transaction par tranche. Chaque tranche porte le prédicat, donc se
   rejoue. Le journal est recompté à 0 (jusqu'à trois passes). `tool_calls` n'a pas de
   clé étrangère : rien n'empêche cet ordre.
4. **Archives**, sous le verrou de l'archivage quotidien (`deploy/archive_tool_calls.py`,
   `LOCK_KEY`) :
   - le registre doit citer tout objet du préfixe des archives (le relevé de l'effacement
     d'une org). La réécriture garde la même clé : elle n'en crée pas de nouveau ;
   - chaque archive touchée doit avoir UNE version, au versionId réel (pas `null`), sans
     marqueur de suppression, et la gestion de versions doit être `Enabled` ou
     `Suspended` : en `Suspended`, l'écriture crée la version `null` et laisse vivre la
     version au versionId réel, qui sert de filet. Tout autre cas est refusé avant toute
     écriture ; le compte à blanc dit, par archive, la version courante, le verdict et
     les lignes à retirer ;
   - la part du tenant est extraite dans `P/journal-archive/`, ou dans
     `--extraction-faite`. Une extraction complète déjà là est reprise ;
   - chaque mois concerné est réécrit ; la NOUVELLE version, relue par son versionId, doit
     porter part 0, le même nombre de lignes et la même **empreinte** que ce qu'on garde de
     l'ancienne : le sha256 de l'en-tête et des lignes gardées, dans l'ordre, sur les octets
     décompressés. Un encodage, une fin de ligne, un champ vide ou un ordre qui change
     change l'empreinte ; la compression n'y compte pas. L'empreinte de la nouvelle version
     se recalcule à la main : `gunzip -c <objet> | sha256sum` ;
   - le registre est mis à jour, l'empreinte est notée dans `etat.json` (`archives_mois`),
     puis l'ANCIENNE version est supprimée par son versionId : sans cela, la purge n'est
     pas finie, elle porte encore le tenant. Le registre est relu juste avant, sur la
     connexion qui tient le verrou : connexion perdue, rien n'est supprimé ;
   - si la nouvelle version ne se relit pas à l'identique, l'ancienne est gardée : la
     nouvelle est retirée par son versionId si l'ancienne est relue présente (elle redevient
     courante), sinon le refus nomme les deux versionId et le geste à faire.
5. **Objets** : toutes les versions sous les préfixes figés, sauf celles des fichiers joints
   au tableau d'autrui, sont supprimées, chacune par son versionId (une suppression sans versionId ne poserait qu'un marqueur).
6. **Recompte**, dans une nouvelle transaction `READ ONLY`, depuis le périmètre figé :
   - toutes les tables purgées, la ligne du tenant et les comptes à son préfixe ;
   - l'inventaire des objets ;
   - les archives.

   Il alimente le **constat** (`P/constat.json`, et en texte) : par élément, ce qui était
   là, ce qui a été supprimé, ce qui reste (attendu 0), ce qui est conservé et pourquoi,
   les appels de support, l'empreinte de chaque archive réécrite, et les
   gestes hors script. Le code de sortie est 0 si tout reste vaut 0, 1 sinon.

**Reprise.** `P/etat.json` dit les étapes faites. Une étape qui échoue arrête tout et s'y
inscrit (`echec` : l'étape, l'erreur, les étapes faites). Rejoué sur le même dossier, le
passage saute ce qui est fait et reprend là. Un seul passage tourne à la fois sur un
dossier. Pour les archives :

- une panne entre le dépôt d'une archive et la mise à jour du registre est reconnue à la
  relecture : l'objet courant est déjà la version purgée (part 0, total égal à
  l'inscrit moins la part extraite). Seuls le registre et les versions anciennes (par
  leur versionId) sont alors traités ;
- une panne avant la suppression des versions anciennes est reprise de même ;
- dans les deux cas, la preuve est refaite d'abord : la version courante et chaque version
  ancienne sont relues par leur versionId, et doivent garder le même contenu, l'ancienne
  portant en plus les lignes extraites. Sans version ancienne à comparer, avec une version
  illisible ou un contenu différent, le passage s'arrête sans rien supprimer et sans
  toucher au registre : les deux versions sont à examiner.

**Le volume.** Sur une base jetable, 1,5 M lignes de journal sur 4,2 M sont parties en
3,8 s par lots de 50 000 ids, et la transaction de la base a pris 1,8 s. Sur la prod,
avec des lignes plus lourdes et sous charge, il faut compter de l'ordre de la minute pour
le journal, avec des verrous de ligne seulement. Aucune transaction longue ne retient le
nettoyage de la base. Un créneau creux suffit.

## Le constat attendu

```
base     : N ligne(s) avant (dont S appels de support), N supprimée(s), 0 restante(s) ; conservé : {legal_acceptances: …}
objets   : V version(s) avant, V supprimée(s), 0 restante(s) ; G fichier(s) d'un tableau d'autrui gardé(s) ; H clé(s) hors préfixe non touchée(s)
archives : A ligne(s) du tenant avant, 0 restante(s)
  AAAA-MM : R ligne(s) retirée(s) ; ancienne version supprimée <versionId> ; nouvelle version <versionId> ; empreinte <sha256>
annuaire : À FAIRE HORS SCRIPT — …
sauvegardes: À FAIRE HORS SCRIPT — …
sieges_unipile: À FAIRE HORS SCRIPT — … : n
bacs_a_sable: À FAIRE HORS SCRIPT — … : n
dossier  : À FAIRE HORS SCRIPT — …
COMPLET
```
