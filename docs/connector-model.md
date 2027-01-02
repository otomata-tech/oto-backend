---
title: Modèle de connecteur — les 3 couches
type: explanation
description: >-
  Carte conceptuelle canonique des trois couches orthogonales qui gouvernent tout
  connecteur oto (unipile, google, pennylane, sirene…) : disponibilité (connector_activation
  master ± override org + availability self_serve/platform_granted), authentification
  (cascade resolve_api_key BYO-user > groupe > org > tenant > clé plateforme), et option de
  connecteur (has_option d'une option payante = droit déclaré de l'org, org_entitlements,
  ADR 0070 §7 ; option_open = has_option ∪ BYO). Restreindre un connecteur = placer la clé au
  bon niveau (ADR 0053 D1). À lire AVANT de toucher activation, clés ou options ; les autres docs
  (connector-vault, roles-and-resolution) sont le détail de chaque couche.
adr:
  - "0025"
  - "0043"
---

# Modèle de connecteur — les 3 couches

> **Pourquoi ce doc.** Un connecteur (unipile, google, pennylane, sirene…) a son
> comportement gouverné par **trois couches indépendantes** qui se confondent vite.
> Cette page est la carte canonique : avant de toucher activation / clés / options,
> lire ici. Sources de vérité code : `connectors/activation.py`, `access.resolve_api_key`,
> `access.has_option`.

Pour qu'un connecteur **marche** pour un utilisateur, les **trois** doivent être OK :

| # | Couche | Question | Substrat |
|---|--------|----------|----------|
| 1 | **Disponibilité** | le connecteur est-il exposé ? | `connector_activation` (master ± override org) + `availability` |
| 2 | **Authentification** | avec quelle clé appelle-t-il l'API ? | cascade `resolve_api_key` — ordre complet dans [`roles-and-resolution.md`](roles-and-resolution.md) |
| 3 | **Option** *(options gatées only)* | l'option est-elle débloquée ? | `option_open(sub, connector)` = **BYO** ∪ `has_option` (droit déclaré de l'**org** : `org_entitlements`) |

La plupart des connecteurs n'ont que **1 + 2**. Seuls les **connecteurs à option gatée**
(le compte unipile et ses six canaux) ont la couche **3**.

> **⚠️ Un connecteur peut ne PAS porter sa propre clé** (`Connector.credential_of`,
> split unipile du 2026-08-28). Les canaux hébergés — `linkedin_unipile`,
> `whatsapp`, `telegram`, `instagram` — ont leur **couche 1**
> en propre (activation, sélection : c'est tout l'intérêt du split) mais
> empruntent les **couches 2 et 3** au compte `unipile`. Deux questions cohabitent
> donc, et tout site doit choisir laquelle il pose :
>
> | la question | ce qu'elle gouverne | le nom à employer |
> |---|---|---|
> | qui a le DROIT d'appeler ? | couche 1 | le nom **NU** |
> | avec quelle CLÉ ? | couche 2, couche 3, quota, clé plateforme, **pin `_instance=`** | `providers.credential_provider(nom)` |
>
> Le pin `_instance=` est du côté **clé** parce qu'un ref d'instance nomme une LIGNE
> du coffre, et qu'un délégant n'en a aucune : il se compare *et* se lit sous le
> porteur. Ne normaliser que la comparaison fait reconnaître le pin puis le perdre
> à la lecture (`require_credential` refuse le nom d'un délégant).
>
> **Couche 1, cran TENANT (2026-09-26)** : entre le master plateforme et l'override d'org,
> un tenant coupe un connecteur pour toutes ses orgs — un plafond, jamais une exposition
> (`docs/tenants.md` §Le plafond d'activation du tenant).
>
> **Second porteur depuis le 2026-09-26 : `google`.** Les six services — `gmail`, `drive`,
> `sheets`, `calendar`, `tasks`, `chat`, puis `bigquery` (2026-10-02), `google_ads`
> (2026-10-08) et `search_console` (2026-11-15) — hors fan-out du split : connecteurs neufs, rien à déménager — sont des connecteurs à part entière
> (`credential_of="google"`) : couche 1 en propre, ET leur propre **consentement**
> (`auth/google.SERVICE_SCOPES`, autorisation incrémentale sur le même compte). Ce que
> le split apporte ici que unipile n'avait pas : un scope Google n'est demandé que par
> la carte qui en a besoin — un tenant ne fait vérifier que ce qu'il offre.
>
> **Troisième porteur depuis le 2026-10-08 : `microsoft`** (le compte Microsoft 365,
> OAuth délégué par personne, ou au nom de l'org ou d'une équipe : `docs/partage-de-compte.md`
> lot 5). `sharepoint` en devient le premier service
> (`credential_of="microsoft"`), `outlook`, `outlook_calendar`, `teams`, `onenote` et l'annuaire `entra` (licences, comptes, groupes,
> approuvé par un administrateur depuis sa seule carte : `ADMIN_ONLY_SERVICES`) les suivants,
> chacun né avec ses outils (une carte sans outil se présenterait comme un connecteur
> sans en avoir les effets) — flux, lien, indice et identités se DÉRIVENT du registre
> (`credential_of="microsoft"`). Un service peut avoir un PALIER ADMIN que nulle carte
> ne demande (`SERVICE_ADMIN_TIER` : Teams, lire les messages d'un canal) : vérifié à
> l'usage, dit par l'indice de la fiche, accordé par le lien d'approbation ; ou un palier
> À LA DEMANDE (`SERVICE_ON_DEMAND_TIER` : Outlook, lire une boîte partagée ou déléguée),
> même mécanique mais que la fiche tait — seul le refus de la lecture le dit. Entra cumule les consentements d'un compte : un seul refresh token,
> `meta.scopes` = l'union normalisée, relue à chaque renouvellement (`.default`).
> Le coffre et les coordonnées d'application posés sous `sharepoint` sont COPIÉS au
> démarrage (`copier_depuis_sharepoint`, idempotent par marque `copied_to`) : la base est
> partagée, le code servi d'avant lit encore `sharepoint` ; retirer ces lignes est un
> lot ultérieur. Détail : `connectors/docs/microsoft.md`, docstring d'`auth/microsoft.py`.
>
> La normalisation vit dans **`walk_cascade`** — le seam que traversent la résolution,
> le miroir de mode et le statut. La refaire ailleurs, c'est rouvrir la divergence du
> 2026-07-07. Détail : `docs/unipile.md` §Le split.

---

## Couche 1 — Disponibilité (le connecteur est-il exposé ?)

- **Master switch** : `connector_activation` ligne `org_id IS NULL` → activé/désactivé pour
  toute la plateforme. Deny-by-default.
- **Override par org** : `connector_activation` ligne `org_id=<X>` → force on/off pour cette
  org (sinon hérite du master).
- **`availability`** (registre `providers/`, déclaré dans `providers/<nom>.py`) : `self_serve` (l'user l'installe lui-même, BYO
  possible) | `platform_granted` (deny-by-default, débloqué par un **grant de namespace** admin).
- Appliqué à la **visibilité par session** (middleware, fail-open) + au catalogue `/api/connectors`,
  et **à l'appel** (`connectors/activation_gate.py`, fail-closed) : direct comme par `oto_call`,
  un outil d'un connecteur coupé pour l'org — ou l'équipe — sous laquelle l'appel résout est
  refusé `connector_disabled`, cran et geste de réouverture nommés (#1064).
- **Et au démarrage d'une connexion** (`activation_gate.exiger_connectable`, même lecture de la
  coupure) : un connecteur coupé n'ouvre ni consentement ni session, refus `connector_disabled`
  avant toute URL ou écriture. Points fermés : le flux commun (`connectors/flow.start`, donc
  `POST /api/me/connectors/{name}/connect` pour tous les flux déclarés), `auth/google.build_auth_url`
  (le compte, chaque service, et `GET /api/google/oauth/start`), le connecteur CIBLE du
  départ Zoho (`zoho_connect.start_for`), le canal de `unipile_connect.hosted_auth_url` (trois chemins) et la Live View
  (`.../session/start`). Une clé BYOK posée sur un connecteur coupé n'ouvre aucun consentement :
  elle reste posable, et la garde d'appel la rend inerte.
- Surfaces : `/platform/connectors` (master + clé plateforme, super_admin) ; `/org/connectors`
  (override org).
- **Plus de restriction « vers le bas » (retirée le 24/09/2026, ADR 0053 D1).** Réserver un
  connecteur à une partie des membres d'une org ou d'une équipe (ex-RBAC ADR 0025 / 0012 B2,
  table `connector_acl`, outil `oto_connector_access`, routes `/api/{orgs,groups}/{id}/connectors/…/access`)
  n'existe plus. **Restreindre, c'est placer la clé au bon niveau** : une clé perso ne se résout
  que pour son porteur, une clé d'équipe que pour les membres de l'équipe, une clé d'org pour
  toute l'org. La table `connector_acl` n'est plus lue ; elle part par la révision
  `0053_connector_acl_retiree`, qui exige d'abord son export attesté (oto-backend#1169,
  `docs/connector-vault.md` §« Retirer connector_acl »).
- **Clé perso interdite, par connecteur et par org (13/10/2026, oto-backend#1239).** Un admin
  d'org déclare « pour `<connecteur>`, pas de clé perso dans cette org »
  (`PUT /api/orgs/{id}/connectors/{name}/personal-key-policy` `{forbidden}`, lu par
  `GET /api/orgs/{id}/connectors/personal-key-policy`, capacités
  `connectors.personal_key_policy.{set_org,org_list}`, `ORG_ADMIN_OF`). Ce n'est PAS la
  restriction par membre ci-dessus : personne n'est nommé, la politique retire le **palier
  membre** de la cascade pour toute l'org. Restent résolues les clés partagées : équipe du
  membre, org, tenant, clé incluse (clé plateforme accordée). Effets :
  - **à l'appel** : le walker et la chaîne sautent la clé perso (y compris l'instance
    perso cross-org), lue à sa source (`connectors/cle_perso.interdite`) seulement quand une
    clé perso existe ; quand plus rien ne sert, la résolution lève `personal_key_forbidden`
    (`ClePersoInterdite`) — le refus nomme l'org et la politique, et renvoie vers un admin
    de l'org, jamais « aucune clé ». Une instance perso désignée (`_instance=`, binding de
    projet) est refusée de même ;
  - **à la connexion** : `activation_gate.exiger_connectable(…, perso=True)` refuse
    `personal_key_forbidden` avant tout consentement (flux communs : `perso` sauf
    `scope` org|group ; Google selon son `scope` ; Live View au `finalize` perso) ; la pose
    d'une clé perso (`me.credential.set`) refuse 403 `personal_key_forbidden` ;
  - **l'activation ne bouge pas** : le connecteur reste exposé ; c'est la résolution qui
    refuse.
  Stockage : une ligne `connector_settings` (scope `org`, clé `personal_key`, valeur
  `forbidden`, connecteur = PORTEUR du credential) — aucune migration. Lue à la demande
  (clé primaire), pas d'instantané : une politique posée vaut sur toutes les couleurs dès
  l'appel suivant. **Réserver un connecteur à une équipe** = cette politique + la clé posée
  sur l'équipe (ou la clé incluse accordée à l'équipe).
- **La clé incluse s'accorde à une ÉQUIPE (13/10/2026, oto-backend#1239).** Le scope `group`
  entre `user` et `org` — tranché par Alexis, que `grants_chain.grantee_scopes` réservait à
  l'ADR : `user:<sub>` > `group:<gid>` > `org:<id>`, dans la chaîne (arêtes `grants`) et en
  miroir dans l'ancien chemin (`access.platform_grant._platform_grantee_scope`,
  `share_down` / `rate_limit_by` / `share_denied`). Le grain est celui de l'org : l'équipe
  ACTIVE, et seulement si l'appelant en est membre dans l'org active
  (`grants_chain.active_group`) — un axe `_group=` lisible sans appartenance n'ouvre rien.
  La révocation prime toujours sur tout accord, quel que soit le grain. Pose : super admin
  (`POST/DELETE /api/admin/groups/{id}/grants/{provider}`, capacités
  `platform.group.{grant_key,revoke_key}`, `oto_admin_key_grant scope=group`). **Pas d'arête
  tenant→équipe** : la convention du 08/10/2026 gèle le tenant (`docs/tenants.md`) ; sur une
  instance dédiée, c'est l'opérateur de l'instance qui pose la clé incluse sur l'équipe.

## Couche 2 — Authentification (quelle clé ?)

`access.resolve_api_key(provider)` — cascade, **la plus spécifique gagne** :

```
clé MEMBRE (BYO, scopée (sub, org))  >  secret groupe  >  secret org  >  clé de TENANT  >  clé PLATEFORME (partagée)
```

> **L'étage TENANT existe depuis le 2026-08-29 (L-clés PR 1, blueprint ADR 0052).** Une clé
> posée sur un tenant (coffre `entity_type='tenant'`, `entity_id` = son slug) sert à
> **toutes les orgs de ce tenant qui n'en ont pas de plus proche** — membre, équipe, org —
> et prime sur la clé plateforme. Trois règles, toutes tenues par le walker et rien d'autre :
> - **le tenant se lit sur le sub qualifié de l'APPELANT** (`tenant_vault.rung_tenant`),
>   jamais sur le rattachement de l'org (lot L1 : aucun chemin de résolution n'en dépend).
>   Conséquence : l'endpoint MCP anonyme (pas de sub) n'a pas cet étage ;
> - **un sub nu relève du tenant `oto`, qui n'a PAS de clé de tenant** : ses clés partagées
>   SONT les instances plateforme (avec leurs grants). Refusé à la pose ET jamais sondé à la
>   lecture — les deux d'un même geste, sinon une ligne acceptée que personne ne lit (#409).
>   Mesurable : pour 99 % du trafic, le barreau ne coûte aucune lecture ;
> - **même gate que l'équipe et l'org** (`ORG_SHAREABLE_PROVIDERS`) : c'est une clé partagée.
>   Et c'est le **BYO du tenant** (`BYO_MODES`) : l'option couche 3 est levée par
>   construction, comme pour une clé d'org.
>
> La chaîne 0053 de la fenêtre L7 calcule le même étage (`chain_shadow`) — sinon chaque clé
> tenant servie compterait une divergence `inconnu`.
>
> **Depuis la PR 2 (2026-08-29)**, l'étage porte l'**arête tenant→org** de 0053 : trois états
> (MUETTE = la clé sert, comme en PR 1 ; ACCORDE = budget par org, partagé — R10 ; REFUSE =
> le barreau est sauté, l'org retombe sur la plateforme), lus par le walker ET la chaîne à la
> même source (`grants_chain.tenant_rung`). L'anonyme n'obtient l'étage que par une arête
> vivante. Le rôle « admin de tenant » (`TENANT_ADMIN_OF`, sur le sub qualifié) pose la clé
> et les arêtes par la face REST. `oto_instance op=list` rend la clé au niveau `tenant`.
> Surface et pièges : `docs/tenants.md`.

> **Scope membre (ADR 0033).** Il n'y a **plus de clé « perso » org-agnostique** : la clé
> BYO d'un membre est keyée **(sub, org de contexte)** — coffre `entity_type='member'`,
> `entity_id="{org}:{sub}"`. Posée dans l'org A, elle ne résout PAS depuis l'org B (avant,
> elle suivait l'user partout et écrasait même la clé d'org). Vaut pour les clés API
> keyed/fields, les sessions browser (Contexts Browserbase), les comptes **Google**
> (l'org du start OAuth voyage dans le state) et les bindings **unipile**
> (`unipile_accounts` PK `(sub, org_id, provider)`). Les **mounts oauth fédérés**
> (atlassian/folkmcp) en étaient la dernière exception — ils restaient `entity_type='user'`
> jusqu'au **2026-09-09**, où ils sont partis avec la fédération MCP elle-même (**ADR 0069**).
> ⚠️ **Plus aucun connecteur n'ÉCRIT à ce scope ; le scope, lui, existe toujours en base** —
> des lignes `("user", sub)` y dorment, seuls leurs écrivains ont disparu.

Deux notions à ne **pas** confondre :
- **BYO** (*bring your own*) : l'entité **pose SA propre clé**, stockée chiffrée dans
  `connector_credentials` (`entity_type` member|group|org). Possible aux **3 niveaux**.
- **Partage de la clé PLATEFORME** : Otomata détient **une** clé (`platform_keys`), et on
  **prête son usage** (métré, **jamais révélée/copiée**) via un **grant**. ⚠️ Aujourd'hui le
  grant de clé plateforme est **per-USER uniquement** (`user_grants`, `access.get_active_grant`).
  **Pas** de partage de clé plateforme au niveau org (trou connu — cf. §Trous).
- `auth_modes` du registre déclare ce qui est permis : `byo_user`, `byo_org`, `platform`.
- Gate de défense : le chemin clé-plateforme n'est valide que si `platform ∈ auth_modes`.

Surfaces : fiche user `/platform/users/<sub>` carte « connector access » → **« grant key »**
(prête la clé plateforme à CET user, métré) ; `/account` (l'user pose sa BYO).

**Attribution côté système tiers (BYO partagé groupe/org).** Un secret **partagé** (byo_org)
= **une seule identité** côté tiers : c'est **oto** qui agit sous le **propriétaire du credential**
(compte de service), pas le membre qui déclenche l'action. Sans effet en **lecture** ; en
**écriture**, l'audit « créé par » est le compte de service, pas l'utilisateur. Mitigation quand
le tiers sépare audit et assignation : poser explicitement le champ **owner** par enregistrement
(map *user oto → user tiers*) — ex. **Zoho CRM** `Owner` (le lead **appartient** au bon
commercial, seul « Created By » reste le compte de service). Attribution **native par personne**
⇒ il faut du **per-user** (BYO user, ou credential OAuth per-user — google, zoho, salesforce), pas un secret
partagé. (Noté 2026-06-24 — pertinent pour l'automatisation d'écriture Zoho (CRM client).)

### Niveau d'accès d'un connecteur OAuth — ce que l'hôte laisse faire (14/10/2026)

Conception validée : dépôt `connectors`, `docs/conception/niveaux-d-acces.md`. Un connecteur
à consentement OAuth peut déclarer des **niveaux nommés** (`full` obligatoire, ici `read`),
chacun avec les scopes que son consentement demande ; une `scope_implies` (une donnée du
fournisseur, jamais une règle devinée) ; et, pour chaque outil — ou chaque `op` d'un outil
multiplexé — les scopes qu'il **exige**. Un outil ou une op est **couvert** par un niveau
si chacun de ses scopes est dans la fermeture des scopes du niveau par `scope_implies`.

- **Déclaration** : `ACCESS_LEVELS` dans `providers/<nom>.py` (donnée pure, agrégée par
  `providers._ACCESS_LEVELS_BY_CONNECTOR`), validée et lue par `connectors/access_levels.py`.
  Premiers déclarants : `zoho` (`read` = `ZohoCRM.modules.READ` + `ZohoCRM.settings.modules.READ`,
  `ZohoCRM.modules.ALL` implique les quatre verbes) et `zohodesk` (`read` =
  `Desk.articles.READ` + `Desk.search.READ`). `zohosign`, le 4ᵉ connecteur Zoho (signature
  électronique), naît avec les siens : `read` = `ZohoSign.documents.READ` +
  `ZohoSign.templates.READ` (les six lectures de l'outil `zohosign`) ; `full` = les mêmes +
  `ZohoSign.documents.CREATE` (envoi depuis un modèle) + `ZohoSign.documents.UPDATE`
  (relance, rappel) — les trois ops de `zohosign_act`. Ni `ALL` ni `DELETE`, `scope_implies`
  vide : la doc Zoho classe ses scopes par groupe sans dire lequel ouvre quel endpoint, la
  table est la lecture du client (`oto.tools.zohosign.client._SCOPE_BY_CALL`).
  `zohoanalytics` n'en déclare pas.
  `auth/zoho.SCOPES` **dérive** de `full` (source unique). Le consentement y ajoute les
  scopes de **vérification** de l'organisation consentie (`auth/zoho.VERIFICATION_SCOPES` :
  `ZohoCRM.org.READ` au CRM, `Desk.basic.READ` à Desk, aucun à Zoho Sign, qui ne documente
  aucune lecture d'organisation : `auth/zoho.ORG_UNREADABLE`, une app qui nomme un
  `zoho_org_id` y est refusée, sans quoi le consentement passe avec l'avertissement
  `zoho_org_unverifiable`, les autres connecteurs avec `zoho_org_unverified`) — HORS des niveaux, qui disent quels
  outils sont servis ; la liste exacte demandée est figée par
  `test_les_scopes_du_consentement_sont_figes`. Cliquets :
  `tests/connectors/test_access_levels.py` (`full` == le consentement d'avant, à l'octet) et
  `tests/connectors/test_access_levels_declares.py` (tout outil SERVI d'un connecteur à
  niveaux a sa déclaration, ses ops sont celles du schéma servi — population tirée du montage).
- **`full` ne filtre rien** : visibilité, schéma servi, garde et consentement y sont
  exactement ceux d'un connecteur sans niveaux.
- **Réglage** : `connector_settings`, clé `access_level`, scope `org` puis `group` (le
  porteur du credential en `connector`), lu **à l'appel** — pas l'instantané de cardinalité.
  Résolution : l'équipe active si elle a une valeur, sinon l'org, sinon `full`. Monotone
  (ADR 0012) : une équipe restreint, n'élargit jamais (`docs/groups-and-roles.md`). Une valeur
  en base qui n'est pas un niveau déclaré **lève**. ⚠️ Un **service** qui emprunte un compte
  (`credential_of`, les services Google) range son niveau sous **son propre nom**, pas sous
  le porteur : le niveau gouverne CE service (`access_levels.setting_connector`).
- **Interrupteur d'instance** (`instance_gates`, niveau → nom d'un interrupteur de
  `access_levels.INSTANCE_GATES`) : un niveau qui change le produit pour toutes les orgs
  (un scope d'écriture à déclarer au fournisseur) est **fermé** tant que l'instance ne
  l'allume pas. Fermé, le poser est refusé (409 `access_level_off_on_instance`) et une
  valeur posée s'applique comme le niveau par défaut (source `instance`) — visibilité,
  garde et consentement lisent le niveau rabattu. Premier déclarant : `search_console`
  (connexion Google), `read` par défaut (`webmasters.readonly`, le consentement d'avant),
  `full` = `webmasters` (implique la lecture), derrière `GOOGLE_SEARCH_CONSOLE_WRITE` ; un
  compte qui détient l'un ou l'autre scope couvre les lectures (`auth/google.SCOPE_IMPLIES`),
  seul `webmasters` couvre `search_console_act`, et le niveau voyage signé dans le state
  Google (`l`) pour borner un compte partagé au retour.
- **Application** (seulement sous un niveau ≠ `full`) : couche `access_level` de la visibilité
  (`docs/tool-visibility.md`), ops non couvertes retirées de l'enum `op` servi, garde d'appel
  fail-closed `access_level_denied` aux deux sites (middleware de contexte, `oto_call`) —
  `connectors/access_level_gate.py`.
- ⚠️ **La garde juge aussi le contexte qui POSSÈDE la clé servie**, pas seulement l'org et
  l'équipe de l'appel : l'équipe propriétaire prêtée par l'héritage d'un projet partagé
  (`groupe_herite`), l'instance épinglée par `_instance=` ou liée par le projet (équipe →
  son niveau sous son org ; org ou membre → l'org). Chacun doit couvrir l'appel. Sans cela,
  la clé d'une équipe restreinte s'atteignait depuis un contexte jugé `full`.
- **Consentement** : les scopes du niveau en vigueur pour l'org et l'équipe du contexte,
  niveau et équipe signés dans le state, rejoués au retour ; le credential garde en meta le
  niveau (`access_level`) et le `scope` que Zoho dit avoir accordé
  (`docs/connector-vault.md` §Application ≠ jeton).
- ⚠️ **Le niveau est une politique, pas une propriété du jeton** : un ancien jeton `full`
  n'écrit pas sous `read` ; à l'inverse, élargir le niveau n'élargit pas un jeton obtenu
  pour `read` — il faut un nouveau consentement.
- ⚠️ Le `full` du Desk n'accorde **aucun** scope d'écriture (consentement historique) :
  `zohodesk_create_ticket`, `zohodesk_update_ticket` et `zohodesk_create_contact` ne sont
  couverts par aucun niveau. Servis à `full` (rien n'y est filtré), refusés par Zoho comme
  avant ; nommés par le cliquet plutôt que tus.

## Couche 3 — Option de connecteur (unipile, linkedin hébergé)

Certains connecteurs (messagerie hébergée) sont **gatés par une option** : ils consomment des
sièges sur la clé plateforme Otomata — l'accès s'ouvre donc par l'**offre** ou par un **geste
d'admin**.

**Deux seams, deux questions distinctes — ne pas les confondre :**

**`access.has_option(sub, option)`** — « l'option est-elle ACCORDÉE ? ». Pour une option
**payante** (`unipile`), une seule règle (**ADR 0070 §7**) : un droit déclaré **vivant**,
`access.has_right(sub, org, option)`, lu dans `org_entitlements` — celui de l'org active ou
une ligne posée sur la personne (dans l'org ou partout), quelle que soit sa source
(abonnement, don, partenaire, essai). Le cœur ne sait pas qui paie : c'est le
service de facturation, oto-commerce, qui écrit ces lignes, avec leur échéance, par l'API de
service — le cœur n'en pose aucune depuis la coupure (#1097, cf. `droits-declares.md`). Une
clé du catalogue ne se lit jamais dans `option_comps` : `has_option` lève si on le lui
demande hors de la branche payante.
⚠️ **La marque de compte (`option_comps`) n'ouvre pas d'option payante** (depuis le lot 2
de #806) : seule une ligne de droit déclaré le fait. `user_has_option` ne sert plus
qu'aux options non payantes (`beta`, un drapeau de population), que `has_option` lit
sur le compte ou l'org.

**`access.option_open(sub, connector)`** — « l'option est-elle LEVÉE pour cet appel ? », donc
`has_option` **∪ BYO** (clé propre user/groupe/org). C'est le seam que lisent le statut de la
carte connecteur (`connectors_selection.option_ok`) ET le gate « connecter » (`status_for.
subscribed`) : les faire diverger a déjà produit une carte « clé d'org » + « Bloqué »
incohérente (corrigé 2026-07-07). **Un nouveau chemin appelle `option_open`**, pas les sources.

> ⚠️ **Le BYO lève la couche 3 par CONSTRUCTION, pas par faveur** : l'entité gère sa propre
> instance chez le fournisseur, il n'y a donc aucun siège plateforme à protéger. C'est la
> raison, et elle explique pourquoi le gate ne se contourne pas autrement.

> ⚠️ **Ce doc a affirmé le contraire jusqu'au 13/08/2026** (« plus de paiement — le modèle
> billing/Stripe a été retiré, la gouvernance de l'option est purement admin »). C'était vrai
> à l'écriture, faux depuis l'**ADR 0043** (abonnement par org, PSP Mollie, LIVE prod le
> 03/08/2026) : l'abonnement est redevenu une source de `has_option`, et la carte canonique
> disait encore qu'il n'en existait qu'une. Un lecteur qui s'y fiait concluait qu'un client
> abonné devait quand même recevoir un comp.

Surfaces : bouton **« accorder l'option »** (super_admin) sur la fiche **org** (`option_comps`
org, recopié en droit `offered` avec son échéance) ; l'abonnement pose les droits de son plan
(source `subscription`). Le don sur la fiche **user** est encore posable, mais n'ouvre plus
l'option payante.

**Le droit est relu à CHAQUE usage de la clé plateforme** (lot 3 de #806) : au palier
plateforme de `resolve._resolve_credential_impl` et de l'endpoint anonyme, quand
`check_usage` est vrai, un connecteur qui exige une option payante refuse si l'org ne porte
pas le droit vivant (`quotas.exiger_option_payante` ; pour le bénéficiaire d'un projet
partagé à qui rien n'est prêté, aucune org ne le couvre, #480) — le refus nomme la cause,
sans repli.
Une clé propre (BYO) reste servie ; configurer une connexion (`check_usage=False`) ne
change pas. Avant ce lot, l'option ne gardait que l'ENTRÉE : un siège déjà connecté
continuait de fonctionner après la fin de l'abonnement.

---

## Lire les trois couches ENSEMBLE — `ready`, et pourquoi il a fallu l'inventer

⚠️ **`state` ne dit PAS si le connecteur marche.** Ajouté le 28/08/2026 après les
signaux #476, #504, #574 et #452 — quatre formes d'un même défaut : *une surface
publie UNE couche en laissant croire qu'elle répond pour les trois*.

Le cas fondateur (**#476**, 16/08) : la carte rendait `state:"active"` +
`recommended:true`, `oto_instance(op="verify")` répondait `ok:true` — et rien ne
pouvait partir, aucun canal hébergé n'était lié. **Trois lectures vertes, capacité
absente.** L'opérateur a lu « active » comme « connecté », ce qui est la lecture
naturelle, et a cherché **cinq jours** au mauvais endroit. Chaque surface disait vrai
séparément :

| surface | ce qu'elle SAIT | ce qu'on lui faisait dire |
|---|---|---|
| `state` (`connectors.me`) | le membre l'a installé dans sa boîte à outils | « il est connecté » |
| `oto_instance op=verify` | la clé résolue répond | « tout est bon » |
| `oto_identity op=list` | les comptes liés | (vide, sans dire pourquoi — #504) |

**Le seam qui les lit ensemble : `oto_mcp/connectors/readiness.py`** (`diagnose`), qui
rend la **PREMIÈRE** couche manquante dans l'ordre `option (3) → clé (2) → quota →
clé REJETÉE par l'amont → étape restante` — plus le geste, relayé tel quel depuis
`status_hints`. ⚠️ Un connecteur **sans credential** (`secret_kind="none"`, hors
`providers.CREDENTIAL_PROVIDERS` : `droit`, `web`, `culture`, `foncier`…) n'a **pas de
couche 2** : la marche de clé est sautée (`mode = None`), sinon elle rend `forbidden`
par construction et la carte envoie poser une clé qui n'existe pas (oto#173). Deux surfaces le consomment, et **une troisième formulation est
interdite** : c'est ce qui avait déjà fait diverger `option_ok` et
`status_for.subscribed` (corrigé le 07/07/2026).

- **carte connecteur** → `ready` / `not_ready` / `next_step`, sur une lecture **ciblée**
  (`op='list', name=…`). Sur le catalogue entier : `readiness:"not_computed"` + le geste
  pour l'obtenir. Ce n'est pas de la pudeur — **mesuré sur la prod le 28/08 : 1 993 ms
  pour 90 connecteurs** (≈22 ms l'unité, une marche de cascade chacun), sur un serveur
  MONO-LOOP ; un connecteur seul coûte ~244 ms. La règle qui en sort vaut au-delà d'ici :
  **dire « je n'ai pas calculé » coûte moins cher que rassurer à tort.**
- **liste d'identités** → `reason` + `next_step` sur `identities: []` (#504).

### `credential_rejected` — la clé est là, le fournisseur n'en veut pas (#541, 03/09/2026)

Cinquième forme du même défaut. La clé `linear` d'une org était **refusée par Linear**
sur l'appel le plus simple (`AUTHENTICATION_ERROR`) — invalide ou révoquée. Le verdict
EXISTAIT en base : `oto_instance op=verify` l'y écrit depuis toujours
(`connector_credentials.meta.health_ko` + `health_reason`). Il n'avait simplement
**aucun lecteur du côté où l'on regarde** : son seul consommateur, `access.status_for`,
ne lit que les clés de palier **MEMBRE**, donc jamais celle d'un connecteur `byo_org`
only. `ready` répondait `true` sur une clé morte, et le porteur n'apprenait le refus
qu'au premier appel, sous la forme du **message brut du fournisseur**.

Trois pièces, et il fallait les trois :

1. **Le lire** — `access.credential_rejection_for` remarche la cascade et lit la santé
   de la ligne qui résoudrait *vraiment* (une clé perso saine ne doit pas masquer le
   rejet d'une clé d'org, ni l'inverse). ⚠️ **C'est une SECONDE marche** (~22 ms) :
   assumée plutôt que de faire rendre deux choses à `credential_mode_for`, dont le
   contrôle de quota plateforme ne se recopie pas.
2. **L'écrire là où il tombe** — la cible de santé de `op=verify` ne valait que pour le
   palier membre : un `level="auto"` qui résolvait une clé d'ORG n'écrivait **rien**.
   Elle vaut désormais pour la ligne réellement testée (compte compris), **sauf** les
   paliers `tenant` et `platform` : le hoquet réseau d'un seul membre n'a pas à peindre
   en rouge une clé partagée par des orgs entières.
3. **Nommer le refus à l'appel** — `tools/linear.py` portait une branche 401/403 qui
   nommait exactement ce cas, **inatteignable** : Linear répond son refus d'auth dans un
   `errors[]` GraphQL sous **HTTP 200**, donc `LinearGraphQLError` est levée avant tout
   `raise_for_upstream`. Leçon transférable : *une branche d'erreur gardée sur le statut
   HTTP ne voit pas un fournisseur GraphQL* — le code est dans le corps.

Le constat se **lève** en rejouant `op=verify` (un succès écrit `health_ko: false`) ou
en reposant la clé (une repose réécrit `meta`). C'est dit dans le `next_step`, parce
qu'un état qui ne sait pas s'effacer devient un faux positif permanent.

#### Crédits épuisés, vus à l'APPEL (`quota_exhausted`, 25/09/2026)

La sonde classait déjà un 402 en `no_quota`, mais personne ne la rejoue avant de
travailler : un agent tombait sur « crédits épuisés » en plein travail (theirstack,
AI Ark…), recevait `invalid_input` (« corrige ton appel »), et la carte restait verte —
13 signaux avant ce lot. Désormais :

- **la taxonomie** (`error_taxonomy.classify`, cran 0) classe tout **402** amont en
  `quota_exhausted`, non rejouable, **même sous la `McpError` curée** qu'un outil lève
  dans son `except` (son message est gardé ; le code dit la catégorie) ;
- **l'enveloppe** (`ErrorEnvelopeMiddleware`, et `oto_call` qui court-circuite la
  chaîne) marque alors la ligne du coffre **qui a servi l'appel** — le relevé porte
  `credential_row`, posé par le résolveur unique — avec `meta.health_verdict =
  "no_quota"` (`connectors.health.suivre_appel`). Garde de portée inchangée : une clé
  **plateforme ou tenant n'est jamais marquée** (l'agent reçoit quand même
  `quota_exhausted`) ;
- **le premier appel réussi** sur cette clé lève la marque : une seule écriture
  conditionnelle (`credentials_store.clear_call_health`) par clé et par process,
  hors de la boucle — jamais une marque de la SONDE (son `unauthorized` ne se lève qu'à
  la sonde ou à la repose) ;
- **la carte** (`readiness`) lit le verdict : « à sec, recharge chez le fournisseur »
  plutôt que « repose la clé » (`credential_health` préfixe la raison par
  `NO_QUOTA_REASON_PREFIX`) ; la sonde `op=verify` persiste aussi son verdict classé.

Un 403 n'est **pas** lu comme un solde vide : c'est un rejet de clé, sauf chez un
fournisseur qui le déclarerait (aucun à ce jour). Limite connue : AI Ark refuse par
point d'accès, une clé peut donc être marquée « à sec » alors qu'un autre point d'accès
répond encore.

#### Écriture dont la réponse est perdue

Un délai, une coupure ou un 5xx ne dit pas que rien n'a été fait. La règle est unique
(`lost_answer.py`) ; la taxonomie en tire deux textes selon le geste
(`error_taxonomy.for_a_write`, posé par `error_envelope.selon_le_geste`, appel direct et
cible d'`oto_call`) :

- **lecture** : « retry in a moment », réessayable ;
- **écriture** : même `code`, `retryable: false`, « The action MAY have been done: check
  before calling again. ». Le geste vient de `tools/effets.py` (`ecrit`) ; un outil ou une
  `op` sans effet déclaré est une écriture ;
- **refus sûrs** (4xx sauf 408, 429, connexion jamais ouverte) : inchangés ;
- un outil qui sait que recommencer est sans dommage (une valeur posée, un fichier
  remplacé, une lecture faite avant d'écrire) le déclare par
  `with lost_answer.retry_is_safe():` et garde « retry » ;
- un message que l'outil rédige lui-même (`McpError`) est servi tel quel : c'est à lui de
  dire le doute (`email_send`, `_microsoft_graph.run_write`).

#### Clé refusée, vue à l'APPEL (07/10/2026)

Même chemin pour une clé que l'amont **refuse** : sans lui, seule la sonde la peignait
en rouge, et l'alerte des clés en panne (`maintenance alertes-credential`, qui lit cette
marque) restait aveugle sur une clé morte qu'un agent programmé heurtait chaque heure.

- `error_taxonomy.credential_rejected_in_chain` : un **401** n'importe où dans la chaîne,
  y compris sous la `McpError` curée — ou le verdict que le connecteur DÉCLARE sur son
  exception (`credential_rejected: bool`, même couture que `retryable`, et il l'emporte) ;
- l'enveloppe et `oto_call` marquent alors la clé servie `unauthorized`, avec
  `meta.health_source = "call"` (même garde de portée : ni plateforme ni tenant) ;
- le premier appel réussi la lève (`clear_call_health`) ; une marque de la sonde, sans
  source d'appel, reste — la sonde teste ce que l'appel ne teste pas, un scope manquant
  par exemple ;
- **un 403 seul ne marque pas** : c'est aussi souvent une ressource que la clé ne peut
  pas lire, ou la limite de débit d'un fournisseur (Hunter). Un connecteur dont le 403
  veut dire « clé morte » le déclare sur son exception.

#### Les scopes, mesurés par la sonde (`auth+scopes`, 09/10/2026)

Troisième couverture de sonde, après `auth` et `auth+quota` (`connectors/verify.py`) :
la clé s'authentifie, **et** on sait, famille par famille, ce qu'elle a le droit de lire.
Née sur HubSpot, qui accorde ses scopes objet par objet : un portail sans le scope
tickets s'affichait sain, et le manque n'apparaissait qu'au 403 d'un agent en pleine
tâche.

- **Une mesure, jamais le verdict.** Les scopes sortent dans `scopes` (clé de mesure,
  comme `quota` et `identity`) : `granted` | `missing` | `unknown` par famille, les scopes
  à ajouter, et un résumé (`connected, tickets scope missing`). Une famille manquante
  laisse `ok:true` — la clé marche pour le reste (troisième règle d'oto#69), et la
  carte ne passe pas au rouge pour autant.
- **Lu sur le jeton quand le fournisseur le dit** (HubSpot :
  `POST /oauth/v2/private-apps/get/access-token-info`), sinon **une lecture minimale par
  famille** (`limit=1`), où seul le `MISSING_SCOPES` du fournisseur vaut `missing` — un
  autre 403 vaut `unknown`. Sans effet de bord, et **bornée à son propre niveau** : 8 s
  par requête, 20 s en tout, sans la reprise sur 429 du client ; ce qui n'a pas été
  atteint dit `unknown`.
- **Le refus à l'appel nomme le scope.** Il le prend dans le corps du fournisseur quand il
  y est (`requiredGranularScopes`), sinon dans la table de référence du connecteur, et
  dit laquelle des deux sources a parlé (`scopes_source`).

**Des faits structurés sur un refus : `oto_detail`.** L'enveloppe réécrit toute erreur et
ne gardait que le message. Un outil peut désormais poser un dict `oto_detail` sur son
exception ; l'enveloppe le relaie tel quel en `data.oto.detail` (HubSpot : `scope_to_add`,
`accepted_scopes`, `object_id`…). Attribut **dédié**, posé exprès : jamais le `data`
d'une `McpError` quelconque, jamais rien du corps amont.

**Un fournisseur qui dit « à sec » autrement qu'en 402** se traduit DANS son module, vers
une exception qui porte `status_code = 402` : la taxonomie et la sonde font le reste, sans
chemin parallèle. C'est le cas de **Serper**, qui répond `400 « Not enough credits »`
(`tools/serper.py`, `a_sec` / `SerperASec` ; tout autre 400 reste une entrée invalide).
`web_read`, dont le cran serper n'est qu'un cran, le **saute** en le disant et marque la
clé lui-même (`connectors.health.marquer_quota_epuise`), puis retire `credential_row` du
relevé : un `web_read` réussi par un autre cran ne doit pas effacer la marque.

Le refus « aucune clé » ne propose le **prêt d'une clé plateforme** que si oto en détient
une pour ce connecteur (`access.resolve._poser_ou_accorder`) — et dit qu'il relève des
admins d'oto, pas de ceux de l'org. Pour les connecteurs de
`credentials_store.OUVERTURE_IGNOREE`, le refus ne le propose jamais : il dit seulement de poser
sa propre clé (le diagnostic de la fiche, `connectors.readiness`, de même).

⚠️ **`ready` n'inclut PAS l'état de sélection** (`not_selected` / `paused`), et c'est
volontaire : un connecteur non sélectionné reste **appelable par `oto_call`** (dispatch
universel, ADR 0036). La sélection gouverne la **visibilité** des outils, jamais
l'aptitude — les mélanger recréerait la confusion de #476 sous un autre nom.

> Le coût de cette confusion, re-mesuré le **08/09/2026** (org 249, signal 800) : une
> procédure lisait `state` comme un verdict de capacité et a traité Slack comme bloqué
> **quatorze jours** — alors que la même procédure prescrivait `oto_call`, qui
> contourne la sélection par construction. `state: not_selected` + `ready: true` +
> `oto_call` qui passe est l'état NORMAL, et c'est celui qui a été lu comme une panne.

### `credential` — « une clé ou un compte existe », sur TOUT le catalogue (#1112)

`ready` ne se calcule que sur une lecture ciblée ; or c'est sur le **catalogue** que
l'agent conclut. Deux agents ont dit « ton LinkedIn n'est pas connecté » en lisant
`state: not_selected`, sans appeler l'outil de statut, alors que le compte était lié et
vivant. Trois axes, désormais servis séparément sur chaque ligne d'`oto_connector op=list`
et sur chaque groupe d'`oto_list_my_tools` :

- **sélectionné** — `state` (visibilité des outils, rien d'autre) ;
- **credential disponible** — `credential: {status: connected|pending_step, level,
  nature, next_step}`, présent dès qu'une clé ou un compte résout à un palier de la
  cascade, **même `not_selected`** ; absent = rien ne résout. Source unique :
  `connectors/credential_presence.py`, adossé au snapshot `access.status_for` que
  `/api/me` sert déjà (sonde préchargée) — les deux surfaces agent l'appellent, aucune ne
  re-dérive. L'enveloppe dit toujours `credentials: computed|unavailable` ;
- **vérifié vivant** — jamais calculé par le catalogue : `credential.next_step` nomme
  l'outil qui le vérifie, déclaré par le connecteur (`status_hints.register_verify_step`
  — `linkedin_unipile_account op=status`), sinon la sonde `oto_instance op=verify`.

`name=` accepte aussi un libellé ou un namespace d'outils (« linkedin » rend
`linkedin_unipile` et `aiark`, tous deux) et refuse un nom inconnu en **proposant** les noms
proches, lus au registre `providers/` (aucun alias persisté, cf. #905). Les gestes
(`select`/`pause`/`unselect`) gardent le nom exact.

### Une couche que rien ne regardait : QUI la clé authentifie

Les trois couches disent si un appel **partirait**. Aucune ne dit **au nom de qui**. Une
clé remplacée par celle d'une **autre application du même fournisseur** authentifie
parfaitement : le coffre voit une clé saine, `ready` reste vrai, `verify` répond `ok` —
et tout ce que l'application précédente avait acquis est perdu, parce que ça
appartenait à l'app, pas à la clé.

Vécu sur l'org 196 (signaux **802** et **814**, 3→8/09/2026) : le credential Slack
reposé le 07/09 appartenait à une app créée la veille. Les quatre canaux clients
**privés** sont devenus illisibles — `not_in_channel`, le **même code** qu'un canal
jamais rejoint, donc indistinguable d'un problème de droits — et le seul remède
disponible sur un canal public, re-rejoindre, écrivait « a rejoint le canal » **six
fois par jour dans le canal d'un client**. Un canal privé, lui, ne se rejoint par
aucune API : il faut qu'un humain tape `/invite`.

Ce qui manquait n'était pas une sonde de plus : `_verify` **appelait déjà** `auth.test`
et **jetait la réponse**. C'est le seul corps où le fournisseur NOMME son application.
Il est maintenant rendu, sous `identity`, un bloc par jeton posé
(`oto_instance op=verify` / `POST /api/me/connectors/{provider}/verify`) :

```json
"identity": {"bot":  {"app_id": "A0B…", "bot_id": "B0C…", "team": "…", "user_id": "U0C…"},
             "user": {"team": "…", "user_id": "U0B…"}}
```

⚠️ **oto ne compare rien et ne garde aucun hier.** `identity` rend la question
répondable, pas répondue : c'est à l'appelant de retenir la valeur et de la comparer.
Un changement d'app est donc **constatable par qui regarde**, il ne se **signale** pas.
Son absence veut dire « ce connecteur ne l'expose pas », jamais « rien n'a changé ».

### Purge silencieuse des mounts OAuth (atlassian/folk) — oto#25 lot (a), 2026-09-04

> ⚠️ **Récit au passé.** Les deux connecteurs de cette section, `atlassian` et `folkmcp`,
> ont été retirés le **2026-09-09** avec le mécanisme lui-même : la **fédération MCP**
> (`kind="mount"`) ne fait plus partie de la plateforme (**ADR 0069** — trois connecteurs
> fédérés déclarés, aucun jamais utilisé, zéro appel sur 40 jours). La leçon, elle, reste
> vraie et transférable : **un credential rangé à un scope que le batch générique ne
> regarde pas est un credential dont la santé n'est lisible nulle part.**

Sixième forme, propre à la famille des connecteurs OAuth **fédérés « mount »**
(atlassian, folkmcp — Rovo Remote MCP, MCP officiel Folk) : leur credential vivait au
scope **LEGACY** `("user", sub)`, pas au scope MEMBRE `(org, sub)` des connecteurs
keyés (`connectors/link.py` explique pourquoi — un module par module, jamais une
boucle générique qui devinerait le rangement). `access_token_for(sub)` rafraîchissait
l'access token de façon transparente à chaque appel ; jusqu'à ce lot, un refresh token
mort (`invalid_grant`) faisait **PURGER** la ligne (`clear_credential`) — le fait
« ça a été révoqué » redevenait indiscernable de « jamais posé », un repli qui
masque un problème plutôt que de le nommer.

**Le correctif** réutilisait le mécanisme déjà en place pour les connecteurs keyés :
la ligne reste, et se fait marquer via `credentials_store.update_meta(..., {
"health_ko": True, "health_reason": <motif brut>})` — même paire de champs que
`_record_health`, motif fournisseur **brut** en valeur de champ (`invalid_grant`),
pas la seule catégorie opaque `credential_rejected`. Elle se levait en reposant la
clé (reconnexion : `persist_token` écrase `meta`) ou par un futur refresh réussi
(qui écrase `meta` lui aussi). **Ce patron-là n'est pas parti** : il reste celui des
connecteurs keyés, et c'est lui qu'un prochain connecteur OAuth réutilisera.

**Rendre la marque observable avait demandé un second geste**, propre à cette famille :
le batch générique de `access.status_for` qui lit `health_ko`/`health_reason`
(cf. #541 ci-dessus) **ne regarde que le palier MEMBRE** — il ne voyait donc
*jamais* une ligne `("user", sub)`. `connectors/link.py::LinkState` porte
toujours `health_ko`/`health_reason` ; chaque module lit sa propre ligne dans
son `_link_state()` (il sait sous quel scope il range son credential, une boucle
générique se tromperait), et la 4ᵉ boucle de `status_for` (celle qui ferme le
trou « ces connecteurs n'ont aucune entrée dans `me.providers` ») relaie ces deux
champs sur l'entrée `ProviderStatus` — c'est ce que lit la fiche `/api/me` du
dashboard. ⚠️ Depuis le 2026-09-09 ce seam n'a plus qu'**un seul déclarant, `google`**,
et il ne se replie pas pour autant : sa valeur n'a jamais tenu au nombre d'occupants.

✅ **Fermé le 2026-09-05 (oto-backend#876), puis rendu INERTE le 2026-09-09** : le
walker (`access/cascade.py`) porte un barreau dédié au scope legacy `("user", sub)`,
gaté par la liste FERMÉE `LEGACY_USER_SCOPE_PROVIDERS` — à ne pas confondre avec
`connectors.link.entries()` (google y est aussi, migré au scope membre). Cette liste
valait `("atlassian", "folkmcp")` ; elle est **vide** depuis le retrait de la
fédération, donc le barreau ne se déclenche plus pour personne — il est **gardé, pas
supprimé** : ⚠️ le scope legacy porte encore des **lignes en base**, seuls ses
écrivains ont disparu, et c'est la seule marche du walker qui saurait les lire.
`oto_instance op=verify` avait fonctionné pour `atlassian` : sa sonde relisait
`access_token_for` (refresh transparent, marque plutôt que purge) PUIS interrogeait
réellement l'API du fournisseur — leçon qui survit au retrait : **un refresh qui
réussit ne suffit pas à dire « connecté »** si l'app a été révoquée côté admin du
fournisseur. Le banc `tests/test_cascade_legacy_user_rung.py` porte encore l'histoire
de ce barreau. La migration
ADR 0033 de ces deux connecteurs au scope membre (suivant Google, commit 79759702)
était restée une décision **séparée** ; elle est sans objet depuis leur retrait, mais
les lignes dormantes, elles, n'ont jamais été migrées ni purgées.

Changement de comportement **servi** au moment du lot : un connecteur qui, avant lui,
semblait redevenir « à connecter » (purge muette) après un grant mort disait ensuite
`health_ko: true` sur sa fiche.

### La quatrième confusion : la boîte à outils n'est pas l'org de l'appel (#577)

La toolbox d'une session MCP est calculée **au handshake**
(`session_visibility.compute_hidden_tools`, sur `on_initialize`) : à cet instant aucun
jeton `_org=` n'existe, donc `current_org` retombe sur l'**org maison**. Une session
planifiée épingle ensuite `_org=` à **chaque appel** — mais le registre d'outils, lui,
reste figé sur la maison. Prouvé par différentiel le 28/08 : le sub qui fait tourner la
procédure de #577 a pour maison une org à deux connecteurs (`folk`, `grain`) et
travaille sur une AUTRE org, qui en porte treize. Les sept outils « manquants » **existaient, résolvaient, et
ont répondu du premier coup via `oto_call`** — trois matinées de faux rapports « Linear
est en panne » (20-22/08).

`connectors.me` NOMME désormais l'écart (`toolbox_scope`), et seulement quand il y en a
un : un champ toujours présent devient du bruit qu'on cesse de lire.

---

## La connexion menée par l'agent (24/11/2026)

Contrat commun aux deux plateformes qui servent les connecteurs de la lib : `oto-now/connectors`,
`docs/conception/refus-de-connexion.md`. Le seul geste qui reste à la personne est le sien
(consentir, coller une clé, brancher son compte, ou, administrateur, rouvrir le connecteur) ;
l'agent l'y mène en lui donnant l'adresse exacte.

- **Les refus portent l'adresse** (`connectors/connect_link`), dans `data.oto` (enveloppe
  uniforme, `middleware/error_envelope`), et le message finit par `open <url>` :
  `reason` (`connector_off` | `no_account` | `reconnect`), `gesture` (`oauth` | `key` |
  `hosted_link` | `admin_activation`), `connector`, `space` (`me` | `org` | `team:<group_id>`),
  `url`. Trois refus : `connector_disabled` (coupé par l'org ou l'équipe ; il garde ses clés
  plates et ajoute `data.oto`), la clé absente (`access/resolve`, code servi inchangé
  `invalid_input`), la reconnexion (clé refusée par l'amont, ou `<X>ReauthRequired` d'un
  module OAuth — lue au relevé de l'appel). Les codes servis ne bougent pas : le contrat
  s'ajoute.
- **Le geste** suit le connecteur : un flux déclaré (`connectors/flow`) → `oauth` ; un canal
  hébergé (porteur `unipile`) → `hosted_link` ; un porteur à clé → `key` (sur la fiche du
  PORTEUR) ; une coupure → `admin_activation`.
- **L'adresse** est une page du tableau de bord, sous l'org du refus (une clé perso se range
  par org) : `connect_member` (`/o/{org}/connectors/{connector}`), `connect_org`,
  `connect_team` (`links.DEFAULT_PATHS`). Elle ne porte ni code, ni `state`, ni jeton ; son
  ouverture ne lance rien — c'est le bouton de la fiche qui appelle `me.connector_connect`
  sous la session de la personne, et le retour se termine par cette même session (#1914).
  Un produit qui ne déclare pas la page lève `PageDeConnexionAbsente` (409
  `connect_page_undeclared` sur la capacité ; journalisé en erreur sur un refus, qui garde
  son message) : jamais de repli vers une page que ce produit n'a pas.
- **Sur demande** : `oto_connector_connect` (capacité `connector.connect`), entrée
  `{connector, space?, access?}`, sortie `{url, gesture, connector, space, by}` ou
  `{gesture: "none", connector, space, account}` quand un compte sert déjà (`account.id` =
  l'instance `inst:<id>`, `owner` nommé, jamais identifié). Elle remplace `zoho_connect` et
  `salesforce_connect` (et leurs anciens noms `oto_…`), qui rendaient une URL de
  consentement avec son `state` : ces noms refusent en nommant le nouvel appel
  (`outils_retires`).
- **Qui reçoit l'adresse d'une reconnexion** (`error_envelope._contrat_reconnexion`), sous
  l'org où vit la clé, lue sur sa ligne du coffre (`entity_id`, ou l'org de l'équipe), jamais
  l'org courante de l'appelant : une clé **personnelle**, seulement si elle est à l'appelant ;
  une clé **d'org ou d'équipe**, tout membre de cette org qu'elle a servi, administrateur ou
  non — la page revérifie le droit de poser la clé à chaque geste. Une clé d'une org dont
  l'appelant n'est pas membre (prêt entre orgs) : pas d'adresse.
- **La capacité ne désigne que ce qu'on peut nommer** : `space: team:<id>` refuse
  `unknown_team` pour une équipe d'une autre org, comme pour une équipe inexistante ; le
  `label` d'un compte prêté par un autre membre qui est une adresse (email d'un compte Google
  ou Microsoft) est remplacé par le nom du connecteur ; un compte qui sert sans être
  désignable est un refus nommé (409 `serving_account_undesignatable`), jamais un 500.
- **Hors contrat, assumé** : une coupure par le tenant ou la plateforme n'a pas d'adresse
  (personne dans l'org ne la lève) ; une clé de l'hôte ou prêtée par une autre personne non
  plus. `administrators`, `shared_accounts` et `account_id` ne sont pas encore servis.

## Récap — « activer unipile pour quelqu'un »

1. **Disponible** ? unipile master ON (✓ par défaut).
2. **Clé** ? il pose sa clé Unipile (BYO) **ou** un admin lui **grant la clé plateforme** (fiche user → « grant key »).
3. **Option débloquée** ? l'org est **abonnée** à un plan qui l'inclut, **ou** un admin
   **accorde l'option** (comp, fiche user ou org), **ou** l'entité est en BYO.
4. Puis **lui** connecte son LinkedIn/WhatsApp (hosted-auth, `/connectors`).

## Trous connus (à combler)

- **Clé de tenant (L-clés PR 2, 29/08)** : le dashboard (`keyStack.ts`, oto-front) ne
  connaît pas encore le mode `tenant` de `/api/me`, ni les surfaces REST de l'admin de tenant
  (clés, arêtes, admins). Le budget d'arête est débité à la résolution, pas au succès
  (bascule avec L8). (couche 2)

- **Partage de clé plateforme org-level** : aujourd'hui le grant de clé plateforme est per-user
  seulement ; pas de « partager la clé plateforme à toute une org ». (couche 2)

## Un travail différé se note à son lancement

Un run, un lot d'enrichissement ou un parcours de site a un identifiant chez son
fournisseur. Au lancement, l'outil appelle `travaux_lances.noter(genre, id)` (table
`travaux_lances` : org, personne, identifiant). Un échec ne fait pas échouer le lancement,
il est journalisé en erreur. La relecture par identifiant ne consulte pas la table.

Branchés : `apify` (runs et jeux de données), `monid`, `fullenrich`, `dropcontact`,
`firecrawl` (parcours, extractions), `pipecorn` (enrichissements, recherches, listes).
