---
title: Effacer une org — entière, confirmée, vérifiée
type: reference
description: >-
  L'effacement définitif d'une org (RGPD art. 17) : demandé par un admin de l'org ou
  par un super admin pour le compte du client, confirmé par le titulaire depuis un lien
  à usage unique, suspendu sur-le-champ, purgé au terme d'un délai de grâce de 7 jours
  par le travail de fond `oto-mcp maintenance effacements`. Ce qui part (chaque table
  du classement de l'export, plus une décision écrite pour chacune de celles qu'il
  laisse), ce qui reste et pourquoi (pièces comptables, preuve d'acceptation des CGU
  sans IP), les comptes qui partent avec l'org (ceux dont c'était la seule), les
  gestes hors base (stockage, Unipile, Logto, archives froides du journal), le reçu, et
  la face du commerce.
---

# Effacer une org

`oto_mcp/effacement/`, capacité `org.erasure` (`capabilities/org_erasure.py`). Décisions
du 12/11/2026 : déclenché par un admin de l'org **ou** par un super admin pour le compte du
client ; confirmé par le titulaire, par mail ; **7 jours** de grâce ; un compte dont c'était
la **seule** org part avec elle ; l'effacement d'une PERSONNE seule (ADR 0062-D2) est un
autre geste, à venir.

⚠️ Ce geste **renverse** la règle « aucun hard-delete, les FK restent pour l'audit » —
pour ce seul chemin, et sous ses gardes. Archiver (`org.archive`), suspendre
(`docs/orgs-suspendues.md`), mettre un compte en pause (`docs/comptes-en-pause.md`)
restent des gestes qui ne détruisent rien.

## Le cycle

| état | qui | ce qui se passe |
|---|---|---|
| `requested` | admin de l'org (`via=owner`) ou super admin (`via=operator`, `reason` exigé) | le périmètre est vérifié, un lien `/erasure/<jeton>` (72 h, usage unique, seule l'EMPREINTE est gardée) part chez le **titulaire** : le créateur de l'org s'il en est admin, sinon l'admin le plus ancien. Rien n'est suspendu. |
| `scheduled` | le titulaire, connecté sous SON compte | il voit le plan (`op=preview`), confirme (`op=confirm`) : les refus se rejouent, le périmètre est **figé**, l'org est **suspendue**, la purge est fixée à `confirmed_at + 7 j`. |
| `cancelled` | admin de l'org ou super admin | possible jusqu'au début de la purge ; la suspension posée par la confirmation est levée (et elle seule : une suspension d'une autre origine reste). |
| `expired` | — | lien non utilisé en 72 h. |
| `running` | `oto-mcp maintenance effacements` | les étapes ci-dessous, chacune notée au reçu ; un échec garde l'état et rejoue au passage suivant. |
| `failed` | — | 5 échecs : l'équipe reçoit un courriel, un opérateur lit `last_error`. |
| `done` | — | reçu écrit ; nom de l'org, adresse de confirmation et périmètre retirés de la demande ; mail « c'est fait ». |

Surfaces (REST seule — le jeton est un secret porteur, aucune face MCP ne le reçoit) :
`POST /api/orgs/{id}/erasure` (`op=plan|request|cancel|status`),
`POST /api/org-erasures/confirmation` (`op=preview|confirm`, jeton dans le CORPS),
`GET /api/service/org-erasures`, `POST /api/service/org-erasures/{id}/commerce-erased`.
**Un geste de personne** : les deux premières routes refusent tout jeton `oto_`
(`allow_api_token=False`), délégation d'un agent hébergé comprise — session interactive
seule. La confirmation refuse aussi le « voir en tant que » et un titulaire qui n'est plus
admin de l'org (`not_recipient`). Un partant fusionné dans un autre compte pendant le
délai (`sub_aliases`) ne part pas : il n'est plus un compte à lui.
`org.erasure` et `org.erasure_confirm` restent servies à une org **suspendue**
(`org_suspension.OUVERTES`) : c'est suspendue qu'on suit ou annule, et une org arrêtée en
fin d'essai est la première à vouloir partir.

## Refus (avant le lien, et rejoués à la confirmation)

`operator_account` (un compte d'opérateur n'a que cette org), `tenant_admin_account` (un
admin de tenant n'a que cette org), `no_owner` (aucun admin joignable), `already_erased`,
`erasure_pending`. **Aucune garde d'abonnement** : le cœur ne connaît ni plan ni paiement ;
résilier est l'affaire du back de l'exploitant (voir « Le commerce »).

## Le périmètre (`effacement/perimetre.py`)

L'org, ses équipes, et toute ligne de l'org quel que soit le membre (`ParOrg`, `member`
`'<org>:<sub>'`). Les **partants** — les membres dont c'est la seule org — partent
entiers (`ParSub`, `user`, `ParSubSansOrg`) ; les **restants** gardent leur compte et ce
qui est à eux hors de l'org (leurs objets personnels, même créés dans l'org, restent à
eux). Le tenant n'est jamais du périmètre. Le périmètre est figé à la confirmation dans
`org_erasures.snapshot` : la purge efface les appartenances qui le définissent.

## Ce que devient chaque table (`effacement/disposition.py`)

Le classement de l'export (`export_perimetre/classement.py`) dit déjà quelles lignes
appartiennent à une org, et refuse une table non classée. L'effacement y ajoute UNE
décision : une table exportée est **effacée** (sauf `EXCEPTIONS`) ; une table que
l'export laisse (`exclue`, `instance`) est tranchée **une à une** dans `NON_EXPORTEES` —
une table sans décision REFUSE l'effacement (`disposition.verifier`, banc
`tests/effacement/test_purge_org.py`). ⚠️ **Ajouter une table au schéma, c'est la classer
ET, si l'export la laisse, trancher son effacement, dans le même commit.**

Ce qui reste, à dessein :

- **pièces comptables** (`org_subscriptions`, `billing_*`) : 10 ans (Code de commerce
  L123-22). Elles désignent l'org par clé étrangère, d'où la **pierre tombale** : la ligne
  `orgs` reste, renommée `org effacée`, toute colonne hors `PIERRE_TOMBALE_GARDE` remise à
  son défaut (une colonne ajoutée demain est vidée sans y penser), archivée, suspendue ;
- **preuve d'acceptation de nos CGU** (`legal_acceptance_events`) : la ligne reste sous
  le seul identifiant du compte, **sans IP ni navigateur** (prescription, 5 ans) ;
- **écritures du budget d'unités** (`credit_balances`, `credit_movements`) : sous un
  identifiant de payeur opaque ;
- **journal des lectures sensibles** (`lectures_sensibles`, et sa durée
  `lectures_sensibles_conservation`) : la preuve de qui a lu quel dossier, en ajout seul ;
  sa purge datée la retire à l'échéance (`docs/lectures-sensibles.md`) ;
- **la demande elle-même** (`org_erasures`) : la preuve (RGPD art. 5 §2), qui ne garde à
  la fin que des comptes, des dates et l'empreinte des noms publics de projet.

Un PARTAGE (`destinataire` du classement) part si sa ressource **ou** son destinataire est
de l'org — l'export exige les deux.

Une ligne dont `org_id` est vide est à son compte (`ParSubSansOrg`) : elle part avec un
partant, et reste à un restant.

## La purge (`effacement/purge.py`, `effacement/travail.py`)

**Sous le rôle applicatif** (`docs/role-applicatif.md`), comme le plan servi par
`op=plan` : le schéma se lit dans `pg_catalog`, jamais dans `information_schema`, qui cache
au rôle les tables où il n'a aucun droit (`alembic_version`) et ferait refuser le
classement. Les bancs `tests/effacement/` se jouent sous ce rôle.

Hors du processus MCP : le timer quotidien de maintenance (**prod seulement** — la préprod
partage la base et ne doit jamais purger), **fermé par `OTO_EFFACEMENTS`** : absente, le
travail liste ce qu'il ferait et n'écrit rien. Dans l'ordre, chaque étape notée au reçu :

0. **périmètre revu** : un partant qui a rejoint une autre org pendant le délai de grâce
   devient restant et garde son compte (la liste ne fait que rétrécir) ; les refus sur
   les comptes (opérateur, admin de tenant) se rejouent ;
   **sonde** (`archives.sonder`) : un objet témoin déposé sous le préfixe des archives,
   relu, supprimé, puis, sur un seau versionné, ses versions et marqueurs par leur versionId ;
   un refus lève `DroitManquant`, qui nomme le droit en cause (`DeleteObject`,
   `DeleteObjectVersion`…), AVANT la purge de la base ;
   **relevé** (`archives.verifier_au_depart`) : le relevé du seau de l'étape 6, sous le verrou de
   l'archivage, rejoué à chaque passage tant que l'étape 1 n'est pas faite. Un objet hors
   registre arrête l'effacement ici (`ObjetsHorsRegistre`), rien d'irréversible n'étant fait.
   Une archive inscrite qui a plus d'une version l'arrête aussi (`ArchivesAPlusieursVersions`) :
   l'ancienne peut porter des lignes de l'org, qu'un mois sans rien à réécrire laisserait. Ce
   contrôle se rejoue après la réécriture (étape 6) : l'effacement reste alors inachevé, repris
   au passage suivant ;
   **répétition** : la purge entière jouée puis ANNULÉE dans une seule transaction
   (journal sauté) — une clé étrangère qu'une ligne restante pose sur une ligne effacée
   lève ici, nommée, AVANT tout geste irréversible hors base ;
1. **objets** du stockage que l'org désigne (clés de fichiers, pièces jointes de l'agent
   intégré, avatar d'un partant, logo) — retirés pour de bon (`retrait_seau` : sur un
   seau versionné, chaque version et chaque marqueur par son versionId), puis contrôlés :
   un refus ou un reste LÈVE, le reçu ne compte que ce qui n'est plus nulle part ;
2. **Unipile** : un siège sur la clé plateforme que plus aucune org ne sert est rendu
   (supprimé chez Unipile — on le paierait, la session y survivrait) ; servi ailleurs, il
   est seulement délié ; sur la clé propre de l'org, il est à elle ;
3. **organisation Logto** miroir (double authentification), si l'org en a une ;
4. **comptes de connexion** des partants (`annuaire.supprimer_compte`) et leurs jetons
   `oto_` ; un compte d'un annuaire de tenant tiers n'est pas le nôtre : compté
   (`a_faire_par_le_tenant`). ⚠️ Puis **attente d'une heure** (`ATTENTE_APRES_COMPTES`) :
   un JWT déjà émis vit encore, et son premier appel recréerait la ligne `users` — la
   purge se termine donc au tir du lendemain ;
5. **noms publics** : l'empreinte (SHA-256) de chaque nom public (`<nom>.mcp.<domaine>`)
   qu'un projet effacé portait ou avait porté est notée au reçu (`noms_publics`), jamais le
   nom : l'adresse est connue de tiers, elle reste réservée et personne ne la reprend
   (`db/noms_de_projet.py`) ;
   **base** : un restant dont l'org active était l'org effacée bascule sur sa plus
   ancienne org non archivée (le geste d'`archive_org`) ; la pierre tombale EN PREMIER
   (elle vide des colonnes qui désignent des lignes effacées, `kb_project_id`) ; puis les
   ENFANTS avant leurs parents (FK et `Via`), un journal qu'un déclencheur nourrit après
   sa source (`classement.NOURRIES_PAR_DECLENCHEUR`), par lots de 5 000 (`ctid`), chaque lot sa
   transaction ; enfin le recomptage — un résidu relance une passe, un résidu après deux
   passes est un échec nommé. Une table qui se désigne ELLE-MÊME est tranchée dans
   `AUTO_REFERENCES` (refus sinon) : un partage dérivé d'un partage effacé part aussi
   (il élargirait un accès), une instance de connecteur héritée est détachée ;
6. **archives froides du journal** (`effacement/archives.py`) : chaque mois archivé depuis
   la création de l'org est relu en flux et redéposé SANS ses lignes, sous une clé neuve
   (une archive n'est jamais écrasée), repointé dans `journal_archives`, puis l'ancien objet
   retiré — sous le verrou consultatif de l'archivage. Une **preuve de contenu**, la même que
   la purge d'un tenant (`export_perimetre/purge_archives.py`), précède tout retrait : l'objet
   neuf et chaque version de l'ancien, relus du stockage, gardent les mêmes lignes (même
   nombre, même empreinte, rien de l'org). Preuve impossible : le mois lève, rien n'est
   retiré. Une suppression coupée se rejoue au passage suivant, preuve refaite ; un objet retiré l'est pour de bon (versions et
   marqueurs compris sur un seau versionné) ; l'étape n'est notée que si le registre cite tout ce que
   porte le préfixe des archives. Un **relevé du seau** (`archives.refuser_hors_registre`,
   qui ne supprime rien), déjà joué au départ, le vérifie avant et après la réécriture :
   un objet, ou une version même sous un marqueur, que le registre ne cite pas lève
   `ObjetsHorsRegistre`, qui liste les clés (marche à suivre plus bas). Avant, il laisse de côté l'origine et la neuve de CET
   effacement, que le passage traite lui-même ; celles d'un AUTRE effacement coupé
   l'arrêtent avant toute réécriture (cet autre doit pouvoir finir la sienne) ;
7. **done**.

Les objets du stockage sont ceux des colonnes de clé, des colonnes d'URL, ET de toute URL
de notre stockage citée dans le TEXTE d'une ligne effacée (une image déposée par un agent
n'a d'autre trace) ; les archives froides sont recopiées OCTET POUR OCTET pour les lignes
gardées (le CSV de PostgreSQL distingue NULL de `""`, le module `csv` non).

Pendant le délai de grâce, la suspension posée par la confirmation **ne se lève que par
l'annulation** : `op=resume` (super admin, commerce) refuse en 409 `erasure_scheduled`.

Ce que l'effacement ne touche pas, et le dit : les **sauvegardes** de la base expirent selon
leur rétention (dépôt `infra`) ; les événements **Sentry** selon la leur ; le **bac à
sable** d'un abonnement de modèle (`user_model_subscriptions.sandbox_id`) vit hors base et
n'est pas détruit par ce geste.

Un passage en échec est au journal de l'unité `oto-mcp-maintenance` (pas à Sentry, que ce
processus n'initialise pas) et rejoué ; au cinquième, la demande passe en `failed` et attend un
opérateur. **L'équipe est prévenue au même passage** (`effacement/alerte.py`) : un courriel aux
admins de plateforme de l'instance, comme les autres alertes du minuteur, avec le numéro de
l'effacement, celui de l'org, le type de l'erreur et si la base est déjà purgée. Une fois par
arrêt (`receipt.alerte_echec`) ; refusé par toutes les adresses, il repart au passage suivant.
Il ne part pas si le minuteur ne tourne pas, si `OTO_EFFACEMENTS` est absent, ou si l'instance
n'a aucun admin de plateforme joignable (une ligne ERROR le dit).

### Marche à suivre : un objet d'archive hors registre

`ObjetsHorsRegistre` arrête l'effacement (ou la purge d'un tenant) tant que le seau porte,
sous `journal/tool_calls/`, un objet que `journal_archives` ne cite pas : il peut porter des
lignes de l'org, et rien ne le réécrirait. L'erreur liste les clés et dit, pour chacune :

| ce que dit l'erreur | ce que c'est | quoi faire |
|---|---|---|
| `remplacé par l'effacement <id>` | l'origine d'un mois réécrit, dont le retrait a été coupé | la marche ci-dessous |
| `déposé et jamais inscrit par l'effacement <id>` | la neuve d'un effacement coupé entre le dépôt et le registre | laisser finir cet effacement (point 4 s'il est `failed`) : il l'adopte sur preuve. Si un autre a réécrit le mois depuis, il ne l'adoptera pas : faire examiner |
| `jamais inscrit` | un jour dont l'archivage a été coupé avant l'inscription, ou `--export-only` | attendre l'archivage suivant, qui l'adopte ou dit pourquoi (`ArchiveIncoherente`) ; toute autre clé : faire examiner |

Aucun de ces objets ne se supprime parce qu'il n'est pas cité : il peut être la seule copie
de ses lignes.

`ArchivesAPlusieursVersions` nomme les archives inscrites qui ont plus d'une version. Celle d'une
purge de tenant arrêtée avant son dernier retrait se finit en rejouant cette purge sur son
dossier (`docs/purge-de-tenant.md`), qui refait la preuve ; toute autre est à faire examiner.
Une version ne se supprime pas parce qu'elle est ancienne.

**Une origine laissée par un effacement antérieur.** Avant le retrait par versions et la
reprise des suppressions coupées, un effacement a pu se dire fait en laissant l'objet
d'origine d'un mois réécrit, ou ses versions sous un marqueur (seau versionné).

1. **Ne pas remettre d'effacement en service tant que la sonde refuse** (`DroitManquant`
   dans `last_error`) : chaque refus compte un essai sur 5, et la demande finit en
   `failed`. Accorder d'abord le droit nommé à la clé du stockage.
2. **Lire le cas**, avant tout geste : le registre du mois (`SELECT cle, lignes FROM
   journal_archives WHERE mois = '<mois>'`), et l'effacement qui a laissé l'origine
   (`SELECT org_id, state FROM org_erasures WHERE id = <id>`).
   - Il n'est pas `done` : ne rien retirer à la main. Le remettre en file (point 4) : sa
     reprise refait la preuve et retire elle-même son origine.
   - Il est `done` : seule la preuve de contenu du point 3 autorise le retrait. ⚠️ Un nombre
     de lignes juste, une clé plus courte que celle du registre ou une date ancienne n'en
     sont pas une.
3. **Prouver, puis retirer**, d'un seul geste, depuis le commit déployé, sur la box de prod.
   La preuve est celle de l'effacement (`archives._prouver`) : l'archive inscrite et chaque
   version de l'origine sont relues en entier, et gardent les mêmes lignes (même nombre,
   même empreinte, rien de l'org). Le retrait relit ensuite le registre et les versions.

   ```python
   from oto_mcp import media_store, retrait_seau
   from oto_mcp.db._conn import _connect_autocommit
   from oto_mcp.effacement import archives

   mois, origine = "<mois>", "<clé>"     # ce que nomme l'erreur
   id_effacement, org_id = <id>, <org>   # l'effacement qui l'a remplacée, et son org
   partants = set()                      # vide : un effacement `done` ne les garde plus

   s3, seau = media_store.client_et_seau()
   with _connect_autocommit(bornee=False) as conn:
       assert conn.execute("SELECT pg_try_advisory_lock(%s) AS ok",
                           (archives.LOCK_KEY,)).fetchone()["ok"], "l'archivage tourne"
       neuve = conn.execute("SELECT cle FROM journal_archives WHERE mois = %s",
                            (mois,)).fetchone()["cle"]
       assert neuve == archives.cle_neuve(origine, id_effacement), "réécrite depuis"
       statut = retrait_seau.statut_versionnement(s3, seau)
       preuve = archives._prouver(s3, seau, statut, origine, neuve,
                                  archives._regle(org_id, partants))
       print(statut, preuve)             # les versions qui vont partir, et leur relevé
       archives._retirer_prouvee(conn, s3, seau, statut, mois, origine, neuve, preuve)
       assert not retrait_seau.reste(s3, seau, statut, origine)
   ```

   **Une ligne du bloc lève : ne rien retirer, et faire examiner le cas.** Sans preuve, on ne
   sait pas laquelle des deux copies est la bonne. C'est ce qui arrive notamment quand un
   autre effacement a réécrit le mois depuis (« réécrite depuis »), quand l'origine porte des
   lignes sans org d'un compte parti (les partants d'un effacement `done` ne sont plus
   connus), ou quand une version ne se relit pas. Ne pas contourner en appelant
   `retrait_seau.retirer` à la main, et ne pas remettre en file la demande arrêtée.

4. **Remettre la demande en file.** Une demande `running` est reprise seule au tir
   suivant. Une demande déjà `failed` ne l'est PAS : la repasser en `running`, essais
   remis à zéro (le reçu est gardé, le passage reprend à la première étape non notée) :

   ```sql
   UPDATE org_erasures SET state = 'running', attempts = 0, last_error = NULL
   WHERE id = <id> AND state = 'failed';
   ```

## Le commerce

`service.org.erasures` liste ce qu'il n'a pas acquitté : `scheduled` → rien (encore
restaurable) ; `running` → résilier ; `done` → effacer sa part (ses tables par org, le client Stripe — les
factures émises restent chez Stripe), puis `service.org.erasure_ack`.
