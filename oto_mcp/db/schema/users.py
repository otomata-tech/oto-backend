"""DDL du domaine « users » — fragment du schéma assemblé par `db/_schema.py`.

Ce module ne porte QUE du DDL, en chaînes SQL, et n'est jamais exécuté seul :
`_schema._SCHEMA` concatène tous les domaines dans un ordre FIGÉ (les FK en
dépendent — une table référencée doit être créée avant celle qui la référence).
Changer l'ordre, c'est éditer `_schema.ASSEMBLAGE`, pas ce fichier.

Les évolutions de colonnes sur tables EXISTANTES ne vivent pas ici mais dans
`_init.init_db` (ALTER idempotents) — cf. `docs/live-migrations.md`, en
particulier le piège du `CREATE INDEX` sur une colonne ajoutée par migration.
"""
from __future__ import annotations

# identité (table racine)
USERS = """
-- Identité seule. Les credentials (clés API, sessions linkedin/crunchbase,
-- OAuth Google) vivent TOUS dans le coffre chiffré `connector_credentials`.
CREATE TABLE IF NOT EXISTS users (
    sub TEXT PRIMARY KEY,
    email TEXT,
    name TEXT,
    role TEXT NOT NULL DEFAULT 'member',  -- member | admin (opérateur) | super_admin
    avatar_url TEXT,
    -- Préférence de langue de l'UI dashboard ('en'|'fr'). NULL = pas de préférence
    -- explicite (le front retombe sur la langue du navigateur).
    locale TEXT,
    -- Mise en pause du compte (2026-09-03). NULL = compte vivant, c'est le cas
    -- de tout le monde. Non NULL = le compte est NEUTRALISÉ : il ne peut plus
    -- rien faire, sur aucune face, dès la requête suivante — mais RIEN de ce
    -- qui pend de lui n'est touché (appartenances, projets, documents, coffre,
    -- journal restent en place et continuent de le désigner comme auteur).
    -- C'est le cran qui manquait entre « vivant » et « supprimé », le second
    -- n'existant ici que par `migrate_sub` et laissant des pointeurs morts.
    suspended_at TIMESTAMPTZ,
    suspended_by TEXT,        -- le sub de l'opérateur qui a mis en pause
    suspended_reason TEXT,    -- exigé à l'écriture : une pause sans motif est un oubli
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

# fiche profil du compte
PROFILE = """
-- Fiche « situation avec oto » par utilisateur. `profile` = data model libre (qui est
-- l'user, son métier, ses objectifs, connecteurs voulus, ton…) entretenu au fil de l'eau
-- via `oto_profile` et relu à chaque session (injecté au handshake). Une ligne par sub,
-- créée à la 1re écriture. (L'onboarding n'est PAS un mode : c'est un projet, ADR 0032 §7.)
CREATE TABLE IF NOT EXISTS user_account_profile (
    sub TEXT PRIMARY KEY,
    profile JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- (Ex-`user_agent_readme` : la note personnelle de l'utilisateur est un GUIDE
-- `scope='user', delivery='init'` depuis l'ADR 0042 — plus une table à elle. La
-- DDL est retirée ici ; le DROP de la table résiduelle suit au lot d'après.)

"""

# alias de sub (bascule de compte)
ALIASES = """
-- Bascule de tenant Logto (B1, otomata#35) : alias ancien_sub → nouveau_sub. Posé
-- par migrate_sub, désormais sur acte d'OPÉRATEUR seulement : le merge automatique
-- par email au login a été retiré le 2026-09-03 (cf. oto_mcp/tenant_migration.py).
-- Sert à canonicaliser les tokens portant un ancien sub pendant le drain — qui, lui,
-- reste armé (sinon un vieux token re-créerait le compte supprimé par le merge).
CREATE TABLE IF NOT EXISTS sub_aliases (
    old_sub TEXT PRIMARY KEY,
    new_sub TEXT NOT NULL,
    migrated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

# empreinte des facteurs de double authentification d'un compte
EMPREINTES_2FA = """
-- La dernière empreinte vue des facteurs de double authentification d'un compte de
-- l'annuaire primaire (`auth/revocation_2fa.py`) : un hachage des couples (id, type)
-- que rend la Management API, jamais un facteur ni sa valeur. Une empreinte qui change
-- entre deux livraisons du webhook Logto dit un facteur ajouté, retiré ou régénéré :
-- toutes les sessions et tous les jetons du compte sont alors fermés. Une ligne par
-- compte, posée à la première livraison. Sans clé étrangère : le webhook nomme un
-- compte de l'annuaire, qui n'a pas forcément encore de ligne `users`.
CREATE TABLE IF NOT EXISTS empreintes_2fa (
    sub TEXT PRIMARY KEY,
    empreinte TEXT NOT NULL,
    vue_le TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

# date de révocation des jetons d'un compte (« révoqué avant »)
REVOCATIONS_COMPTES = """
-- L'instant avant lequel tout jeton d'un compte est refusé à l'usage
-- (`auth/revocation_mot_de_passe.fermer_tout`, contrôle par `garde_identite`) : un JWT
-- d'accès dont l'`iat` est antérieur, un jeton `oto_` créé avant. Posé à chaque fermeture
-- de toutes les sessions du compte (mot de passe changé, double authentification
-- changée ou remise à zéro), jamais reculé. Une ligne par compte, sans clé étrangère :
-- le webhook nomme un compte de l'annuaire, qui n'a pas forcément de ligne `users`.
CREATE TABLE IF NOT EXISTS revocations_comptes (
    sub TEXT PRIMARY KEY,
    revoque_avant TIMESTAMPTZ NOT NULL,
    motif TEXT NOT NULL
);
"""

# refus de recevoir par courriel les alertes de ses agents
AGENT_ALERT_EMAIL_OPTOUTS = """
-- Une personne qui ne veut plus recevoir PAR COURRIEL les alertes de ses agents :
-- agent bloqué (`alerte_agents_bloques`) et clé en panne sous des agents
-- (`maintenance.alertes_credential`). Une ligne = refus ; aucune ligne = reçu (le défaut).
-- Posé depuis les réglages personnels (`PUT /api/me/agent-alert-emails`) ou par le lien
-- signé du pied du courriel (`/o/a/<token>`). Le refus suit la PERSONNE, toutes ses orgs ;
-- il ne touche ni Slack ni le courriel d'équipe de la plateforme.
CREATE TABLE IF NOT EXISTS agent_alert_email_optouts (
    sub TEXT PRIMARY KEY REFERENCES users(sub) ON DELETE CASCADE,
    source TEXT NOT NULL DEFAULT 'settings',   -- 'settings' | 'link'
    opted_out_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""
