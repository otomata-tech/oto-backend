---
title: Auth — Logto
type: reference
description: >-
  Contrat d'authentification JWT entre oto-backend et Logto self-hosted :
  algorithme ES384 (gotcha RS256 → tout rejeté), discovery OAuth RFC 9728 via
  WWW-Authenticate sur 401, registre d'émetteurs `issuer → (tenant, verifier)` et
  qualification du sub par tenant (ADR 0052 — le tenant `oto` garde un sub NU, l'AAD
  du coffre en dérive), et inscription des clients MCP chez Logto par CIMD (Client ID
  Metadata Document, Logto ≥ 1.44) : la métadonnée de ressource protégée annonce
  l'émetteur Logto lui-même (auth/decouverte.py) ; les clients sans CIMD (Le Chat, Grok)
  s'inscrivent par DCR RFC 7591 sous le domaine de l'émetteur
  (auth/inscription_dynamique.py, sans relais : l'`iss` reste celui de Logto). Inclut
  les variables d'environnement requises (LOGTO_ENDPOINT, LOGTO_ENDPOINT_ALT,
  OTO_MCP_LOGTO_M2M_*) ; à consulter dès qu'un 401 JWT ou un échec d'installation MCP
  est à diagnostiquer.
---

# Auth — Logto

Le backend valide les bearer JWT émis par le Logto de la plateforme (`LOGTO_ENDPOINT`,
aujourd'hui `auth.oto.ninja/oidc`). Sur 401, le header `WWW-Authenticate` pointe vers
`/.well-known/oauth-protected-resource/mcp` (RFC 9728) ce qui amorce le discovery OAuth
côté client MCP.

⚠️ **Une instance exige un Logto avec CIMD activé (version minimale 1.44).** Le client MCP
s'inscrit chez Logto par CIMD (§ « L'inscription des clients MCP : CIMD, chez Logto ») ;
seuls les clients sans CIMD passent par l'inscription dynamique (§ « Les clients sans
CIMD : inscription dynamique sous le domaine de l'émetteur »). Un Logto sans CIMD ne sait inscrire aucun client à la
volée, et l'installation d'un connecteur MCP y échoue.

### Le corps du 401 de `/mcp` (#1071)

Le 401 naît dans `RequireAuthMiddleware` de fastmcp : corps vide sans jeton, JSON
`{error, error_description}` sur jeton invalide. `mcp_accueil.McpAccueilMiddleware` (ASGI,
posé par `main`) y ajoute un court texte — ce qu'est oto, `https://oto.cx/llms.txt`, les
trois gestes pour se connecter : corps vide → `text/plain` ; JSON → le même JSON avec un
champ `help`. **Le statut, `WWW-Authenticate` et la découverte ne changent pas.** Servi
**sur l'hôte principal d'oto seulement** (`mcp.oto.cx`, `mcp.oto.ninja`, liste fermée) :
une instance servie ailleurs, l'hôte d'un tenant, l'endpoint d'une org ou d'un projet
gardent le 401 d'avant — le texte est de notre marque.

## Registre d'émetteurs & sub qualifié par tenant (ADR 0052, lot L2)

Le verifier n'est plus mono-émetteur : `server._build_verifier` construit un **registre
`issuer → (tenant, verifier)`** (`tenancy.py`). Sélection par le claim `iss`, **non
vérifié** — il ne sert qu'à CHOISIR ; le verifier retenu revalide l'émetteur pour de vrai
(signature contre SON JWKS + `iss` byte-à-byte), donc un jeton forgé qui revendique
l'émetteur d'un tiers est rejeté par le verifier de ce tiers, et un `iss` inconnu retombe
sur le primaire, qui le rejette.

- **L'émetteur primaire vient de l'ENV**, jamais de la base : l'auth canonique est
  DB-indépendante. `LOGTO_ENDPOINT_ALT` (fenêtre de drain d'une bascule d'instance Logto)
  n'est plus un `fallback` à part — c'est une **entrée du registre sur le même tenant
  `oto`** : deux émetteurs, un tenant. Les tenants TIERS viennent de `tenants`
  (`slug`, `issuer`, `jwks_uri` — `jwks_uri` NULL ⟹ dérivé `<issuer>/jwks`). Registre
  construit **au boot** ⟹ déclarer un tenant demande un restart.
- **Le sub est qualifié à l'entrée, opaque ensuite.** Tenant `oto` : sub **NU**,
  inchangé. Tenant tiers : `"<slug>:<sub>"`. Un seul qualificateur
  (`tenancy.qualify`), appelé aux deux endroits où un jeton devient un sub —
  `_IatGatedVerifier.verify_token` (les faces MCP et REST partagent l'instance, donc
  `api.routes._authenticate` et `auth.hooks` en héritent) et `api.routes._claimed_sub`
  (attribution du journal REST, qui décode sans vérifier). La qualification est le
  DERNIER geste : un jeton recalé par l'audience ou l'iat-gate n'a jamais produit de sub.
  Un jeton d'API `oto_` sort avant : son sub vient de `users`, déjà qualifié.

⚠️ **Pourquoi le tenant `oto` garde un sub nu** : l'AAD du coffre dérive du sub
(`credentials_store._aad`). Qualifier le sub du tenant `oto` rendrait **tous** les
credentials de production indéchiffrables (`InvalidTag`). C'est aussi ce qui rend le
chantier additif : aucune ligne retouchée, rien de rechiffré. Corollaire : une ligne
`tenants` qui réclamerait l'émetteur primaire est **refusée et loggée** — sinon un
`UPDATE` re-tenanterait les comptes existants.

⚠️ **Le sub est une chaîne opaque en aval** — jamais découpé. L'énoncé naïf « aucun
call-site ne parse `:` » est faux : au scope membre `entity_id` vaut `{org}:{sub}` et se
découpe à son PREMIER `:`. L'énoncé gardé (`tests/test_tenant_l2_sub_opaque.py`) est *le
sub n'est jamais découpé ; `entity_id` ne l'est qu'à son premier `:`*, et jamais quand
`entity_type='user'` (où `entity_id` EST le sub). Pour savoir de quel tenant relève un
sub, **classer par préfixe** : `tenancy.current().tenant_of(sub)`.

⚠️ **Pas de fédération d'identités entre tenants** (0052 §6) : `db.users.migrate_sub`
refuse un alias cross-tenant (le merge par email n'a de sens qu'entre deux émetteurs du
MÊME tenant, cas de la bascule `auth.oto.zone`→`auth.oto.ninja`).

Restent au lot **L3** : l'audience stricte par tenant (retrait des `mcp_audience_alts()`
globales) et le PRM/401 Host-aware — d'où la colonne `tenants.hosts`, posée mais **lue
par personne**. Et au lot **L3bis** : la migration des comptes existants vers un tenant
(un sub neuf ⟹ une AAD neuve ⟹ des secrets illisibles ; cf. 0052 §Migrer).

**Gotcha** : Logto self-hosted signe en `ES384` (P-384 ECDSA). Le default de
`JWTVerifier` est RS256 → tous les tokens rejetés. Vérifié sur
`GET /oidc/jwks`.

### Les accès d'administration de l'annuaire d'un TENANT (`tenants.logto_mgmt`)

Un tenant dont NOUS hébergeons l'annuaire peut déclarer où frapper, dans `tenants.logto_mgmt`
(JSONB) :

```json
{"token_endpoint": "https://logto-<tenant>.<domaine>",
 "api_endpoint":   "https://auth.<tenant>.<domaine>",
 "credential":     "LOGTO_<TENANT>_MGMT"}
```

⚠️ **Aucun secret en base** : `credential` est le NOM d'un couple de variables
d'environnement (`<credential>_ID` / `<credential>_SECRET`) que le process lit à
l'appel — même convention que le primaire (`OTO_MCP_LOGTO_M2M`), qui n'est donc pas un
cas particulier mais le premier annuaire (`auth/annuaire.py`).

⚠️ **Les deux endpoints sont un COUPLE, jamais dérivés l'un de l'autre** : chez Logto le
jeton de management s'obtient sur l'endpoint d'ADMINISTRATION et les appels `/api` vont
sur l'endpoint PRINCIPAL. L'inverse rend `401 aud check_failed`, très loin de sa cause.

⚠️ **Le cache de jeton est clefé par annuaire** (`annuaire._mgmt_toks`, un dict). Partagé,
il servirait à l'un le jeton de l'autre.

L'écran de suivi (`oto_admin_tenant op=list`) rend `logto_mgmt` (déclaré) et
`directory_admin` (déclaré **et** clé présente ici). Depuis le retrait de la façade
d'enregistrement (20/10/2026), plus aucun geste de la plateforme ne s'en sert : la
déclaration reste lisible, son usage est à redécider (et `tenants.oauth_client_id`, le
client que la façade servait sur les hosts d'un tenant, n'a plus de lecteur — sa
suppression passe par une révision, `docs/migrations-versionnees.md` §5.3).

**Onboarding actuel = self-serve ouvert.** Le tenant a sign-up activé par
email magic link, sans allowlist (sauf inscriptions fermées, ci-dessous). Quiconque trouve l'URL peut s'inscrire, et
**un compte neuf, sans aucun grant, résout déjà la clé plateforme des connecteurs du
palier gratuit**, sous quota journalier — c'est voulu (tranché le 02/09/2026) : le
palier gratuit est la découverte de la plateforme. Ce paragraphe affirmait jusqu'au
23/09/2026 que les platform keys « ne sont accessibles qu'avec un grant explicite » :
c'était faux (oto-backend#804). Ce que le palier ouvre, connecteur par connecteur et
avec son quota, est tenu dans `SECURITY.md` §4 (« Free tier »), gardé contre le
registre par `tests/test_securite_palier_gratuit.py`. Installer le connecteur n'est
pas une garde : c'est un filtre d'affichage, que `oto_call` traverse.

**Inscriptions fermées : `OTO_SIGNUPS_INVITE_ONLY=1`** (`oto_mcp/inscriptions.py`). Un compte
ne naît alors qu'en acceptant une invitation en attente, dans la même transaction : par le
lien reçu (en-tête `X-Oto-Invitation` de la page d'invitation) ou par l'adresse que le jeton
dit vérifiée. Un lien n'ouvre donc qu'un compte. Sinon `signups_closed` (403 en REST, erreur
du protocole en MCP) ; l'identité créée chez Logto reste, sans compte ici. La règle vaut sur
les deux faces, drain d'alias armé ou non. `GET /api/version` porte alors
`signups: "invite_only"`, que la page de connexion lit.

- **Rouvrir** : retirer le réglage et redémarrer suffit. Rien d'autre à défaire.
- **Revenir à un cœur d'avant ce réglage** : les inscriptions redeviennent libres. Remettre
  d'abord l'écran d'avant.

## Jetons d'API `oto_` — authentification non-interactive

La face MCP accepte aussi un jeton d'API `oto_` (v1.57.0) en plus des JWT Logto.
`_IatGatedVerifier._verify_api_token` essaie `db.verify_api_token` avant le JWT
(DB **hors de la loop**), et un jeton reconnu rend un `AccessToken` porteur du `sub`
de son émetteur — donc un vrai compte, avec son dashboard et ses connecteurs. Sans ce
chemin, un runtime **non interactif** (Claude Tag dans Slack, une CI) n'avait que
`client_credentials`, donc une app Logto par intégration, donc un compte machine
orphelin (ni email, ni dashboard, org à poser par `PUT /api/me/active-org` faute d'UI).

⚠️ **Un jeton PORTÉ (`scopes`) est refusé ici** : son gate `auth.token_scopes.authorize`
raisonne sur méthode + chemin HTTP, notions absentes d'un appel MCP — l'accepter
élargirait sa portée en silence. Fail-closed figé par `tests/test_mcp_api_token.py`.
La portée qui lit une org entière : `docs/jeton-lecture-organisation.md`.
Procédure côté utilisateur = guide plateforme `claude-tag` (+ template public
`otomata-tech/oto-claude-tag-template`, Claude Tag n'acceptant qu'un dépôt privé
comme source de plugins).

### Durée de vie : 90 jours au plus (10/11/2026)

Un jeton `oto_` NEUF vit au plus **90 jours** (`db.tokens.TTL_MAX_JOURS`) : une demande
au-delà est refusée `400 token_ttl_too_long` (jamais rabotée), une demande sans échéance
reçoit 90 jours, que la réponse rend (`ttl_days`). La règle vit au store
(`db.echeance_bornee`, appelée par `create_api_token`) et les capacités la lisent au
même endroit — membre, admin, clé d'org, et `scripts/issue_token.py`. Les jetons de
délégation (`ttl_seconds`, la durée d'un bail) sont sous le plafond par construction.
⚠️ **Les jetons émis avant le plafond sans échéance expirent 90 jours après la mise en
prod** (décision du 10/11/2026) : la révision Alembic `20261111_0920_jetons_echeance`
pose `expires_at = NOW() + 90 jours` sur chaque jeton NON révoqué dont `expires_at` est
NULL, toutes natures (`user`, `org`, `delegation`). Elle est jouée par
`oto-mcp migrer upgrade head` après le tag (le démarrage ne la joue pas), et ne se
défait pas : rien ne distingue ensuite un jeton qu'elle a borné d'un jeton émis avec 90
jours, d'où un retour arrière qui lève `RetourImpossible` plutôt que de rendre
éternels des jetons qui ne l'étaient pas. ⚠️ Une **clé d'org** sans échéance (intégration tierce)
et un jeton du script de bootstrap expirent désormais à 90 jours : leur porteur doit
les renouveler.

## Mot de passe changé — révocation par webhook Logto (10/11/2026)

Logto ne ferme rien quand un mot de passe change : ni sessions, ni autorisations
(grants, qui portent les jetons de rafraîchissement des clients OAuth), et un jeton
`oto_` ne dépend pas de Logto. Qui avait tenu une session pouvait s'émettre un jeton
`oto_` qui survivait au changement. `POST /api/logto/webhook`
(`api/logto_webhook.py` → `auth/revocation_mot_de_passe.py`) reçoit les webhooks
Logto et, pour un mot de passe changé :

1. révoque tous les jetons `oto_` actifs du compte (natures `user` et `delegation`,
   par le geste unique `db.revoke_api_token`, trace `revoked_by = logto-webhook`) ;
2. ferme toutes ses sessions Logto, autorisations comprises
   (`DELETE /api/users/{id}/sessions/{uid}?revokeGrantsTarget=all`), puis révoque les
   autorisations qui survivent à leur session (`GET /api/users/{id}/grants`,
   `DELETE …/grants/{grantId}`) — `annuaire.fermer_sessions`, sous le credential de
   management existant `OTO_MCP_LOGTO_M2M_ID`/`_SECRET` (ressource Management API,
   scope `all`, le seul que Logto OSS déclare).

3. pose, avant les deux gestes ci-dessus et de nouveau après, l'instant « révoqué
   avant » du compte (§ suivante, « Un jeton émis avant la fermeture est refusé »).

**Ce qui déclenche** : `PostResetPassword` (« mot de passe oublié ») et
`User.Data.Updated` émis par `PATCH /users/:userId/password` (le corps porte `method`
et `matchedRoute`). Tout autre événement signé rend `200 {ignored: true}`, sauf un
changement de double authentification (§ suivante).
⚠️ **Le changement par l'Account API (`POST /api/my-account/password`) n'est PAS
reconnu** : Logto 1.44 l'annonce par un `User.Data.Updated` qui ne porte que
l'entité utilisateur, sans route ni champ « mot de passe » — trait pour trait la
livraison d'un changement d'email, de profil ou de MFA. Le tableau de bord d'oto ne
change pas de mot de passe par cette voie aujourd'hui.

**La preuve** : HMAC-SHA256 du corps BRUT avec la clé de signature du webhook, digest
hexadécimal dans `logto-signature-sha-256`, comparé à temps constant. Clé déclarée par
`OTO_LOGTO_WEBHOOK_SIGNING_KEY` (secret, réglage d'instance) ; absente, toute livraison
est refusée `503 logto_webhook_not_configured`. La signature n'a pas d'horodatage :
le `createdAt` signé doit tomber à moins d'une heure (`400 stale_event`).
Réponses : `401 invalid_signature`, `400 invalid_event`, `502 logto_sessions_not_closed`
(jetons coupés, Logto pas entièrement fermé ; Logto retente, le geste est idempotent),
`502 logto_mfa_not_read` (facteurs de double authentification non lus, rien de fermé),
`500 logto_webhook_failed`. Classe `webhook` de la limite de débit.

**Brancher une instance** : console Logto → Webhooks → endpoint
`https://<instance>/api/logto/webhook`, événements `PostResetPassword`,
`User.Data.Updated`, `PostSignIn` et `PostRegister` (ces deux derniers APRÈS
`oto-mcp maintenance empreintes-2fa --appliquer`, `docs/commands.md`) ; recopier la clé de signature dans
`OTO_LOGTO_WEBHOOK_SIGNING_KEY`. Le credential M2M doit porter le rôle de Management API
(scope `all`). Seul l'annuaire PRIMAIRE est couvert : un tenant à annuaire propre
n'envoie pas ses webhooks ici.

## Double authentification changée — toutes les sessions fermées (24/11/2026)

Après tout changement de double authentification — facteur ajouté, retiré, remplacé,
codes de secours régénérés, remise à zéro par un opérateur —, toutes les sessions et
tous les jetons du compte sont fermés, la session qui a fait le geste comprise : la
même fermeture que pour un mot de passe changé (jetons `oto_`, puis sessions et
autorisations Logto). Le compte se reconnecte avec ses facteurs du moment.

**Le constat** (`auth/revocation_2fa.py`). Logto n'a aucun événement propre à la double
authentification : un geste de l'Account API sur un facteur s'annonce par un
`User.Data.Updated` sans route ni champ, qui ne porte que l'entité APRÈS le geste (ni les
facteurs, ni l'état d'avant). À chaque `User.Data.Updated` qui ne dit pas un mot de
passe, et à chaque `PostSignIn` et `PostRegister` (le compte : `userId`, ou `user.id` —
un facteur enrôlé pendant la connexion ne passe par aucun `User.Data.Updated`), le
webhook lit donc les facteurs du compte
(`GET /api/users/{id}/mfa-verifications`, une requête bornée à 10 s) et les réduit à une
empreinte : le SHA-256 des couples `(id, type)` triés — les ids changent à l'ajout, au
remplacement et à la régénération ; les codes restants, la date de dernier usage et le
nom d'une clé n'y entrent pas. L'empreinte est comparée à la dernière posée (table
`empreintes_2fa`, une ligne par compte) :

- différente, y compris d'aucun facteur à un premier facteur → fermeture
  (`200 {reason: "mfa_changed", …}`) ;
- aucune posée (premier passage du compte) → **fermeture**, puis pose. La livraison ne
  permet jamais d'exclure qu'un facteur vienne d'être RETIRÉ — un facteur ancien, enrôlé
  par un tiers, que la personne retire —, et la date de création des facteurs n'en dit
  rien : la règle sûre est de fermer, quelle que soit cette date. Seule exception,
  `PostRegister` : un compte qui vient de naître n'a aucune session d'avant ; on pose
  sans fermer. Pour que ce premier passage reste rare, `oto-mcp maintenance
  empreintes-2fa` pose l'empreinte des comptes existants sans rien fermer
  (`docs/commands.md`) ;
- identique → `200 {ignored: true}`.

L'empreinte neuve n'est posée qu'après une fermeture réussie : un `502` laisse l'écart,
que la relivraison retrouve. Deux livraisons concurrentes qui voient le même écart
ferment deux fois — sans effet de plus — et posent la même empreinte.

**La connexion qui enrôle un facteur** (`PostSignIn`). Logto ne dit pas si le webhook
part avant ou après que le client a échangé son code contre ses jetons, et la fermeture
(une à quelques secondes) court en parallèle de cet échange. La session de cette
connexion peut donc être fermée elle aussi : si son jeton d'accès est émis avant la fin
de la fermeture, il est refusé (§ suivante) et ses autorisations sont révoquées ; la
personne se reconnecte une fois, et cette seconde connexion ne ferme plus rien
(l'empreinte est posée). Émis après, il est servi jusqu'à son terme ; son autorisation,
si la fermeture l'a vue, est révoquée et le rafraîchissement redemandera une connexion. Facteurs illisibles → `502 logto_mfa_not_read`, rien n'est
fermé ni posé.

**La remise à zéro par un opérateur** (`POST /api/admin/users/{sub}/reset-mfa`) passe
par la Management API, qui n'émet aucun webhook : elle ferme elle-même (trace
`revoked_by` = l'opérateur) et pose l'empreinte d'aucun facteur. Fermeture Logto en
échec → `502 logto_sessions_not_closed`, à rejouer (le geste est idempotent).

**L'alerte d'un compte d'administration** (`auth/alerte_facteurs_admin.py`). Quand le
compte dont les facteurs ont changé — sur le webhook comme à la remise à zéro — a le rôle
`admin` ou `super_admin` en base (`OTO_MCP_ADMIN_SUB` compris, lu hors de la garde de
requête), quel que soit `OTO_ADMIN_MFA` :

- **un courriel au titulaire** — le seul à savoir si le geste vient de lui —, dans sa
  langue : quel compte, quel changement, quand (le `createdAt` de la livraison), et « si
  ce n'est pas vous, répondez ou prévenez un autre administrateur » ; et un courriel
  séparé, en français, à chacun des AUTRES admins de la plateforme
  (`alertes_equipe.destinataires`), qui dit le geste à faire si le titulaire ne le
  reconnaît pas. Par la voie des courriels transactionnels de la plateforme
  (`email_templates.send_admin_facteurs_email`). Ni facteur, ni secret ;
- **le canal d'exploitation** : une ligne WARNING au journal et un message au suivi
  d'erreurs (Sentry, tag `oto.admin_facteurs` = l'événement Logto ou `reset_mfa`), avec
  une **empreinte par événement** (`oto.admin_facteurs`, sub, `createdAt`) : chaque
  changement ouvre son propre ticket et notifie, une relivraison du même événement
  retombe sur le même. Le message ne porte que le sub, le rôle et l'événement. Il part
  pendant la requête du webhook, dont l'intégration Starlette du SDK a lu le corps — l'entité
  utilisateur de Logto, adresse et téléphone compris — et l'attache à tout événement :
  le scope de l'alerte ne laisse partir que ses propres champs (liste blanche,
  `_CHAMPS_GARDES`). Pour toute autre erreur de la route, `sentry_setup` retire le corps
  de la requête `/api/logto/webhook` avant l'envoi.

Ordre : le rôle se lit après la fermeture et AVANT la pose de l'empreinte (une base en
panne rend `500`, l'écart reste, la relivraison refait le constat) ; l'alerte part APRÈS
la pose. Un courriel refusé ou en échec (transport absent compris) se dit en ERREUR au
journal et au suivi d'erreurs (tag `oto.admin_facteurs_courriel`), et le webhook répond
`200` : un `500` ferait relivrer Logto, et chaque relivraison refermerait les sessions
du compte sans rien envoyer de plus.

## Un jeton émis avant la fermeture est refusé (25/11/2026)

Fermer les sessions Logto et révoquer les jetons `oto_` ne coupait ni un JWT d'accès
déjà émis — vérifié HORS LIGNE (`server.verify_token` : signature, émetteur, audience),
il restait servi jusqu'à son terme, environ une heure —, ni un jeton `oto_` créé entre
la liste et la révocation. Chaque fermeture (`fermer_tout` : mot de passe changé, double
authentification changée ou remise à zéro) pose donc pour le compte un instant
« révoqué avant » (table `revocations_comptes`, une ligne par sub de l'annuaire, jamais
reculé), une fois avant de fermer et une fois après la fermeture chez Logto (un jeton
rafraîchi pendant la fermeture est couvert).

À chaque requête authentifiée, la date d'émission du jeton est comparée à cet instant :
l'`iat` d'un JWT (absent : 0), la création d'un jeton `oto_`. Émis avant → refusé, code
`session_revoked` (`session_revoquee.py`), par un **`401` HTTP sur les deux faces**. Émis
après — la reconnexion — → servi.

- **Face REST** : `api.base._authenticate` (`garde_identite.entree_du_jeton`, avant le drain
  d'alias) rend `401 {"error": "session_revoked", "detail": …}`.
- **Face MCP** : le refus tombe dans la couche HTTP, au backend d'authentification que
  fastmcp pose devant l'app (`auth/entree_mcp.py`, `FournisseurOto` → `BackendOto`), juste
  après la vérification du jeton, sur toute méthode de `/mcp` (`POST`, mais aussi le flux
  `GET` et le `DELETE` de fin de session : un flux de notifications ne reste pas ouvert
  sous un jeton révoqué). Réponse : `401` avec
  `WWW-Authenticate: Bearer error="invalid_token", error_description="…",
  resource_metadata="…"` (RFC 6750 §3.1 ; le même `resource_metadata` que les autres 401
  de `/mcp`), et le corps `{"error": "invalid_token", "error_description", "code":
  "session_revoked", "detail"}`. Un client MCP relance ainsi son OAuth tout de suite ; une
  erreur JSON-RPC dans une réponse 200 le laissait réessayer le même jeton jusqu'à son terme.
  La pause et le tenant désactivé, eux, restent des erreurs du protocole (`-32003`) servies
  par `AccountSuspendedMiddleware`.

**Coût : aucune requête de plus.** L'instant est joint (deux clés primaires, une jointure)
à la lecture d'entrée du compte (`db.get_suspension`, la pause avec) ; la date d'un
jeton `oto_` sort de l'`UPDATE … RETURNING` qui le vérifie. Sur la face MCP, cette
lecture est faite UNE fois par requête `/mcp`, par le backend, et posée dans le `scope` de
la requête : la garde (`AccountSuspendedMiddleware`) la reprend (`entree_mcp.entree_lue`)
au lieu de la relire. Écarts : un `GET`/`DELETE /mcp` (pas de message, pas de garde) et un
`POST` qui ne porte qu'une notification (`notifications/initialized`, une fois par
session) la paient aussi, alors que la garde, qui ne voit que les requêtes, ne la faisait
pas. La face REST la fait dans sa propre porte, une fois par requête. Aucun cache : une fermeture
mord à la requête suivante, sur tous les processus, sans fenêtre de retard. Grain : l'`iat`
est en secondes, l'instant en microsecondes — un jeton émis dans la seconde même de la
fermeture, après elle, est refusé (il se réémet) ; l'instant vient de l'horloge de la base,
l'`iat` de celle de Logto.

Sub jugé : l'instant est posé sous le sub que nomme le webhook (l'identifiant Logto), et
lui seul. Les deux faces le lisent sous le sub du jeton tel que vérifié, avant le drain
d'alias (`garde_identite.entree_du_jeton`, partagé par `BackendOto` et
`api.base._authenticate`) : c'est ce même identifiant. Pour un ancien identifiant redirigé
par une bascule de tenant (`sub_aliases`), la garde lit en plus l'état du sub CANONIQUE
(pause, tenant désactivé, révocation) : une lecture de plus, pour ce seul cas. Un ancien
identifiant redirigé perd donc son jeton à la fermeture, en REST comme en MCP.

## Connexion d'un client de bureau par le navigateur (12/2026)

Un client de bureau (une fenêtre qui charge le front) ne montre plus les pages de
connexion : il ouvre le navigateur sur le front, la personne s'y connecte et approuve,
et le navigateur renvoie un CODE à l'écouteur local du client
(`http://127.0.0.1:<port>/callback`). Le client l'échange contre un **one-time token**
de l'annuaire — le même que celui des liens d'invitation — qu'il consomme par la
connexion ordinaire : une vraie session Logto naît dans sa fenêtre. Aucune application
Logto ni URI de retour nouvelle.

- `POST /api/desktop/handoff` — capacité `desktop.handoff`, REST seule, **session
  interactive seule** (`allow_api_token=False` : ni jeton `oto_`, ni worker, ni service),
  jamais « en tant que » (`403 view_as_forbidden`). Corps `{state, code_challenge,
  code_challenge_method: "S256", redirect_uri}`, sinon `400 invalid_request`. Rend
  `{code, expires_in}`. Débit : 10 codes / 10 min par compte, 30 par adresse (`429
  rate_limited`). Refusé d'avance (`409 ott_unavailable`) pour un compte d'un tenant
  tiers ou sans email primaire — la garde du lien magique des invitations ;
  `503 directory_unavailable` si l'annuaire ne répond pas.
- `POST /api/desktop/exchange` — écrite à la main (`api/desktop.py`), **sans auth**,
  sans CORS. Corps `{code, code_verifier, state, redirect_uri}`. Rend
  `{one_time_token, login_hint, expires_in}`, token minté À L'ÉCHANGE pour l'email
  primaire du `sub` du code, lu dans l'annuaire. Tout problème de code — inconnu, rejoué,
  échu, `state`/`redirect_uri`/vérificateur faux — rend le même `400 invalid_grant` ; le
  journal dit lequel. `400 invalid_request`, `409 ott_unavailable`, `429 rate_limited`
  (30 / 10 min par adresse), `503 ott_mint_failed`.

Le code est un jeton **signé** (HMAC sous une sous-clé de `OTO_MCP_OAUTH_STATE_SECRET`,
famille `desktop_handoff`), pas une ligne : 60 s (`OTO_DESKTOP_HANDOFF_TTL_S`), usage
unique par l'anti-rejeu commun (`upload_tokens_used`, `db.consume_state_jti`), **consommé
avant** les vérifications qui peuvent échouer — une tentative par code, partagée entre
processus. Le one-time token vit 120 s (`OTO_DESKTOP_OTT_TTL_S`). Signé, pas chiffré :
le code laisse lire le `sub`. Jamais journalisés : code, vérificateur, token. Le noyau
est `oto_mcp/desktop_handoff.py`.

## Identité de service — un client machine, pas un compte (#1068, 24/09/2026)

Un service consommateur de l'API (le commerce, ADR 0070 §7.4(b)) parle au cœur sous
son propre nom : un client machine de l'annuaire (`client_credentials`), jamais une
ligne `users`. Le cœur vérifie un jeton et garde un identifiant ; il ne possède pas
l'annuaire. Code : `oto_mcp/auth/service_identity.py`.

- **Déclaré dans l'annuaire de l'instance, rien dans l'env** : une ressource d'API
  d'identifiant `<OTO_MCP_PUBLIC_URL>/api/service`, sa permission `commerce`, un rôle
  machine qui la porte, et l'application machine qui a ce rôle. Sans ressource, aucun
  service n'existe.
- **Reconnu à l'audience, vérifié pour de vrai** : `_authenticate` lit l'`aud` non
  vérifié pour choisir, puis le verifier des services revalide signature, émetteur
  (le primaire, plus `LOGTO_ENDPOINT_ALT` pendant la fenêtre de drain d'une bascule de
  domaine, comme pour les personnes — sinon le service tombe entre la bascule de l'annuaire
  et celle du cœur ; jamais l'émetteur d'un tenant tiers), audience stricte et expiration. Le jeton doit être celui d'une
  machine (`sub == client_id`) et porter un rôle du catalogue (`ROLES`) dans `scope`.
  Le verifier des personnes (audience MCP) refuse ce jeton : un service n'entre
  jamais par la face agent.
- **Refusé par défaut, deux verrous** : `_authenticate(allow_service=False)` le refuse
  (`service_forbidden`) sur toute route qui ne l'ouvre pas ; l'adaptateur REST ne
  l'ouvre que pour une capacité dont la règle le lit (`_authz.SERVICE_ROLE`,
  `COMMERCE_SERVICE`). Et `_require_sub` le refuse dans toute autre règle.
- **Journalisé à son nom** : principal `service:<client_id>`, `token_kind="service"`.
  Aucun `upsert_user`, aucune pause, aucun view-as.

Refus nommés : `service_forbidden`, `service_machine_required`, `service_role_missing`,
`service_required`, `invalid_token`. Banc : `tests/test_service_identity_1068.py`.
Les capacités ouvertes au rôle `commerce` : `docs/droits-declares.md` §L'API du commerce.

**Routes d'administration ouvertes au service** (combinateur `_authz.SERVICE_OU(role, règle)`).
Certaines routes `/api/admin/*` acceptent aussi le service de rôle `commerce`, sans
route-sœur sous `/api/service/` : une identité de service posée → `SERVICE_ROLE` seule ;
sinon → la règle de compte d'origine, inchangée (jeton `oto_` et session comme avant). Le
service n'a pas de borne : il voit tous les tenants et toutes les orgs de l'instance, comme
sur `/api/service/*`. Liste : `docs/rest-api.md` §Routes d'administration ouvertes au service.

**Un rôle par service** (22/11/2026). Le catalogue `ROLES` porte `commerce` et `visitors` :
le second est le service des visites de site, qui n'a qu'un geste — écrire les lignes d'un
tableau d'org que l'org lui a ouvert (`docs/datastore.md` §Écrivains de service), dans les
seules orgs que l'instance lie à son client (`OTO_SERVICE_VISITORS_ORGS`, comme
`read_audit`). Chaque
service est SON client machine, avec SA permission sur la ressource `…/api/service` :
la fuite du secret de l'un ne donne pas les gestes de l'autre (`COMMERCE_SERVICE` refuse
un jeton `visitors`, et l'inverse). `ROLES_ECRIVAINS` dit lesquels une org peut inscrire
comme écrivains d'un tableau — `commerce` n'en est pas.

## Coexistence multi-domaine (pré-cutover, 2026-07-02)

Avant le cutover ADR 0040 (cf. ci-dessous), `mcp.oto.cx/mcp` servait le MCP en
plus de `mcp.oto.ninja` — via **`MCP_AUDIENCE_ALT`** (audiences canoniques
secondaires, vide = no-op), resource Logto dédiée, PRM Host-aware
(`config.mcp_audience_alt_hosts`). DNS `mcp.oto.cx` = grey+ACME direct box.

Env requis : `LOGTO_ENDPOINT`, `MCP_AUDIENCE`, `OTO_MCP_PUBLIC_URL`,
`OTO_MCP_ADMIN_SUB` (le sub Logto du compte admin **canonique**, pas celui du
dual-sub gmail), `OTO_MCP_LOGTO_M2M_*` (M2M dédié à l'administration de l'annuaire). S3 Scaleway (`OTO_MCP_S3_*`, bucket média)
pour les avatars/logos. Tous ces secrets sont dans SOPS `projects/oto-mcp.yaml`.

## L'inscription des clients MCP : CIMD, chez Logto (20/10/2026)

**Ce qui est servi.** Un seul document de découverte : la métadonnée de ressource protégée
(RFC 9728, `auth/decouverte.py`, sur `/.well-known/oauth-protected-resource` et
`…/mcp`), sensible au host. Elle annonce dans `authorization_servers` **l'émetteur Logto
lui-même** — `LOGTO_ENDPOINT` + `/oidc` pour notre annuaire, `tenants.issuer` sur le host
d'un tenant — avec `scopes_supported = openid profile email offline_access` et la
`resource` (l'audience) qui suit le host. Le client lit ensuite la métadonnée
d'autorisation CHEZ Logto, s'y inscrit par CIMD (son `client_id` est l'URL du document de
métadonnées qu'il publie), s'y autorise et y rafraîchit ses jetons. Le backend ne fait
que vérifier : émetteur, signature (JWKS), audience, `iat` — jamais le `client_id`, qui
n'est que journalisé (`auth.hooks.current_client_id_from_token`).

**Ce qui est retiré** : la métadonnée d'autorisation que nous servions
(`/.well-known/oauth-authorization-server`, `/.well-known/openid-configuration`), la DCR
(`/oauth/register`, qui ajoutait le rappel du client à UNE application Logto partagée et
rendait son `client_id` fixe), le consentement forcé (`/oauth/authorize`, oto#202), le
relais RFC 9207 (`/oauth/relay/authorize`, `/oauth/callback`, `/oauth/token`), leurs
variables (`OTO_MCP_CLAUDE_APP_ID`, `LOGTO_PUBLIC_ENDPOINT`, `OTO_MCP_OAUTH_RELAY_HOSTS`),
les déclarations par tenant qu'ils lisaient (`logto_mgmt.redirect_uris`,
`logto_mgmt.refresh_tokens`) et la commande `oto-mcp maintenance oauth-relay-callbacks`.
Pas de repli conditionné par un réglage : une instance qui sert ce code exige un Logto
avec CIMD.

**Pourquoi on annonce l'émetteur, et seulement lui.** Logto sert ses endpoints sur chaque
domaine qui l'atteint, mais son `issuer` ne suit pas l'en-tête `Host` : il est gravé
(`auth.oto.ninja/oidc` pour notre annuaire, `auth.oto.cx` sert les mêmes endpoints sous le
même `issuer`). Annoncer un autre domaine que l'émetteur fait lire au client une
métadonnée dont l'`issuer` diffère de celui qu'il a demandé (RFC 8414 §3.3), puis un
retour d'autorisation dont l'`iss` diffère (RFC 9207) : un client strict refuse les deux.
C'est exactement ce que la façade avait dû contourner par un relais. Conséquence assumée :
l'écran de connexion est celui du domaine de l'émetteur — ce que `LOGTO_PUBLIC_ENDPOINT`
évitait jusqu'ici (vécu le 10/09).

**Pièges qui restent :**

- ⚠️ **« openid » sans `resource` donne un jeton OPAQUE**, refusé en 401 : c'est la
  `resource` du PRM (RFC 8707) qui fait émettre un JWT pour l'audience. Un sous-domaine
  de projet publié doit être une ressource d'API Logto (`annuaire.ensure_api_resource`).
- ⚠️ **Le consentement qui délivre un jeton de rafraîchissement n'est plus ajouté par
  nous** : Logto retire `offline_access` d'une demande sans `prompt=consent` (oto#202).
  Un client qui ne l'envoie pas reçoit des jetons d'accès seuls et refait une autorisation
  à leur expiration ; le régler relève de Logto, plus du backend.
- **Les connexions établies avant le retrait** : leurs jetons restent valides (rien de ce
  que vérifie le backend ne dépend du client) et leur rafraîchissement va chez Logto, SAUF
  pour un client qui avait lu la métadonnée d'un host relayé : son `token_endpoint` était
  `<host>/oauth/token`, qui répond désormais 404 — il doit se reconnecter.
- **L'application partagée et ses rappels restent dans Logto** : rien ne les retire. La
  nettoyer est un geste d'exploitation, une fois les clients passés à CIMD.

## Les clients sans CIMD : inscription dynamique sous le domaine de l'émetteur

Un assistant qui ne porte pas CIMD (Le Chat, Grok) lit la description d'autorisation et
attend un `registration_endpoint`, que Logto n'annonce pas. Il est ajouté
(`auth/inscription_dynamique.py`) **sans changer d'émetteur** : le PRM annonce toujours
Logto, l'`iss` reste le sien (RFC 9207), et seuls trois chemins du domaine de l'émetteur
(l'origine de `LOGTO_ENDPOINT`) sont menés au backend par son proxy :

| chemin | rendu |
| --- | --- |
| `GET /.well-known/oauth-authorization-server/oidc` | la description de Logto (`/oidc/.well-known/openid-configuration`) TELLE QUELLE + `registration_endpoint` |
| `GET /.well-known/openid-configuration/oidc` | idem |
| `POST /oauth/register` | l'inscription RFC 7591 |

- **Une application Logto tierce par assistant**, créée d'avance par l'exploitant (ci-dessous).
  Tierce : Logto demande l'accord de la personne ; droits d'identité : `email`, `profile`.
  L'inscription rend son `client_id`, lu en configuration, et un nom fixé dans le code ;
  elle n'écrit rien et n'appelle pas Logto.
- **Liste fermée** (`ASSISTANTS`) : une adresse de retour par assistant, en égalité
  exacte. Toute autre adresse : `400 invalid_redirect_uri`.
- **Client public seulement** : `token_endpoint_auth_method: none`. Toute autre méthode, et
  la méthode absente (`client_secret_basic`, RFC 7591 §2) : `400 invalid_client_metadata`.
- **Configuration** : `OTO_MCP_DCR_LE_CHAT_CLIENT_ID`, `OTO_MCP_DCR_GROK_CLIENT_ID`, sans
  valeur par défaut. Absente : cet assistant est refusé, en le nommant. Aucune posée :
  `registration_endpoint` n'est pas annoncé. Mal formée : le serveur refuse de démarrer.
- **Journal** : un refus écrit son motif et l'hôte de l'adresse refusée, jamais l'adresse.
- **Aucun repli** : Logto injoignable, la description rend une erreur 500.
- **Débit** : la limite globale (`limite_debit`, classe `anonyme`, par adresse) ; pas de
  borne propre à la route.

**Créer l'application d'un assistant** : `oto-mcp maintenance assistant-logto le-chat`
(ou `grok`), puis `--appliquer` (`docs/commands.md`) ; poser la ligne affichée dans
l'environnement de l'instance, redémarrer.

Les applications « DCR · » créées par une version antérieure ne servent plus à de nouveaux branchements : après la montée, remplacer leurs adresses de retour, dans la console Logto, par une adresse de l'instance qui ne sert à rien d'autre. Une session en cours se renouvelle encore ; une liste d'adresses vide, ou la suppression de l'application, la couperait.

**Gemini** ne s'inscrit pas lui-même : il affiche une adresse de retour propre à la
personne et lui demande un identifiant et un secret. L'exploitant crée son application par
la même commande, une par personne ; la route ne l'admet pas.

## Administration de la plateforme : session interactive ET second facteur (CASA 3.3.1)

**Réglage d'instance, éteint par défaut** (`OTO_ADMIN_MFA`, non posé = `off`) : la règle
ci-dessous ne mord que sur une instance qui s'y inscrit — `report` d'abord, puis
`enforce`. Sans déclaration, le tronc est inchangé : un opérateur exerce son rôle comme
avant, sous jeton compris, et Logto n'est jamais lu.

**La règle** (sous `enforce`) : un compte `admin` ou `super_admin` n'exerce son rôle plateforme que dans
une **session Logto interactive** (JWT vérifié) d'un compte qui a un **second facteur
fort enrôlé** (`Totp` ou `WebAuthn`). Sinon il lit `member`, à chaque requête. Exigence
CASA AL1 3.3.1 (« le MFA est imposé à tout compte d'administration ») ; code :
`oto_mcp/garde_admin.py`, tests : `tests/test_garde_admin.py`.

- **Un seul point** : `access.scope.role_effectif`, d'où dérivent TOUS les prédicats
  plateforme (`is_platform_operator`, `is_super_admin`, l'escalade
  `roles.is_platform_admin` vers les orgs tierces, la consultation « en tant que » et son
  écriture acceptée, la visibilité des `oto_admin_*`). La garde s'y applique en DERNIER,
  après `OTO_MCP_ADMIN_SUB` et le verrou des jetons de délégation : le compte de
  bootstrap n'y échappe pas. Couvre donc les routes `/api/admin/*`, les outils
  `oto_admin_*` et toute règle future, sans drapeau par route. Un tripwire appelle toute
  branche d'autz à plancher plateforme du registre sous un jeton d'API et exige le refus
  nommé ; un second refuse une comparaison de rôle plateforme littérale hors du seam.
- **Refusés** : un jeton `oto_` (utilisateur, clé d'org) — il ne passe aucun second
  facteur ; une session dont le compte n'a aucun facteur fort (`BackupCode` seul ne compte
  pas ; un code par SMS ou e-mail ne compte pas non plus, par choix : seuls TOTP et
  WebAuthn ouvrent l'administration) ; une session dont
  les facteurs sont illisibles (Logto injoignable, compte d'un tenant tiers dont nous
  n'administrons pas l'annuaire) — **fail-closed**.
- **Le seul chemin non interactif** : un jeton de **délégation** (travail du runner)
  garde le rôle de son porteur PENDANT l'appel d'un `oto_admin_*` que son agent nomme
  (`platform_tools`, `verrou_org.outil_admin_permis`, déjà tracé), et seulement si ce
  porteur a lui-même un facteur enrôlé — quel que soit `OTO_VERROU_ROLES_PLATEFORME`.
  Hors de ces outils, `member`. Les secrets de worker et les identités de service n'ont
  aucun rôle de compte : rien ne change pour eux (`_require_sub` les refuse déjà).
- **Le porteur seul** : la garde juge le rôle de celui qui a présenté le bearer de la
  requête, jamais celui d'un tiers (lister les opérateurs reste exact). Il est posé
  POSITIVEMENT à chaque branche de `api.base._authenticate` (rejeu compris) et lu, sur la
  face MCP, sur le jeton vérifié par FastMCP (`client_id="oto_api_token"` / `token_id` =
  jeton d'API). **Hors requête** (scripts, maintenance, boucles de fond) : aucun porteur,
  rien n'est borné. Deux portes agissent sous un sub sans bearer et restent donc hors
  de la garde : le worker des travaux Jev (`jev_jobs_worker`, sous le sub du travail
  émis plus tôt) et l'upload signé (`api/uploads.py`, une URL frappée en session) —
  aucune n'est une surface d'administration, mais un travail d'opérateur y garde son
  rôle.
- **Les facteurs** : `GET /api/users/{id}/mfa-verifications` (API de gestion, credential
  `OTO_MCP_LOGTO_M2M_*`, `auth.annuaire.facteurs_2fa`), sur l'identifiant Logto du JWT
  (avant le drain d'alias), délai 5 s par appel (jeton de gestion compris), une seule
  lecture à la fois par compte. Cache par compte : 5 min positif, 1 min « aucun
  facteur », 10 s panne. `reset_user_mfa` le vide, comme toute empreinte de facteurs
  posée (`revocation_2fa.poser`, changement constaté par le webhook Logto). Payé
  uniquement pour un compte dont le rôle EN BASE est `admin`/`super_admin`.
- **Le refus se dit** : `PLATFORM_ADMIN`, `SUPER_ADMIN`, `LIBRARY_PUBLISHER`,
  `PLATFORM_OPERATOR_OPT` et les règles de tenant rendent `403` avec un code nommé —
  `admin_interactive_session_required`, `admin_mfa_required` (enrôler TOTP ou clé
  d'accès, se reconnecter), `admin_mfa_unverifiable` (réessayer) — au lieu de « réservé à
  un admin plateforme ».
- **`OTO_ADMIN_MFA`** : non posé ou vide = `off` (défaut du tronc) ; `report`
  (journalise ce qui serait retiré, ne retire rien) ; `enforce`. Une valeur POSÉE mais
  inconnue vaut `enforce`, sur le modèle des verrous de délégation : une faute de frappe
  dans une déclaration qui voulait fermer n'ouvre pas l'administration. Lu à chaque
  requête ; en changer demande un redémarrage du processus (environnement).
- **S'inscrire** (une instance) : poser `OTO_ADMIN_MFA=report`, relever dans le journal
  (`garde admin (report)`) les opérateurs qui perdraient le rôle ; quand chaque
  `admin`/`super_admin` a enrôlé TOTP ou une clé d'accès ET s'est reconnecté, passer à
  `enforce`.
- **La nomination** (`garde_admin.refus_promotion`) : sous `report` ou `enforce`, nul
  n'est NOMMÉ `admin` ou `super_admin` sans facteur fort enrôlé — sinon un compte
  porterait un rôle qu'il ne peut exercer, et le relevé de `report` le découvrirait après
  coup. Lecture fraîche chez Logto (le cache n'est pas consulté). `enforce` refuse en
  `409 admin_mfa_required_for_promotion`, et les facteurs illisibles en
  `403 admin_mfa_unverifiable` (fail-closed, réessayer) ;
  `report` journalise (`garde admin (report) : … nommé`) et laisse passer ; `off` ne lit
  rien. Rétrograder vers `member` passe toujours. Les chemins qui écrivent `users.role` :
  - `platform.user.set_role` (`users_admin._set_role`) — la route
    `POST /api/admin/users/{sub}/role` et `oto_admin_user op=set_role` partagent ce
    handler : gardé ;
  - `scripts/migrate_admin_to_super.py` (maintenance, `admin` → `super_admin`) : chaque
    compte jugé ; en `enforce`, un seul refus et rien n'est écrit ;
  - `OTO_MCP_ADMIN_SUB` n'écrit rien en base : c'est un rôle effectif, borné à chaque
    requête par la garde ci-dessus (le compte d'amorçage n'y échappe pas) ;
  - la fusion de deux identifiants (`db.users.migrate_sub`, bascule de tenant) reporte
    le rôle le plus fort sur le nouvel identifiant : elle transporte un rôle existant,
    elle n'en nomme pas — non gardée, et bornée à la requête comme tout opérateur.
- **L'alerte** : tout changement de facteur d'un compte `admin`/`super_admin` (webhook
  Logto, remise à zéro par un opérateur) part par courriel au titulaire et aux autres
  admins, au journal et au suivi d'erreurs (une empreinte par événement), quel que soit
  `OTO_ADMIN_MFA` (§ Double authentification changée).

**Pourquoi « enrôlé » et pas « utilisé dans cette session »** : Logto re-vérifie le
facteur enrôlé à chaque connexion (§ MFA par org, `guardMfaVerificationStatus`), et le
jeton d'accès ne porte pas le niveau d'authentification (pas d'`amr`, pas de step-up
`acr_values`). Le lire demanderait un claim posé par le script de claims du tenant — un
changement de configuration Logto, hors de ce lot. Limites restantes, à dire telles
quelles :

- une session ouverte **avant** l'enrôlement continue de produire des jetons par
  rafraîchissement sans avoir vu le facteur : après l'enrôlement, se déconnecter partout ;
- la garde vérifie qu'un facteur fort est ENRÔLÉ, pas qu'il a servi à la connexion : une
  connexion par un fournisseur social (Google) d'un compte qui a un facteur enrôlé peut
  ne pas le présenter. Une évolution prévue lira le contexte d'authentification du jeton
  (`acr`) ;
- la récupération par lien magique (e-mail) reste mono-facteur (§ MFA par org, Limite) ;
- les agents hébergés d'un opérateur qui appellent un `oto_admin_*` doivent le nommer
  dans `platform_tools` : hors de cette liste, ils lisent `member` même en mode
  `report` du verrou des rôles ;
- **prérequis d'`enforce`** : tout compte `admin`/`super_admin`, et le sub de
  `OTO_MCP_ADMIN_SUB`, doit avoir enrôlé TOTP ou une clé d'accès AVANT le passage à
  `enforce` — sinon il perd l'administration à la première requête (récupérable :
  enrôler, se reconnecter ; ou revenir à `OTO_ADMIN_MFA=report` le temps de le faire).
  Un opérateur dont le seul second facteur est un code par SMS doit enrôler TOTP ou une
  clé d'accès en plus.

## MFA par org## MFA par org (« une org impose le 2ᵉ facteur à ses membres »)

But : un `org_admin` peut rendre le MFA **obligatoire** pour tous les membres de
son org. Décision d'archi (vérifiée contre le source Logto `@logto/core@1.38.0` +
l'instance live) :

- **On garde le login ordinaire** (token de resource, org résolue côté serveur, org
  fluide — ADR 0023/0038). PAS de token org-scopé. Le MFA d'org de Logto est évalué
  pendant la sign-in experience sur **l'appartenance** de l'user (agrégation de TOUTES
  ses orgs), pas sur l'org du token — cf. `mfa.ts::isMfaRequiredByUserOrganizations`.
- **Deux réglages combinés** :
  1. **Tenant, une fois** : `mfa.organizationRequiredMfaPolicy = Mandatory` sur la
     Sign-in Experience de `auth.oto.ninja` (`PATCH /api/sign-in-exp`). **Inerte** tant
     qu'aucune org n'a `isMfaRequired`. Défaut rétrocompat = `NoPrompt` (aucun effet).
  2. **Par org** : une **organization Logto MIROIR** avec `isMfaRequired=true` +
     ses membres synchronisés **par `sub`**.
- Résultat : dès qu'un membre appartient à ≥1 org à MFA, Logto le force à enrôler +
  utiliser un 2ᵉ facteur à **chaque login** (le gate général `guardMfaVerificationStatus`
  fait re-vérifier le facteur à chaque sign-in). Le **switch d'org** ne redéclenche
  rien (résolution serveur, pas de nouveau token).

Implémentation :

- Source de vérité = PG oto : `orgs.require_mfa` (drapeau) + `orgs.logto_org_id` (id du
  miroir). L'org Logto n'a **aucune autorité** (juste l'enforcement au login).
- `mfa_mirror.py` = provisioning + sync (client Management API organizations, réutilise
  le M2M `auth.annuaire._mgmt_token`). `ensure_mirror`/`disable_mirror`/`sync_members` ;
  `on_membership_changed(org_id)` branché sur `org_store.add/remove_org_member`
  (import paresseux, best-effort). ⚠️ Le roster miroir = **tous** les membres, jamais
  filtré sur `org_members.is_active` (ce flag = l'org active par défaut du sub, pas
  l'appartenance).
- **Le MFA d'org est une capacité du tenant `oto`** (arbitrage #274, 11/08) : le miroir
  vit dans NOTRE Logto, donc un membre venu d'un **tenant tiers** (sub qualifié
  `slug:sub`, ADR 0052 L2) n'y est pas inscriptible — et il n'en a pas besoin, son
  émetteur applique sa propre politique. `_split_members_by_tenant` l'écarte du roster
  (le SEUL filtre en plus du tenant : aucun rapport avec `is_active`). Ce n'était pas
  cosmétique : `POST …/users` poste tout le roster d'un coup, donc UN sub qualifié
  faisait échouer la synchro de **toute l'org**, en silence (chemin best-effort). Le
  filtrage est **constatable** — `org.mfa.get` rend `members_other_tenant` (un
  filtrage muet ferait dire « MFA actif » à une org mixte). Les deux helpers de fil
  (`_add_logto_members`, `_remove_logto_member`) refusent en plus un sub qualifié
  (`tenancy.require_primary_tenant` → `ForeignTenantDirectory`), même garde que
  `auth.annuaire.logto_user_primary_email` : administrer un annuaire tiers demanderait
  ses credentials de management, que la table `tenants` ne porte pas.
- Capacité `org.mfa.{get,set}` (`capabilities/orgs/mfa.py`) → `oto_get/set_org_mfa`
  + REST `/api/orgs/{id}/mfa` (`ORG_MEMBER`/`ORG_ADMIN`). **Pas de fail-open** :
  activation = provisionner AVANT le drapeau (Logto plante → drapeau non posé) ;
  désactivation = baisser `isMfaRequired` AVANT le drapeau (Logto plante → reste
  enforced). Exposé en lecture dans `oto_whoami` + `/api/me` (`active_org_require_mfa`).
  Toggle dashboard : `OrgMfaCard.vue` sur `/org`.

Limite : la **récupération par magic-link email** reste un mono-facteur (backlog, cf.
`infra/docs/logto.md`). Le vrai **step-up par appel** (`acr_values`) n'existe pas dans
Logto → non implémentable côté serveur ; l'enforcement est donc au **login**.

## `email_verified` dans `GET /api/me`

`GET /api/me` sert `email_verified`, lu dans le claim OIDC du **jeton d'accès** Logto de la
requête (le script de claims du tenant le pose vrai dès que `primaryEmail` existe) : aucun
appel à l'API de gestion, aucune colonne. `_authenticate` (`api/base.py`) le pose avec le
compte qui le porte, `email_verifie_de(sub)` le rend. **`null` = inconnu, jamais un faux** :
jeton API (`oto_`), jeton sans le claim ou d'une autre forme qu'un booléen (journalisé), et
« voir en tant que » (le jeton est celui de l'opérateur, pas de la cible).

**L'adresse enregistrée (`users.email`) ne se remplace que par une adresse dite vérifiée**
(`db.users.upsert_user`, les deux faces) : un jeton où `email_verified` n'est pas `true`
remplit une ligne neuve ou sans adresse, et ne change jamais celle qui y est. Quand le jeton
n'a pas le claim, l'adresse primaire de l'annuaire de l'installation est lue hors de la
requête (`auth/adresse_annuaire.py`) : la même que celle du jeton, elle remplace. Un compte
d'un annuaire tiers qui n'émet pas le claim garde l'adresse de la première connexion. Sur un compte `admin` ou `super_admin`, le remplacement
est signalé à l'ancienne adresse, aux autres admins de la plateforme et au suivi d'erreurs
(`auth/alerte_adresse_admin.py`, #1986).

## CUTOVER ADR 0040 (2026-07-06) — `.ninja` ↔ `.cx` inversés

> **⚠️ CUTOVER ADR 0040 (2026-07-06) — `.ninja`↔`.cx` inversés.** Désormais **PROD =
> `mcp.oto.cx`** (:9103, audience canonique `mcp.oto.cx/mcp`, dashboard `manage.oto.cx`) et
> **PREPROD = `mcp.oto.ninja`** (:9105, audience `mcp.oto.ninja/mcp`, dashboard `manage.oto.ninja`).
> DB découplée (backends inchangés, seuls domaines/audiences/dashboards ont basculé ; prod
> reste sur l'instance PG managée). ⚠️ **Logto = 2 instances** : la vraie prod/preprod = **`auth.oto.ninja`**
> (creds SOPS `LOGTO_NINJA_MGMT_*`), PAS `auth.oto.zone`. Les mentions `mcp.oto.ninja=prod`
> ailleurs dans ce fichier sont **antérieures au cutover**.
>
> ⚠️ **`MCP_AUDIENCE_ALT` est une LISTE (virgules) : ÉTENDRE, jamais remplacer.** Un
> `sed 's|^MCP_AUDIENCE_ALT=.*|…|'` écrase les audiences déjà déclarées — sans erreur au
> boot, le service démarre : la casse ne se voit qu'au premier `invalid_token` d'un client.
> Vécu 03/08 (un tenant tiers) : la preprod portait `mcp-canari.oto.ninja/mcp`, l'écraser aurait coupé
> le canari. Chaque environnement a SA liste (`/opt/oto-mcp/.env` ≠ `/opt/oto-mcp-canari/.env`) :
> poser une audience sur l'un ne la pose PAS sur l'autre — le symptôme est alors « ça marche en
> prod, pas en preprod ». Même règle pour tout env-liste partagé (`OTO_MCP_CORS_ORIGINS`,
> `MAILER_FROM_DOMAINS`, SPF, redirect URIs OAuth) : lire la valeur, y ajouter, réécrire.

## Ligne de stack (reprise du CLAUDE.md, 2026-08-31)

- Auth = JWT Logto (`RemoteAuthProvider + JWTVerifier(jwks_uri=…, algorithm="ES384")`)
