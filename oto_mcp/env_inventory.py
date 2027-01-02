"""Inventaire des variables d'environnement lues par ce backend — SOURCE UNIQUE.

oto-backend#968 (ADR 0070, chantier « découpage cœur/commerce »). Trois surfaces en
dérivent, pour qu'il n'existe jamais deux listes qui divergent :

1. `tests/test_env_inventory_complet.py` — un walker AST qui parcourt `oto_mcp/**/*.py`,
   trouve CHAQUE lecture d'une variable d'environnement, et échoue si l'une d'elles
   n'est pas ici. Il ne mord que dans un sens : une entrée d'ici que le code a cessé de
   lire ne fait rougir personne (même asymétrie que `test_org_store_surface_frozen.py`
   FROZEN — un retrait de lecture n'oblige pas à toucher l'inventaire dans le même
   commit).
   Il parcourt AUSSI oto-core au pin : une variable lue par la dépendance au nom du
   serveur se déclare ici comme les autres, et une lecture d'oto-core qui ne concerne
   pas le serveur se range dans `LUES_PAR_OTO_CORE_HORS_SERVEUR`, avec sa raison.
2. `scripts/generer_env_example.py` — régénère `.env.example` depuis `NOMS_FIXES`.
3. Quiconque doit savoir, avant de démarrer une instance, ce qui est vraiment exigé.

## Les 3 classes

- **REQUISE** (a) — le boot ou le premier appel qui en dépend échoue proprement sans
  elle (soit via `config.require_env`, soit « de fait » : une lecture nue suivie d'un
  `raise` nommé au premier usage réel, pas au moment de la lecture — ce sont ces
  sites-là que `refs` pointe).
- **IDENTITE** (b) — ce que l'instance émet SOUS SON NOM : ses adresses, ses emails, sa
  marque, ses contrats. Ces variables avaient un défaut, et ce défaut était le NÔTRE —
  une instance servie ailleurs démarrait en envoyant ses utilisateurs chez nous.
  **Décision du 28/09/2026 (Alexis, #968) — elle remplace celle du 15/09/2026, qui les
  laissait documentées mais facultatives : refus partout.** Aucune n'a de défaut ;
  toute instance, notre production comprise, les déclare (en développement, dans le
  `.env`), et `identite_instance.verifier` refuse le démarrage s'il en manque une. Pas
  de marqueur « instance tierce » : il serait lui-même un défaut à deviner.
- **REGLAGE** (c) — défaut neutre, légitime en toute instance (timeout, cadence,
  taille, rétention, interrupteur, secret optionnel dont l'absence dégrade proprement).
  Un défaut de réglage ne pointe jamais chez nous :
  `tests/test_env_inventory_complet.py` refuse toute lecture dont le défaut littéral
  porte un de nos domaines.

## Les 2 familles dynamiques

Deux endroits construisent un nom de variable au runtime (`f"{x}_ID"`, jamais un
littéral) : le quota par provider (`access/quotas.py`) et le credential de management
par annuaire tenant (`auth/annuaire.py`, dont `OTO_MCP_LOGTO_M2M_ID`/`_SECRET` est
l'instance du tenant PRIMAIRE — les autres viennent de `tenants.logto_mgmt.credential`
en base). Le walker les reconnaît par la FORME de la construction (préfixe/suffixe
littéral autour d'un segment dynamique), jamais par une énumération de noms.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class Classe(str, Enum):
    REQUISE = "requise"    # (a) boot/appel échoue proprement sans elle
    IDENTITE = "identite"  # (b) émis sous le nom de l'instance : déclaré, vérifié au boot
    REGLAGE = "reglage"    # (c) défaut neutre légitime


@dataclass(frozen=True)
class Variable:
    nom: str
    classe: Classe
    # Toujours `None` pour REQUISE et IDENTITE (elles n'ont pas de défaut). Chaîne vide
    # légitime pour (c) quand le code teste `if raw:`.
    defaut: "str | None"
    description: str
    refs: tuple[str, ...]   # "chemin/relatif.py:ligne", au moins une entrée


@dataclass(frozen=True)
class FamilleDynamique:
    """Une famille de noms construits au runtime — jamais un littéral au call site.

    `prefixe`/`suffixe` décrivent la forme (l'un des deux peut être vide) ; `motif`
    est le regex dérivé, utilisé par le walker pour reconnaître la CONSTRUCTION
    elle-même (un `ast.JoinedStr` dont les segments constants collés bout à bout,
    trou dynamique compris, matchent ce motif) — jamais un nom déjà résolu, puisqu'il
    ne l'est pas avant l'exécution."""
    nom: str
    prefixe: str
    suffixe: str
    classe: Classe
    description: str
    refs: tuple[str, ...]

    @property
    def motif(self) -> re.Pattern[str]:
        # Le "trou" dynamique est représenté par le walker avec un caractère hors
        # texte (U+E000, zone d'usage privé Unicode) qu'aucun code source légitime
        # n'écrit — \x00+ serait tout aussi sûr, mais ambigu à l'œil dans une trace.
        return re.compile("^" + re.escape(self.prefixe) + "+" + re.escape(self.suffixe) + "$")


# ═══════════════════════════════════════════════════════════════════════════════
# CLASSE (a) — REQUISE
# ═══════════════════════════════════════════════════════════════════════════════

_REQUISES: tuple[Variable, ...] = (
    Variable("DATABASE_URL", Classe.REQUISE, None,
             "Connexion PG managée — source unique du pool applicatif ET des "
             "migrations Alembic (décision du 15/09/2026 : un message de boot "
             "nommé plutôt qu'une erreur psycopg opaque).",
             ("oto_mcp/db/_conn.py:57", "oto_mcp/db/migrations/env.py:51")),
    Variable("LOGTO_ENDPOINT", Classe.REQUISE, None,
             "Émetteur Logto qui SIGNE (vérification JWT ES384), et que la découverte "
             "ANNONCE comme serveur d'autorisation (+ `/oidc`) : une seule adresse, "
             "celle de l'`issuer`. Le Logto doit avoir CIMD activé.",
             ("oto_mcp/server.py:243", "oto_mcp/auth/decouverte.py:37",
              "oto_mcp/auth/annuaire.py:70")),
    Variable("MCP_AUDIENCE", Classe.REQUISE, None,
             "Audience RFC 9728 canonique vérifiée sur chaque jeton.",
             ("oto_mcp/server.py:290",)),
    Variable("OTO_MCP_S3_ENDPOINT", Classe.REQUISE, None,
             "Endpoint S3/Scaleway du store média.", ("oto_mcp/media_store.py:60",)),
    Variable("OTO_MCP_S3_ACCESS_KEY", Classe.REQUISE, None,
             "Clé d'accès S3 du store média.", ("oto_mcp/media_store.py:62",)),
    Variable("OTO_MCP_S3_SECRET_KEY", Classe.REQUISE, None,
             "Clé secrète S3 du store média.", ("oto_mcp/media_store.py:63",)),
    Variable("OTO_MCP_S3_BUCKET", Classe.REQUISE, None,
             "Bucket S3 du store média.", ("oto_mcp/media_store.py:70",)),
    Variable("OTO_MCP_MASTER_KEY", Classe.REQUISE, None,
             "Clé plate AES-256 (hex 64 ou base64) du coffre — HORS DB, `key_ref` 0x01 du "
             "trousseau. Requise (mode plate, et transition vers Key Manager), SAUF sous "
             "`OTO_MCP_COFFRE_MODE=key_manager` (Key Manager seul, après le rechiffrement "
             "de fond : `oto-mcp maintenance rechiffrer-coffre`), où elle doit être absente "
             "(`env_secrets.REQUIS_SAUF_SI`, docs/connector-vault.md).",
             ("oto_mcp/crypto.py:150",)),
    Variable("OTO_MCP_OAUTH_STATE_SECRET", Classe.REQUISE, None,
             "Clé qui signe l'état OAuth et les jetons courts (upload, invite, "
             "optout). Obligatoire DE FAIT à 4 des 5 sites qui la lisent (lèvent "
             "nommé) ; `journal_secrets.py` est l'exception VOLONTAIRE — sans elle "
             "(dev, tests) il dégrade vers une clé de process aléatoire, le masque "
             "reste correct et cesse seulement d'être corrélable entre deux boots. "
             "Rotation : docs/cle-de-signature.md.",
             ("oto_mcp/auth/flow.py:66", "oto_mcp/auth/google.py:87",
              "oto_mcp/outreach_optout.py:57", "oto_mcp/upload_tokens.py:72")),
    Variable("GOOGLE_ACCOUNT_SERVICES", Classe.REGLAGE, "",
             "Services Google que demande la carte du COMPTE sous notre app, sur cette "
             "instance : sous-ensemble séparé par des virgules de sheets, drive, gmail, "
             "tasks, calendar, chat, ou `none` (l'identité seule). Absente ou vide = les "
             "six. Pour une instance dont le projet Google n'est vérifié que pour "
             "certains scopes ; un service inconnu lève.",
             ("oto_mcp/auth/google.py:140",)),
    Variable("GOOGLE_SEARCH_CONSOLE_WRITE", Classe.REGLAGE, "0",
             "Interrupteur : ouvre le niveau d'accès `full` du service `search_console` "
             "(Search Console par connexion Google), qui demande le scope `webmasters` "
             "et sert `search_console_act` (envoi d'un sitemap). Éteint (défaut) : poser "
             "`full` est refusé, un `full` posé s'applique en `read`, aucun consentement "
             "ne demande `webmasters`. À n'allumer qu'une fois `webmasters` déclaré au "
             "projet Google de l'instance (Data Access ; chaque instance déclare "
             "sur SON projet). Valeur illisible = refus.",
             ("oto_mcp/connectors/access_levels.py:59",)),
    Variable("LINKEDIN_ADS_AUDIENCES", Classe.REGLAGE, "0",
             "Interrupteur : ouvre le niveau d'accès `full` du connecteur `linkedin_ads`, "
             "qui demande en plus le scope `rw_dmp_segments` (Matched Audiences) et sert "
             "`linkedin_ads_act` (créer une audience, y pousser des contacts, email haché, ou "
             "des entreprises, la supprimer). Éteint (défaut) : poser `full` est refusé, "
             "un `full` posé s'applique en `read`, aucun consentement ne demande "
             "`rw_dmp_segments`. À n'allumer qu'une fois le produit Matched Audiences "
             "accordé par LinkedIn à l'application de l'instance. Valeur illisible = refus.",
             ("oto_mcp/connectors/access_levels.py:64",)),
    Variable("GOOGLE_WORKSPACE_CLIENT_ID", Classe.REQUISE, None,
             "Client OAuth Google Workspace — NOTRE app, servie à tout compte dont le "
             "tenant n'a pas posé la sienne en app d'éditeur (`google_oauth.app_for`). "
             "Obligatoire DE FAIT : lève nommé au premier appel de `_client_id()`.",
             ("oto_mcp/auth/google.py:92",)),
    Variable("GOOGLE_WORKSPACE_CLIENT_SECRET", Classe.REQUISE, None,
             "Secret OAuth Google Workspace (même repli). Obligatoire DE FAIT : lève "
             "nommé au premier appel de `_client_secret()`.",
             ("oto_mcp/auth/google.py:99",)),
    Variable("FOD_BASE_URL", Classe.REQUISE, None,
             "Base URL du service FOD (ADR 0028 — CCN, jurisprudence, lois, "
             "règlements, DVF). Obligatoire DE FAIT : lue nue au niveau module, "
             "`_client()` lève nommé au premier appel si absente.",
             ("oto_mcp/fod/http.py:24", "oto_mcp/fod/http.py:42")),
    Variable("FOD_API_TOKEN", Classe.REQUISE, None,
             "Jeton du service FOD. Même mécanique que `FOD_BASE_URL`.",
             ("oto_mcp/fod/http.py:25", "oto_mcp/fod/http.py:42")),
    Variable("OTO_ENTITLEMENT_DEFAULTS", Classe.REQUISE, None,
             "Les défauts des droits déclarés (ADR 0070 §7, #1066) : la valeur de chaque "
             "droit du catalogue pour qui n'en a aucun posé, en JSON — "
             '`{"unipile": 0, "platform_unmetered": 0, "unipile_seats": 5, '
             '"members_max": "unlimited", "large_project_files": 0, "platform_key:*": 0, '
             '"platform_key:<c>": n}` '
             "(oui/non = 1/0, nombre >= 0 ou `unlimited`, joker `platform_key:*` et "
             "surcharges par connecteur). Une clé du catalogue ni déclarée ni couverte "
             "refuse le démarrage — sauf un droit « fermé si non déclaré » "
             "(`large_project_files`) : absent, il vaut 0 et le démarrage le dit au "
             "journal ; une valeur invalide refuse toujours le démarrage. "
             "`scripts/defauts_des_droits.py` imprime ceux de "
             "l'instance historique, dérivés du registre.",
             ("oto_mcp/access/entitlements.py:42", "oto_mcp/server.py:997")),
)


# ═══════════════════════════════════════════════════════════════════════════════
# CLASSE (b) — IDENTITE (émis sous le nom de l'instance : sans défaut, vérifié au boot)
# ═══════════════════════════════════════════════════════════════════════════════
# Décision du 28/09/2026 : refus partout — voir l'en-tête. Chaque entrée est lue par
# un accesseur qu'appelle `identite_instance.verifier` au démarrage.

_IDENTITE: tuple[Variable, ...] = (
    Variable("OTO_MCP_PUBLIC_URL", Classe.IDENTITE, None,
             "L'adresse publique de CETTE instance — seule source des liens donnés à "
             "un tiers (redirection OAuth, rappel de paiement, jeton de "
             "téléversement, suffixe d'hôte, contact des sondes sortantes).",
             ("oto_mcp/config.py:37", "oto_mcp/server.py:418")),
    Variable("OTO_PROJECT_DOMAIN", Classe.IDENTITE, None,
             "Domaine racine des endpoints de projet publiés (`<slug>.mcp.<D>`, "
             "`<slug>.share.<D>`).",
             ("oto_mcp/config.py:66",)),
    Variable("OTO_APP_URL", Classe.IDENTITE, None,
             "Première variable de la cascade `config.dashboard_url()` (adresse du "
             "tableau de bord servie aux utilisateurs) — une seule des trois suffit.",
             ("oto_mcp/config.py:229", "oto_mcp/auth/flow.py:189")),
    Variable("OTO_DASHBOARD_URL", Classe.IDENTITE, None,
             "Deuxième variable de la cascade `dashboard_url()` — voir `OTO_APP_URL`.",
             ("oto_mcp/config.py:229",)),
    Variable("OTO_DASHBOARD_BASE_URL", Classe.IDENTITE, None,
             "Troisième variable de la cascade `dashboard_url()` — voir `OTO_APP_URL`.",
             ("oto_mcp/config.py:229",)),
    Variable("OTO_DASHBOARD_LINK_PATHS", Classe.REGLAGE, "",
             "Chemins des liens servis vers le tableau de bord de CETTE instance, en JSON "
             "`{type: chemin}` fusionné sur `links.DEFAULT_PATHS` (ex. "
             "`{\"table\": \"/org/{org}/tables/{id}\"}`). Vide = les chemins par défaut. "
             "Cinq types n'existent que déclarés, sans chemin par défaut "
             "(`links.DECLARED_ONLY_KINDS`) : `app` (une app plein écran, ex. "
             "`\"/org/{org}/apps/{id}\"`), `connect` (la page d'UN connecteur et de son "
             "formulaire d'ajout, ex. `\"/org/{org}/connect/{connector}\"`, où "
             "`oto_connector op=setup_link` envoie la personne ; non déclaré = la page des "
             "connecteurs), `webhook` (l'écran où une personne tire le jeton d'un agent "
             "webhook, ex. `\"/org/{org}/webhook/{id}\"` ; un choix d'instance : déclaré, un "
             "agent ne reçoit que ce lien, jamais le jeton ; non déclaré, l'agent reçoit "
             "le jeton, une fois), `agent` et `agent_repair` (la page d'UN agent hébergé, "
             "et la même ouverte sur sa réparation, ex. `\"/org/{org}/agents?agent={id}\"` "
             "et `\"/org/{org}/agents?agent={id}&fix=1\"` : les boutons d'une alerte "
             "d'agent ; non déclarés, l'alerte part sans eux). "
             "Une déclaration illisible ou un type de lien inconnu refuse le démarrage "
             "(`links.verifier_reglages`).",
             ("oto_mcp/links.py:113",)),
    Variable("OTO_INVITE_BASE_URL", Classe.IDENTITE, None,
             "Base des liens d'invitation d'une org sans front déclaré "
             "(`orgs.front_base_url` gagne quand il est posé).",
             ("oto_mcp/config.py:246",)),
    Variable("OTO_MCP_CORS_ORIGINS", Classe.IDENTITE, None,
             "Origines navigateur autorisées sur `/api/*`, séparées par des virgules — "
             "les fronts de l'instance, et en développement les ports `localhost` du "
             "poste. Un env-liste s'ÉTEND, ne se remplace jamais (docs/auth-logto.md).",
             ("oto_mcp/config.py:255",)),
    Variable("OTO_MAILER_URL", Classe.IDENTITE, None,
             "Relais mailer des emails de plateforme (endpoint `/api/send`, bearer "
             "`OTO_MAILER_SEND_BEARER`). Un des deux transports de l'instance : laissée "
             "vide quand elle envoie par son API Scaleway TEM (`OTO_TEM_SECRET_KEY`, "
             "`OTO_TEM_PROJECT_ID`, `OTO_TEM_REGION`). Aucun des deux, ou les deux : "
             "refus de démarrer (`email.transport_plateforme`).",
             ("oto_mcp/email.py:49",)),
    Variable("OTO_MAIL_FROM", Classe.IDENTITE, None,
             "Expéditeur par défaut des emails composés.",
             ("oto_mcp/email.py:74", "oto_mcp/scheduler.py:99",
              "oto_mcp/tools/email.py:228")),
    Variable("OTO_CONTACT_TO", Classe.IDENTITE, None,
             "Boîte de réception (reply-to) d'un email composé sans `reply_to` "
             "explicite.", ("oto_mcp/email.py:79",)),
    Variable("OTO_LEGAL_DOCS", Classe.IDENTITE, None,
             "Les documents légaux que l'instance fait accepter, en JSON — un objet par "
             "slug de `legal_docs.CONTEXTS` : "
             '`{"terms": {"version": "1.0", "label": "CGU", "url": "https://…"}, '
             '"cgv": {…}, "dpa": {…}}`. Un slug manquant ou en trop, un champ vide : '
             "refus de démarrer. Bumper `version` redemande l'acceptation.",
             ("oto_mcp/legal_docs.py:66",)),
    Variable("OTO_BRAND_NAME", Classe.IDENTITE, None,
             "Nom du produit du tenant primaire, tel qu'il s'imprime dans les emails "
             "et les pages publiques.", ("oto_mcp/email_brand.py:222",)),
    Variable("OTO_BRAND_SITE", Classe.IDENTITE, None,
             "Site du tenant primaire, hôte nu (`exemple.tld`) : pied des emails, lien "
             "du pied des pages publiques.", ("oto_mcp/email_brand.py:226",)),
    Variable("OTO_TENANT_PRIMAIRE_SLUG", Classe.IDENTITE, None,
             "Slug du tenant PRIMAIRE de l'instance (#969, ADR 0070 §7.2) : la ligne 1 "
             "de `tenants`, semée à la naissance de la base sous ce slug et le nom "
             "`OTO_BRAND_NAME`, dont les subs restent nus. Plus de constante « nous ». "
             "Une base existante dont la ligne 1 porte un autre slug refuse le "
             "démarrage. L'instance historique déclare `oto`.",
             ("oto_mcp/tenancy.py:74", "oto_mcp/identite_instance.py:45",
              "oto_mcp/db/_tenant_primaire.py:45")),
)


# ═══════════════════════════════════════════════════════════════════════════════
# CLASSE (c) — REGLAGE (défaut neutre légitime : timeouts, cadences, tailles,
# rétention, interrupteurs, secrets/URLs optionnels dont l'absence dégrade proprement)
# ═══════════════════════════════════════════════════════════════════════════════

_REGLAGES: tuple[Variable, ...] = (
    # -- déclaratif / neutre --------------------------------------------------
    Variable("OTO_BRAND_LANGUE", Classe.REGLAGE, "",
             "Langue (`fr`|`en`) des emails du tenant primaire pour un destinataire "
             "sans préférence connue (un invité sans compte). Vide = FR ; toute autre "
             "valeur lève `LangueInconnue` à l'envoi.",
             ("oto_mcp/email_brand.py:218",)),
    Variable("OTO_BRAND_CHARTE", Classe.REGLAGE, "",
             "La charte des emails du tenant primaire, en JSON : les sept teintes "
             "(`fond`, `surface`, `encre`, `discret`, `filet`, `bouton_fond`, "
             "`bouton_encre`, hexadécimales), en option `bouton_rayon` (px) et `logo` "
             '(`{"url": "https://…", "largeur": n, "hauteur": n}`). Vide = la charte du '
             "code ; posée mais invalide ou partielle, elle refuse le démarrage "
             "(`email_brand.verifier_reglages`) et lève `CharteInvalide` à l'envoi.",
             ("oto_mcp/email_brand.py:154",)),
    Variable("OTO_ENV", Classe.REGLAGE, None,
             "`prod`|`preprod`, DÉCLARÉ jamais deviné (ADR 0070). Absente → `None` "
             "(poste de dev, tests) : rien n'engage un tiers. Une valeur hors des "
             "deux lève `EnvironnementAmbigu`.",
             ("oto_mcp/config.py:108",)),
    Variable("OTO_TOOL_PREFIX", Classe.REGLAGE, None,
             "Repli du préfixe d'outils du tenant primaire (`tenants.tool_prefix` de "
             "sa ligne, qui fait foi) : lu seulement si la base est illisible quand le "
             "registre d'émetteurs se construit (boot, rechargement à chaud). Même "
             "forme que la colonne (`[a-z][a-z0-9]{1,23}`, sans `_`). Absente ou vide "
             "avec une base illisible ⟹ `PrefixeOutilsIndetermine` : le boot s'arrête, "
             "un rechargement garde le registre d'avant — jamais `oto_*` par défaut. "
             "Posée et différente de la ligne ⟹ la ligne gagne, l'écart est alerté. "
             "Une instance dont le primaire déclare un préfixe la pose à cette valeur.",
             ("oto_mcp/tenancy.py:577",)),
    Variable("OTO_FUNCTIONS_SANDBOX_DIR", Classe.REGLAGE, "",
             "Répertoire du bac à sable des fonctions (ADR 0073), posé par "
             "`scripts/installer_bac_a_sable.py`. Absente : `<arbre>/.bac-a-sable`, que le "
             "déploiement bleu/vert pose dans l'arbre de chaque couleur ; s'il n'existe "
             "pas non plus, l'instance n'exécute pas de fonction — `oto_function` et les "
             "recettes-code rendent 503 `sandbox_unavailable`, le reste répond.",
             ("oto_mcp/functions/executor.py:100",)),
    Variable("OTO_FUNCTIONS_ISOLATION", Classe.REGLAGE, "systemd",
             "Isolement du processus du bac à sable des fonctions (`functions/isolement.py`). "
             "`systemd` (défaut) : unité transitoire durcie sous l'utilisateur dédié "
             "`OTO_FUNCTIONS_USER`, pour un service qui peut lancer une unité sous un autre "
             "uid. `bwrap` : espace de noms utilisateur non privilégié, pour un service "
             "sans privilège. "
             "`direct` : sans isolement système, à DEMANDER (poste de dev, CI) — jamais en "
             "prod. Une autre valeur, ou un outil ou un utilisateur absent, lève : 503 "
             "`sandbox_unavailable`, jamais de repli.",
             ("oto_mcp/functions/isolement.py:108",)),
    Variable("OTO_FUNCTIONS_USER", Classe.REGLAGE, "oto-fonctions",
             "L'utilisateur dédié, non privilégié, sous lequel le mode `systemd` lance le "
             "bac à sable. Absent de la machine, ou privilégié : refus (503 "
             "`sandbox_unavailable`).",
             ("oto_mcp/functions/isolement.py:135",)),
    Variable("OTO_FUNCTIONS_MAX_SIMULTANEES", Classe.REGLAGE, "4",
             "Exécutions SIMULTANÉES du bac à sable (fonctions et recettes-code) dans le "
             "processus (`functions/places.py`). Une personne en tient au plus ce plafond moins "
             "`OTO_FUNCTIONS_RESERVE` ; au-delà, la demande attend son tour "
             "(`OTO_FUNCTIONS_ATTENTE_MAX_S`), ou 429 `sandbox_busy` avec `Retry-After`. "
             "Défaut 4 : 4 × 1 Go (`isolement.MEMOIRE_MO`) sous la mémoire libre de la box. "
             "PAR PROCESSUS : pendant une bascule bleu/vert, les deux couleurs tournent et le "
             "plafond effectif double. Pas un entier ≥ 1 : refus de démarrer.",
             ("oto_mcp/functions/places.py:139",)),
    Variable("OTO_FUNCTIONS_RESERVE", Classe.REGLAGE, "1",
             "Places du bac à sable qu'une personne laisse toujours aux autres "
             "(`functions/places.py`) : il en tient au plus `OTO_FUNCTIONS_MAX_SIMULTANEES` "
             "moins cette réserve (toutes orgs confondues), et au moins une. 0 = une personne peut prendre tout le "
             "processus. Pas un entier ≥ 0 : refus de démarrer.",
             ("oto_mcp/functions/places.py:146",)),
    Variable("OTO_SIGNUPS_INVITE_ONLY", Classe.REGLAGE, "0",
             "`1` : un compte ne naît qu'en acceptant une invitation en attente (adresse vérifiée, "
             "ou lien reçu). Les comptes existants et ceux d'un annuaire tiers ne sont pas "
             "concernés. Autre valeur que `0` ou `1` : refus de démarrer.",
             ("oto_mcp/inscriptions.py:44",)),
    Variable("OTO_FUNCTIONS_ATTENTE_MAX_S", Classe.REGLAGE, "0",
             "Secondes qu'une demande d'exécution du bac à sable attend une place avant le "
             "refus 429 `sandbox_busy` (`functions/places.py`) ; la place libérée va au compte "
             "qui en tient le moins, puis au plus ancien ; file bornée (la part par personne, 2 × "
             "le plafond au total). Défaut 0 = refus immédiat (le comportement servi), "
             "l'attente s'allume instance par instance. Pas un nombre ≥ 0 : refus de démarrer.",
             ("oto_mcp/functions/places.py:159",)),
    Variable("OTO_FUNCTIONS_FERME", Classe.REGLAGE, "",
             "`hôte:port` de la FERME de recettes (`functions/distant.py`, agent "
             "`ferme_recettes/agent.py`) : seul le processus du bac à sable part sur cette "
             "box privée, le serveur garde le pont et les gardes des appels d'outils. Vide = "
             "le bac à sable tourne ici (le défaut). Posée, elle exige le secret et les trois "
             "fichiers TLS (lien en TLS mutuel), sinon refus de démarrer. Ferme pleine : 429 "
             "`sandbox_busy` avec `Retry-After` ; injoignable, secret ou certificat refusé, "
             "empreinte durablement différente : 503 `sandbox_unavailable`.",
             ("oto_mcp/functions/distant.py:104",)),
    Variable("OTO_FUNCTIONS_FERME_SECRET", Classe.REGLAGE, "",
             "Le secret partagé avec l'agent de la ferme de recettes "
             "(`FERME_RECETTES_SECRET` chez lui), au moins 32 caractères, présenté à chaque "
             "exécution (dans le lien TLS) et comparé en temps constant. Exigé quand "
             "`OTO_FUNCTIONS_FERME` est posée : sinon refus de démarrer.",
             ("oto_mcp/functions/distant.py:119",)),
    Variable("OTO_FUNCTIONS_FERME_TLS_CA", Classe.REGLAGE, "",
             "Chemin de l'autorité (PEM) qui signe le certificat de la ferme de recettes : "
             "le serveur n'accepte que lui, au nom de l'hôte de `OTO_FUNCTIONS_FERME`. "
             "Exigé quand la ferme est posée.",
             ("oto_mcp/functions/distant.py:154",)),
    Variable("OTO_FUNCTIONS_FERME_TLS_CERT", Classe.REGLAGE, "",
             "Chemin du certificat CLIENT (PEM) que le serveur présente à la ferme de "
             "recettes (TLS mutuel). Exigé quand la ferme est posée.",
             ("oto_mcp/functions/distant.py:155",)),
    Variable("OTO_FUNCTIONS_FERME_TLS_KEY", Classe.REGLAGE, "",
             "Chemin de la clé privée (PEM) du certificat client vers la ferme de recettes. "
             "Exigé quand la ferme est posée.",
             ("oto_mcp/functions/distant.py:156",)),
    Variable("OTO_FUNCTIONS_FERME_ATTENTE_S", Classe.REGLAGE, "20",
             "Secondes qu'une exécution attend une place SUR la ferme de recettes (l'agent "
             "n'attend pas plus) ; comptées, avec la connexion, dans la borne de dernier "
             "recours des recettes-code et dans l'échéance de leur place. Pas un nombre ≥ 0 : "
             "refus de démarrer.",
             ("oto_mcp/functions/distant.py:129",)),
    # L'AGENT de la ferme de recettes (`ferme_recettes/agent.py`, sur sa propre box) :
    # ses réglages vivent dans l'EnvironmentFile de son unité, jamais sur le serveur.
    Variable("FERME_RECETTES_HOTE", Classe.REGLAGE, "",
             "Agent de la ferme de recettes (sa box, pas le serveur) : l'adresse PRIVÉE "
             "d'écoute, jamais toutes les interfaces. Exigée : absente, l'agent refuse de "
             "démarrer.",
             ("ferme_recettes/agent.py:83",)),
    Variable("FERME_RECETTES_PORT", Classe.REGLAGE, "8790",
             "Agent de la ferme de recettes : le port d'écoute (TLS).",
             ("ferme_recettes/agent.py:95",)),
    Variable("FERME_RECETTES_SECRET", Classe.REGLAGE, "",
             "Agent de la ferme de recettes : le secret partagé avec le serveur "
             "(`OTO_FUNCTIONS_FERME_SECRET`), 32 caractères au moins, comparé en temps "
             "constant. Exigé : absent ou court, l'agent refuse de démarrer.",
             ("ferme_recettes/agent.py:79",)),
    Variable("FERME_RECETTES_TLS_CERT", Classe.REGLAGE, "",
             "Agent de la ferme de recettes : son certificat (PEM), au nom (ou à l'IP) que "
             "le serveur déclare dans `OTO_FUNCTIONS_FERME`. Exigé (TLS mutuel).",
             ("ferme_recettes/agent.py:88",)),
    Variable("FERME_RECETTES_TLS_KEY", Classe.REGLAGE, "",
             "Agent de la ferme de recettes : la clé privée (PEM) de son certificat. Exigée.",
             ("ferme_recettes/agent.py:88",)),
    Variable("FERME_RECETTES_TLS_CA", Classe.REGLAGE, "",
             "Agent de la ferme de recettes : l'autorité (PEM) dont un client doit présenter "
             "un certificat signé — sans lui, la poignée de main échoue. Exigée.",
             ("ferme_recettes/agent.py:88",)),
    Variable("FERME_RECETTES_PLACES", Classe.REGLAGE, "2",
             "Agent de la ferme de recettes : processus du bac à sable simultanés sur la box "
             "(environ 200 Mo mesurés chacun, 1 Go au plus).",
             ("ferme_recettes/agent.py:97",)),
    Variable("FERME_RECETTES_ATTENTE_S", Classe.REGLAGE, "20",
             "Agent de la ferme de recettes : attente d'une place avant le refus `busy` "
             "(bornée aussi par ce que le serveur annonce attendre).",
             ("ferme_recettes/agent.py:98",)),
    Variable("FERME_RECETTES_DUREE_MAX_S", Classe.REGLAGE, "900",
             "Agent de la ferme de recettes : durée maximale d'un processus (sa location de "
             "place) ; au-delà, il est tué.",
             ("ferme_recettes/agent.py:99",)),
    Variable("FERME_RECETTES_CONNEXIONS", Classe.REGLAGE, "32",
             "Agent de la ferme de recettes : connexions ouvertes à la fois (en attente "
             "comprises) ; au-delà, fermées aussitôt.",
             ("ferme_recettes/agent.py:103",)),
    Variable("OTO_ABONNEMENT_OUVERT_A_TOUS", Classe.REGLAGE, "",
             "Agents sur l'abonnement Claude de la personne : ouverts à TOUT compte "
             "de l'instance (`1`, `true`, `yes`, `on`). Absente, vide ou un non = "
             "seulement les porteurs de l'option `claude_subscription` ; toute autre "
             "valeur lève.",
             ("oto_mcp/capabilities/_abonnement.py:205",)),
    Variable("OTO_ABONNEMENT_RUNS_PAR_COMPTE", Classe.REGLAGE, "1",
             "Agents sur l'abonnement Claude de la personne : combien de ses travaux "
             "tournent à la fois sur SON abonnement (de 1 à 4). Un abonnement prêté au "
             "pool d'une org en sert toujours un seul, pour son titulaire aussi. À ne "
             "monter qu'après la ferme (`FERME_SESSIONS_PAR_SANDBOX`, "
             "claude-sandbox-manager), jamais au-dessus d'elle : le run en trop y est "
             "refusé et coûte une tentative. Absente ou vide = 1 ; "
             "toute autre valeur refuse le démarrage.",
             ("oto_mcp/db/runner_jobs.py:213",)),
    Variable("OTO_APPS_LIENS_EXTERIEURS", Classe.REGLAGE, "",
             "L'hôte des apps de CETTE instance ouvre un lien vers l'extérieur, après "
             "l'accord du lecteur (message `open-link`, `oto.open(url)`, `docs/apps.md` "
             "§Liens vers l'extérieur) : `1`, `true`, `yes`, `on`. Un choix d'instance : "
             "la description d'`oto_apps` ne nomme `open(url)` que s'il est déclaré. "
             "Absente, vide ou un non = l'hôte ne le gère pas. Toute autre valeur lève "
             "au démarrage.",
             ("oto_mcp/capabilities/apps.py:505",)),
    Variable("OTO_APPS_LOT_SANS_FUSION", Classe.REGLAGE, "",
             "Coupe la réunion des comptes d'un lot de lectures d'app (`docs/apps.md` "
             "« Un lot de lectures ») : `1`, `true`, `yes`, `on` = chaque compte relit son "
             "tableau, comme avant. Absente, vide ou un non = des comptes du même tableau "
             "sous les mêmes filtres partagent une requête ; les réponses sont les "
             "mêmes. Toute autre valeur lève au démarrage.",
             ("oto_mcp/capabilities/apps_fusion.py:49",)),
    Variable("OTO_APPS_STANDARD_SECURITE_EXIGE", Classe.REGLAGE, "",
             "Le standard de sécurité des apps REFUSE sur CETTE instance (`docs/apps.md` "
             "§ App security standard) : une app exposée (partage Utiliser, prêt act_as, "
             "partage par défaut en Utiliser) dont le manifeste ne le respecte pas ne "
             "s'écrit, ne se partage, ne se prête et ne change de rôles qu'une fois "
             "corrigée (400 `app_security_standard`). `1`, `true`, `yes`, `on` "
             "l'allument ; absente, vide ou un non = les violations partent en "
             "avertissements, rien n'est refusé. Toute autre valeur lève au démarrage. "
             "Aucun réglage par org.",
             ("oto_mcp/capabilities/apps.py:678",)),
    Variable("OTO_APPS_RECIPES", Classe.REGLAGE, "",
             "Les organisations dont les apps lancent des recettes (`start_recipe`, "
             "`docs/apps.md` § Lancer une recette) : `all` = toute l'instance ; des numéros "
             "d'organisations séparés par des virgules (`42,57`) = celles-là seules ; "
             "absente, vide ou `0` = aucune. À n'ouvrir que si l'hôte des apps affiche ce "
             "que l'accord montre (outils, publieur, envois). Illisible, même en partie, "
             "ou `1` seul (un oui, ou l'organisation n° 1 ?) = aucune, avec une erreur au "
             "journal. La description d'`oto_apps` se lit au démarrage, le reste à chaque "
             "appel.",
             ("oto_mcp/capabilities/apps_recettes_ouvertes.py:57",)),
    Variable("OTO_APPS_ROW_FILES_DELETE", Classe.REGLAGE, "1",
             "À 0 : les fichiers joints aux lignes d'un tableau (docs/apps.md) se joignent "
             "et se lisent, mais ne se retirent pas (403 `file_delete_unavailable`, "
             "`can_delete: false`). Pour une instance dont la clé de stockage n'a pas le "
             "droit de supprimer.", ("oto_mcp/capabilities/apps_appel.py:1788",)),
    Variable("OTO_PUBLIC_FORMS", Classe.REGLAGE, "",
             "CETTE instance sert les formulaires publics d'un tableau (`data_form`, "
             "`/f/{token}`, docs/datastore.md) : une page écrite par un membre d'org, "
             "servie sur le domaine de l'instance, et des lignes écrites sans compte. "
             "`1`, `true`, `yes`, `on` l'ouvrent ; absente, vide ou un non = "
             "l'outil et sa route n'existent pas, et les liens déjà remis ne répondent "
             "plus. Toute autre valeur ferme, avec une erreur au journal.",
             ("oto_mcp/datastore/formulaires_ouverts.py:25",)),
    Variable("OTO_APPS_ACT_AS_DEFAULT", Classe.REGLAGE, "",
             "Le défaut de CETTE instance pour les orgs qui n'ont rien choisi : leurs apps "
             "peuvent-elles prêter l'accès d'une personne nommée à qui elles sont "
             "partagées (`oto_apps op=act_as`, `docs/apps.md` § Une app qui prête l'accès "
             "de quelqu'un) : `1`, `true`, `yes`, `on`. Absente, vide ou toute autre "
             "valeur = éteint. Le choix d'un admin d'org (`oto_org_settings "
             "domain=apps_act_as`) passe devant. Lu à chaque appel.",
             ("oto_mcp/capabilities/orgs/apps_act_as.py:53",)),
    Variable("OTO_RUNS_BLOQUES_COMPTES", Classe.REGLAGE, "",
             "Un travail `done` dont l'agent a conclu son run `blocked` ou `failed` "
             "(`run_finish`) compte comme un travail MORT pour le médecin des agents, "
             "la guérison et l'alerte au titulaire ; l'issue et sa note sont posées "
             "sur le travail et servies par les listes (`db/issues_des_travaux.py`). "
             "`1`, `true`, `yes`, `on` l'allument ; absente, vide ou un non = un "
             "travail n'est mort que `failed` ; toute autre valeur lève.",
             ("oto_mcp/db/issues_des_travaux.py:68",)),
    Variable("OTO_REPLI_API_PAR_DEFAUT", Classe.REGLAGE, "",
             "Repli d'un travail d'abonnement Claude épuisé sur la clé API DÉPOSÉE par "
             "son org, pour une org qui ne l'a jamais réglé (`1`, `true`, `yes`, `on`). "
             "Absente, vide ou un non = ces travaux attendent la réinitialisation ; "
             "l'org peut toujours l'ouvrir ou le couper. Toute autre valeur lève.",
             ("oto_mcp/db/org_subscription_pool.py:75",)),
    Variable("OTO_REPLI_CLE_PLATEFORME_PERMIS", Classe.REGLAGE, "",
             "Permet qu'un travail d'abonnement Claude épuisé, d'une org SANS clé déposée "
             "qui l'a choisi (`repli_cle_plateforme`, réglé par un org_admin), rejoue sur "
             "la clé PARTAGÉE de la plateforme accordée à l'org, chaque appel refacturé à "
             "ses crédits (`1`, `true`, `yes`, `on`) ; et qu'une org choisisse de se "
             "replier AUSSI quand l'abonnement est déconnecté depuis dix minutes "
             "(`repli_quand`), et de choisir le modèle de repli de chaque modèle "
             "(`repli_modeles`). Absente, vide ou un non = rien de neuf n'est servi (ses "
             "routes `…/platform-key-fallback`, `…/fallback-when` et "
             "`…/fallback-models` ne sont pas montées, "
             "lu au démarrage) et un réglage déjà posé est ignoré. À ne déclarer que sur "
             "une instance qui facture sa clé partagée. Toute autre valeur lève.",
             ("oto_mcp/db/org_subscription_pool.py:196",)),
    Variable("OTO_CONNECTEURS_ACTIFS_PAR_DEFAUT", Classe.REGLAGE, "",
             "Ouvre à la plateforme, à chaque boot, tout connecteur du registre qui n'y "
             "a encore AUCUNE ligne (`1`, `true`, `yes`, `on`) — arriéré compris : au "
             "premier boot, tous les connecteurs jamais décidés, pas seulement ceux de la "
             "release. Les connecteurs à clé plateforme (`platform_key_open`) sont exclus "
             "et restent fermés tant qu'une ligne plateforme ne les ouvre pas. Un OFF "
             "explicite reste OFF ; le boot journalise les ouverts et les exclus. Posée "
             "par rôle, elle écrit la BASE : si préprod et prod partagent la base, la "
             "poser sur un rôle ouvre pour les deux. Absente, vide ou un non = "
             "deny-by-default. Toute autre valeur lève.",
             ("oto_mcp/connectors/activation.py:150",)),
    Variable("OTO_EQUIPE_PAR_DEFAUT_TENANTS", Classe.REGLAGE, "",
             "Slugs de tenants (virgules) dont les membres d'équipe ne sont jamais "
             "« sans équipe » : faute d'équipe désignée, l'équipe du sub dans l'org "
             "résolue. Absente = aucun tenant, le niveau org de toujours.",
             ("oto_mcp/access/scope.py:156",)),
    Variable("OTO_PROCEDURE_APP_BUNDLE", Classe.REGLAGE, "",
             "URL du bundle JS (`…/process-graph.js`, sa feuille `.css` à côté) qui "
             "peint le graphe d'une procédure dans l'hôte MCP (`oto_procedure_app`). "
             "Absente = l'app ne s'enregistre pas : une instance sans front qui la "
             "porte ne sert aucune page qui pointerait vers personne.",
             ("oto_mcp/procedure_diagram.py:439",)),
    Variable("OTO_DATA_APP_BUNDLE", Classe.REGLAGE, "",
             "URL du bundle JS d'un front (`…/process-graph.js`, sa feuille `.css` à "
             "côté) qui peint `data_app` dans l'hôte MCP, au lieu de la carte Prefab. "
             "Absente = la carte Prefab, inchangée.",
             ("oto_mcp/tools/datastore_table_app.py:51",)),
    Variable("OTO_EGRESS_ALLOW", Classe.REGLAGE, "",
             "Destinations internes autorisées en egress, chacune liée à son "
             "titulaire (`nom=adresse:port[@palier:id[,palier:id]]`, palier group, "
             "org ou tenant ; sans `@` = la plateforme seule ; virgules). Absente = "
             "aucune exception : fail-closed. Une entrée mal formée refuse le "
             "démarrage.",
             ("oto_mcp/egress.py:300",)),
    Variable("REQUESTS_CA_BUNDLE", Classe.REGLAGE, None,
             "Magasin de certificats (fichier PEM) que les sessions gardées par la garde "
             "d'egress reprennent pour VÉRIFIER le TLS, comme `requests` le ferait : une "
             "autorité de certification privée d'une installation. N'ajoute aucune "
             "destination. Absente = magasin par défaut (`certifi`).",
             ("oto_mcp/egress_transport.py:209",)),
    Variable("CURL_CA_BUNDLE", Classe.REGLAGE, None,
             "Même rôle que `REQUESTS_CA_BUNDLE`, lue après elle (l'ordre de `requests`).",
             ("oto_mcp/egress_transport.py:209",)),
    Variable("OTO_EGRESS_IP", Classe.REGLAGE, "",
             "Adresse IP sortante de l'instance, servie par le marqueur `{{egress_ip}}` "
             "des docs connecteur (liste blanche d'IP chez le fournisseur, ex. "
             "Salesforce). Absente = la doc dit « demandez-la au support », jamais "
             "l'adresse d'une autre instance.",
             ("oto_mcp/connectors/docs_reader.py:87",)),
    Variable("OTO_VERROU_ORG_DELEGATION", Classe.REGLAGE, None,
             "Verrou d'org des jetons de délégation (`verrou_org.py`) : `enforce` "
             "(défaut) refuse toute résolution du porteur hors de l'org de son travail, "
             "`report` la journalise et la laisse passer, `off` le coupe. Une valeur "
             "inconnue vaut `enforce`.",
             ("oto_mcp/verrou_org.py:164",)),
    Variable("OTO_MCP_PROTOCOLE_2026", Classe.REGLAGE, "",
             "Ère MCP 2026-07-28 (`server/discover`, extensions Tasks et Skills), réglage "
             "d'instance : non posé ou `off` = fermée, `server/discover` et toute requête de "
             "cette ère répondent -32601 et un client récent se connecte par le handshake ; "
             "`on` l'ouvre. Illisible : refus de démarrer.",
             ("oto_mcp/middleware/protocole_moderne.py:28",)),
    Variable("OTO_ADMIN_MFA", Classe.REGLAGE, "",
             "Garde des rôles PLATEFORME (`garde_admin.py`, CASA 3.3.1), réglage "
             "d'instance : non posé = `off` (le tronc inchangé). `enforce` lit `member` "
             "le porteur `admin`/`super_admin` d'une requête qui n'est pas une session "
             "Logto interactive avec un second facteur enrôlé (jeton `oto_`, compte sans "
             "TOTP ni clé d'accès, Logto injoignable) ; `report` journalise ce qui serait "
             "retiré et ne retire rien (à jouer avant `enforce`). Posée mais inconnue, "
             "elle vaut `enforce`. Lue à chaque requête.",
             ("oto_mcp/garde_admin.py:146",)),
    Variable("OTO_VERROU_ROLES_PLATEFORME", Classe.REGLAGE, "enforce",
             "Verrou des rôles PLATEFORME des jetons de délégation (`verrou_org.py`) : "
             "`enforce` (défaut) lit `member` le porteur `admin`/`super_admin` d'un "
             "travail du runner (aucune garde plateforme, aucun `oto_admin_*` — sauf, "
             "pendant leur appel, ceux que son agent nomme : `platform_tools`), `report` "
             "(posé explicitement) journalise ce qui serait retiré et ne retire rien, "
             "`off` le coupe. Une valeur inconnue vaut `enforce`. Indépendant "
             "d'`OTO_VERROU_ORG_DELEGATION`.",
             ("oto_mcp/verrou_org.py:270",)),
    Variable("OTO_SERVICE_READ_AUDIT_ORGS", Classe.REGLAGE, "",
             "Les orgs que chaque client de service `read_audit` peut lire (journal des "
             "lectures sensibles, `GET /api/service/orgs/{id}/connector-reads`, "
             "docs/lectures-sensibles.md) : un objet JSON `{\"<client_id>\": [<org_id>, "
             "…]}`. Vide (défaut) = aucun client n'atteint aucune org (403 "
             "`service_org_not_allowed`) ; illisible = de même, journalisé. Lu à chaque "
             "requête.",
             ("oto_mcp/auth/service_identity.py:133",)),
    Variable("OTO_SERVICE_VISITORS_ORGS", Classe.REGLAGE, "",
             "Les orgs où chaque client de service `visitors` peut écrire (lignes d'un "
             "tableau ouvert à ce rôle, `POST /api/service/orgs/{id}/datastores/…/rows/batch`, "
             "docs/datastore.md § Écrivains de service) : même forme que "
             "`OTO_SERVICE_READ_AUDIT_ORGS`. Vide (défaut) = aucun client n'écrit nulle part "
             "(403 `service_org_not_allowed`) ; illisible = de même, journalisé. Lu à chaque "
             "requête.",
             ("oto_mcp/auth/service_identity.py:139",)),
    Variable("OTO_COPILOT_SUBS", Classe.REGLAGE, "",
             "L'agent intégré à l'application (`capabilities/copilot`, docs/copilot.md) : "
             "les `sub` autorisés, séparés par des virgules. Vide (défaut) = personne — les "
             "quatre routes `/api/copilot/*` répondent 403 `copilot_not_enabled`. `*` = "
             "tout compte (session console, membre de l'org, jamais en « voir en tant "
             "que »). Lu à chaque requête.",
             ("oto_mcp/capabilities/copilot/routes.py:68",)),
    Variable("OTO_COPILOT_DAILY_CAP_USD", Classe.REGLAGE, "20",
             "L'agent intégré à l'application : plafond de dépense au modèle PAR COMPTE ET "
             "PAR JOUR UTC, en dollars (prix publics du fournisseur × jetons rapportés, "
             "`capabilities/copilot/depense.py`), quelle que soit la clé et quel que soit "
             "`OTO_CREDITS_MODE`. Atteint : 429 `copilot_daily_cap` avant le flux, refus "
             "nommé dans le flux avant l'appel suivant. Lu à chaque appel ; une valeur "
             "qui n'est pas un montant positif lève (jamais le défaut en silence).",
             ("oto_mcp/capabilities/copilot/depense.py:79",)),
    Variable("OTO_SLACK_COPILOT_MAX_SIMULTANES", Classe.REGLAGE, "8",
             "L'agent intégré à l'application, dans Slack : tours SIMULTANÉS dans le "
             "processus (`slack_copilot_places.py`), en plus d'un seul par compte. Un "
             "tour tient un fil du pool du serveur ; au-delà, la personne lit dans Slack "
             "« déjà occupé, réessaie dans un instant » et rien ne tourne, sans attente ni "
             "nouvel essai. PAR PROCESSUS : double pendant une bascule bleu/vert. Lu au "
             "démarrage ; une valeur qui n'est pas un entier ≥ 1 refuse de démarrer.",
             ("oto_mcp/slack_copilot_places.py:48",)),
    Variable("OTO_SLACK_MENTION_ONLY", Classe.REGLAGE, "",
             "Slack : le défaut d'une org qui n'a rien choisi (`oto_org_settings "
             "domain=slack`, `db/slack_reglage.py`). Non posé, vide ou `true` : hors d'un "
             "DM, l'app ne répond qu'à un message qui la tague. `false` : une réponse dans "
             "le fil d'un agent le relance sans mention. Revenir en arrière = changer la "
             "valeur, aucune org n'est réécrite. ⚠️ `false` demande les événements "
             "`message.channels`, `message.groups` et `message.mpim` sur l'app Slack. Lu à "
             "chaque réponse ; toute autre valeur refuse de démarrer.",
             ("oto_mcp/db/slack_reglage.py:66",)),
    Variable("OTO_SLACK_UNTAGGED_REPLIES_PER_DAY", Classe.REGLAGE, "20",
             "Slack : combien de réponses qui ne taguent PAS l'app peuvent relancer un même "
             "agent sur 24 h glissantes, hors DM, qu'il déclare un `max_per_day` ou non "
             "(`db/slack_reglage.py`). Atteint : rien ne part, la livraison est journalisée "
             "`refused_daily_cap` et la personne apprend qu'elle peut taguer l'app. `0` = "
             "aucune. Lu à chaque réponse ; une valeur qui n'est pas un entier ≥ 0 refuse "
             "de démarrer.",
             ("oto_mcp/db/slack_reglage.py:76",)),
    Variable("OTO_COPILOT_MODEL", Classe.REGLAGE, "claude-sonnet-5-6",
             "L'agent intégré à l'application : le modèle sur lequel une conversation "
             "COMMENCE (`capabilities/copilot/palier.py`, docs/copilot.md §Quel modèle "
             "répond). Un modèle sans prix connu (`copilot/depense.py::PRIX_PAR_MTOK`), vide "
             "compris, refuse le démarrage (`palier.verifier_reglages`) — jamais le défaut "
             "en silence. Lu au démarrage puis à chaque nouvelle conversation ; une "
             "conversation garde le sien. ⚠️ Sur une clé refacturée, le "
             "barème du commerce doit porter ce modèle, sinon chaque appel est refusé "
             "(`credits_unpriced`).",
             ("oto_mcp/capabilities/copilot/palier.py:61",)),
    Variable("OTO_COPILOT_MODEL_UP", Classe.REGLAGE, "claude-opus-5-6",
             "L'agent intégré à l'application : le modèle sur lequel une conversation PASSE "
             "quand le travail est difficile (agents, processus, consignes, refus, échecs "
             "répétés, carte refusée — `capabilities/copilot/palier.py`). Sans retour : "
             "elle y reste. Même refus au démarrage et même ⚠️ de barème que "
             "`OTO_COPILOT_MODEL`.",
             ("oto_mcp/capabilities/copilot/palier.py:61",)),
    Variable("OTO_COPILOT_VOICE_ID", Classe.REGLAGE, "EXAVITQu4vr4xnSDxMaL",
             "L'agent intégré à l'application : la voix ElevenLabs qui lit ses réponses "
             "quand le panneau demande `speak` (`capabilities/copilot/voix.py`, modèle "
             "`eleven_flash_v2_5`, par la clé ElevenLabs de l'org ou la clé plateforme "
             "octroyée). Absente ou vide : la voix prédéfinie « Sarah ». Lu à chaque tour.",
             ("oto_mcp/capabilities/copilot/voix.py:47",)),
    Variable("OTO_CREDITS_MODE", Classe.REGLAGE, "report",
             "Budget d'unités au moment de l'appel (`access/credits.py`) : `report` "
             "(défaut) réserve et règle sans jamais refuser, et journalise ce "
             "qu'`enforce` refuserait ; `enforce` refuse (`insufficient_credits`, "
             "`credits_unpriced`, `spend_ledger_unavailable`) ; `off` ne réserve rien. "
             "Illisible : LÈVE au boot.",
             ("oto_mcp/access/credits.py:94",)),
    Variable("OTO_CREDITS_MODE_FUNCTIONS", Classe.REGLAGE, None,
             "Budget d'unités : le mode PAR FONCTION du barème, qui l'emporte sur "
             "`OTO_CREDITS_MODE` pour elle (`access/credits_modes.mode_de`) — liste "
             "`<connecteur>.<fonction>=<mode>` séparée par des virgules, `*` final = "
             "toute fonction qui commence ainsi ; un nom exact l'emporte toujours sur "
             "un motif, et entre motifs le préfixe le plus long. Ex. "
             "`anthropic.messages:*=enforce` : les appels au modèle (agents hébergés, "
             "agent intégré) refusent, le reste reste en `report` (#1376, E). Une "
             "entrée préfixée d'une SURFACE, `runner/anthropic.<fonction>=<mode>` ou "
             "`copilot/anthropic.<fonction>=<mode>`, ne vaut que pour les tours de "
             "modèle de cette surface (agent hébergé, agent intégré) ; ordre : exacte "
             "de la surface, motif de la surface, exacte, motif, `OTO_CREDITS_MODE`. "
             "Ex. `runner/anthropic.messages:*=enforce` : le runner refuse, le copilot "
             "garde son mode. Sans entrée de surface : les deux lisent le mode de la "
             "fonction. Absente ou vide : aucune. Illisible, nommée deux fois, surface "
             "inconnue ou posée hors `anthropic`, ou qui ne nomme aucune fonction "
             "tarifable (coût déclaré d'un connecteur, modèle du catalogue) : LÈVE au "
             "boot.",
             ("oto_mcp/access/credits_modes.py:53",)),
    Variable("OTO_CREDITS_JOB_FLOOR", Classe.REGLAGE, None,
             "Budget d'unités : le solde disponible (solde − réservations ouvertes), "
             "en unités, qu'un travail d'agent hébergé sur une clé REFACTURÉE doit "
             "avoir pour démarrer — il couvre l'entrée du premier tour, jamais "
             "réservée (`access/credits_tours.sous_le_plancher`, #1376, B). Mord dans "
             "le mode de la fonction du modèle : `enforce` arrête le travail, raison "
             "écrite (`insufficient_credits`), et rend à la file un travail dont le "
             "solde est illisible (`spend_ledger_unavailable`, rejouable) ; `report` "
             "journalise. Absente ou 0 : aucun plancher. Illisible ou négative : LÈVE "
             "au boot.",
             ("oto_mcp/access/credits_modes.py:137",)),
    Variable("OTO_MCP_APOLLO_PHONE_REVEALS_PER_ORG_DAILY", Classe.REGLAGE, None,
             "Plafond quotidien (UTC) des révélations de téléphone Apollo qu'une org "
             "commande sur la clé PLATEFORME (défaut 100 dans le code, 0 = aucune). "
             "Compté sur les commandes elles-mêmes : le droit `platform_unmetered` ne le "
             "lève pas. Illisible ou négative : LÈVE au boot.",
             ("oto_mcp/tools/apollo.py:107",)),
    Variable("OTO_CREDITS_HOLD_MAX_S", Classe.REGLAGE, None,
             "Durée maximale d'une réservation sans échéance connue (travail "
             "asynchrone sans `within_s`, tranche de fond `jev_rows`, appel synchrone "
             "quand OTO_BORNE_OUTIL_S=0 et sans `timeout_s`), en secondes (défaut 86400 "
             "dans le code, 1 au moins). Illisible : LÈVE au boot.",
             ("oto_mcp/access/credits.py:107",)),
    Variable("OTO_CREDITS_SYNC_MARGIN_S", Classe.REGLAGE, None,
             "Marge de l'échéance d'un appel synchrone : max(OTO_BORNE_OUTIL_S, "
             "`timeout_s` déclaré) + cette marge, en secondes (défaut 60 dans le code, 1 "
             "au moins). Illisible : LÈVE au boot.",
             ("oto_mcp/access/credits.py:113",)),
    Variable("OTO_PLATFORM_KEY_ORG_RATE", Classe.REGLAGE, "report",
             "Équité d'une clé PLATEFORME partagée entre orgs (F-051, "
             "`access/platform_rate.py`) : `enforce` refuse l'appel d'une org au-delà "
             "de sa part de la fenêtre, `report` (défaut) journalise une fois par "
             "fenêtre l'org qui la dépasse et ne refuse rien, `off` ne compte rien. "
             "Une valeur inconnue LÈVE au boot.",
             ("oto_mcp/access/platform_rate.py:77",)),
    Variable("OTO_PLATFORM_KEY_ORG_RATE_LIMIT", Classe.REGLAGE, None,
             "Appels d'UNE org sur UNE clé plateforme partagée par fenêtre (défaut 120 "
             "dans le code ; 0 = sans limite). Illisible : LÈVE au boot.",
             ("oto_mcp/access/platform_rate.py:124",)),
    Variable("OTO_PLATFORM_KEY_ORG_RATE_WINDOW_S", Classe.REGLAGE, None,
             "Durée en secondes de la fenêtre fixe de l'équité des clés plateforme "
             "(défaut 60 dans le code, 1 au moins). Illisible : LÈVE au boot.",
             ("oto_mcp/access/platform_rate.py:100",)),
    Variable("OTO_PLATFORM_KEY_ORG_RATE_OVERRIDES", Classe.REGLAGE, "",
             "Limites par connecteur porteur de la clé, `serper=600,aiark=30` ; "
             "`0` = sans limite pour ce connecteur. Au-dessus des défauts du code "
             "(`DEFAULT_OVERRIDES` : `google_ads=30`). Vide = ces défauts, et la "
             "limite commune ailleurs. "
             "Une paire illisible LÈVE au boot.",
             ("oto_mcp/access/platform_rate.py:110",)),
    Variable("OTO_GOOGLE_ADS_DAILY_OPS", Classe.REGLAGE, None,
             "Requêtes Google Ads par jour UTC pour TOUTE la plateforme (`tools/"
             "google_ads.py`) : le quota est celui du projet Google Cloud du client "
             "OAuth (Explorer 2 880 / 24 h glissantes, Basic 15 000). Défaut 1 440 dans "
             "le code (la moitié d'Explorer : une journée fixe peut doubler à minuit) ; "
             "toujours appliqué, quel que soit le mode F-051 (la borne par org et par "
             "minute, elle, est F-051) ; `0` = sans budget du jour. Illisible : "
             "LÈVE au boot.",
             ("oto_mcp/tools/google_ads.py:103",)),
    Variable("OTO_JOURNAL_REVISIONS", Classe.REGLAGE, "on",
             "Interrupteur du journal des révisions de ligne du datastore (oto#273) : "
             "`off` le coupe pour les écritures de CE processus, sans redéployer (un "
             "redémarrage suffit). Toute autre valeur que `on`/`off` LÈVE au boot.",
             ("oto_mcp/db/journal_revisions.py:70",)),
    # -- timeouts / cadences / tailles / rétention -----------------------------
    Variable("OTO_SLOW_CALLBACK_WARN", Classe.REGLAGE, "1.0",
             "Seuil (s) d'avertissement d'un callback lent (event loop).",
             ("oto_mcp/hang_watch.py:200", "oto_mcp/loop_watch.py:35")),
    Variable("OTO_SLOW_CALLBACK_SENTRY", Classe.REGLAGE, "10.0",
             "Seuil (s) au-delà duquel un callback lent part vers Sentry.",
             ("oto_mcp/loop_watch.py:36",)),
    Variable("OTO_EMAIL_PLATFORM_DAILY_RECIPIENTS", Classe.REGLAGE, "200",
             "Plafond quotidien de destinataires (`to` + `cc`) d'`email_send` par org sur "
             "le transport commun (le relais de l'instance) ; une org qui envoie avec sa "
             "clé n'en a aucun. Une valeur illisible lève au premier envoi.",
             ("oto_mcp/tools/email.py:78",)),
    Variable("OTO_JOURNAL_RETENTION_DAYS", Classe.REGLAGE, "30",
             "Rétention EN LIGNE (jours) du journal d'appels : au-delà, chaque jour clos "
             "est archivé sur S3 puis supprimé (`deploy/archive_tool_calls.py`).",
             ("oto_mcp/maintenance.py:98",)),
    Variable("OTO_JOURNAL_ARCHIVES_SANS_CONTENU", Classe.REGLAGE, "",
             "Les prochaines archives du journal partent sans les arguments ni les textes "
             "d'erreur ; le journal en ligne ne change pas. Absente : elles portent tout.",
             ("deploy/archive_tool_calls.py",)),
    Variable("OTO_JOURNAL_ARCHIVES_JOURS", Classe.REGLAGE, None,
             "Durée d'une archive du journal, en jours DEPUIS L'APPEL (temps en ligne "
             "compris, donc plus que `OTO_JOURNAL_RETENTION_DAYS`). Absente : aucune "
             "archive n'est échue. Posée seule, chaque passage compte les échues.",
             ("deploy/archive_tool_calls.py",)),
    Variable("OTO_JOURNAL_ARCHIVES_RETIRER", Classe.REGLAGE, "",
             "Retire les archives que `OTO_JOURNAL_ARCHIVES_JOURS` dit échues, toutes "
             "versions. Absente : elles sont comptées, jamais retirées.",
             ("deploy/archive_tool_calls.py",)),
    Variable("OTO_JOURNAL_REVISIONS_RETENTION_DAYS", Classe.REGLAGE, "90",
             "Rétention (jours) du journal des révisions de ligne du datastore "
             "(oto#273) : `oto-mcp maintenance revisions` purge au-delà, sauf les "
             "révisions `import` d'une ligne qui existe encore. Lue à chaque tir ; "
             "illisible (pas un entier ≥ 1), le travail LÈVE.",
             ("oto_mcp/db/journal_revisions.py:116",)),
    Variable("OTO_MCP_RUN_THREAD_RETENTION_DAYS", Classe.REGLAGE, "30",
             "Rétention (jours) des fils de run avant purge.",
             ("oto_mcp/maintenance.py:63",)),
    Variable("LOG_LEVEL", Classe.REGLAGE, "INFO",
             "Niveau de log du process. Sous INFO, refusé hors préproduction "
             "(`journal_erreurs.verifier_niveau`).",
             ("oto_mcp/server.py:887", "oto_mcp/cli.py:40")),
    Variable("FASTMCP_LOG_LEVEL", Classe.REGLAGE, "INFO",
             "Niveau de log de fastmcp, lu par la bibliothèque. Sous INFO, refusé hors "
             "préproduction (`journal_erreurs.verifier_niveau`).",
             ("oto_mcp/journal_erreurs.py:175",)),
    Variable("OTO_MCP_CLAIM_DEADLOCK_ATTEMPTS", Classe.REGLAGE, "3",
             "Nombre d'essais de `datastore_claim_next` sur `DeadlockDetected` "
             "(oto-backend#990, Sentry PYTHON-STARLETTE-8Z) — victime d'un cycle "
             "contre une migration de boot, rien n'est jamais posé côté claim, "
             "un rejeu est aussi sûr qu'un premier essai.",
             ("oto_mcp/db/rowlock.py:215",)),
    Variable("OTO_MCP_CLAIM_DEFAULT_MAX_CLAIMS", Classe.REGLAGE, "3",
             "Plafond de reprises d'un tableau qui ne déclare pas "
             "`lifecycle.max_claims` (oto#101) : une ligne réservée autant de fois "
             "sans écriture est mise de côté (`abandon_reason`, statut inchangé). "
             "Illisible (pas un entier ≥ 1), la réservation LÈVE.",
             ("oto_mcp/db/rowabandon.py:67",)),
    Variable("OTO_ORG_CREATED_HOOK_URL", Classe.REGLAGE, "",
             "Adresse appelée en POST quand une org est créée (`{org_id}` y est remplacé) : "
             "un service externe pose ainsi les droits de l'org tout de suite plutôt qu'à son "
             "prochain passage. Vide = pas de crochet. Voir `org_created_hook.py`.",
             ("oto_mcp/org_created_hook.py:43",)),
    Variable("OTO_ORG_CREATED_HOOK_TOKEN", Classe.REGLAGE, "",
             "Secret envoyé en `Authorization: Bearer` au crochet de création d'org. Vide = "
             "pas de crochet (jamais d'appel de service sans secret).",
             ("oto_mcp/org_created_hook.py:44",)),
    Variable("OTO_MCP_UNIPILE_DEFAULT_LIMIT", Classe.REGLAGE, "5",
             "Plafond par défaut de comptes hébergés (clé plateforme) par org, quand "
             "l'org ne pose pas le sien (`orgs.unipile_account_limit`) : garde contre "
             "l'emballement des sièges que la plateforme paie. `0` = sans plafond.",
             ("oto_mcp/unipile_connect.py:49",)),
    Variable("OTO_MCP_UPLOAD_MAX_BYTES", Classe.REGLAGE, "26214400",
             "Plafond dur (octets) d'un contenu poussé par jeton de téléversement — "
             "25 Mo, distinct du plafond image S3.",
             ("oto_mcp/upload_tokens.py:67", "oto_mcp/upload_tokens.py:49")),
    Variable("OTO_MCP_LARGE_UPLOAD_MAX_BYTES", Classe.REGLAGE, "10737418240",
             "Plafond (octets) d'un GROS fichier de projet déposé par parties directement "
             "au stockage (`large_uploads`) — 10 Gio (une heure de vidéo 4K), jamais "
             "au-delà de 1 000 parties.",
             ('oto_mcp/large_uploads.py:78',)),
    Variable("OTO_MCP_LARGE_UPLOAD_PART_BYTES", Classe.REGLAGE, "104857600",
             "Taille (octets, arrondie au Mio) de chaque partie d'un gros fichier — "
             "100 Mio, entre 5 Mio et 5 Gio (limites du stockage).",
             ('oto_mcp/large_uploads.py:68',)),
    Variable("OTO_MCP_LARGE_UPLOAD_TTL_S", Classe.REGLAGE, "86400",
             "Durée de vie (s) d'un lien de gros fichier — 24 h, au plus 24 h.",
             ('oto_mcp/large_uploads.py:86',)),
    Variable("OTO_MCP_LARGE_UPLOAD_KEEP_DAYS", Classe.REGLAGE, "14",
             "Jours de garde d'un gros fichier de projet après son dépôt, puis retrait "
             "automatique (boucle fichiers_echus) — 14, entre 1 et 365.",
             ('oto_mcp/large_uploads.py:94',)),
    Variable("OTO_MCP_LARGE_UPLOAD_ORG_MAX_OPEN", Classe.REGLAGE, "3",
             "Dépôts de gros fichiers ouverts à la fois par org — 3, entre 1 et 100.",
             ('oto_mcp/large_uploads.py:124',)),
    Variable("OTO_MCP_LARGE_UPLOAD_ORG_MAX_BYTES", Classe.REGLAGE, "21474836480",
             "Octets de gros fichiers non échus par org — 20 Gio (deux fichiers au "
             "plafond), 1 Mio au moins.",
             ('oto_mcp/large_uploads.py:131',)),
    Variable("OTO_PENNYLANE_FIRM_UPLOAD_MAX_BYTES", Classe.REGLAGE, "104857600",
             "Plafond (octets) d'un fichier relayé vers la GED Pennylane (cabinet) — "
             "100 Mo, PROVISOIRE : à relever après mesure de la limite de Pennylane. "
             "Distinct de OTO_MCP_UPLOAD_MAX_BYTES.",
             ("oto_mcp/tools/pennylane_firm_relais.py:50",)),
    Variable("OTO_PENNYLANE_FIRM_RELAY_CONCURRENCY", Classe.REGLAGE, "4",
             "Relais d'upload Pennylane (cabinet) simultanés par processus ; au-delà, "
             "503 `relay_busy` réessayable.",
             ("oto_mcp/tools/pennylane_firm_relais.py:55",)),
    Variable("OTO_HIGGSFIELD_MAX_USD_PAR_APPEL", Classe.REGLAGE, "5",
             "Connecteur Higgsfield : plafond, en dollars, du `max_usd` qu'une génération "
             "peut déclarer (`higgsfield_act` op=create_generation). Au-dessus : refus "
             "nommé `max_usd_above_cap`, avant tout appel à Higgsfield. Lu à chaque "
             "appel ; une valeur qui n'est pas un montant positif lève (jamais le défaut "
             "en silence).",
             ("oto_mcp/tools/higgsfield.py:82",)),
    Variable("MIN_TOKEN_IAT", Classe.REGLAGE, "0",
             "Horodatage Unix plancher : un jeton émis avant est refusé (révocation "
             "globale par date).",
             ("oto_mcp/server.py:293",)),
    Variable("MCP_TRANSPORT", Classe.REGLAGE, "streamable_http",
             "Transport MCP (`streamable_http` ou `stdio` en local).",
             ("oto_mcp/server.py:918",)),
    Variable("HOST", Classe.REGLAGE, "127.0.0.1",
             "Adresse d'écoute du serveur.", ("oto_mcp/server.py:945",)),
    Variable("PORT", Classe.REGLAGE, "9103",
             "Port d'écoute du serveur.", ("oto_mcp/server.py:946",)),
    Variable("FR_DIRECTORS_CADENCE_S", Classe.REGLAGE, "0.2",
             "Cadence (s) entre appels dans le scan dirigeants FR.",
             ("oto_mcp/tools/fr.py:432",)),
    Variable("OTO_DESKTOP_HANDOFF_TTL_S", Classe.REGLAGE, "60",
             "Durée de vie (s) du code qu'un client de bureau reçoit du navigateur et "
             "échange contre un one-time token (`desktop_handoff.py`).",
             ("oto_mcp/desktop_handoff.py:73",)),
    Variable("OTO_DESKTOP_OTT_TTL_S", Classe.REGLAGE, "120",
             "Durée de vie (s) du one-time token d'annuaire minté à l'échange du code "
             "d'un client de bureau.",
             ("oto_mcp/desktop_handoff.py:79",)),
    Variable("OTO_DESKTOP_HANDOFF_CLIENT_IDS", Classe.REGLAGE, "",
             "Ids d'application Logto (claim `azp`/`client_id` du JWT), séparés par des "
             "virgules, dont la session peut approuver la connexion d'un client de bureau "
             "(`POST /api/desktop/handoff`) : le SPA du tableau de bord de l'instance, et "
             "lui seul. Vide = toute demande refusée (`403 client_forbidden`), la "
             "connexion par le navigateur est alors fermée.",
             ("oto_mcp/desktop_handoff.py:89",)),
    Variable("OTO_DASHBOARD_CLIENT_IDS", Classe.REGLAGE, "",
             "Ids d'application Logto (claim `azp`/`client_id` du JWT), séparés par des "
             "virgules, du tableau de bord de l'instance — la même valeur que l'écran "
             "reçoit à sa construction (`VITE_LOGTO_APP_ID`). Un id seul vaut chez "
             "l'annuaire de l'instance (`LOGTO_ENDPOINT`) ; `<émetteur>#<id>` nomme l'écran "
             "d'un tenant tiers qui a le sien. Publier un projet lisible sans compte n'est ouvert "
             "qu'à une session de cette application. Vide = tout est refusé (`403 publication_reservee_a_l_humain`), "
             "avec un avertissement au démarrage. Distinct de "
             "`OTO_DESKTOP_HANDOFF_CLIENT_IDS`, qui ouvre un autre geste.",
             ("oto_mcp/session_tableau_de_bord.py:42",)),
    Variable("OTO_ANON_RATE_PER_MIN", Classe.REGLAGE, "120",
             "Débit anonyme (req/min) par endpoint de projet publié.",
             ("oto_mcp/subdomain_project.py:132",)),
    Variable("OTO_ANON_RATE_BURST", Classe.REGLAGE, "60",
             "Rafale anonyme autorisée en plus du débit régulier.",
             ("oto_mcp/subdomain_project.py:139",)),
    Variable("OTO_DEBIT_MODE", Classe.REGLAGE, "report",
             "Limite de débit applicative (`limite_debit.py`, F-025) : `report` (défaut) "
             "mesure et journalise ce qui serait refusé sans rien refuser, `enforce` "
             "refuse en 429, `off` la coupe ; une valeur inconnue empêche le démarrage. "
             "`enforce` SEULEMENT derrière un proxy qui écrase `CF-Connecting-IP` et "
             "`X-Forwarded-For` (sinon les classes par adresse se contournent). Le MÊME "
             "interrupteur gouverne les bornes globales du processus (`bornes_processus`, "
             "#1232 : corps, délai d'outil, `statement_timeout`, inactivité des sessions "
             "MCP) : `report` les mesure, `enforce` les applique. Lue au démarrage : en "
             "changer demande un redémarrage.",
             ("oto_mcp/limite_debit.py:179", "oto_mcp/bornes_processus.py:111")),
    Variable("OTO_BORNE_CORPS_OCTETS", Classe.REGLAGE, "4194304",
             "Borne du processus (#1232) : taille max (octets) du corps d'une requête "
             "HTTP hors routes d'upload. Mesurée en `report`, `413` en `enforce` "
             "(`OTO_DEBIT_MODE`) ; `0` désarme ; une valeur illisible empêche le démarrage.",
             ("oto_mcp/bornes_processus.py:113",)),
    Variable("OTO_BORNE_CORPS_UPLOAD_OCTETS", Classe.REGLAGE, "115343360",
             "Borne du processus (#1232) : taille max (octets) du corps sur une route "
             "d'upload (reconnue à son contrat : corps déclaré non JSON). Mesurée en "
             "`report`, `413` en `enforce` ; `0` désarme ; illisible : refus de démarrer.",
             ("oto_mcp/bornes_processus.py:116",)),
    Variable("OTO_BORNE_OUTIL_S", Classe.REGLAGE, "120",
             "Borne du processus (#1232) : durée max (s) d'un appel d'outil MCP, la même "
             "pour tous. Mesurée en `report`, erreur MCP `tool_timeout` en `enforce` ; "
             "`0` désarme ; illisible : refus de démarrer.",
             ("oto_mcp/bornes_processus.py:117",)),
    Variable("OTO_BORNE_SESSION_INACTIVE_S", Classe.REGLAGE, "1800",
             "Borne du processus (#1232) : inactivité max (s) d'une session MCP, fermée "
             "par l'SDK `mcp` dès que `OTO_DEBIT_MODE` n'est pas `off` (`report` compris : "
             "hygiène mémoire, pas un refus) ; `0` désarme ; "
             "illisible : refus de démarrer.",
             ("oto_mcp/bornes_processus.py:122",)),
    Variable("OTO_BORNE_CORPS_MCP_OCTETS", Classe.REGLAGE, "33554432",
             "Transport de l'SDK `mcp` 1.30 : taille max (octets) du corps d'une requête "
             "`/mcp` acceptée par l'SDK (`max_request_body_size`, `413` au-delà), posée "
             "dans TOUS les modes. 32 MiB par défaut, au-dessus du proxy (32 Mo) ; la "
             "borne `OTO_BORNE_CORPS_OCTETS` reste en dessous. `0` ou illisible : refus "
             "de démarrer.",
             ("oto_mcp/bornes_processus.py:171",)),
    Variable("OTO_BORNE_SESSIONS_MCP_MAX", Classe.REGLAGE, "10000",
             "Transport de l'SDK `mcp` 1.30 : nombre max de sessions MCP ouvertes à la "
             "fois, par gestionnaire (`max_sessions`, `503` sur une ouverture de plus), "
             "posé dans TOUS les modes. Global au processus, sans état par principal. "
             "`0` ou illisible : refus de démarrer.",
             ("oto_mcp/bornes_processus.py:174",)),
    Variable("OTO_DEBIT_ADRESSES_EXEMPTEES", Classe.REGLAGE, "",
             "Adresses ou CIDR (séparés par des virgules) de NOS machines, exemptés des "
             "classes de débit par adresse et du budget d'échecs ; leurs jetons paient "
             "toujours la classe par jeton. Vide par défaut ; une entrée illisible "
             "empêche le démarrage. Lue au démarrage.",
             ("oto_mcp/limite_debit.py:190",)),
    Variable("OTO_PROXIES_DE_CONFIANCE", Classe.REGLAGE, "",
             "Adresses ou CIDR (séparés par des virgules) des proxies dont on croit les "
             "en-têtes d'adresse (`CF-Connecting-IP`, `X-Forwarded-For`) : lus seulement "
             "si le pair TCP en fait partie. Vide par défaut : on lit le pair TCP — derrière "
             "un proxy, TOUT le trafic aurait alors son adresse. Une entrée illisible "
             "empêche le démarrage. Lue au démarrage.",
             ("oto_mcp/client_trace.py:56",)),
    Variable("OTO_DEBIT_JETON_PAR_MIN", Classe.REGLAGE, "1200",
             "Débit (req/min) par jeton porté (`Authorization`), rafale = la moitié ; "
             "`0` désarme la classe.",
             ("oto_mcp/limite_debit.py:221",)),
    Variable("OTO_DEBIT_ANONYME_PAR_MIN", Classe.REGLAGE, "600",
             "Débit (req/min) par adresse d'une requête sans jeton, hors routes "
             "sensibles et webhooks (DCR compris) ; rafale = la moitié ; `0` désarme.",
             ("oto_mcp/limite_debit.py:223",)),
    Variable("OTO_DEBIT_SENSIBLE_PAR_MIN", Classe.REGLAGE, "60",
             "Débit (req/min) par adresse sur les routes à secret dans le chemin et les "
             "gestes d'authentification interactifs (invitation, partage public, "
             "autorisation, retours OAuth) ; rafale = la moitié ; `0` désarme.",
             ("oto_mcp/limite_debit.py:225",)),
    Variable("OTO_DEBIT_WEBHOOK_PAR_MIN", Classe.REGLAGE, "300",
             "Débit (req/min) par (adresse, chemin) des webhooks entrants, plus un "
             "plafond par adresse à dix fois ce débit ; rafale = la moitié ; `0` désarme.",
             ("oto_mcp/limite_debit.py:227",)),
    Variable("OTO_DEBIT_ECHECS_PAR_MIN", Classe.REGLAGE, "120",
             "Budget (par min) de réponses 401/403 (et 404 sur routes à secret) par "
             "adresse ; épuisé, l'adresse voit refuser ses jetons inconnus et ses routes "
             "à secret — jamais un jeton déjà accepté, ni l'anonyme, ni un webhook ; "
             "`0` désarme ce budget.",
             ("oto_mcp/limite_debit.py:228",)),
    Variable("OTO_MCP_MAX_ORGS_PER_USER", Classe.REGLAGE, "10",
             "Plafond d'orgs créées par un même compte (hors super_admin et admin de son tenant).",
             ("oto_mcp/capabilities/orgs/core.py:19",)),
    Variable("OTO_MCP_INVITATION_TTL_HOURS", Classe.REGLAGE, "168",
             "Durée de vie, en HEURES, d'une invitation (org, équipe, plateforme), d'un "
             "partage en attente et du lien de connexion joint au mail ; le mail dit la "
             "durée. Réglage d'instance, 7 jours par défaut. Pas un entier ≥ 1 : refus "
             "de démarrer.",
             ("oto_mcp/config.py:279",)),
    Variable("OTO_FORMER_PROJECT_DOMAINS", Classe.REGLAGE, "",
             "Anciens domaines des projets publiés de cette instance, séparés par des "
             "virgules. Ne sert qu'à réduire une adresse dans les rapports techniques, "
             "jamais à servir, router ou autoriser. Mal formé : refus de démarrer.",
             ("oto_mcp/config.py:118",)),
    Variable("OTO_MCP_INVITE_TTL_DAYS", Classe.REGLAGE, "",
             "RETIRÉE le 22/11/2026, remplacée par `OTO_MCP_INVITATION_TTL_HOURS` (en "
             "heures). Encore définie : refus de démarrer, jamais ignorée en silence.",
             ("oto_mcp/config.py:274",)),
    Variable("OTO_MCP_DB_IDLE_TX_TIMEOUT_MS", Classe.REGLAGE, "60000",
             "`idle_in_transaction_session_timeout` du pool applicatif.",
             ("oto_mcp/db/_conn.py:73",)),
    Variable("OTO_MCP_DB_STATEMENT_TIMEOUT_MS", Classe.REGLAGE, "30000",
             "Borne du processus (#1232) : `statement_timeout` (ms) du pool applicatif. "
             "En `report` (`OTO_DEBIT_MODE`), rien n'est coupé : les ordres qui la "
             "dépassent sont comptés ; en `enforce`, posée sur chaque connexion du pool "
             "(la préparation de la base au démarrage, le DDL à chaud et le travail de "
             "fond hors pool en sont exemptés). `0` désarme ; illisible : refus de démarrer.",
             ("oto_mcp/bornes_processus.py:119",)),
    Variable("OTO_MCP_DDL_LOCK_TIMEOUT_MS", Classe.REGLAGE, "5000",
             "`lock_timeout` du DDL à chaud (`CREATE INDEX CONCURRENTLY`).",
             ("oto_mcp/db/_conn.py:97", "oto_mcp/db/_conn.py:104")),
    Variable("OTO_MCP_DDL_STATEMENT_TIMEOUT_MS", Classe.REGLAGE, "60000",
             "`statement_timeout` du DDL à chaud.",
             ("oto_mcp/db/_conn.py:98", "oto_mcp/db/_conn.py:105")),
    Variable("OTO_MIGRATION_INDEX_MAX_LIGNES", Classe.REGLAGE, "",
             "Plafond de lignes jusqu'où une RÉVISION construit elle-même un index "
             "CONCURRENTLY — posé par l'appelant de `migrer` (la porte d'une instance "
             "cible, #1195) ; absent = le plafond de l'index (100 000). Le démarrage ne "
             "le lit pas.",
             ("oto_mcp/db/index_concurrent.py:156",)),
    Variable("OTO_MCP_DB_POOL_MAX", Classe.REGLAGE, "24",
             "Taille max du pool de connexions PG applicatif.",
             ("oto_mcp/db/_conn.py:126",)),
    Variable("OTO_MCP_DB_POOL_TIMEOUT", Classe.REGLAGE, "5",
             "Attente max (s) d'une connexion du pool avant `PoolTimeout`.",
             ("oto_mcp/db/_conn.py:134",)),
    Variable("OTO_MCP_DB_POOL_MAX_IDLE", Classe.REGLAGE, "60",
             "Durée (s) après laquelle une connexion inactive au-delà de `min_size` est "
             "rendue à la base (#1141).",
             ("oto_mcp/db/_conn.py:160",)),
    Variable("OTO_MCP_DB_HORS_POOL_MAX", Classe.REGLAGE, "2",
             "Plafond des connexions HORS pool (DDL à chaud, verrou de session) par "
             "processus (#1141).",
             ("oto_mcp/db/_conn.py:316",)),
    Variable("FOD_DVF_TIMEOUT_S", Classe.REGLAGE, "20",
             "Timeout (s) des requêtes DVF (FOD).", ("oto_mcp/fod/foncier.py:29",)),
    Variable("OTO_MCP_APP_ROLE", Classe.REGLAGE, "",
             "Le rôle applicatif (règle « Migrations » du socle, docs/role-applicatif.md). "
             "Absente : régime d'avant la bascule, le démarrage joue le schéma sous "
             "`DATABASE_URL`. Posée (nom du rôle) : le démarrage ne joue plus aucun DDL, "
             "l'étape des migrations de la livraison le joue sous le propriétaire.",
             ("oto_mcp/role_applicatif.py:46",)),
    Variable("OTO_MCP_ROLE_APPLICATIF_EXIGE", Classe.REGLAGE, "",
             "L'instance se déclare basculée sous le rôle applicatif (docs/role-applicatif.md). "
             "`1`, `true`, `yes`, `on` l'allument : sans `OTO_MCP_APP_ROLE`, ou sous une "
             "connexion qui n'est pas celle du rôle, le démarrage refuse et la sonde "
             "`maintenance role-applicatif` échoue. Absente, vide ou un non : comportement "
             "d'avant, pour les instances non basculées (absente : un avertissement au "
             "journal). Toute autre valeur lève, rôle déclaré ou non.",
             ("oto_mcp/role_applicatif.py:53",)),
    Variable("OTO_MCP_MIGRATION_DATABASE_URL", Classe.REGLAGE, "",
             "L'URL du PROPRIÉTAIRE de la base, lue par la seule étape des migrations "
             "(`oto-mcp base preparer`, `oto-mcp migrer`) quand `OTO_MCP_APP_ROLE` est "
             "posée ; elle vit dans `/etc/oto-mcp/migration.env` (root 600), jamais dans "
             "l'environnement du service, qui refuse de démarrer s'il l'y trouve. Secret "
             "hors serveur (`env_secrets.HORS_SERVEUR`) : jamais tirée du Secret Manager, le "
             "lanceur ne la laisse passer qu'à une commande, jamais au serveur.",
             ("oto_mcp/role_applicatif.py:70", "oto_mcp/role_applicatif.py:90")),
    Variable("OTO_MCP_INIT_DB_ATTEMPTS", Classe.REGLAGE, "3",
             "Tentatives de `init_db()` au boot avant abandon.",
             ("oto_mcp/db/_init.py:53",)),
    Variable("OTO_MCP_INIT_DB_LOCK_TIMEOUT_MS", Classe.REGLAGE, "5000",
             "`lock_timeout` du verrou consultatif d'init DB au boot.",
             ("oto_mcp/db/_init.py:162",)),
    Variable("FOD_RETRY_ATTEMPTS", Classe.REGLAGE, "3",
             "Tentatives sur un appel FOD en échec.", ("oto_mcp/fod/http.py:34",)),
    Variable("FOD_RETRY_BACKOFF_S", Classe.REGLAGE, "0.5",
             "Backoff (s) entre tentatives FOD.", ("oto_mcp/fod/http.py:35",)),
    Variable("FOD_RETRY_AFTER_MAX_S", Classe.REGLAGE, "10",
             "Plafond (s) d'un `Retry-After` FOD honoré.",
             ("oto_mcp/fod/http.py:177",)),
    Variable("OTO_MCP_S3_REGION", Classe.REGLAGE, "fr-par",
             "Région S3/Scaleway du store média.", ("oto_mcp/media_store.py:61",)),
    Variable("OTO_MCP_S3_PRESIGN_EXPIRY", Classe.REGLAGE, "3600",
             "Durée de vie (s) d'une URL S3 présignée.",
             ("oto_mcp/media_store.py:139",)),
    Variable("OTO_MCP_S3_MAX_IMAGE_BYTES", Classe.REGLAGE, "2097152",
             "Plafond (octets) d'une image poussée au store média — 2 Mo.",
             ("oto_mcp/media_store.py:46",)),
    Variable("MCP_AUDIENCE_ALT", Classe.REGLAGE, "",
             "Audiences MCP secondaires (coexistence multi-domaine), liste "
             "séparée par des virgules. Vide = no-op.",
             ("oto_mcp/config.py:197",)),
    Variable("OTO_MCP_DCR_ALLOWED_REDIRECTS", Classe.REGLAGE, None,
             "Hôtes https de rappel supplémentaires tolérés par le shim OAuth "
             "anonyme des projets publiés, séparés par des virgules.",
             ("oto_mcp/auth/anon.py:59",)),
    Variable("OTO_MCP_DCR_LE_CHAT_CLIENT_ID", Classe.REGLAGE, None,
             "Identifiant de l'application Logto tierce de Le Chat, créée par `oto-mcp "
             "maintenance assistant-logto le-chat` (21 minuscules et chiffres ; mal formé "
             "= refus de démarrer). Pas un secret. Absent, l'inscription de Le Chat est "
             "refusée ; sans aucun assistant, `registration_endpoint` n'est pas annoncé.",
             ("oto_mcp/auth/inscription_dynamique.py:86",)),
    Variable("OTO_MCP_DCR_GROK_CLIENT_ID", Classe.REGLAGE, None,
             "Même réglage que `OTO_MCP_DCR_LE_CHAT_CLIENT_ID`, pour Grok (`oto-mcp "
             "maintenance assistant-logto grok`).",
             ("oto_mcp/auth/inscription_dynamique.py:87",)),
    # -- interrupteurs booléens (défaut neutre = comportement historique) -----
    Variable("OTO_HANG_WATCH_ENABLED", Classe.REGLAGE, "1",
             "Surveillance des callbacks lents de l'event loop.",
             ("oto_mcp/hang_watch.py:68", "oto_mcp/hang_watch.py:85")),
    Variable("OTO_SCHEDULER_ENABLED", Classe.REGLAGE, "1",
             "Boucle de fond : ordonnanceur.",
             ("oto_mcp/boucles_de_fond.py:147",)),
    Variable("OTO_EMBED_WORKER_ENABLED", Classe.REGLAGE, "1",
             "Boucle de fond : worker d'embeddings.",
             ("oto_mcp/boucles_de_fond.py:152",)),
    Variable("OTO_EMBED_PLAFOND_TOKENS_JOUR", Classe.REGLAGE, "5000000",
             "Plafond de tokens d'embedding FACTURÉS (Mistral) par jour UTC et par "
             "instance, indexation et requêtes de recherche confondues. Atteint : le "
             "worker d'indexation s'arrête jusqu'à minuit UTC et prévient les admins de "
             "plateforme ; la recherche passe en lexical seul (journalisé). `0` "
             "n'embarque rien ; illisible : refus.",
             ("oto_mcp/embeddings.py:123",)),
    Variable("OTO_EMBED_STABILITE_S", Classe.REGLAGE, "600",
             "Secondes sans écriture avant qu'une source (page, brief, couche, ligne) "
             "soit indexée : une rafale d'écritures se paie une fois. `0` : aussitôt ; "
             "illisible : refus.",
             ("oto_mcp/embed_worker.py:75",)),
    Variable("OTO_FILE_EXTRACT_WORKER_ENABLED", Classe.REGLAGE, "1",
             "Boucle de fond : worker d'extraction de fichiers.",
             ("oto_mcp/boucles_de_fond.py:157",)),
    Variable("OTO_FILES_EXPIRY_ENABLED", Classe.REGLAGE, "1",
             "Boucle de fond : retrait des fichiers de projet échus.",
             ("oto_mcp/boucles_de_fond.py:202",)),
    Variable("OTO_IMAGES_CONNUES_ENABLED", Classe.REGLAGE, "0",
             "Images connues des apps : apprentissage des adresses à l'écriture et boucle "
             "de copie dans le stockage média (tout le lot éteint tant que l'instance ne "
             "pose pas `1`).",
             ("oto_mcp/boucles_de_fond.py:220", "oto_mcp/images_connues.py:136")),
    Variable("OTO_RANK_BACKFILL_ENABLED", Classe.REGLAGE, "1",
             "Boucle de fond : backfill de classement.",
             ("oto_mcp/boucles_de_fond.py:161",)),
    Variable("OTO_FORMULA_BACKFILL_ENABLED", Classe.REGLAGE, "1",
             "Boucle de fond : recalcul des colonnes formule (oto-backend#1008 v2).",
             ("oto_mcp/boucles_de_fond.py:166",)),
    Variable("OTO_CONTENUS_REDUITS", Classe.REGLAGE, "0",
             "Durée et contenu des copies gardées (docs/commands.md). À `1` : le journal ne "
             "garde ni texte, ni objet, ni destinataires des messages envoyés ou préparés ; "
             "les emails planifiés finis perdent les leurs après 7 ou 30 jours ; un travail "
             "de transcription n'a pas de seconde copie du texte et perd le nom du fichier "
             "après 7 jours. Absente ou `0` : ces copies restent entières et sans durée. Les "
             "secrets sont masqués et l'audio effacé dans les deux cas. À poser aussi pour "
             "`oto-mcp maintenance`. Mal formée : refus de démarrer.",
             ("oto_mcp/contenus_reduits.py:34",)),
    Variable("OTO_EMAILS_PLANIFIES_ANCIENS", Classe.REGLAGE, "",
             "Sans effet si `OTO_CONTENUS_REDUITS` n'est pas posé. "
             "Étend la durée de conservation des emails planifiés (travail de maintenance "
             "`emails-planifies`) aux emails finis AVANT cette règle. Absente : ils sont "
             "comptés chaque jour, jamais touchés. À lire d'abord : `oto-mcp maintenance "
             "emails-planifies --dry-run`.",
             ("oto_mcp/maintenance.py",)),
    Variable("OTO_TRANSCRIPTIONS_ANCIENNES", Classe.REGLAGE, "",
             "Sans `OTO_CONTENUS_REDUITS`, ne vaut que pour l'audio. "
             "Étend la durée de conservation des travaux de transcription (travaux de "
             "maintenance `transcriptions` et `transcriptions-audio`) aux travaux finis "
             "AVANT cette règle. Absente : ils sont comptés chaque jour, jamais touchés. "
             "À lire d'abord : `oto-mcp maintenance transcriptions --dry-run`.",
             ("oto_mcp/maintenance.py",)),
    Variable("OTO_TRANSCRIPTION_WORKER_ENABLED", Classe.REGLAGE, "1",
             "Boucle de fond : worker de transcription (ADR 0074, #674) — prod "
             "seule, donc lu aussi par `est_la_production()`.",
             ("oto_mcp/boucles_de_fond.py:174",)),
    Variable("OTO_JEV_JOBS_WORKER_ENABLED", Classe.REGLAGE, "1",
             "Boucle de fond : `jev_rows(background=true)` — dépense sur la clé Jev "
             "partagée, prod seule.",
             ("oto_mcp/boucles_de_fond.py:180",)),
    Variable("OTO_CREDITS_ECHEANCES_ENABLED", Classe.REGLAGE, "1",
             "Boucle de fond : règle au montant réservé les réservations du budget "
             "d'unités passées leur échéance (`credits_echeances.py`). N'écrit qu'en "
             "base, tous environnements.",
             ("oto_mcp/boucles_de_fond.py:185",)),
    Variable("OTO_EFFACEMENTS_ANCIENS", Classe.REGLAGE, "0",
             "`1` rouvre la purge des fichiers échus AVANT que la base ait la file des "
             "objets à retirer (gros fichiers, fichiers d'app, pièces jointes de l'agent "
             "intégré, copies d'images d'apps sans organisation) : effacement DÉFINITIF pour "
             "les gros fichiers et les copies d'images. Éteinte par défaut : "
             "ils sont comptés et laissés en place (docs/projects.md).",
             ("oto_mcp/db/objets_a_retirer.py:75",)),
    Variable("OTO_ALERTE_AGENTS_ENABLED", Classe.REGLAGE, "0",
             "Boucle de fond : prévient l'admin d'une org quand un de ses agents "
             "programmés est bloqué (`alerte_agents_bloques.py`) — AGIT sur un tiers "
             "(courriel), donc production seulement. ÉTEINTE par défaut : `1` "
             "l'allume, chaque instance le décide.",
             ("oto_mcp/boucles_de_fond.py:212",)),
    Variable("OTO_MEDECIN_AGENTS_ENABLED", Classe.REGLAGE, "0",
             "Boucle de fond : soigne un agent hébergé en panne quand la panne est la "
             "nôtre — relance un travail mort (`medecin_agents.py`) ; AGIT sur un tiers "
             "(l'agent relancé), donc production seulement. ÉTEINTE par défaut : `1` "
             "l'allume, chaque instance le décide.",
             ("oto_mcp/boucles_de_fond.py:222",)),
    Variable("OTO_ALERTES_SLACK_AGENTS_ENABLED", Classe.REGLAGE, "",
             "Alertes d'agents sur le Slack des orgs (`alertes_slack_agents.py`) : la "
             "boucle qui prévient une org qu'un agent ne fonctionne plus, qu'il a été "
             "réparé, qu'il refonctionne — AGIT sur un tiers (un message chez le "
             "client), donc production seulement —, les routes Réglages ▸ Alertes, "
             "l'allumage à la connexion de Slack, `problem` sur la file des travaux et "
             "les champs `client_*` du médecin. `1`, `true`, `yes`, `on` l'allument ; "
             "absente, vide ou un non l'éteignent ; toute autre valeur lève.",
             ("oto_mcp/alertes_slack_agents.py:79",)),
    Variable("OTO_POSTHOG_OAUTH_ENABLED", Classe.REGLAGE, "",
             "« Connect with PostHog » (`auth/posthog.py`) : bouton de la carte, départ, "
             "retour et document client. `1`, `true`, `yes`, `on` l'ouvrent ; absente, "
             "vide ou un non le ferment ; toute autre valeur lève. Fermé, la clé collée "
             "continue et les comptes déjà connectés ainsi restent servis et renouvelés.",
             ("oto_mcp/auth/posthog.py",)),
    Variable("OTO_CATALOGUE_CAUSES_DECIDE", Classe.REGLAGE, "",
             "Le catalogue des causes de panne d'agent DÉCIDE (`medecin_agents.py`) : une "
             "cause approuvée range une panne que la regex dit `inconnu` — sa classe et son "
             "côté, donc qui l'alerte vise et ce que le client lit ; jamais une relance. "
             "Éteint, le catalogue reste en ombre. `1`, `true`, `yes`, `on` l'allument ; "
             "absente, vide ou un non l'éteignent ; toute autre valeur lève.",
             ("oto_mcp/medecin_agents.py:286",)),
    Variable("OTO_FERME_URL", Classe.REGLAGE, "",
             "L'agent de la ferme des sandboxes d'abonnement (réseau privé du parc). "
             "Absente : l'instance ne propose PAS l'abonnement personnel — `/api/me` rend "
             "`claude_subscription: false`, et se connecter, prêter ou ouvrir son "
             "abonnement, effacer son sandbox ou poser un agent sur un modèle `sub:` "
             "refusent d'emblée en `subscription_not_offered`, sans appel réseau. "
             "Posée, le jeton `OTO_FERME_TOKEN` est tiré avec elle ; une ferme posée mais "
             "injoignable rend un 502 `farm_unavailable`.",
             ("oto_mcp/ferme.py:56",)),
    Variable("OTO_FERME_TOKEN", Classe.REGLAGE, "",
             "Le jeton de l'agent de la ferme (1Password « Ferme de Claude — jeton de "
             "l agent »). Va avec OTO_FERME_URL : les deux ou aucune, l'une sans l'autre "
             "lève. Secret conditionnel : le lanceur le tire dès que OTO_FERME_URL est "
             "posée (`env_secrets.REQUIS_SI`), sans déclaration.",
             ("oto_mcp/ferme.py:56",)),
    Variable("OTO_RUNNER_MENAGE_S", Classe.REGLAGE, "30",
             "Intervalle (s) du ménage de la file quand elle est vide ; dès qu'un travail "
             "est en vue, il passe à chaque sondage.",
             ("oto_mcp/db/runner_jobs.py:729",)),
    Variable("OTO_RUNNER_TICK_ENABLED", Classe.REGLAGE, "1",
             "Tick du runner d'agents.", ("oto_mcp/runner_tick.py:163",)),
    Variable("OTO_L7_SHADOW", Classe.REGLAGE, "1",
             "Écrit l'observation shadow de la fenêtre L7 sans en changer l'issue.",
             ("oto_mcp/access/chain_shadow.py:89",)),
    Variable("OTO_L7_DECIDE", Classe.REGLAGE, "",
             "Fait PASSER la fenêtre L7 de l'observation à la décision — vide = "
             "observe seulement.",
             ("oto_mcp/access/chain_shadow.py:209",)),
    Variable("OTO_ALERTE_CREDENTIAL", Classe.REGLAGE, "",
             "Ouvre l'envoi du travail `alertes-credential` : un courriel par org à "
             "ses admins quand une clé est retirée, refusée ou à sec sous des agents "
             "programmés actifs. Absente : le travail compte ce qui partirait, "
             "n'envoie rien.",
             ("oto_mcp/maintenance.py:374", "oto_mcp/maintenance.py:378")),
    Variable("OTO_UNIPILE_FIN_DE_DROIT", Classe.REGLAGE, "",
             "Ouvre le travail `unipile-fin-de-droit` (#806) : préavis puis suppression "
             "chez unipile des comptes sur la clé plateforme d'une org sans droit "
             "`unipile`. Absente : le travail compte ce qu'il ferait, n'écrit rien. "
             "À poser seulement une fois `org_entitlements` rempli par oto-commerce, "
             "qui pose seul les droits depuis la coupure du cœur (#1097) : une "
             "ligne qu'il n'a pas posée ferait supprimer le compte d'un client qui "
             "paie.", ("oto_mcp/unipile_fin_de_droit.py:64",)),
    Variable("OTO_ACTIVATION", Classe.REGLAGE, "",
             "L'email d'activation par tenant, en JSON : `{slug: {reply_to, cc, "
             "app_url, mcp_url, help_url?, exclude_domains, delay_hours, window_days, "
             "sequence_days, max_per_run, mailer_url?, link_base?, steps?, "
             "agent_label?}}` ; l'expéditeur est celui de la marque du tenant "
             "(`tenants.brand.expediteur`), un `sender` ici lève, et le slug du tenant "
             "primaire est refusé. Absente : le "
             "travail `activation` ne lit rien. Le détail est dans `activation.py`.",
             ("oto_mcp/activation.py:99",)),
    Variable("OTO_ACTIVATION_ENVOI", Classe.REGLAGE, "",
             "Ouvre l'envoi réel du travail `activation`. Absente : le passage "
             "dit qui recevrait l'email, n'envoie ni n'écrit rien. Même ouverte, rien ne "
             "part sans un essai reçu pour le contenu servi.",
             ("oto_mcp/activation.py:64",)),
    Variable("OTO_ACTIVATION_MAILER_BEARER", Classe.REGLAGE, "",
             "Jeton du relais d'envoi qu'un tenant déclare (`mailer_url` dans "
             "`OTO_ACTIVATION`). Absent alors qu'un relais est déclaré : l'envoi est "
             "refusé, jamais reporté sur le relais de l'instance.",
             ("oto_mcp/activation.py:236",)),
    Variable("OTO_DIGEST_LECTEURS", Classe.REGLAGE, "",
             "Ouvre le travail `digest-lecteurs` : un mail par jour au propriétaire "
             "d'une procédure partagée par lien qui a de nouveaux lecteurs visibles. "
             "Absente (ou autre que 1/true/on) : le travail compte ce qu'il enverrait, "
             "n'envoie ni ne marque rien.", ("oto_mcp/digest_lecteurs.py:34",)),
    Variable("OTO_EFFACEMENTS", Classe.REGLAGE, "",
             "Ouvre le travail `effacements` (docs/effacement-d-org.md) : la purge des "
             "orgs dont l'effacement est confirmé et le délai de grâce échu — base, "
             "stockage, sièges Unipile, comptes Logto, archives du journal. Absente "
             "(ou autre que 1/true/yes/on) : le travail liste ce qu'il ferait, n'écrit "
             "rien. Prod seulement : la préprod partage la base.",
             ("oto_mcp/effacement/travail.py:43",)),
    Variable("OTO_UNIPILE_FIN_DE_DROIT_DELAI_JOURS", Classe.REGLAGE, "7",
             "Jours entre le premier constat de la perte du droit `unipile` et la "
             "suppression du compte chez unipile. Entier ≥ 1, sinon le travail lève.",
             ("oto_mcp/unipile_fin_de_droit.py:70",)),
    Variable("OTO_UNIPILE_ORPHELINS", Classe.REGLAGE, "",
             "Ouvre le travail `unipile-orphelins` (#2211) : suppression chez unipile "
             "des comptes de la clé plateforme qu'aucune ligne `unipile_accounts` ne "
             "rattache, créés depuis plus d'1 h (plus la marge d'horloge) et après "
             "`OTO_UNIPILE_ORPHELINS_DEPUIS`. Sans effet sans `OTO_UNIPILE_CLE_EXCLUSIVE`. "
             "Absente : le travail journalise ce qu'il supprimerait, ne supprime rien.",
             ("oto_mcp/maintenance.py:804",)),
    Variable("OTO_UNIPILE_CLE_EXCLUSIVE", Classe.REGLAGE, "",
             "Déclare que la clé plateforme unipile ne sert que cette instance. À ne "
             "jamais poser si un autre produit y branche des comptes : le travail "
             "`unipile-orphelins` les prendrait pour des orphelins et les supprimerait. "
             "Absente : ce travail reste à blanc.", ("oto_mcp/maintenance.py:809",)),
    Variable("OTO_UNIPILE_ORPHELINS_DEPUIS", Classe.REGLAGE, None,
             "Borne de mise en service du travail `unipile-orphelins`, en ISO 8601 "
             "(`AAAA-MM-JJ` ou `AAAA-MM-JJThh:mm:ss`, UTC si sans fuseau) : un compte "
             "créé chez unipile avant elle n'est jamais touché. Sans défaut : absente "
             "ou illisible, le travail lève dès qu'une clé plateforme unipile existe, "
             "à blanc compris.", ("oto_mcp/maintenance.py:817",)),
    # -- secrets / URLs optionnels (absence = dégradation propre) -------------
    Variable("OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS", Classe.REGLAGE, None,
             "Ancienne valeur de `OTO_MCP_OAUTH_STATE_SECRET`, posée le temps d'une rotation "
             "de la clé de signature. Vérification seule, et seulement pour trois liens de "
             "désinscription qui n'expirent pas (relances, digest de signaux, résumé des "
             "lecteurs) ; ni les alertes d'agents ni aucune autre famille de jetons ne la "
             "lit, et elle ne signe rien. Absente ou vide : rien ne change. Égale à la clé "
             "courante, faite d'espaces ou de moins de 32 caractères : refus de démarrer. "
             "Secret facultatif, tiré par le lanceur "
             "(`OTO_SECRETS_OPTIONNELS`). Procédure : docs/cle-de-signature.md.",
             ("oto_mcp/cle_de_signature.py:36",)),
    Variable("BLS_API_KEY", Classe.REGLAGE, None,
             "Clé d'enregistrement BLS de l'exploitant — lève le quota de l'API publique "
             "(500 requêtes/jour au lieu de 25, partagées par toute la plateforme). "
             "Absente, le connecteur open data `bls` sert le régime sans clé.",
             ("oto_mcp/tools/bls.py:69",)),
    Variable("LOGODEV_TOKEN", Classe.REGLAGE, None,
             "Jeton Logo.dev — absent, la résolution de logo dégrade sans lui.",
             ("oto_mcp/logodev.py:17",)),
    Variable("BROWSERBASE_API_KEY", Classe.REGLAGE, None,
             "Clé Browserbase (API privée cookie-bound).",
             ("oto_mcp/browserbase.py:36",)),
    Variable("BROWSERBASE_PROJECT_ID", Classe.REGLAGE, None,
             "Projet Browserbase.", ("oto_mcp/browserbase.py:43",)),
    Variable("OTO_SCRUB_MODEL_URL", Classe.REGLAGE, None,
             "Racine (sans `/chat/completions`) du point d'accès compatible OpenAI du modèle "
             "qui désigne noms, adresses et identifiants dans le texte (action `scrub`). "
             "Va avec `OTO_SCRUB_MODEL` et `OTO_SCRUB_MODEL_KEY`, les trois ou aucune : "
             "absentes, une règle qui demande le modèle est refusée à la pose. "
             "L'adresse d'un seul hébergeur, dont on connaît la conservation : OpenRouter est "
             "refusé, il peut envoyer les textes à un hébergeur qui les garde.",
             ("oto_mcp/scrub_model.py:23",)),
    Variable("OTO_SCRUB_MODEL", Classe.REGLAGE, None,
             "Nom du modèle servi par `OTO_SCRUB_MODEL_URL` (action `scrub`).",
             ("oto_mcp/scrub_model.py:24",)),
    Variable("OTO_SCRUB_MODEL_KEY", Classe.REGLAGE, None,
             "Clé du point d'accès `OTO_SCRUB_MODEL_URL` (action `scrub`).",
             ("oto_mcp/scrub_model.py:25",)),
    Variable("MISTRAL_API_KEY", Classe.REGLAGE, None,
             "Clé Mistral — absente, le worker d'embeddings ne tourne pas.",
             ("oto_mcp/embeddings.py:62",)),
    Variable("OTO_ANTHROPIC_ADMIN_KEY", Classe.REGLAGE, None,
             "Clé d'ADMIN Anthropic (`sk-ant-admin…`) de l'organisation qui porte la clé "
             "`anthropic` de plateforme — absente, `oto_admin_model_spend` refuse "
             "(`admin_key_not_configured`) : le relevé d'Anthropic ne se rapproche pas du journal.",
             ("oto_mcp/anthropic_usage.py:56",)),
    Variable("OTO_MAILER_SEND_BEARER", Classe.REGLAGE, None,
             "Bearer du relais mailer commun (byo-org a le sien en coffre).",
             ("oto_mcp/email.py:151",)),
    Variable("OTO_TEM_SECRET_KEY", Classe.REGLAGE, None,
             "Clé d'API Scaleway TEM de l'instance : ses emails de plateforme partent "
             "en direct par l'API TEM, sans relais mailer. Va avec `OTO_TEM_PROJECT_ID` "
             "et `OTO_TEM_REGION`, les trois ou aucune, et exclut `OTO_MAILER_URL`. "
             "Le domaine de `OTO_MAIL_FROM` doit être vérifié dans ce projet TEM : "
             "Scaleway refuse l'envoi sinon.",
             ("oto_mcp/email.py:50",)),
    Variable("OTO_TEM_PROJECT_ID", Classe.REGLAGE, None,
             "Projet Scaleway du TEM de l'instance — voir `OTO_TEM_SECRET_KEY`.",
             ("oto_mcp/email.py:51",)),
    Variable("OTO_TEM_REGION", Classe.REGLAGE, None,
             "Région Scaleway du TEM de l'instance (`fr-par`) — voir "
             "`OTO_TEM_SECRET_KEY`.",
             ("oto_mcp/email.py:52",)),
    Variable("OTO_LOGTO_WEBHOOK_SIGNING_KEY", Classe.REGLAGE, None,
             "Clé de signature du webhook Logto (console Logto → Webhooks) qui reçoit "
             "`PostResetPassword` et `User.Data.Updated` sur `POST /api/logto/webhook` : "
             "un mot de passe changé révoque les jetons `oto_` du compte et ferme ses "
             "sessions Logto (Management API, credential `OTO_MCP_LOGTO_M2M`). Absente, "
             "la route refuse toute livraison (`503 logto_webhook_not_configured`) — "
             "jamais une acceptation non signée.",
             ("oto_mcp/auth/revocation_mot_de_passe.py:80",)),
    Variable("OTO_MCP_S3_PUBLIC_BASE_URL", Classe.REGLAGE, None,
             "Base publique alternative d'un objet S3 — absente, dérivée de "
             "`OTO_MCP_S3_ENDPOINT` (virtual-hosted Scaleway).",
             ("oto_mcp/media_store.py:87",)),
    Variable("OTO_MCP_FILES_BASE_URL", Classe.REGLAGE, None,
             "Base des liens de fichiers SIGNÉS (téléchargements, exports, pièces "
             "jointes, fichiers d'app et de transit, parties d'un gros dépôt) servis "
             "par l'instance elle-même — `<base>/api/files/<jeton>`, relayés en flux au "
             "stockage — au lieu de l'hôte régional du stockage objet, partagé par tous "
             "ses clients : un bac à sable à liste de sortie n'ouvre alors que le domaine "
             "de l'instance. Son DNS doit pointer sur ce service (ce peut être "
             "`OTO_MCP_PUBLIC_URL` elle-même). Absente ou vide, chaque lien reste l'URL "
             "présignée du stockage, comme avant.",
             ("oto_mcp/config.py:61",)),
    Variable("OTO_SENTRY_DSN", Classe.REGLAGE, "",
             "DSN Sentry — vide, Sentry est no-op.", ("oto_mcp/sentry_setup.py:90",)),
    Variable("OTO_SENTRY_ENV", Classe.REGLAGE, "",
             "Environnement annoncé à Sentry. Sert AUSSI de seconde déclaration "
             "croisée avec `OTO_ENV` dans `est_la_production()` — vide, il ne vote "
             "pas.",
             ("oto_mcp/sentry_setup.py:102", "oto_mcp/config.py:151")),
    Variable("OTO_SENTRY_RELEASE", Classe.REGLAGE, None,
             "Release annoncée à Sentry — vide, l'étiquette de la version servie "
             "(`v1.2.3+6d5bf16b`, celle de `/api/version`).",
             ("oto_mcp/sentry_setup.py:103",)),
    Variable("OTO_SENTRY_TRACES_SAMPLE_RATE", Classe.REGLAGE, "0",
             "Taux d'échantillonnage du tracing de perf Sentry — 0 = off.",
             ("oto_mcp/sentry_setup.py:115",)),
    Variable("OTO_MCP_TENANT_MIGRATION_ISS", Classe.REGLAGE, None,
             "Issuer additionnel toléré pendant une migration de tenant.",
             ("oto_mcp/tenant_migration.py:60", "oto_mcp/tenant_migration.py:71")),
    Variable("OTO_MCP_ADMIN_SUB", Classe.REGLAGE, None,
             "Sub d'un compte admin plateforme, pour des scripts hors requête.",
             ("oto_mcp/access/scope.py:47",)),
    Variable("OTO_MCP_DEV_SUB", Classe.REGLAGE, None,
             "Repli d'identité DEV local, sans jeton — refusé au boot s'il coexiste "
             "avec `LOGTO_ENDPOINT` (`verifier_repli_identite_dev`).",
             ("oto_mcp/auth/hooks.py:164", "oto_mcp/config.py:179")),
    Variable("LOGTO_ENDPOINT_ALT", Classe.REGLAGE, "",
             "Second émetteur Logto toléré (coexistence multi-domaine), pour les "
             "personnes comme pour les services.",
             ("oto_mcp/server.py:228", "oto_mcp/auth/service_identity.py:91")),
    Variable("OTO_MCP_COFFRE_MODE", Classe.REGLAGE, "",
             "Le mode du coffre, DÉCLARÉ : vide (défaut) = la clé plate "
             "`OTO_MCP_MASTER_KEY` est requise (mode plate, ou transition vers Key Manager "
             "avec `OTO_MCP_TROUSSEAU`) ; `key_manager` = Key Manager seul, posé au retrait de "
             "la clé plate, après le rechiffrement de fond : le lanceur ne tire plus la clé "
             "plate, le serveur refuse qu'elle soit présente et exige le trousseau. Toute "
             "autre valeur refuse le démarrage (docs/connector-vault.md).",
             ("oto_mcp/crypto.py:206",)),
    Variable("OTO_MCP_TROUSSEAU", Classe.REGLAGE, "",
             "Mode Key Manager du coffre : les clés de données ENVELOPPÉES de l'instance, "
             "en JSON `{\"02\": \"<sortie de GenerateDataKey>\"}` (key_ref en deux "
             "chiffres hexadécimaux, jamais 01). Secret facultatif, tiré du Secret Manager "
             "par le lanceur (`OTO_SECRETS_OPTIONNELS`). Chaque clé est ouverte UNE fois par "
             "processus par `Decrypt` de Scaleway Key Manager, et ne vit qu'en RAM. Vide = "
             "mode plate. Posée, elle exige `OTO_MCP_KMS_CLE` et `OTO_MCP_KMS_REGION`, "
             "sinon refus de démarrer (docs/connector-vault.md).",
             ("oto_mcp/crypto.py:201",)),
    Variable("OTO_MCP_KMS_CLE", Classe.REGLAGE, "",
             "Identifiant de la clé Scaleway Key Manager qui enveloppe les clés de "
             "`OTO_MCP_TROUSSEAU` (non secret). Exigée avec le trousseau, refusée sans lui.",
             ("oto_mcp/crypto.py:202",)),
    Variable("OTO_MCP_KMS_REGION", Classe.REGLAGE, "",
             "Région Scaleway de cette clé Key Manager (ex. fr-par ; non secret). Exigée "
             "avec le trousseau, refusée sans lui.",
             ("oto_mcp/crypto.py:203",)),
    Variable("OTO_MCP_KMS_FICHIER", Classe.REGLAGE, "",
             "Le chemin du fichier de la clé d'API de Key Manager du rôle, que les refus du "
             "coffre citent ; rien ne l'ouvre par là. Écrite par `deploy/cible/declaration.py` "
             "dans le `lanceur.env` d'un rôle qui déclare `OTO_MCP_TROUSSEAU`, jamais à la "
             "main (docs/instance-cible.md § 3 bis).",
             ("oto_mcp/crypto.py:350",)),
    Variable("OTO_MCP_CLE_ECRITURE", Classe.REGLAGE, "01",
             "Le key_ref sous lequel le coffre ÉCRIT (deux chiffres hexadécimaux) : `01` "
             "(clé plate) par défaut, `02` une fois le trousseau posé et vérifié. Un key_ref "
             "absent du trousseau refuse le démarrage.",
             ("oto_mcp/crypto.py:204",)),
    Variable("CREDENTIALS_DIRECTORY", Classe.REGLAGE, "",
             "Posée par systemd, jamais à la main : le dossier des credentials de l'unité. "
             "Le coffre y lit `scw-kms`, la clé d'API de `Decrypt` de Key Manager "
             "(`LoadCredential=scw-kms:<fichier>`, ligne ajoutée à l'unité au passage à Key "
             "Manager), en mode Key Manager seulement.",
             ("oto_mcp/crypto.py:271",)),
    Variable("OTO_EXPORT_CLE_CIBLE", Classe.REGLAGE, None,
             "Clé maîtresse (hex 64 ou base64) de l'instance CIBLE d'un export par "
             "périmètre, pour cette seule exécution de `oto-mcp perimetre export` : les "
             "secrets y sont rechiffrés depuis `OTO_MCP_MASTER_KEY`. Absente, un périmètre "
             "qui porte des secrets refuse. Jamais dans l'environnement du serveur.",
             ("oto_mcp/export_perimetre/commande.py:49",)),
    Variable("OTO_DEPLOY_REF", Classe.REGLAGE, None,
             "Réf. git du deploy en cours, affichée par `/api/version`.",
             ("oto_mcp/version.py:61", "oto_mcp/version.py:122")),
    Variable("OTO_DEPLOY_SHA", Classe.REGLAGE, None,
             "SHA git du deploy en cours.", ("oto_mcp/version.py:62",)),
    Variable("OTO_DEPLOY_AT", Classe.REGLAGE, None,
             "Horodatage du deploy en cours.", ("oto_mcp/version.py:63",)),
    Variable("MALLOC_ARENA_MAX", Classe.REGLAGE, "",
             "Nombre maximal d'arènes de malloc de glibc. Lue par glibc au démarrage du "
             "processus, jamais par le code : elle borne la mémoire que les threads "
             "réservent chacun de leur côté (fil d'exécution des appels synchrones), "
             "qui fait croître la mémoire résidente sans fuite. Vide : le défaut de "
             "glibc (8 arènes par cœur). Déclarée ici pour qu'une instance puisse la "
             "poser dans sa déclaration ; elle rejoint le processus par l'`EnvironmentFile` "
             "de l'unité.",
             ("deploy/cible/instance@.service:22",)),
)


NOMS_FIXES: tuple[Variable, ...] = _REQUISES + _IDENTITE + _REGLAGES


# Lectures d'environnement d'OTO-CORE qui ne concernent PAS ce serveur : le client qui
# les lit n'est jamais instancié par `oto_mcp/` (outil du CLI local, ou client de l'API
# oto elle-même). Le walker parcourt aussi oto-core (au pin) : toute lecture littérale
# qu'il y trouve est soit dans `NOMS_FIXES` (lue au nom du serveur), soit ici avec la
# raison pour laquelle le serveur n'en dépend pas. Une lecture neuve d'oto-core, rangée nulle part, fait rougir.
LUES_PAR_OTO_CORE_HORS_SERVEUR: dict[str, str] = {
    "OTO_API_URL": "base des clients oto-core qui appellent l'API oto elle-même "
                   "(`accords`, `datastore`, `ninja`, `sirene.stock`) — le serveur EST "
                   "cette API et n'instancie aucun de ces clients.",
    "GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON": "bibliothèque Slides d'oto-core "
                                         "(`tools/google/slides`), que le serveur "
                                         "n'importe pas.",
}


FAMILLES_DYNAMIQUES: tuple[FamilleDynamique, ...] = (
    FamilleDynamique(
        nom="quota_provider",
        prefixe="OTO_MCP_QUOTA_", suffixe="_DAILY",
        classe=Classe.REGLAGE,
        description="Quota journalier de la clé plateforme d'UN connecteur "
                     "(`OTO_MCP_QUOTA_<PROVIDER>_DAILY`, provider en MAJUSCULES). "
                     "Normalisé vers le porteur du credential.",
        refs=("oto_mcp/access/quotas.py:119",),
    ),
    FamilleDynamique(
        nom="credential_management_annuaire",
        prefixe="", suffixe="_ID",
        classe=Classe.REQUISE,
        description="Moitié `_ID` du credential de management d'un annuaire "
                     "tenant (`<CREDENTIAL>_ID`) — le primaire est "
                     "`OTO_MCP_LOGTO_M2M_ID`, les autres viennent de "
                     "`tenants.logto_mgmt.credential` en base. Obligatoire DE FAIT "
                     "pour l'annuaire visé : `_mgmt_token()` lève nommé si absent.",
        refs=("oto_mcp/auth/annuaire.py:98", "oto_mcp/auth/annuaire.py:105"),
    ),
    FamilleDynamique(
        nom="credential_management_annuaire_secret",
        prefixe="", suffixe="_SECRET",
        classe=Classe.REQUISE,
        description="Moitié `_SECRET` du même credential — voir "
                     "`credential_management_annuaire`.",
        refs=("oto_mcp/auth/annuaire.py:99", "oto_mcp/auth/annuaire.py:106"),
    ),
)


def par_nom() -> dict[str, Variable]:
    return {v.nom: v for v in NOMS_FIXES}


def est_couverte(nom: str) -> bool:
    """`nom` (déjà résolu — un vrai nom de variable, jamais un motif) est-il connu de
    l'inventaire : littéralement, ou par la FORME d'une famille dynamique ? Utile pour
    valider un nom résolu à la main (ex. outillage admin) — le walker AST, lui, ne
    résout jamais un nom dynamique en entier : il reconnaît la CONSTRUCTION elle-même
    via `FamilleDynamique.motif`."""
    if nom in par_nom():
        return True
    return any(nom.startswith(f.prefixe) and nom.endswith(f.suffixe)
               and len(nom) > len(f.prefixe) + len(f.suffixe)
               for f in FAMILLES_DYNAMIQUES)
