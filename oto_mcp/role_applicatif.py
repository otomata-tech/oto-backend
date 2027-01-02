"""Le rôle applicatif : le service joint la base sans pouvoir en changer le schéma.

Règle « Migrations » de la convention commune (socle) : le service se connecte sous un
rôle qui ne fait que du DML ; le propriétaire des tables ne sert qu'à l'étape des
migrations, jouée à la livraison, jamais au démarrage. Conception :
`docs/role-applicatif.md`.

Le régime est déclaré par `OTO_MCP_APP_ROLE` (le nom du rôle applicatif) :

- **absente** — le régime d'avant la bascule, inchangé : le service joint la base sous
  `DATABASE_URL` (le propriétaire) et son démarrage joue le schéma (`db.init_db`) ;
- **posée** — le démarrage ne joue plus aucun DDL. L'étape des migrations de la
  livraison (`oto-mcp base preparer`, `oto-mcp migrer …`) se connecte sous l'URL du
  propriétaire, `OTO_MCP_MIGRATION_DATABASE_URL`, que seul le fichier d'environnement
  de cette étape porte (`/etc/oto-mcp/migration.env`, root 600).

Dans les deux régimes, le service refuse de démarrer si l'URL du propriétaire est dans
son environnement.

Une instance basculée le déclare aussi par `OTO_MCP_ROLE_APPLICATIF_EXIGE` (interrupteur
oui/non) : le régime y devient obligatoire, le démarrage et la sonde refusent qu'il manque.
"""
from __future__ import annotations

import logging
import os

from . import interrupteurs

logger = logging.getLogger(__name__)

#: Le régime : le nom du rôle applicatif. Absente ou vide, régime d'avant la bascule.
REGIME = "OTO_MCP_APP_ROLE"
#: L'URL du propriétaire, lue par la seule étape des migrations.
URL_DES_MIGRATIONS = "OTO_MCP_MIGRATION_DATABASE_URL"
#: La déclaration d'une instance basculée : le régime y est exigé (interrupteur oui/non).
EXIGE = "OTO_MCP_ROLE_APPLICATIF_EXIGE"


class RegimeIncoherent(RuntimeError):
    """Le régime déclaré et l'environnement ne vont pas ensemble : refus nommé."""


def role_declare() -> str | None:
    """Le rôle applicatif déclaré, ou None (régime d'avant la bascule)."""
    role = os.environ.get(REGIME, "").strip()
    return role or None


def regime_exige() -> bool:
    """L'instance se déclare basculée : le rôle applicatif y est obligatoire. Une valeur
    qui n'est ni un oui ni un non lève (`interrupteurs.oui_non`)."""
    return interrupteurs.oui_non(EXIGE, os.environ.get(EXIGE))


def _exiger_le_role() -> str | None:
    """Le rôle déclaré ; None s'il manque sur une instance qui n'exige pas le régime.
    La déclaration se lit d'abord, toujours : illisible, elle lève, rôle présent ou non ;
    absente, un avertissement. Rôle manquant alors que l'instance l'exige : refus nommé."""
    exige = regime_exige()
    if not os.environ.get(EXIGE, "").strip():
        logger.warning("%s absente : l'instance ne se déclare pas basculée sous le rôle "
                       "applicatif (docs/role-applicatif.md)", EXIGE)
    role = role_declare()
    if role is None and exige:
        raise RegimeIncoherent(
            f"{EXIGE} est posée : l'instance tourne sous le rôle applicatif, mais "
            f"{REGIME} manque (docs/role-applicatif.md)")
    return role


def refuser_l_url_des_migrations() -> None:
    """Au démarrage du service, dans les deux régimes : l'URL du propriétaire n'a rien à
    faire dans son environnement. Une faille du service lui donnerait le DDL."""
    if os.environ.get(URL_DES_MIGRATIONS, "").strip():
        raise RegimeIncoherent(
            f"{URL_DES_MIGRATIONS} est dans l'environnement du service : elle ne sert qu'à "
            "l'étape des migrations de la livraison (docs/role-applicatif.md)")


def prendre_l_url_des_migrations(geste: str = "l'étape des migrations") -> str:
    """Pour l'étape des migrations (`oto-mcp base preparer`, `oto-mcp migrer`, la garde
    des migrations d'une instance cible) et les commandes d'exploitation qui exigent le
    propriétaire (`perimetre naitre|import|journal import`, `maintenance check-boot`,
    `maintenance index-concurrents`) : rend le nom de la variable sous laquelle la base
    est jointe. `geste` nomme la commande dans le refus.

    Régime d'avant la bascule : rien ne change, `DATABASE_URL`. Rôle applicatif déclaré :
    l'URL du propriétaire est exigée, et elle REMPLACE `DATABASE_URL` dans
    l'environnement de CE processus — le pool, Alembic et les sous-processus qu'il lance
    lisent alors tous la même base sous le même rôle, sans seconde source. Le processus
    de l'étape des migrations ne sert rien : il n'a pas d'autre usage de `DATABASE_URL`."""
    if role_declare() is None:
        return "DATABASE_URL"
    url = os.environ.get(URL_DES_MIGRATIONS, "").strip()
    if not url:
        raise RegimeIncoherent(
            f"{geste} se joue sous le propriétaire de la base, jamais sous le rôle "
            f"applicatif : {REGIME} est posée mais {URL_DES_MIGRATIONS} manque. Lancer la "
            "commande avec le fichier d'environnement des migrations "
            "(docs/role-applicatif.md)")
    os.environ["DATABASE_URL"] = url
    return URL_DES_MIGRATIONS


# --- la table des droits (`db/droits_du_role.py`) ---------------------------------------

# La clé d'un objet dans la table des droits. Une séquence possédée par une colonne
# (SERIAL ou `OWNED BY` : dépendance 'a' ; identité : 'i') se désigne par
# « table.colonne » : son nom suit la table à sa naissance, pas à un renommage de la
# table, et une base historique garde l'ancien. Tout autre objet, séquence autonome
# comprise : son nom.
_CLE = """
    COALESCE((SELECT t.relname || '.' || att.attname
              FROM pg_depend d
                   JOIN pg_class t ON t.oid = d.refobjid
                   JOIN pg_attribute att ON att.attrelid = d.refobjid
                                        AND att.attnum = d.refobjsubid
              WHERE c.relkind = 'S' AND d.classid = 'pg_class'::regclass
                AND d.objid = c.oid AND d.refclassid = 'pg_class'::regclass
                AND d.deptype IN ('a', 'i')),
             c.relname)
"""

# La clé d'une fonction dans la table des droits : son nom et ses arguments.
_CLE_FONCTION = "format('%%s(%%s)', f.proname, pg_get_function_identity_arguments(f.oid))"

# Tout ce qui, dans le schéma courant, porte des droits : tables, tables partitionnées,
# vues, vues matérialisées, séquences. Avec leur clé et leur nom réel, que vise le GRANT.
_OBJETS = f"""
    SELECT {_CLE} AS cle, c.relname, c.relkind = 'S' AS sequence
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
"""

# Les droits réels du rôle, lus dans les ACL : `information_schema` ne montre que les droits
# donnés ou reçus par le rôle courant, un droit donné par un autre y échapperait. Les droits
# par colonne comptent aussi : la table n'en accorde aucun, un droit par colonne est en trop.
# Comptent encore, toujours en trop : un droit donné à PUBLIC sur un objet du schéma
# (privilège suffixé « (PUBLIC) », `alembic_version` compris), et un droit du rôle sur une
# relation ou un schéma hors du schéma de l'application (objet « schéma.nom »). Et EXECUTE
# accordé au rôle sur une fonction du schéma (objet « nom(arguments) »).
_REELS = f"""
    SELECT {_CLE} AS objet, a.privilege_type AS privilege, NULL::text AS colonne
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(c.relacl) a
    WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
      AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = %(role)s)
    UNION ALL
    SELECT c.relname, a.privilege_type, att.attname::text
    FROM pg_attribute att JOIN pg_class c ON c.oid = att.attrelid
         JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(att.attacl) a
    WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
      AND NOT att.attisdropped AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = %(role)s)
    UNION ALL
    SELECT c.relname, a.privilege_type || ' (PUBLIC)', NULL::text
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(c.relacl) a
    WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
      AND a.grantee = 0
    UNION ALL
    SELECT c.relname, a.privilege_type || ' (PUBLIC)', att.attname::text
    FROM pg_attribute att JOIN pg_class c ON c.oid = att.attrelid
         JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(att.attacl) a
    WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
      AND NOT att.attisdropped AND a.grantee = 0
    UNION ALL
    SELECT n.nspname || '.' || c.relname, a.privilege_type, NULL::text
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(c.relacl) a
    WHERE n.nspname <> current_schema() AND n.nspname NOT IN ('pg_catalog', 'information_schema')
      AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = %(role)s)
    UNION ALL
    SELECT n.nspname || '.' || c.relname, a.privilege_type, att.attname::text
    FROM pg_attribute att JOIN pg_class c ON c.oid = att.attrelid
         JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(att.attacl) a
    WHERE n.nspname <> current_schema() AND n.nspname NOT IN ('pg_catalog', 'information_schema')
      AND NOT att.attisdropped AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = %(role)s)
    UNION ALL
    SELECT n.nspname, a.privilege_type, NULL::text
    FROM pg_namespace n, aclexplode(n.nspacl) a
    WHERE n.nspname <> current_schema()
      AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = %(role)s)
    UNION ALL
    SELECT {_CLE_FONCTION}, a.privilege_type, NULL::text
    FROM pg_proc f JOIN pg_namespace n ON n.oid = f.pronamespace, aclexplode(f.proacl) a
    WHERE n.nspname = current_schema()
      AND a.grantee = (SELECT oid FROM pg_roles WHERE rolname = %(role)s)
"""


def objets_du_schema(conn) -> dict[str, tuple[str, bool]]:
    """clé de la table des droits -> (nom réel, séquence ?), pour chaque objet du schéma
    courant qui porte des droits. Deux objets sous la même clé : refus nommé."""
    objets: dict[str, tuple[str, bool]] = {}
    for r in conn.execute(_OBJETS):
        if r["cle"] in objets:
            raise RegimeIncoherent(
                f"deux objets du schéma sous la clé « {r['cle']} » : "
                f"{objets[r['cle']][0]} et {r['relname']}")
        objets[r["cle"]] = (r["relname"], r["sequence"])
    return objets


def _en_droits(*tables: dict) -> set[tuple[str, str, str | None]]:
    return {(objet, privilege, None)
            for table in tables for objet, privileges in table.items()
            for privilege in privileges}


def attendus() -> set[tuple[str, str, str | None]]:
    """(objet, privilège, colonne ou None) qu'accorde la table des droits, fonctions
    comprises — hors droits tolérés (`TOLERES`), que le contrôle ne compte pas."""
    from .db.droits_du_role import DROITS, FONCTIONS
    return _en_droits(DROITS, FONCTIONS)


def ecarts(conn, role: str) -> tuple[set, set]:
    """(manquants, en trop) : les droits réels du rôle comparés à la table des droits. Un
    droit toléré (`TOLERES`) n'est compté ni en manque ni en trop."""
    from .db.droits_du_role import TOLERES
    reels = {(r["objet"], r["privilege"], r["colonne"])
             for r in conn.execute(_REELS, {"role": role})} - _en_droits(TOLERES)
    voulus = attendus()
    return voulus - reels, reels - voulus


#: Les rôles dont le rôle applicatif peut être membre. Vide : il n'est membre d'aucun
#: rôle, NOINHERIT compris (SET ROLE suffit à prendre les droits d'un rôle dont on est
#: membre). Y ajouter un nom est un choix explicite, relu.
APPARTENANCES_ADMISES: frozenset[str] = frozenset()

def _securite_definer_admises() -> dict[str, tuple[str, str]]:
    from .db import lectures_sensibles
    return {f"{lectures_sensibles.NOM_FONCTION_PURGE}()":
            ("lectures_sensibles", lectures_sensibles.CORPS_PURGE)}


#: Les fonctions SECURITY DEFINER admises dans le schéma de l'application, chacune nommée :
#: nom et arguments exacts -> (la table dont le propriétaire doit aussi posséder la
#: fonction, le corps attendu). Une fonction admise est encore en plpgsql, a pour seul
#: réglage `search_path = <schéma de l'application>, pg_temp` et n'est pas exécutable par
#: PUBLIC. Y ajouter une fonction est un choix explicite, relu.
SECURITY_DEFINER_ADMISES: dict[str, tuple[str, str]] = _securite_definer_admises()

#: Les seuls droits qu'un objet du schéma peut donner au rôle, ou à PUBLIC.
PRIVILEGES_ADMIS: frozenset[str] = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE", "USAGE"})

# Une base créée par l'hébergeur, et restée à lui : deux droits s'y ajoutent, que le
# propriétaire du schéma ne peut pas retirer. Rien ne se déclare ; les faits lus en base
# décident, et ces colonnes n'ouvrent que `temporary_base` et `par_defaut` de `_EXCES`.
#
# `base_a_l_hebergeur` : aucun propriétaire d'une relation du schéma de l'application n'est
# le propriétaire de la base, ni membre de son rôle (il pourrait retirer ces droits : c'est
# la condition d'`appliquer`), et le rôle applicatif non plus. Les relations font foi, pas
# `nspowner` : depuis PostgreSQL 15, `public` est à `pg_database_owner` sur toute base.
# Aucune relation : faux.
# `temporary_public` : PUBLIC a aussi TEMPORARY ; le droit n'est admis qu'au rôle.
# `hebergeur_possede` : le propriétaire de la base possède un objet du schéma, quel que soit
# son genre (une relation ferme déjà `base_a_l_hebergeur`). Les objets d'une extension
# ('e') n'y comptent pas : c'est l'hébergeur qui installe les extensions.
# `defaut_public` : ses droits par défaut donnent à PUBLIC plus que PostgreSQL seul (une
# entrée globale recopie EXECUTE sur les fonctions et USAGE sur les types).
_BASE_DE_L_HEBERGEUR = """
    SELECT b.datdba,
      COALESCE((SELECT bool_and(NOT pg_has_role(c.relowner, b.datdba, 'MEMBER'))
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = current_schema()
                  AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')), false)
        AND NOT pg_has_role(r.oid, b.datdba, 'MEMBER') AS base_a_l_hebergeur,
      has_database_privilege('public', b.oid, 'TEMPORARY') AS temporary_public,
      EXISTS (
        SELECT 1 FROM (
          SELECT 'pg_proc'::regclass AS cat, oid, proowner AS proprio, pronamespace AS nsp
            FROM pg_proc
          UNION ALL SELECT 'pg_type'::regclass, oid, typowner, typnamespace FROM pg_type
          UNION ALL SELECT 'pg_operator'::regclass, oid, oprowner, oprnamespace
            FROM pg_operator
          UNION ALL SELECT 'pg_opclass'::regclass, oid, opcowner, opcnamespace
            FROM pg_opclass
          UNION ALL SELECT 'pg_opfamily'::regclass, oid, opfowner, opfnamespace
            FROM pg_opfamily
          UNION ALL SELECT 'pg_collation'::regclass, oid, collowner, collnamespace
            FROM pg_collation
          UNION ALL SELECT 'pg_conversion'::regclass, oid, conowner, connamespace
            FROM pg_conversion
          UNION ALL SELECT 'pg_ts_config'::regclass, oid, cfgowner, cfgnamespace
            FROM pg_ts_config
          UNION ALL SELECT 'pg_ts_dict'::regclass, oid, dictowner, dictnamespace
            FROM pg_ts_dict
          UNION ALL SELECT 'pg_statistic_ext'::regclass, oid, stxowner, stxnamespace
            FROM pg_statistic_ext
        ) o JOIN pg_namespace n ON n.oid = o.nsp
        WHERE n.nspname = current_schema() AND o.proprio = b.datdba
          AND NOT EXISTS (SELECT 1 FROM pg_depend d
                          WHERE d.classid = o.cat AND d.objid = o.oid
                            AND d.deptype = 'e')) AS hebergeur_possede,
      EXISTS (SELECT 1 FROM pg_default_acl d, aclexplode(d.defaclacl) a
              WHERE d.defaclrole = b.datdba AND a.grantee = 0
                AND NOT (d.defaclnamespace = 0 AND (d.defaclobjtype, a.privilege_type)
                         IN (('f', 'EXECUTE'), ('T', 'USAGE')))) AS defaut_public
    FROM pg_database b, r WHERE b.datname = current_database()
"""

# Ce qui fait d'un rôle autre chose qu'un rôle applicatif. UN prédicat, évalué pour un rôle
# NOMMÉ : par le propriétaire avant d'accorder (`appliquer`), par le service sur lui-même
# au démarrage et par la sonde (`verifier_le_role`).
_EXCES = f"""
    WITH r AS (SELECT * FROM pg_roles WHERE rolname = %(role)s),
         h AS ({_BASE_DE_L_HEBERGEUR})
    SELECT
      r.rolsuper AS superutilisateur, r.rolcreaterole AS createrole,
      r.rolcreatedb AS createdb, r.rolbypassrls AS bypassrls, r.rolreplication AS replication,
      ARRAY(SELECT b.rolname FROM pg_roles b
            WHERE b.oid <> r.oid AND pg_has_role(r.oid, b.oid, 'MEMBER')
              AND b.rolname <> ALL(%(admises)s::text[])
            ORDER BY 1) AS membre_de,
      ARRAY(SELECT n.nspname FROM pg_namespace n
            WHERE has_schema_privilege(r.oid, n.oid, 'CREATE') ORDER BY 1) AS create_schemas,
      has_database_privilege(r.oid, current_database(), 'CREATE') AS create_base,
      has_database_privilege(r.oid, current_database(), 'TEMPORARY')
        AND NOT (h.base_a_l_hebergeur AND NOT h.temporary_public) AS temporary_base,
      EXISTS (SELECT 1 FROM pg_class c WHERE pg_has_role(r.oid, c.relowner, 'MEMBER'))
        OR EXISTS (SELECT 1 FROM pg_proc f WHERE pg_has_role(r.oid, f.proowner, 'MEMBER'))
        OR EXISTS (SELECT 1 FROM pg_type t WHERE pg_has_role(r.oid, t.typowner, 'MEMBER'))
        OR EXISTS (SELECT 1 FROM pg_namespace n WHERE pg_has_role(r.oid, n.nspowner, 'MEMBER'))
        AS proprietaire,
      ARRAY(SELECT DISTINCT format('%%s:%%s%%s', c.relname, a.privilege_type,
                                   CASE WHEN a.grantee = 0 THEN ' (PUBLIC)' ELSE '' END)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
                 aclexplode(c.relacl) a
            WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
              AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
              AND a.grantee IN (r.oid, 0) AND a.privilege_type <> ALL(%(admis)s::text[])
            UNION
            SELECT DISTINCT format('%%s.%%s:%%s%%s', c.relname, att.attname, a.privilege_type,
                                   CASE WHEN a.grantee = 0 THEN ' (PUBLIC)' ELSE '' END)
            FROM pg_attribute att JOIN pg_class c ON c.oid = att.attrelid
                 JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(att.attacl) a
            WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
              AND NOT att.attisdropped
              AND a.grantee IN (r.oid, 0) AND a.privilege_type <> ALL(%(admis)s::text[])
            ORDER BY 1) AS hors_dml,
      ARRAY(SELECT DISTINCT format('%%s:%%s', c.relname, a.privilege_type)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
                 aclexplode(c.relacl) a
            WHERE n.nspname = current_schema() AND a.grantee = 0
              AND a.privilege_type = ANY(%(admis)s::text[])
            UNION
            SELECT DISTINCT format('%%s.%%s:%%s', c.relname, att.attname, a.privilege_type)
            FROM pg_attribute att JOIN pg_class c ON c.oid = att.attrelid
                 JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(att.attacl) a
            WHERE n.nspname = current_schema() AND NOT att.attisdropped AND a.grantee = 0
              AND a.privilege_type = ANY(%(admis)s::text[])
            ORDER BY 1) AS dml_public,
      ARRAY(SELECT DISTINCT format('%%s.%%s:%%s', n.nspname, c.relname, a.privilege_type)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
                 aclexplode(c.relacl) a
            WHERE n.nspname <> current_schema()
              AND n.nspname NOT IN ('pg_catalog', 'information_schema')
              AND a.grantee = r.oid
            UNION
            SELECT DISTINCT format('%%s.%%s.%%s:%%s', n.nspname, c.relname, att.attname,
                                   a.privilege_type)
            FROM pg_attribute att JOIN pg_class c ON c.oid = att.attrelid
                 JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(att.attacl) a
            WHERE n.nspname <> current_schema()
              AND n.nspname NOT IN ('pg_catalog', 'information_schema')
              AND NOT att.attisdropped AND a.grantee = r.oid
            UNION
            SELECT DISTINCT format('%%s:%%s', n.nspname, a.privilege_type)
            FROM pg_namespace n, aclexplode(n.nspacl) a
            WHERE n.nspname <> current_schema() AND a.grantee = r.oid
            ORDER BY 1) AS hors_schema,
      ARRAY(SELECT format('%%s(%%s)', f.proname, pg_get_function_identity_arguments(f.oid))
            FROM pg_proc f JOIN pg_namespace n ON n.oid = f.pronamespace
            WHERE n.nspname = current_schema() AND f.prosecdef
              AND NOT EXISTS (
                SELECT 1 FROM unnest(%(definer_noms)s::text[], %(definer_tables)s::text[],
                                     %(definer_corps)s::text[]) AS adm(nom, tab, corps)
                WHERE adm.nom = format('%%s(%%s)', f.proname,
                                       pg_get_function_identity_arguments(f.oid))
                  AND f.proowner = (SELECT c.relowner FROM pg_class c
                                    WHERE c.relnamespace = n.oid AND c.relname = adm.tab)
                  AND f.prolang = (SELECT l.oid FROM pg_language l
                                   WHERE l.lanname = 'plpgsql')
                  AND f.prosrc = adm.corps
                  AND f.proconfig = ARRAY[format('search_path=%%s, pg_temp',
                                                 quote_ident(current_schema()))]
                  AND NOT EXISTS (SELECT 1 FROM aclexplode(
                                    COALESCE(f.proacl, acldefault('f', f.proowner))) a
                                  WHERE a.grantee = 0))
            ORDER BY 1) AS security_definer,
      ARRAY(SELECT format('%%s.%%s(%%s)', n.nspname, f.proname,
                          pg_get_function_identity_arguments(f.oid))
            FROM pg_proc f JOIN pg_namespace n ON n.oid = f.pronamespace
            WHERE n.nspname <> current_schema() AND n.nspname !~ '^pg_'
              AND n.nspname <> 'information_schema' AND f.prosecdef
              AND NOT EXISTS (SELECT 1 FROM pg_depend d
                              WHERE d.classid = 'pg_proc'::regclass AND d.objid = f.oid
                                AND d.deptype = 'e')
              AND EXISTS (SELECT 1 FROM aclexplode(
                            COALESCE(f.proacl, acldefault('f', f.proowner))) a
                          WHERE a.grantee = 0)
            ORDER BY 1) AS definer_public_ailleurs,
      ARRAY(SELECT DISTINCT format('%%s.%%s:%%s', n.nspname, c.relname, a.privilege_type)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
                 aclexplode(c.relacl) a
            WHERE n.nspname <> current_schema() AND n.nspname !~ '^pg_'
              AND n.nspname <> 'information_schema'
              AND NOT EXISTS (SELECT 1 FROM pg_depend d
                              WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                                AND d.deptype = 'e')
              AND a.grantee = 0 AND a.privilege_type = ANY(%(admis)s::text[])
            UNION
            SELECT DISTINCT format('%%s.%%s.%%s:%%s', n.nspname, c.relname, att.attname,
                                   a.privilege_type)
            FROM pg_attribute att JOIN pg_class c ON c.oid = att.attrelid
                 JOIN pg_namespace n ON n.oid = c.relnamespace, aclexplode(att.attacl) a
            WHERE n.nspname <> current_schema() AND n.nspname !~ '^pg_'
              AND n.nspname <> 'information_schema' AND NOT att.attisdropped
              AND NOT EXISTS (SELECT 1 FROM pg_depend d
                              WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                                AND d.deptype = 'e')
              AND a.grantee = 0 AND a.privilege_type = ANY(%(admis)s::text[])
            ORDER BY 1) AS dml_public_ailleurs,
      ARRAY(SELECT DISTINCT format('%%s:%%s', c.relname, a.privilege_type)
            FROM pg_class c, aclexplode(c.relacl) a
            WHERE a.grantee = r.oid AND a.is_grantable
            UNION
            SELECT DISTINCT format('%%s.%%s:%%s', c.relname, att.attname, a.privilege_type)
            FROM pg_attribute att JOIN pg_class c ON c.oid = att.attrelid,
                 aclexplode(att.attacl) a
            WHERE NOT att.attisdropped AND a.grantee = r.oid AND a.is_grantable
            UNION
            SELECT DISTINCT format('%%s():%%s', f.proname, a.privilege_type)
            FROM pg_proc f, aclexplode(f.proacl) a
            WHERE a.grantee = r.oid AND a.is_grantable
            UNION
            SELECT DISTINCT format('%%s:%%s', n.nspname, a.privilege_type)
            FROM pg_namespace n, aclexplode(n.nspacl) a
            WHERE a.grantee = r.oid AND a.is_grantable
            UNION
            SELECT DISTINCT format('%%s:%%s', d.datname, a.privilege_type)
            FROM pg_database d, aclexplode(d.datacl) a
            WHERE d.datname = current_database() AND a.grantee = r.oid AND a.is_grantable
            ORDER BY 1) AS transmissibles,
      ARRAY(SELECT DISTINCT format('%%s:%%s', COALESCE(n.nspname, '*'), d.defaclobjtype)
            FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace
            WHERE (d.defaclrole = r.oid
                   OR EXISTS (SELECT 1 FROM aclexplode(d.defaclacl) a WHERE a.grantee = r.oid))
              AND NOT (h.base_a_l_hebergeur AND d.defaclrole = h.datdba
                       AND NOT h.hebergeur_possede AND NOT h.defaut_public)
            ORDER BY 1) AS par_defaut
    FROM r, h
"""


def _premiers(libelle: str, valeurs: list[str], n: int = 10) -> str:
    return (libelle + " " + ", ".join(valeurs[:n])
            + (f" (+{len(valeurs) - n})" if len(valeurs) > n else ""))


def exces_du_role(conn, role: str) -> list[str]:
    """Ce qui fait de `role` autre chose qu'un rôle applicatif, en clair ; vide s'il n'est
    qu'un rôle applicatif. Lève s'il n'existe pas.

    Refusé : superutilisateur, CREATEROLE, CREATEDB, BYPASSRLS, REPLICATION ; membre d'un
    autre rôle (hors `APPARTENANCES_ADMISES`), NOINHERIT compris ; CREATE sur un schéma ou
    sur la base ; propriétaire (ou membre d'un propriétaire) d'une relation, d'une fonction,
    d'un type ou d'un schéma ; un droit sur une relation hors `PRIVILEGES_ADMIS`, à lui ou
    à PUBLIC ; un droit à PUBLIC sur une relation du schéma de l'application, même dans
    `PRIVILEGES_ADMIS` ; un droit du rôle sur une relation ou un schéma hors du schéma de
    l'application ; TEMPORARY sur la base ; une fonction SECURITY DEFINER dans le schéma
    de l'application, hors `SECURITY_DEFINER_ADMISES` ; hors de ce schéma, une fonction
    SECURITY DEFINER exécutable par PUBLIC ou un droit DML à PUBLIC ; un droit reçu avec
    GRANT OPTION ; un privilège par défaut (`pg_default_acl`) posé par le rôle ou à lui.

    Sur une base créée par l'hébergeur et restée à lui (`_BASE_DE_L_HEBERGEUR`), et là
    seulement, deux points sont admis : TEMPORARY sur la base, donné au rôle et pas à
    PUBLIC ; un privilège par défaut posé par le propriétaire de la base, s'il ne possède
    aucun objet du schéma de l'application et ne donne rien par défaut à PUBLIC."""
    definer = sorted(SECURITY_DEFINER_ADMISES.items())
    r = conn.execute(_EXCES, {"role": role, "admises": sorted(APPARTENANCES_ADMISES),
                              "admis": sorted(PRIVILEGES_ADMIS),
                              "definer_noms": [nom for nom, _ in definer],
                              "definer_tables": [table for _, (table, _c) in definer],
                              "definer_corps": [corps for _, (_t, corps) in definer]}
                     ).fetchone()
    if r is None:
        raise RegimeIncoherent(f"{REGIME} : le rôle « {role} » n'existe pas")
    exces = [libelle for libelle, drapeau in (
        ("superutilisateur", r["superutilisateur"]), ("CREATEROLE", r["createrole"]),
        ("CREATEDB", r["createdb"]), ("BYPASSRLS", r["bypassrls"]),
        ("REPLICATION", r["replication"]), ("CREATE sur la base", r["create_base"]),
        ("TEMPORARY sur la base", r["temporary_base"]),
        ("propriétaire d'objets", r["proprietaire"]),
    ) if drapeau]
    if r["membre_de"]:
        exces.append("membre de " + ", ".join(r["membre_de"]))
    if r["create_schemas"]:
        exces.append("CREATE sur le schéma " + ", ".join(r["create_schemas"]))
    for libelle, cle in (("droits hors DML", "hors_dml"),
                         ("droits à PUBLIC dans le schéma", "dml_public"),
                         ("droits hors du schéma", "hors_schema"),
                         ("fonctions SECURITY DEFINER", "security_definer"),
                         ("fonctions SECURITY DEFINER exécutables par PUBLIC hors du schéma",
                          "definer_public_ailleurs"),
                         ("droits à PUBLIC hors du schéma", "dml_public_ailleurs"),
                         ("droits transmissibles (GRANT OPTION)", "transmissibles"),
                         ("privilèges par défaut", "par_defaut")):
        if r[cle]:
            exces.append(_premiers(libelle, r[cle]))
    return exces


def _nommer_le_role_a_accorder(conn, role: str) -> None:
    """Avant tout retrait : un nom de rôle ordinaire, existant, autre que celui qui joue
    les migrations (un REVOKE sur lui-même lui ôterait ses propres droits)."""
    if role.lower() == "public" or role.startswith("pg_"):
        raise RegimeIncoherent(f"{REGIME} : « {role} » n'est pas un rôle applicatif")
    r = conn.execute("SELECT current_user AS moi, EXISTS (SELECT 1 FROM pg_roles WHERE "
                     "rolname = %s) AS existe", (role,)).fetchone()
    if r["moi"] == role:
        raise RegimeIncoherent(f"{REGIME} : « {role} » est le rôle qui joue les migrations")
    if not r["existe"]:
        raise RegimeIncoherent(f"{REGIME} : le rôle « {role} » n'existe pas")


def _verifier_le_role_a_accorder(conn, role: str) -> None:
    """Le rôle désigné doit être un rôle applicatif : le prédicat du démarrage
    (`exces_du_role`), évalué par le propriétaire. Lève sinon."""
    exces = exces_du_role(conn, role)
    if exces:
        raise RegimeIncoherent(
            f"{REGIME} : « {role} » n'est pas un rôle applicatif : {'; '.join(exces)}")


def appliquer(conn, role: str) -> None:
    """Sous le propriétaire, DANS la transaction de l'étape des migrations (l'appelant
    l'ouvre, `init_db(apres=…)`) : tout retirer au rôle, puis accorder la table des droits.

    Le retrait couvre ce qu'un autre geste lui aurait donné (un ancien GRANT, un droit posé
    depuis la console ou l'API de l'hébergeur, qui remplace les droits au lieu de s'y
    ajouter). Aucun droit par défaut n'est jamais posé : une table née d'une migration
    reçoit ses droits ICI, dans la même transaction, ou n'en a aucun. Un objet du schéma
    sans droits déclarés, ou un objet déclaré absent du schéma, lève : rien n'est appliqué."""
    from psycopg import sql

    from .db.droits_du_role import DROITS, FONCTIONS, NON_ACCORDES, TOLERES
    _nommer_le_role_a_accorder(conn, role)
    objets = objets_du_schema(conn)
    presents = set(objets) - set(NON_ACCORDES)
    if presents != set(DROITS):
        raise RegimeIncoherent(
            "db/droits_du_role.DROITS ne décrit pas le schéma : objets sans droits déclarés "
            f"{sorted(presents - set(DROITS))}, objets déclarés absents "
            f"{sorted(set(DROITS) - presents)} (une séquence possédée par une colonne se "
            "déclare « table.colonne »)")
    schema = conn.execute("SELECT current_schema() AS s").fetchone()["s"]
    r, s = sql.Identifier(role), sql.Identifier(schema)
    # Le retrait au grain de la table emporte aussi les droits par colonne (REVOKE).
    conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA {s} FROM {r}").format(s=s, r=r))
    conn.execute(sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA {s} FROM {r}").format(s=s, r=r))
    # Le service ne crée aucune table temporaire : TEMPORARY sur la base est retiré au rôle
    # et à PUBLIC, qui le donne par défaut. Seul le propriétaire de la base le peut ; sinon,
    # le prédicat ci-dessous décide (`_BASE_DE_L_HEBERGEUR`) : admis au rôle seul, ou refusé.
    base = conn.execute("SELECT current_database() AS b, pg_has_role(current_user, datdba, "
                        "'MEMBER') AS proprietaire FROM pg_database "
                        "WHERE datname = current_database()").fetchone()
    if base["proprietaire"]:
        b = sql.Identifier(base["b"])
        conn.execute(sql.SQL("REVOKE TEMPORARY ON DATABASE {b} FROM PUBLIC").format(b=b))
        conn.execute(sql.SQL("REVOKE TEMPORARY ON DATABASE {b} FROM {r}").format(b=b, r=r))
    for objet, privileges in sorted(DROITS.items()):
        nom, sequence = objets[objet]
        genre = sql.SQL("SEQUENCE" if sequence else "TABLE")
        privileges = privileges + tuple(p for p in TOLERES.get(objet, ()) if p not in privileges)
        conn.execute(sql.SQL("GRANT {} ON {} {} TO {}").format(
            sql.SQL(", ").join(map(sql.SQL, privileges)), genre,
            sql.Identifier(schema, nom), r))
    # Les fonctions : tout EXECUTE accordé au rôle dans le schéma est retiré, puis la table.
    # La signature du GRANT est celle du catalogue (`regprocedure`), jamais recomposée.
    conn.execute(sql.SQL("REVOKE ALL ON ALL FUNCTIONS IN SCHEMA {s} FROM {r}").format(s=s, r=r))
    signatures = {row["cle"]: row["signature"] for row in conn.execute(
        f"SELECT {_CLE_FONCTION.replace('%%', '%')} AS cle, f.oid::regprocedure::text "
        "AS signature FROM pg_proc f JOIN pg_namespace n ON n.oid = f.pronamespace "
        "WHERE n.nspname = current_schema()")}
    absentes = sorted(set(FONCTIONS) - set(signatures))
    if absentes:
        raise RegimeIncoherent(
            f"db/droits_du_role.FONCTIONS déclare des fonctions absentes du schéma : {absentes}")
    for cle, privileges in sorted(FONCTIONS.items()):
        conn.execute(sql.SQL("GRANT {} ON FUNCTION {} TO {}").format(
            sql.SQL(", ").join(map(sql.SQL, privileges)), sql.SQL(signatures[cle]), r))
    # Le prédicat du démarrage, sur l'état obtenu : ce que le retrait n'a pas pu ôter
    # (attributs, appartenances, CREATE, TEMPORARY, propriété, droits à PUBLIC, droits hors
    # du schéma, fonctions SECURITY DEFINER) annule la transaction.
    _verifier_le_role_a_accorder(conn, role)


def verifier_le_role(conn, role: str) -> None:
    """Lève si la session n'est pas ouverte ET jouée sous `role` (`session_user` et
    `current_user`), ou si ce rôle est plus qu'un rôle applicatif (`exces_du_role`, le
    prédicat qu'applique aussi le propriétaire avant d'accorder)."""
    r = conn.execute("SELECT session_user AS session, current_user AS courant").fetchone()
    if r["session"] != role or r["courant"] != role:
        raise RegimeIncoherent(
            f"la base est jointe sous « {r['session']} » (rôle courant « {r['courant']} »), "
            f"pas sous le rôle applicatif « {role} » ({REGIME}) : DATABASE_URL doit le "
            "désigner")
    exces = exces_du_role(conn, role)
    if exces:
        raise RegimeIncoherent(
            f"la base est jointe sous « {role} », qui n'est pas un rôle applicatif : "
            f"{'; '.join(exces)}. Le propriétaire ne sert qu'à l'étape des migrations.")


# La session est-elle jouée sous le propriétaire du schéma de l'application (ou un membre
# de son rôle) : celui du schéma lui-même, ou celui de l'une de ses relations ?
_SOUS_LE_PROPRIETAIRE = """
    SELECT current_user AS courant,
           pg_has_role(current_user, n.nspowner, 'MEMBER')
           OR EXISTS (SELECT 1 FROM pg_class c WHERE c.relnamespace = n.oid
                      AND pg_has_role(current_user, c.relowner, 'MEMBER')) AS proprietaire
    FROM pg_namespace n WHERE n.nspname = current_schema()
"""


def refuser_le_proprietaire(conn) -> None:
    """Lève si la session est jouée sous le propriétaire du schéma de l'application, quel
    que soit le régime : la sonde le refuse dans tous les cas."""
    r = conn.execute(_SOUS_LE_PROPRIETAIRE).fetchone()
    if r is not None and r["proprietaire"]:
        raise RegimeIncoherent(
            f"la base est jointe sous « {r['courant']} », propriétaire du schéma de "
            "l'application : le propriétaire ne sert qu'à l'étape des migrations "
            "(docs/role-applicatif.md)")


def _nommer(droits: set, n: int = 10) -> str:
    noms = sorted(f"{o}.{c}:{p}" if c else f"{o}:{p}" for o, p, c in droits)
    return ", ".join(noms[:n]) + (f" (+{len(noms) - n})" if len(noms) > n else "")


def rejouer_les_droits() -> bool:
    """Rejoue la table des droits dans sa propre transaction, sous l'URL déjà prise par
    `prendre_l_url_des_migrations` (`DATABASE_URL` est alors celle du propriétaire). Pour
    `oto-mcp migrer` : une migration lancée à la main est suivie du rejeu, comme la
    livraison. Rend False sans rôle déclaré (rien à rejouer)."""
    role = role_declare()
    if role is None:
        return False
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        appliquer(conn, role)
    return True


def controler_le_demarrage() -> None:
    """Au démarrage du service, avant tout ordre. Régime d'avant la bascule : le dit au
    journal, rien d'autre — sauf sur une instance qui se déclare basculée (`EXIGE`), où il
    manque : refus. Rôle applicatif déclaré : refuse de servir sous un rôle trop
    puissant (`verifier_le_role`) ou auquel manque un droit de la table — la livraison
    échoue alors, l'ancienne couleur continue de servir. Un droit EN TROP est dit sans
    refuser : c'est l'état légitime d'un retour arrière, dont le code précède une table
    accordée depuis."""
    role = _exiger_le_role()
    if role is None:
        logger.warning("%s absente : régime d'avant la bascule, la base est jointe sous "
                       "le propriétaire (docs/role-applicatif.md)", REGIME)
        return
    from .db._conn import _connect
    with _connect() as conn:
        verifier_le_role(conn, role)
        manquants, en_trop = ecarts(conn, role)
    if manquants:
        raise RegimeIncoherent(
            f"le rôle applicatif « {role} » n'a pas les droits de la table : "
            f"{_nommer(manquants)} — rejouer l'étape des migrations (oto-mcp base preparer)")
    if en_trop:
        logger.warning("rôle applicatif « %s » : droits en trop, hors de la table : %s",
                       role, _nommer(en_trop))


def sonde() -> dict:
    """`oto-mcp maintenance role-applicatif` : le rôle et ses droits, relus sous la connexion du
    service. Lève sur tout écart (le timer quotidien le journalise en erreur ; `--strict`
    rend 1). Dans tous les cas, lève si la connexion du service est jouée sous le
    propriétaire du schéma. Régime d'avant la bascule : rien d'autre à comparer, sauf sur
    une instance qui se déclare basculée (`EXIGE`), où il manque : lève.

    Rend aussi, pour information, les baisses de durée de conservation du journal des
    lectures sensibles qui attendent leur délai (`baisses_conservation`) : pas un écart."""
    role = _exiger_le_role()
    from .db import lectures_sensibles
    from .db._conn import _connect
    with _connect() as conn:
        refuser_le_proprietaire(conn)
        if role is None:
            return {"regime": "avant la bascule",
                    "baisses_conservation": lectures_sensibles.baisses_en_attente(conn)}
        verifier_le_role(conn, role)
        manquants, en_trop = ecarts(conn, role)
        if manquants or en_trop:
            raise RegimeIncoherent(
                f"droits du rôle applicatif « {role} » : manquants [{_nommer(manquants)}], "
                f"en trop [{_nommer(en_trop)}] — rejouer l'étape des migrations "
                "(oto-mcp base preparer)")
        # Après les contrôles : un droit manquant sur la table est nommé comme un écart.
        baisses = lectures_sensibles.baisses_en_attente(conn)
    return {"regime": "role applicatif", "role": role, "droits": len(attendus()),
            "baisses_conservation": baisses}
