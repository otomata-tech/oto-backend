"""DDL du domaine « orgs » — fragment du schéma assemblé par `db/_schema.py`.

Ce module ne porte QUE du DDL, en chaînes SQL, et n'est jamais exécuté seul :
`_schema._SCHEMA` concatène tous les domaines dans un ordre FIGÉ (les FK en
dépendent — une table référencée doit être créée avant celle qui la référence).
Changer l'ordre, c'est éditer `_schema.ASSEMBLAGE`, pas ce fichier.

Les évolutions de colonnes sur tables EXISTANTES ne vivent pas ici mais dans
`_init.init_db` (ALTER idempotents) — cf. `docs/live-migrations.md`, en
particulier le piège du `CREATE INDEX` sur une colonne ajoutée par migration.
"""
from __future__ import annotations

# table racine `orgs`, créée avant ses référents
ORGS = """
-- Palier organization (= périmètre / store serveur) — table RACINE, définie en
-- tête car des tables plus bas la référencent (`unipile_accounts` etc.) : sur une
-- base VIERGE, PostgreSQL crée les tables dans l'ordre du DDL et une FK vers une
-- table non encore créée échoue (`relation "orgs" does not exist`, #151). Détail
-- du palier (appartenance, credentials) au bloc org_members plus bas.
CREATE TABLE IF NOT EXISTS orgs (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    logo_url TEXT,
    domain TEXT,
    industry TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    created_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Suspension de l'org (`org_suspension`) — NULL = active. Aussi posées au boot
    -- (`_init.py`) pour une base existante.
    suspended_at TIMESTAMPTZ,
    suspended_by TEXT,
    suspended_reason TEXT,
    -- Le tenant dont la DÉSACTIVATION a posé la suspension (NULL = posée sur l'org
    -- elle-même) : sa réactivation ne lève que celles-là. Base existante : révision
    -- `0042_orgs_suspension_par_tenant`.
    suspended_tenant_id BIGINT,
    -- Fin d'essai de l'org, poussée par le commerce (`service.org.trial`) — lue,
    -- jamais appliquée par le cœur. NULL = pas d'essai en cours. Base existante :
    -- révision `0064_orgs_trial_ends_at`.
    trial_ends_at TIMESTAMPTZ,
    -- Les minutes par type de résultat que l'org substitue aux défauts du temps
    -- gagné des agents (`time_saved.py`) : `{"record": 2, …}`. NULL = les défauts.
    -- Base existante : révision `0066_orgs_time_saved_minutes`.
    time_saved_minutes JSONB,
    -- Ce qu'un objet NEUF de l'org reçoit d'office, par type (`{"app": "lecture"}`,
    -- `capabilities/orgs/partage_par_defaut.py`). NULL = rien. Base existante :
    -- révision `20261024_1101_default_sharing`.
    default_sharing JSONB,
    -- L'org posée par l'INSCRIPTION d'un compte qui n'en avait aucune
    -- (`org_store.ensure_home_org`) : une org ordinaire, la marque est permanente
    -- (`db/org_d_inscription.py`). Base existante : révision
    -- `20261105_1700_orgs_auto_created`.
    auto_created BOOLEAN NOT NULL DEFAULT FALSE,
    -- Hors d'un DM, l'app Slack ne répond qu'à qui la tague (`db/slack_reglage.py`).
    -- TRUE par défaut (19/11/2026) ; FALSE = une réponse dans un fil d'agent le relance
    -- sans mention. Base existante : révisions `20261109_2100_slack_mention_only` puis
    -- `20261119_1200_slack_mention_dflt`.
    slack_mention_only BOOLEAN NOT NULL DEFAULT TRUE,
    -- Le CHOIX de l'org sur ce même réglage, ou rien (NULL) : elle suit alors le défaut de
    -- l'instance (`OTO_SLACK_MENTION_ONLY`, `db/slack_reglage.py`). Base existante :
    -- révision `20270101_2200_slack_mention_org`.
    slack_mention_only_choice BOOLEAN,
    -- Les agents de l'org peuvent tourner sur un modèle qui tourne en Chine
    -- (`db/regions_de_modeles.py`). TRUE = toutes les orgs d'avant. Base existante :
    -- révision `20261112_1900_allow_cn_models`.
    allow_cn_models BOOLEAN NOT NULL DEFAULT TRUE,
    -- Les modèles qu'un admin a éteints pour les agents de l'org (`db/modeles_eteints.py`).
    -- Vide = toutes les orgs d'avant. Base existante : révision
    -- `20261115_2100_disabled_models`.
    disabled_models TEXT[] NOT NULL DEFAULT '{}',
    -- Ceux qu'une révision a éteints d'elle-même, pour que son retour arrière ne défasse
    -- qu'eux (`db/modeles_eteints.py`). Base existante : révision
    -- `20270102_0300_eteints_claude_56`.
    disabled_models_added TEXT[] NOT NULL DEFAULT '{}',
    -- Claude ne tourne que sur les comptes des membres : tout Claude payé à l'usage est
    -- éteint (`db/modeles_eteints.py`). FALSE = toutes les orgs d'avant. Base existante :
    -- révision `20270102_0400_claude_plans_only`.
    claude_plans_only BOOLEAN NOT NULL DEFAULT FALSE,
    -- Les modèles qu'un admin a choisis explicitement, là où rien ne les donne tout seuls
    -- (`db/modeles_eteints.py`). Base existante : révision
    -- `20270102_0500_chosen_models`.
    chosen_models TEXT[] NOT NULL DEFAULT '{}'
);
"""

# appartenance et invitations
MEMBERSHIP = """
-- Palier organization : la table `orgs` est définie en TÊTE du schéma (près de
-- `users`, tables racines) — cf. la note là-bas (#151). Une org possède des
-- credentials propres (coffre `connector_credentials`, entity_type='org') et des
-- opérateurs (org_members) ; source de vérité de l'appartenance = ces tables,
-- résolues par `sub` — JAMAIS un claim du token Logto (le token MCP ne porte que
-- sub). Cf. project_oto_mcp_org_tier.

-- org_role : 'org_admin' | 'org_member' (validé en code, pas par CHECK, comme
-- users.role). is_active = org courante du sub (au plus une TRUE par sub,
-- garantie par l'index partiel + l'écriture ; même pattern que
-- user_google_oauth.is_default).
CREATE TABLE IF NOT EXISTS org_members (
    org_id BIGINT NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    sub TEXT NOT NULL,
    org_role TEXT NOT NULL DEFAULT 'org_member',
    is_active BOOLEAN NOT NULL DEFAULT FALSE,
    joined_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (org_id, sub)
);
CREATE INDEX IF NOT EXISTS idx_org_members_sub ON org_members(sub);
CREATE UNIQUE INDEX IF NOT EXISTS org_members_one_active ON org_members(sub) WHERE is_active;

-- Les credentials d'org (Attio, Pennylane, le token d'un bridge…) vivent dans le coffre
-- chiffré `connector_credentials` (entity_type='org'), pas dans une table dédiée.


-- Invitations (onboarding SaaS). Le token plaintext n'est jamais stocké
-- (seulement son hash, comme user_api_tokens). accepted_at NULL = en attente.
-- **Feature cascade plateforme/org/équipe** (comme les connecteurs) : le SCOPE est
-- dérivé des cibles → `org_id` NULL = invitation plateforme (onboarding pur) ;
-- `org_id` seul = invitation d'org ; `org_id`+`group_id` = invitation d'équipe
-- (colonnes `group_id`/`group_role` ajoutées par ALTER dans _init, après org_groups).
-- `org_id` NULLABLE (plateforme + héritage). `source` = provenance
-- ('org_admin' | 'group_admin' | 'platform_admin').
-- `email` NULLABLE : une invitation nominative cible un email, mais une émission
-- « lien à partager soi-même » (sans envoi mail) peut être anonyme.
-- `code` = ANCIEN code court partageable (lien /invitation/<code>) : RETIRÉ du
-- produit le 15/09/2026 (oto-backend#560 — 7 caractères, ~34 bits, brute-forçable).
-- Colonne conservée non écrite/non lue (boot additif seulement, jamais de DROP) ;
-- le token long (`token_hash`, 256 bits) est désormais l'UNIQUE secret d'accès.
-- `declined_at`/`declined_sub` = le REFUS de l'invité (oto-backend#654), symétrique
-- d'accepted_at/accepted_sub et surtout DISTINCT d'eux : une invitation refusée
-- quitte la file d'attente sans créer d'appartenance. Écrire son refus dans
-- `accepted_at` aurait rendu les deux gestes indiscernables partout — et
-- `_idempotent_accept` aurait resservi un succès « tu as rejoint l'org » à qui
-- vient de refuser. Colonnes ajoutées par ALTER dans _init pour les DB existantes.
CREATE TABLE IF NOT EXISTS org_invitations (
    id BIGSERIAL PRIMARY KEY,
    org_id BIGINT REFERENCES orgs(id) ON DELETE CASCADE,
    email TEXT,
    org_role TEXT NOT NULL DEFAULT 'org_member',
    token_hash TEXT NOT NULL UNIQUE,
    code TEXT,
    invited_by TEXT,
    source TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    accepted_at TIMESTAMPTZ,
    accepted_sub TEXT,
    declined_at TIMESTAMPTZ,
    declined_sub TEXT
);
CREATE INDEX IF NOT EXISTS idx_org_invitations_org ON org_invitations(org_id);
-- idx_org_invitations_code NON déclaré ici : `code` est une colonne LEGACY (le
-- code court retiré le 15/09/2026, cf. plus haut), ajoutée par ALTER (DB
-- existantes) APRÈS ce _SCHEMA → son index vit dans le bloc migration, après
-- l'ADD COLUMN (sinon UndefinedColumn au boot sur une table préexistante).
"""

# équipes et leurs membres
GROUPS = """
-- Sous-palier GROUPE (= départements / équipes au sein d'une org, ADR 0012).
-- Une org se subdivise en groupes plats (pas de sous-groupes en v1) ; chaque
-- groupe a un chef d'équipe (group_role='group_admin'). Modèle de droits
-- hiérarchique unifié (platform_admin > org_admin > group_admin > member) :
-- la résolution effective vit dans `roles.py`, l'appartenance dans ces tables.
-- Un groupe GOUVERNE deux ressources, par DÉLÉGATION de l'org : la doctrine
-- (org_group_instructions) et des secrets partagés (coffre
-- `connector_credentials`, entity_type='group'). Source de vérité de
-- l'appartenance = ces tables, résolues par `sub`.
CREATE TABLE IF NOT EXISTS org_groups (
    id BIGSERIAL PRIMARY KEY,
    org_id BIGINT NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (org_id, name)
);
CREATE INDEX IF NOT EXISTS idx_org_groups_org ON org_groups(org_id);

-- group_role : 'group_admin' (chef d'équipe) | 'group_member' (validé en code,
-- pas par CHECK, comme org_members.org_role). is_active = groupe courant du sub
-- (au plus une TRUE par sub, garantie par l'index partiel — même pattern que
-- org_members.is_active). INVARIANT : le groupe actif appartient toujours à
-- l'org active du sub (posé par set_active_group ; effacé par set_active_org
-- quand l'org bascule).
CREATE TABLE IF NOT EXISTS org_group_members (
    group_id BIGINT NOT NULL REFERENCES org_groups(id) ON DELETE CASCADE,
    sub TEXT NOT NULL,
    group_role TEXT NOT NULL DEFAULT 'group_member',
    is_active BOOLEAN NOT NULL DEFAULT FALSE,
    joined_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (group_id, sub)
);
CREATE INDEX IF NOT EXISTS idx_org_group_members_sub ON org_group_members(sub);
CREATE UNIQUE INDEX IF NOT EXISTS org_group_members_one_active
    ON org_group_members(sub) WHERE is_active;

-- (Les procédures d'ÉQUIPE vivent dans `org_instructions` avec owner_type='group'
--  depuis la fusion du chantier procédures — cadrage 10/07, Lot B/C. Les tables
--  jumelles org_group_instructions/+revisions sont DROPpées en Lot C.)
"""

# journal des entrées et sorties de membres (otomata-tech/oto#145)
MEMBER_EVENTS = """
-- Le JOURNAL des entrées et sorties d'une org : une ligne par geste qui ajoute,
-- retire ou change le rôle d'un membre, écrite dans la transaction du geste
-- (`org_store.members`). `actor_sub` NULL = le système (espace personnel créé
-- d'office, invitation honorée au signup). Lu par les seuls admins de l'org
-- (`org.member.events`) ; la personne retirée n'en lit rien. Pas de clé étrangère
-- vers `users` : un compte fusionné ou supprimé ne doit pas effacer l'historique.
CREATE TABLE IF NOT EXISTS org_member_events (
    id BIGSERIAL PRIMARY KEY,
    org_id BIGINT NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    sub TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('added', 'removed', 'role_changed')),
    old_role TEXT,
    new_role TEXT,
    actor_sub TEXT,
    at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_org_member_events_org ON org_member_events(org_id, id DESC);
"""

# le PARTAGE EN ATTENTE d'un objet vers une adresse sans compte (29/09/2026)
INVITATIONS_RESSOURCE = """
-- Une invitation peut porter UN OBJET au lieu d'une org : partager un projet, un
-- tableau, une procédure ou une page avec une adresse qui n'a pas encore de compte
-- (`oto_resource op=share`). À l'inscription ou à l'acceptation du lien, la personne
-- reçoit l'accès à CET objet (`ownership.grant`) et à rien d'autre : `org_id` reste
-- NULL, aucune adhésion n'est créée (`oto_mcp/partage_en_attente.py`).
--
-- `resource_type` = la famille servie (project, datastore_namespace, procedure, doc) ;
-- `resource_kind` = la clé de `resource_grants` qu'elle désigne ; `resource_name` =
-- le nom à l'émission, pour l'aperçu public du lien (qui ne lit pas l'objet).
-- `resource_ttl_days` = l'échéance du partage, comptée depuis l'acceptation. Son index
-- unique (un partage en attente par objet et par adresse) vit HORS de l'assemblage :
-- `db/invitations_ressource.py`, son prédicat lit `declined_at`.
ALTER TABLE org_invitations ADD COLUMN IF NOT EXISTS resource_type TEXT;
ALTER TABLE org_invitations ADD COLUMN IF NOT EXISTS resource_kind TEXT;
ALTER TABLE org_invitations ADD COLUMN IF NOT EXISTS resource_id TEXT;
ALTER TABLE org_invitations ADD COLUMN IF NOT EXISTS resource_role TEXT;
ALTER TABLE org_invitations ADD COLUMN IF NOT EXISTS resource_ttl_days INTEGER;
ALTER TABLE org_invitations ADD COLUMN IF NOT EXISTS resource_name TEXT;
"""

# le COMPTE DE SERVICE d'une org, porteur de ses clés d'API (oto-backend#1188)
ORG_SERVICE_ACCOUNTS = """
-- Le compte qui porte les CLÉS D'API d'une org (`docs/cles-d-org.md`) : une ligne
-- `users` par org, créée à la première clé (`org_store.service_accounts`), jamais une
-- personne. Il n'a AUCUNE ligne `org_members` : son rôle `org_member` dans son org est
-- DÉRIVÉ de cette table par les lectures d'appartenance (`org_store.members`). Une
-- requête qui joint `org_members` pour décider d'un accès ne le voit donc pas — il est
-- refusé (fail-closed) au lieu d'apparaître dans les listes de membres, les sièges et la
-- facturation. `created_by` = l'admin qui a émis la première clé.
CREATE TABLE IF NOT EXISTS org_service_accounts (
    org_id BIGINT PRIMARY KEY REFERENCES orgs(id) ON DELETE CASCADE,
    sub TEXT NOT NULL UNIQUE REFERENCES users(sub) ON DELETE CASCADE,
    created_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

# les FAVORIS d'une org : pages, tableaux et apps épinglés pour tous ses membres, ou pour soi
ORG_FAVORITES = """
-- Les favoris d'une org (`capabilities/orgs/favoris.py`, 13/11/2026) : une page
-- (`kind = 'doc'`, `ref_id` = `docs.id`), un tableau (`kind = 'table'`, `ref_id` =
-- `user_datastores.id`) ou une app (`kind = 'app'`, `ref_id` = `apps.id`, révision
-- 20261210_1200_favoris_apps) épinglé dans l'org. `owner_sub` NULL = favori PARTAGÉ, que tous
-- les membres voient ; `owner_sub` posé = favori PERSONNEL de ce membre dans cette org,
-- que lui seul voit — retiré quand il quitte l'org (`org_store.remove_org_member`) ou
-- quand son compte disparaît (FK). Chacun n'en LIT que ce que ses droits lui ouvrent :
-- un favori n'accorde rien. `added_by` = l'auteur du geste (colonne d'AUTEUR). Aucune
-- FK vers l'objet : supprimer une page ou un tableau retire ses lignes dans la même
-- transaction (`db/favoris.purger`) ; une ligne morte restée (une app n'a pas de
-- suppression : seules les purges d'org ou de tenant en retirent) part à la lecture.
-- Unicité NULLS NOT DISTINCT : un seul favori partagé par objet et par org.
CREATE TABLE IF NOT EXISTS org_favorites (
    org_id BIGINT NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    owner_sub TEXT REFERENCES users(sub) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('doc', 'table', 'app')),
    ref_id BIGINT NOT NULL,
    added_by TEXT,
    added_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT org_favorites_une_ligne UNIQUE NULLS NOT DISTINCT (org_id, owner_sub, kind, ref_id)
);
CREATE INDEX IF NOT EXISTS idx_org_favorites_owner ON org_favorites(owner_sub)
    WHERE owner_sub IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_org_favorites_cible ON org_favorites(kind, ref_id);
CREATE INDEX IF NOT EXISTS idx_org_favorites_added_by ON org_favorites(added_by)
    WHERE added_by IS NOT NULL;
"""

# L'ÉTAT D'ABONNEMENT d'une org, poussé par le commerce (`service.org.subscription_state`,
# `db/etat_abonnement.py`) : le commerce facture, le cœur le SERT tel quel (fiche d'admin
# d'org, bloc `billing`) et n'agit pas dessus. Une ligne par org, remplacée à chaque envoi.
# `status = 'none'` = le commerce n'a AUCUN abonnement pour l'org : un fait poussé, à ne
# pas confondre avec l'absence de ligne (« jamais poussé »), que la fiche refuse.
# `block_code` / `block_since` : l'échéance que le commerce ne peut pas débiter, et depuis
# quand. `emitted_at` = l'instant où le commerce a lu l'état : un envoi plus ancien que
# celui déjà reçu est refusé (deux envois croisés ne remontent pas le temps).
SUBSCRIPTION_STATES = """
CREATE TABLE IF NOT EXISTS subscription_states (
    org_id BIGINT PRIMARY KEY REFERENCES orgs(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (status IN ('none', 'incomplete', 'active', 'past_due', 'canceled')),
    block_code TEXT,
    block_since TIMESTAMPTZ,
    current_period_end TIMESTAMPTZ,
    grace_until TIMESTAMPTZ,
    canceled_at TIMESTAMPTZ,
    emitted_at TIMESTAMPTZ NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK ((block_code IS NULL) = (block_since IS NULL))
);
"""
