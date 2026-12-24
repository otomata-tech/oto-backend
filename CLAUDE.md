# oto-backend — paquet `oto-mcp`

Le backend d'oto, **produit central et déployable** (SaaS ou on-premise : `Dockerfile`, config 100 % par env) : un
serveur MCP (Streamable HTTP, toujours authentifié Logto) qui expose les connecteurs **oto-core** (`oto.tools`, importés
directement — aucune dépendance à la CLI) et une face REST `/api/*` sur le même service. **Prod** = `mcp.oto.cx`,
seule instance servie : `main` n'est que le tronc (CI seule), un tag `vX.Y.Z` est le seul déploiement (doc d'infra privée) ; le tableau de bord servi aux utilisateurs vient de `config.dashboard_url()`.

> **Ce fichier est une CARTE, pas un journal** : où vit quoi, les règles en vigueur, les pointeurs — ni date ni récit
> d'incident ; l'histoire qui a produit chaque règle vit dans `docs/` (index en bas). **Un lot qui change un concept
> met à jour le doc du concept dans le même commit**, pas la carte. **`docs/conventions.md` se lit avant d'écrire du
> code ici.** **Ce dépôt est PUBLIC** : on n'y écrit **jamais** un nom de client ou de partenaire, une adresse,
> un identifiant de compte, d'organisation, de run ou d'infrastructure réels, ni une adresse IP de tiers — on
> écrit la **forme** ou la **classe**. C'est une règle d'écriture, pas un contrôle : **rien ne l'attrapera à
> votre place.**
>
> Les décisions de conception vivent dans `docs/`.
>
> **Le cœur TypeScript (`oto-now/oto-core`) mène, ce dépôt le rejoint.** Une notion nouvelle (droits, contenu, agents,
> connecteurs) se conçoit d'abord là-bas ; ici, on reprend ses noms, ses règles et ses contrats. Avant de changer un
> comportement, lire ce que fait le cœur (`docs/conception/` et le code) et s'y conformer ; un écart voulu se justifie
> dans la PR. Un correctif urgent n'attend pas. ⚠️ Dans la suite de ce fichier, « oto-core » désigne un **autre**
> paquet : la bibliothèque **Python** de connecteurs (`oto-now/connectors`, publiée sur PyPI sous ce nom).

## Stack & environnement

Python `>=3.12` · `fastmcp[apps]>=4.2.6,<4.3` + `mcp>=2.3,<2.4` (plancher ET plafond : monter de version est un acte) · `psycopg[binary]`
+ `psycopg-pool` · JWT Logto ES384 · `oto-core[anonymize]` **pinné sur un tag git** (`pyproject.toml`).
⚠️ **Ce qui s'installe, c'est `uv.lock`** (versionné) : la CI fait `uv sync --frozen`, tout changement du manifeste
— pin oto-core compris — se fait avec `uv lock` dans le même commit (`uv lock --check` en CI), et `GET /api/version` dit
si l'installé égale le verrou (`deps_conformes`) · le pin est édité par tous les contributeurs → bumper en
**superset**, garder la version haute à tout conflit (`docs/verrou-dependances.md`).
⚠️ `.venv` est **partagé** et porte une copie figée d'oto-core : une grappe de rouges sur les connecteurs récents est un
venv en retard sur le pin — la suite le dit (bannière `PIN oto-core`, tests `exige_pin_oto_core` non concluants) ; ne
pas trier au message, ne pas muter le venv : `docs/commands.md` §Pin oto-core → « Faux rouge ».
⚠️ Les rows PG sont des **dicts** — `r["col"]`, jamais `r[0]`.
⚠️ **Toute variable lue est inventoriée** (`oto_mcp/env_inventory.py`, `.env.example` en dérive) ; ce qu'une instance
émet sous son nom — adresses, email, marque, contrats — n'a **aucun défaut** : non déclaré, refus de démarrer, prod et
dev compris (`identite_instance.py`, #968).

## Architecture

```
oto_mcp/   server.py (FastMCP + uvicorn, montage /api + tools) · config.py (require_env, domaines, dashboard_url)
  capabilities/ les CAPACITÉS, par domaine · api/ la TABLE de routes (ordre = contrat) + 1 handler/domaine
  auth/ qui parle, comment un credential s'acquiert · connectors/ la GOUVERNANCE (activation, sélection, identités)
  providers/ le REGISTRE, 1 déclaration/connecteur, reste PUR · tools/ 1 module/connecteur · fod/ clients FOD
  datastore/ le spine de records typés · middleware/ la chaîne MCP — l'ORDRE d'enregistrement est un contrat
  access/ rôles, contexte, cascade, quotas (surface plate) · org_store/ le palier ORG · db/ le store PG (surface plate)
deploy/    unités et timers systemd (/opt/oto-mcp, :9103), scripts de déploiement et d'ingestion
```
⚠️ **Le dossier d'un fichier EST son domaine** : ≥ 4 fichiers au même marqueur → package, `tests/` en miroir, jamais de
ré-export à l'ancien chemin (`docs/conventions.md` §Où vit un fichier). **4 couches à sens unique** :
backend-core (`db`, `credentials_store`, `org_store`, `access`, `crypto`, `providers`, `auth.hooks`) ← adaptateur MCP,
adaptateur REST, runtime connecteurs — jamais l'inverse, et par interface. ⚠️ Une opération sur deux faces s'écrit UNE
fois, comme **capacité** : **une route neuve naît capacité**, pas dans `api/` ; **secret brut jamais en
argument MCP** ; la table de routes est **figée** (`docs/architecture.md`, `docs/couches-et-capacites.md`).

## Auth, rôles, coffre, REST & version servie

JWT Logto **ES384**, discovery RFC 9728 qui annonce l'émetteur Logto, client MCP inscrit chez Logto par **CIMD** (Logto ≥ 1.44 exigé), DCR RFC 7591 pour les clients sans CIMD sous le domaine de l'émetteur (`auth/inscription_dynamique.py`) ; au-dessus des orgs, l'étage **tenant** · ⚠️ **on n'étend plus le tenant** : ni capacité, route, table,
colonne, rang de cascade, marque ou réglage par tenant neufs — un besoin « par tenant » se traite par instance ou
par org, retirer reste permis ; gelé par `tests/test_tenant_ne_s_etend_plus.py` (`docs/tenants.md` §Convention). ⚠️ Logto de prod = **`auth.oto.ninja`**, pas `.zone` · ⚠️ **on n'annonce que ce qui SIGNE** :
le PRM porte l'`issuer` (`LOGTO_ENDPOINT` + `/oidc`), jamais un autre domaine du même Logto — l'`iss` de RFC 9207
et la métadonnée RFC 8414 divergeraient sinon ; « openid » sans `resource` = jeton opaque, 401 (`docs/auth-logto.md`) · ⚠️ **un env-liste s'ÉTEND, ne se
remplace jamais** (`MCP_AUDIENCE_ALT`, `OTO_MCP_CORS_ORIGINS`, `MAILER_FROM_DOMAINS`, SPF, redirect URIs), chaque env
ayant la sienne (`docs/auth-logto.md`, `docs/tenants.md`).
Paliers `member < admin < super_admin` · ⚠️ **sous `OTO_ADMIN_MFA=enforce` (réglage d'instance, non posé = `off`),
`admin`/`super_admin` ne s'exercent qu'en session Logto avec un second facteur enrôlé** : jeton `oto_`, compte sans TOTP
ni clé d'accès, Logto injoignable ⇒ `member`, au seam `role_effectif` (`garde_admin.py`, `docs/auth-logto.md`
§Administration de la plateforme) ; clé résolue à chaque appel par le **walker unique** `access.walk_cascade`
(`perso > cross-org > équipe active > org > tenant > plateforme`), jamais recopié ; un credential qui se **pose** est
**multi-compte** · ⚠️ compte nommé introuvable ⇒ « introuvable », **jamais un repli plateforme silencieux**
(`docs/roles-and-resolution.md`, `docs/connector-vault.md`) · ⚠️ `connector_settings` est en clair et **refuse toute clé
de forme secret** : un secret d'application OAuth de l'instance va au coffre (`auth/app_instance`, `docs/connector-vault.md`).
**Mettre un compte en pause** (03/09/2026) : le cran qui manquait entre « vivant » et « supprimé » — et **la
suppression d'un compte n'existe pas** comme geste à part : hors l'étape 4 de `migrate_sub`, un compte ne part
qu'avec l'**effacement de sa seule org** (`org.erasure`, `docs/effacement-d-org.md`). Un
compte en pause ne peut plus rien faire **dès la requête suivante, jeton déjà émis compris** (les deux branches
d'`api.base._authenticate`, la levée d'`upsert_user`, et un middleware MCP sur **`on_request`** — pas `on_call_tool`,
sinon un compte sorti lirait encore les instructions d'org du handshake) · ⚠️ **rien n'est détruit ni détaché** :
appartenances, projets, documents, coffre et journal restent et le désignent toujours · ⚠️ **aucune
résurrection automatique** : `upsert_user` refuse de recréer une ligne dont la **chaîne** d'alias mène à un compte en
pause, `migrate_sub` refuse la fusion **dans les deux sens, acte d'opérateur compris** · ⚠️ **le drain d'alias ne s'en
charge PAS** (son prédicat de vivacité est l'existence de la ligne, qu'une pause conserve) · ⚠️ **les sièges ne
bougent pas parce qu'il n'y en a aucun** (forfaits plats par org) · ⚠️ **pas un org_admin** — un compte n'appartient
pas à une org ; c'est l'admin de **tenant**, sur les comptes du sien (`docs/comptes-en-pause.md`).
**Désactiver un tenant** = `oto_admin_tenant op=disable` (REST `POST /api/admin/tenants/{slug}/disablement`),
**jamais** vider son `issuer` : l'état `tenants.disabled_at` est lu à chaque requête par la garde d'identité unique
(`garde_identite.refus`, sub canonique, toutes portes : REST, MCP, upload signé), et le geste révoque les jetons `oto_` de ses comptes et suspend ses orgs (origine marquée, `enable` ne lève que celles-là) · ⚠️ un ancien identifiant de NOTRE annuaire redirigé vers un compte du tenant est
coupé aussi — retirer l'émetteur ne le voyait pas (`docs/tenants.md` §Désactiver un tenant).
`/api/*` sous le même `JWTVerifier` que `/mcp` ; `GET /openapi.json` **dérivé** du registre de capacités ; un jeton
`oto_` peut naître **porté** · ⚠️ **CORS : aucune liste dans le code**, chaque instance déclare `OTO_MCP_CORS_ORIGINS`
(`docs/rest-api.md`). Une étiquette de version unique sur trois surfaces (`GET /api/version`, `info.version`
OpenAPI, en-tête **`X-Oto-Version` de chaque réponse**) · ⚠️ elle dit **ce que le processus exécute**, pas ce qu'un run
vert a déployé (`docs/version-servie.md`).

## Org active, équipes & propriété

« Org active » = trois notions — session (MCP) / consultation (REST, `X-Oto-Org`) / maison — résolues par le **seam
unique** `access.current_org(sub)` · ⚠️ toute résolution d'action passe par ce seam, **scopé sur l'acteur courant**,
jamais pour l'état d'un tiers. Groupes avec chef d'équipe, droits centralisés dans
`roles.py` (`platform_admin ⊇ org_admin ⊇ group_admin ⊇ member`), procédures d'équipe via le store unifié
`org_store.<fn>('group', …)`, **la garde suit le verbe** (écrire = membre, supprimer = chef) · ⚠️ **invariant
monotone** : l'équipe rétrécit ce que l'org expose, jamais l'inverse.
`ownership.py` = seam unique de la ressource possédée (`owner_type∈{user,group,org}` + `resource_grants`
deny-by-default) ; **deux plans**, `can_access` (contenu) vs `can_govern` (gouvernance) ; le **projet** est le
conteneur de travail possédé · ⚠️ une liste de contenu scope sur `active_owner(current_org)`, **jamais
`owner_pairs()`** — fuite fail-open · ⚠️ **plus d'org perso** (05/11/2026) : l'inscription
sans invitation pose une org ORDINAIRE (`org_store.ensure_home_org`, marquée `auto_created`), on ne quitte pas
sa dernière org · ⚠️ **dans une org, une liste rend l'org, ses équipes, et MES objets perso créés en elle**
(`ownership.mes_objets_ici`) ; la **maison** — où se listent ce qui n'a pas d'org de création et les partages
faits à la personne — est l'**org active** (`org_store.home_org`) ; les lentilles « moi » sont servies dans toute org
(`docs/ownership.md`).

## Outils servis : visibilité, guides, journal

Denylist `(sub, org active)` dans `session_visibility.py`, appliquée au handshake ; régime **« non-sélectionné =
masqué »** ; `PROTECTED_TOOLS` (`tool_visibility.py`) = jamais masquables ; stdio local = accès complet · gouvernance,
**pas une barrière de sécurité** · ⚠️ `BETA_TOOLS` = population **choisie** (option `beta` posée par un
admin), **fail-closed**, **noms neufs seulement** · ⚠️ **un contrat servi ne se durcit pas en place, il se double** :
l'héritée garde son défaut écrit dans sa description, la stricte l'exige.
**Agent readme** = prose injectée à chaque session, cumulée plateforme → org → équipe → user, éditée par la seule
surface `me.guide{,s}` ; **procédure** = guide nommé chargé à la demande, qui embarque son schéma
(le « digest d'ouverture » a été retiré le 10/09/2026, oto#159) · ⚠️ l'injection au handshake **n'est pas garantie** : le bloc A est un socle ≤ 2 000 c. (budget CI
`tests/test_instructions_budget.py`) qui pointe le guide `notice` et `oto_context` ; tant que `oto_context` n'est pas lu depuis la
dernière modification du README de l'org de l'appel, **chaque réponse d'outil le rappelle en tête** (`rappel_contexte.py`, sans état) · ⚠️ guides = **tout-DB** (dans `nodes` ; la table `guides` est sortie
du code le 23/09/2026, oto#239, et retirée des bases par la révision 0051),
`oto_mcp/guides/*.md` sont les **seeds** : le semis de démarrage empreinte ce qu'il pose, met à jour un guide dont la
base n'a pas bougé, CONSERVE et signale une base éditée — défauts servis par `oto_admin_guides_semis`, geste unique
`scripts/aligner_guides_plateforme.py` (oto#236, `docs/guides.md`, `docs/alias-deprecies.md`).
`ToolCallLogger` journalise chaque appel dans `tool_calls` (identité = `sub` ; **émetteur déclaré** = client MCP sous
`args._client` + `token_kind`, lisible jamais opposable), lu par trois lentilles (membre / org / plateforme) ; exceptions vers **Sentry** · ⚠️ ne trace ni la connexion d'un connecteur ni `tools/list` → **compte actif
≠ usage** · jamais un jeton en clair ; la table est la **source de vérité des exécutions**.

## Données & autres sous-systèmes

- **SIRENE stock** : le stock INSEE complet, DuckDB sur parquet depuis l'Object Storage — tools `fr_stock_*`
  + REST `/api/sirene/*` (**routes figées**, `oto-cli`/`oto-core` en dépendent) · ⚠️ chercher une boîte = `fr_search`,
  le parquet sert lookups et bulk · ⚠️ `categorie_entreprise` est celle du **groupe** (`docs/sirene-stock.md`).
- **Datastore** : PG/JSONB natif, tools `data_*` + REST `/api/datastore/*` (100 % dérivée), découpé par
  coutures (`db/datastore_ns` = le tableau, `db/datastore` = les lignes, `datastore/core` compose) · ⚠️ **une pose de
  schéma remplace**, éditer = `data_patch_schema` · ⚠️ **une colonne se DÉCLARE avant de s'écrire** (oto#124) : une
  colonne non déclarée est refusée sur tous les tableaux (`unknown_column`, `datastore/colonnes_non_declarees.py`),
  un lot refusé ENTIER ; l'existant a été gelé par `scripts/figer_colonnes.py` (le geste d'une base née avant la
  règle), un tableau neuf naît avec son schéma (`data_create_datastore(schema=…)`, `POST /api/datastores`) ·
  ⚠️ **le format déclaré fait contrat partout, plus aucun réglage** (oto#124) : options, forme des valeurs,
  couches, sous-records fermés sont refusés (`datastore/validation_complete.py`) ; **on juge ce que le geste
  ÉCRIT**, jamais ce que la ligne porte ; `unknown_columns` refusé à la pose · ⚠️ **AJOUTER sur une clé métier
  déjà portée est refusé** sans `upsert=true` (409 `business_key_exists`, oto#141) ; la DÉSIGNER (`id=`, `key=`)
  modifie sa ligne · ⚠️ **écrire la couche
  `origine` se DÉCLARE**
  (`origine_override=true`, les deux faces + au mint d'un upload signé) : la poser sans le dire est refusé — ce
  n'est pas un droit à obtenir · ⚠️ **une colonne peut EXIGER sa provenance** (`required_layers: ["comment"]`, oto#75) : la valeur non
  vide ne s'écrit pas sans la couche, sur les deux faces — capacité livrée, **aucun tableau n'exige de couche**
  (quatre la déclarent VIDE, ce qui n'exige rien et **reste accepté à la pose**) · ⚠️ **un tableau s'adresse par son
  NUMÉRO** (`ns_id`) : un nom est REFUSÉ depuis le 08/11/2026 (`400 datastore_by_name`, `datastore/errors.TableauParNom`, aucun repli) ; les remises (réservation, écriture,
  libération, page, schéma) portent le numéro et `namespace` y est le nom CANONIQUE, plus l'écho de l'adresse reçue
  (`docs/datastore.md`).
- **Browser & cookie-bound** : aucun browser sur la box — **Browserbase** pour l'API privée cookie-bound,
  Unipile pour LinkedIn, le générique `browser` traite un site comme un compte du coffre (`docs/browser-automation.md`).
- **Messagerie** : `unipile` = le **compte**, plus six **connexions** au nom du réseau, noms de tools inchangés ·
  ⚠️ `namespace_of` résout au **plus long préfixe déclaré**, pas au 1er token (`docs/unipile.md`).
- **Google** : `google` = le **compte** (coffre, rappel, app du tenant), plus des **services** (`gmail`, `drive`,
  `sheets`, `calendar`, `tasks`, `chat`, `bigquery`, `google_ads`, `search_console`) qui l'empruntent (`credential_of`) et demandent chacun **ses seuls scopes**
  en autorisation incrémentale (`auth/google.SERVICE_SCOPES`) · ⚠️ un outil de service refuse un compte qui n'a pas
  autorisé CE service en nommant sa carte, jamais un 403 Google muet (`connectors/docs/google.md`, `docs/connector-model.md`).
  · ⚠️ un compte peut être **partagé** par l'org ou l'équipe (consentement d'admin, `scope=org|group`) : résolution membre → équipe active → org, jamais le compte personnel d'un autre.
- **Email per-org** : `scaleway` (TEM) et `resend` en BYO-org, `email_send` route `sender → connecteur → transport` ·
  ⚠️ le front qui héberge une org est **dérivé de l'org cible** (`docs/email.md`) ·
  ⚠️ avec la clé de l'org, notre pied de page reste **tant que l'org n'a pas déclaré son désabonnement** sur le connecteur ; sur la clé commune, toujours (`docs/email.md`, 12/09).
- **Relance des comptes jamais actifs** : **REST seule** (`oto_admin_outreach`) · ⚠️ comptée par **boîte mail**, jamais
  par compte ni par org — un humain s'inscrit deux fois, et l'index unique `(campagne, sub)` ne voit pas ce doublon-là ;
  tenant partenaire écarté **par la requête** ; la langue se choisit, ne se devine pas (`docs/relance-comptes.md`).
- **Activation d'un tenant** : `oto-mcp maintenance activation`, déclarée par `OTO_ACTIVATION`, fermée par
  `OTO_ACTIVATION_ENVOI` · trois étapes lues dans le journal (`connect`, `first-process`, `recurring`), une fois chacune,
  48 h entre deux · ⚠️ c'est le tenant qui écrit à SES comptes, la relance reste intacte · ⚠️ pas d'envoi sans essai
  reçu pour l'empreinte de CHAQUE étape ; refus partagé avec la relance (`docs/activation.md`).
- **Facturation** : ⚠️⚠️ **tenue par oto-commerce, et son code est SORTI du cœur (#1104)** — ni
  capacité `billing*`, ni runner, ni webhook Mollie, ni identité de facturation, ni variable
  `OTO_BILLING_*`. Le cœur ne pose AUCUN droit (`org_entitlements` : oto-commerce seul, par
  l'API de service ; la `source` d'une ligne est une étiquette obligatoire du producteur, sans
  liste fermée) ; les gestes qui écriraient une clé du catalogue refusent en 409
  `billing_moved` (`docs/droits-declares.md`) · ⚠️ les tables de facturation (`org_subscriptions`,
  `billing_*`) restent en base SANS écrivain, jusqu'à leur export puis leur
  retrait (gestes d'exploitation) ; deux lecteurs : l'export de reprise du commerce
  (`/api/service/billing/export`, tant qu'il l'appelle) et la garde d'effacement d'org · ⚠️ la
  fiche d'org ADMIN sert `billing` = l'état POUSSÉ par le commerce (`db/etat_abonnement.py`),
  jamais une table du cœur · ⚠️⚠️ rien qui s'adresse au titulaire d'une org ne touche une org
  d'un **tenant tiers** · ⚠️ le discriminant est `db.org_tenant_slug`, **union de trois axes**.
- **Recherche & KB** : `oto_search` = LE verbe « retrouver », fusion RRF lexicale + sémantique · ⚠️ invariant
  **« cherchable ⇔ lisible »**, tripwire par source = critère de merge (`docs/search-and-kb.md`).
- **Onboarding & profil** : pas de mode d'accueil, un projet « Découverte » semé à la création de l'org
  perso ; `oto_whoami` avant une action sensible (`docs/onboarding-et-profil.md`).
- **Runner** : l'**état** ici (`run_messages`, `runner_jobs`, `runner_triggers`), la **boucle** dans `otomata-tech/oto-runner`
  · ⚠️ la reprise inter-agents lit le **journal**, jamais le fil (`docs/runner-et-automatisations.md`).
- **MCP Apps, veille** : `prefab_ui` rend les `*_app` (`docs/mcp-apps.md`, `docs/mcp-spec-watch.md`) · ⚠️ **la
  fédération MCP (`kind="mount"`) est RETIRÉE** : trois connecteurs déclarés,
  zéro vivant. Un service distant se joint par le connecteur `api` générique (Custom API), ou s'écrit en connecteur natif —
  ce qu'est devenu `planity`. Ne pas la réintroduire sans une décision de conception explicite.

## Démarrage, silences & infra

**Construire n'est pas démarrer** : `_build_mcp` monte le catalogue, `main()` seul prépare la base
(`_prepare_database()`, une fois par process). **Aucune
instance au niveau module** — un import doit définir, pas travailler (`test_server_construction.py`) · **Au boot, le
DDL additif et rien d'autre**, fail-open étape par étape : un backfill qui casse ne doit pas empêcher le serveur de
répondre, mais il le **dit** dans le journal · ⚠️ **la fenêtre du healthcheck est finie (120 s)** : un travail one-shot
ajouté au boot se mesure **avant** de poser son tag, ce qui n'a rien à faire au boot va en maintenance (`oto-mcp
maintenance …`, timer quotidien **prod seulement**), et **tout ce qui attend un tiers doit avoir un délai maximal à son
propre niveau** — une borne posée au plus profond ne borne rien si les enveloppes au-dessus attendent sans délai
(oto-backend#892) · ⚠️ **le boot se juge sur une base qui existe déjà**, jamais sur une base vierge —
`test_boot_order_replay.py` rejoue la séquence sans les colonnes posées par `ALTER`.
⚠️ **Le refus est bruyant, la divergence est muette** : `scripts/lint_silences.py` (joué par la suite) refuse un
`except Exception` qui ne re-lève, ne journalise ni ne rend un refus nommé ; échappatoire unique `# noqa: SILENT —
<raison>` (`docs/silences-2026-08-27.md`).
**Box Scaleway dédiée** (dépôt `infra`) : oto-backend isolé + Caddy ; DB = PG managé partagé (`<instance>`, DB `<base>`) ;
coffre `connector_credentials` chiffré au repos (AES-256-GCM, master key en Secret Manager au boot) ; S3 pour
avatars/logos · ⚠️ **aucun serveur ne suit le tronc** : un geste `avant` se joue depuis un arbre du SHA du tag, juste avant la
bascule (`docs/deploiement.md`) ; seule une instance déclarée `OTO_ENV=prod` fait tourner les boucles de fond qui agissent
sur un tiers (`boucles_de_fond.py`, `config.est_la_production()`) · **détails machine et procédure de déploiement = la doc d'infra (privée)**, pas ici
(ce repo est public).

## Docs

- `conventions.md` — règles de travail, où vit un fichier · **à lire en premier**
- `connector-model.md` — un connecteur : disponibilité / auth / option · **puis**
- `commands.md` — tests, deploy, logs, inspection DB, pin oto-core, et les pièges qui coûtent une
  heure (venv sans pytest, clone qui teste en réalité le tree partagé, **faux rouges d'un venv en
  retard sur le pin**, registre d'outils vide)
- `architecture.md` — l'arbre des modules, les 4 couches
- `couches-et-capacites.md` — capacités
- `connector-vault.md` — registre, coffre, instances, **garde d'egress** (`OTO_EGRESS_ALLOW`)
- `partage-de-compte.md` — un seul geste « partager » (personne, équipe, org) ; le compte de l'org vs le compte
  prêté, qui ne sert que désigné explicitement ; ce que deviennent les chemins d'avant
- `roles-and-resolution.md` — paliers, cascade de clé
- `groups-and-roles.md` — hiérarchie de droits
- `org-context.md` — session / maison / consultation ; jeton de délégation borné à l'org de son travail
- `ownership.md` — `can_access`/`can_govern`, partages
- `demandes-d-acces.md` — une personne bloquée demande, qui peut accorder approuve d'un geste : le geste
  ordinaire rejoué sous l'identité de qui approuve, cinq `kind`, une demande en attente par cible, 14 jours
- `tool-visibility.md` — denylist, `PROTECTED_TOOLS`
- `auth-logto.md` — Logto, inscription CIMD, jetons `oto_`
- `tenants.md` — l'identité au-dessus des orgs
- `comptes-en-pause.md` — neutraliser un compte sans le détruire : un seul état, aucune
  résurrection automatique
- `orgs-suspendues.md` — arrêter un ESPACE sans rien détruire : six portes gardées
  (capacités, outils, réservation, webhook, cron, projet publié sans login), ce qui reste ouvert et pourquoi
- `limites-de-depense.md` — les limites de dépense du jour (org, équipe, personne) : le commerce décide, le cœur
  applique la liste poussée aux seules clés refacturées (`daily_spend_limit`), fail-open, et rend au commerce la
  personne de chaque appel
- `effacement-d-org.md` — EFFACER une org (RGPD art. 17) : demande, lien au titulaire, 7 j de grâce, purge
  hors processus par le classement de l'export + une décision écrite par table qu'il laisse (refus sinon),
  pierre tombale pour les pièces comptables, comptes dont c'était la seule org, archives froides réécrites
- `contributions-forks.md` — recevoir une PR de fork : trois pièges, pin oto-core sur le tronc
- `deploiement.md` — le modèle tronc unique : main = tronc (CI seule), tag = prod, garde « tronc vert », domaines servis, pièges du tag, gestes d'exploitation
- `namespace-fr.md` — sources `fr_`, deux stocks SIRENE, `dirigeants` vide à trois lectures, `data.oto.zone`
- `rest-api.md` — endpoints, OpenAPI, jetons, CORS
- `jeton-lecture-organisation.md` — le jeton qui ne fait que lire une org, pour la transférer
- `version-servie.md` — dater un changement : les 3 surfaces, les 3 coordonnées qui mentent
- `verrou-dependances.md` — `uv.lock` versionné, installation par le verrou (CI, déploiement), le job hebdomadaire
  au plus récent, et ce que l'installation exacte retire du venv
- `instance-cible.md` — déployer le tronc sur une autre machine (#967) : bibliothèque bleu/vert commune
  (nos gestes figés par un banc), lanceur qui tire les secrets de la cible par nom, amorce,
  workflow à la main par cible, porte en commande forcée, et comment déclarer et monter une cible ;
  aussi le passage de NOTRE box au lanceur (checklist par rôle)
- `noeuds.md` — le NOUVEL univers de contenu : page/tableau/ligne, `props` vs `data`, les deux
  univers côte à côte, l'arrêt de la recopie
- `fonctions.md` — `oto_function` : code pur versionné, publié sous la garde de ses tests,
  exécuté dans un bac à sable Pyodide/Deno sans réseau
- `apps.md` — `oto_apps` : écrans bâtis sur la plateforme, rangés dans un projet (manifeste jugé à l'écriture
  contre les droits de l'auteur, HTML jamais exécuté côté serveur, révisions) — pas des pages de mémoire
- `recettes.md` — `oto_recipe` : un outil de connecteur vers un tableau sans modèle —
  recette versionnée, pages appelées par le corps d'`oto_call`, reçu en comptes, `for_each` sur
  les lignes d'un tableau, dérive surveillée ; un agent hébergé la lance comme tout client
  (identité et org de son travail)
- `waterfall.md` — 6 connecteurs `waterfall_email|phone|company|person|people|tech` : cascade des fournisseurs connectés,
  arrêtée au premier trouvé ; ordre = appel > réglage `steps` de la carte > défaut, clés de l'appelant d'abord ;
  `<ns>_act(op="update_rows")` = la même cascade sur les lignes d'un tableau, écrite en retour
- `datastore.md` — spine PG `data_*`, OAuth Google
- `donnees-par-reference.md` — rien de personnel ni d'URL extérieure en argument :
  le receveur Apollo, les `*_push_rows`
- `datastore-colonne-tableau.md` — sa spec
- `projects.md` — liens, partage, périmètre d'URL
- `search-and-kb.md` — `oto_search`, RRF, grains
- `guides.md` — guides & skills d'org, procédure
- `partages-de-procedure.md` — une procédure partagée par lien : vitrine sans le corps, lecteurs, copie, résumé quotidien
- `commentaires-de-procedure.md` — les commentaires d'un process, à côté du corps : optionnels (aucune version, aucune écriture ne les exige), jamais servis à `op=get` ni à un agent hébergé
- `alias-deprecies.md` — noms doublés, date de retrait
- `compat-surfaces-servies.md` — changement cassant d'une surface servie : métier propre tout de suite, ancienne forme traduite en bordure (`deprecations.py`), réglage d'instance éteint par défaut, trace, retrait au compteur zéro, date de REVUE
- `onboarding-et-profil.md` — Découverte, `me.profile`
- `unipile.md` — split compte/canaux, DSN, identités
- `browser-automation.md` — Browserbase, cookie-bound
- `cle-de-signature.md` — `OTO_MCP_OAUTH_STATE_SECRET` : les familles de jetons qu'elle signe, les empreintes du
  journal qui en dépendent, et sa rotation (l'ancienne clé, `_PREVIOUS`, ne vaut qu'en vérification et pour les
  liens de désinscription des relances, du digest et du résumé des lecteurs)
- `liens-de-fichiers.md` — les liens de fichiers signés : URL présignées du stockage, ou servis sous le domaine de l'instance (`OTO_MCP_FILES_BASE_URL`, `/api/files/{token}`, relais en flux) pour un bac à sable à liste de sortie
- `pennylane-firm.md` — Pennylane cabinet : un jeton pour tout le portefeuille, relais d'upload `/api/relay/{token}` (transit disque assumé, cache anti-doublon), liens par lots servis par un manifeste `/api/relay/batch/{token}`
- `email.md` — envoi per-org, quiet hours
- `relance-comptes.md` — relancer qui n'a jamais rien fait : le comptage, l'exclusion partenaire, l'absence de signal de langue
- `activation.md` — les emails d'activation qu'un TENANT déclare pour ses comptes : étapes, réglage, verrous
- `mcp-apps.md` — `prefab_ui`, convention `*_app`
- `mcp-spec-watch.md` — les SEP, pas les specs
- `runner-et-automatisations.md` — l'état ici, la boucle ailleurs
- `copilot.md` — l'agent intégré à l'application : routes SSE nées capacités, outils de la personne en interne, porte d'approbation sur déclarations, annulation par le journal, appels au modèle réservés puis réglés (`OTO_COPILOT_SUBS`)
- `usage-loop.md` — calllog, feedback, déroulés
- `monitoring.md` — enquête, rétention, Sentry
- `event-loop-perf.md` — les gels mono-loop, et la garde « pas de SQL dans la boucle » (`db/_hors_boucle.py`, stock gelé qui ne fait que rétrécir)
- `lecture-des-fichiers.md` — PDF, Word et Excel se lisent dans un processus jetable, jamais dans le serveur : bornes, places, statuts `unreadable` (définitif) et `busy` (à relancer)
- `silences-2026-08-27.md` — `except` muets, `# noqa: SILENT`
- `lectures-sensibles.md` — un outil marqué lecture sensible : réservé à l'admin MEMBRE de l'org de
  l'appel (aucun passe-droit plateforme), appel direct seulement, une ligne par patient servi écrite
  et validée AVANT de rendre ; journal en ajout seul tenu par un déclencheur, conservé à l'effacement
  d'org, durée posée par la plateforme (≥ 180 j, auditée), lu par la route de service `read_audit` au
  curseur sans perte `(xact_id, id)` (#2029)
- `redaction.md` — rédaction de champs, résultat servi, **un seul canal** (le structuré se mérite)
- `live-migrations.md` — migrations vivantes, base partagée ; un ordre de boot sans rien à faire ne part pas (`db/_ddl_garde.py`, zéro verrou fort sur base à jour)
- `migrations-versionnees.md` — ce que le boot exécute ; une base neuve naît estampillée à la tête du registre Alembic, jamais une base existante (`db/_version_alembic.py`, §5.2), sur des prérequis vérifiés (`db/_prerequis.py`) et sous le tenant primaire que l'instance DÉCLARE (`OTO_TENANT_PRIMAIRE_SLUG`, `docs/tenants.md`) ; un retrait (DROP, non additif) passe toujours par une révision, jamais par un geste manuel (§5.3) ; le registre part d'une RÉFÉRENCE vide et ne garde que les révisions sur lesquelles une base vivante est en retard — une base plus ancienne est refusée en nommant le tag qui la monte (§5.4)
- `role-applicatif.md` — règle « Migrations » du socle : `OTO_MCP_APP_ROLE` absente, rien ne change ; posée, le démarrage ne joue plus de DDL et la livraison joue le schéma (`oto-mcp base preparer`) sous le propriétaire (`OTO_MCP_MIGRATION_DATABASE_URL`, `/etc/oto-mcp/migration.env`) ; table des droits rejouée dans la même transaction (`db/droits_du_role.py` : une table neuve y déclare ses droits), refus de démarrer sous un rôle trop puissant ou incomplet, sonde `maintenance role-applicatif` ; ordre de la bascule et conflits ouverts (index de clé du datastore)
- `sirene-stock.md` — DuckDB sur parquet INSEE
- `connector-test-gate-theirstack-origami.md` — porte de test locale
- `export-perimetre.md` — extraire d'une base partagée tout ce qui appartient à un propriétaire, et rien
  d'autre (chaque table classée, un schéma non couvert REFUSE), puis l'importer dans une base née par
  `oto-mcp perimetre naitre`, AVANT le premier démarrage de l'app (sinon refus nommé, #1161) : tenant en ligne 1, comptes dénudés, secrets rechiffrés, vérification par relecture ; le
  journal d'appels hors de la fenêtre de coupure, par tranches de dates poussées puis diff (#1088)
- `purge-de-tenant.md` — effacer de l'instance partagée un tenant parti sur sa propre instance, en un passage
  (`scripts/purger_tenant.py tout`) : périmètre figé au compte à blanc, base en une transaction, puis journal par lots,
  archives froides réécrites, objets par préfixes de propriétaire ; refus nommés, constat par élément ; annuaire et sauvegardes hors script
- `droits-declares.md` — ce que le cœur applique sans savoir qui paie : catalogue, trois portées (org,
  personne dans l'org, personne partout),
  `value_for` (le plus généreux gagne), défauts déclarés par l'instance (`OTO_ENTITLEMENT_DEFAULTS`)
