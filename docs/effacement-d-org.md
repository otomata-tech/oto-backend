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
| `expired` | — | lien non utilisé en 72 h (constaté au passage quotidien). |
| `running` | `oto-mcp maintenance effacements` | les étapes ci-dessous, chacune notée au reçu ; un échec garde l'état et rejoue au passage suivant. |
| `failed` | — | 5 échecs, chacun signalé à l'équipe : un opérateur lit `last_error`. |
| `done` | — | mail « c'est fait », puis reçu écrit. |

**Ce que garde une demande close** (`demandes.SANS_PERSONNE`). En passant à `cancelled`,
`expired` ou `done`, elle perd dans la même écriture le nom de l'org, les comptes
(`requested_by`, vide faute de pouvoir être nul, `confirm_sub`, `cancelled_by`), l'adresse
de confirmation, le motif et le périmètre. Restent l'id de l'org, l'état, l'origine
(`via`), des dates, et des nombres (plan et reçu). `failed` n'est pas une clôture : la
demande les garde, car la remise en file en a besoin. Elle les perd quand elle aboutit, ou
quand une autre demande efface l'org : `terminer` retire la même chose des demandes closes
et en échec de cette org. Le retrait se fait à la clôture ; les demandes closes avant cette
règle le reçoivent de la révision `20261222_2335_effac_closes`, celles en échec seulement si
leur org est effacée.

⚠️ **Demande faite par un opérateur** (`via=operator`) : garder l'ordre ÉCRIT du client
(sa date, qui l'a donné) dans le dossier de la demande, hors de la base, avant `op=request`.
La clôture efface qui a demandé et pourquoi (`requested_by`, `reason`) : la base prouve
ensuite que l'org a été effacée et quand, plus sur l'ordre de qui.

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
  son défaut (une colonne ajoutée demain est vidée sans y penser), archivée, suspendue. De
  la suspension restent la date et le motif technique, pas le compte qui l'a posée
  (`suspended_by`) ;
- **preuve d'acceptation de nos CGU** (`legal_acceptance_events`) : la ligne reste sous
  le seul identifiant du compte, **sans IP ni navigateur** (prescription, 5 ans) ;
- **écritures du budget d'unités** (`credit_balances`, `credit_movements`) : sous un
  identifiant de payeur opaque ;
- **journal des lectures sensibles** (`lectures_sensibles`, et sa durée
  `lectures_sensibles_conservation`) : la preuve de qui a lu quel dossier, en ajout seul ;
  sa purge datée la retire à l'échéance (`docs/lectures-sensibles.md`) ;
- **la demande elle-même** (`org_erasures`) : la preuve (RGPD art. 5 §2), qui ne garde à
  la fin que l'id de l'org, des nombres et des dates (voir « Ce que garde une demande
  close »).

Un PARTAGE (`destinataire` du classement) part si sa ressource **ou** son destinataire est
de l'org — l'export exige les deux.

Une ligne dont `org_id` est vide est à son compte (`ParSubSansOrg`) : elle part avec un
partant, et reste à un restant. Le lien d'une procédure personnelle (`process_shares`) part
avec son auteur (`created_by`), et ses lecteurs avec lui. Un partage en attente
(`org_invitations` sans org) part avec le compte qui l'a émis, accepté ou refusé, et avec
l'objet qu'il partage, quel que soit l'émetteur.

⚠️ Un partage en attente REÇU d'un compte d'ailleurs, sans réponse, ne se rattache pas au
partant : il ne porte que son adresse. Il part à son échéance (`config.invitation_ttl_hours`,
7 jours par défaut) : le passage quotidien `oto-mcp maintenance invitations-echues` retire
toute invitation sans org échue sans réponse, invitations plateforme comprises.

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
5. **base** : un restant dont l'org active était l'org effacée bascule sur sa plus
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
   (une archive n'est jamais écrasée), recompté, repointé dans `journal_archives`, puis
   l'ancien objet retiré — sous le verrou consultatif de l'archivage. Une suppression
   coupée se rejoue au passage suivant ; un objet retiré l'est pour de bon (versions et
   marqueurs compris sur un seau versionné) ; l'étape n'est notée que s'il ne reste rien
   d'aucun objet d'origine (la chaîne entière, quand plusieurs effacements ont touché le
   mois : ni objet, ni version — un marqueur sans version ne porte rien), sinon elle lève
   en le nommant (marche à suivre plus bas). Une origine
   laissée par un effacement ANTÉRIEUR n'est pas retirée d'office : elle arrête
   l'effacement en cours, nommée ;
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

**Un passage en échec** est journalisé, noté sur la demande (`last_error`) et rejoué au
passage suivant ; au cinquième, la demande passe en `failed` et attend un opérateur. Chaque
échec, dès le premier, écrit aux admins de plateforme de l'instance
(`alertes_equipe.prevenir`, le courriel d'équipe de la sonde du rôle applicatif) : la
demande, l'org par son id, l'essai et le type de l'erreur. Le texte de l'erreur n'y est pas,
il peut nommer un compte.

### Marche à suivre : une origine d'archive laissée par un effacement antérieur

Avant le retrait par versions et la reprise des suppressions coupées, un effacement a pu
se dire fait en laissant l'objet d'origine d'un mois réécrit (suppression coupée), ou ses
versions sous un marqueur (seau versionné). Cette origine porte encore des lignes : elle
arrête désormais tout effacement qui relit ce mois, avec `ArchiveNonReecrite` « objet(s)
d'origine encore dans le seau … `<clé>` (remplacé par l'effacement `<id>`) ».

1. **Ne pas remettre d'effacement en service tant que la sonde refuse** (`DroitManquant`
   dans `last_error`) : chaque refus compte un essai sur 5, et la demande finit en
   `failed`. Accorder d'abord le droit nommé à la clé du stockage.
2. **Vérifier** la clé nommée : le registre du mois (`SELECT cle, lignes FROM
   journal_archives WHERE mois = '<mois>'`) pointe une archive dont la chaîne
   (`archives.origines`) contient la clé nommée, et cette archive se relit au compte
   inscrit. Alors la clé nommée n'est plus qu'une copie remplacée.
3. **La retirer avec ses versions**, depuis le commit déployé, sur la box de prod :

   ```python
   from oto_mcp import media_store, retrait_seau
   s3, seau = media_store.client_et_seau()
   cle = "journal/tool_calls/<mois>.csv.gz"           # la clé que nomme l'erreur
   statut = retrait_seau.statut_versionnement(s3, seau)
   print(statut, retrait_seau.versions(s3, seau, cle))  # ce qui va partir
   retrait_seau.retirer(s3, seau, statut, cle)
   assert not retrait_seau.reste(s3, seau, statut, cle)
   ```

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
