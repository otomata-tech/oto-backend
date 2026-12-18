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
"""
from __future__ import annotations

import os

#: Le régime : le nom du rôle applicatif. Absente ou vide, régime d'avant la bascule.
REGIME = "OTO_MCP_APP_ROLE"
#: L'URL du propriétaire, lue par la seule étape des migrations.
URL_DES_MIGRATIONS = "OTO_MCP_MIGRATION_DATABASE_URL"


class RegimeIncoherent(RuntimeError):
    """Le régime déclaré et l'environnement ne vont pas ensemble : refus nommé."""


def role_declare() -> str | None:
    """Le rôle applicatif déclaré, ou None (régime d'avant la bascule)."""
    role = os.environ.get(REGIME, "").strip()
    return role or None


def refuser_l_url_des_migrations() -> None:
    """Au démarrage du service, dans les deux régimes : l'URL du propriétaire n'a rien à
    faire dans son environnement. Une faille du service lui donnerait le DDL."""
    if os.environ.get(URL_DES_MIGRATIONS, "").strip():
        raise RegimeIncoherent(
            f"{URL_DES_MIGRATIONS} est dans l'environnement du service : elle ne sert qu'à "
            "l'étape des migrations de la livraison (docs/role-applicatif.md)")


def prendre_l_url_des_migrations() -> str:
    """Pour l'étape des migrations, et elle seule (`oto-mcp base preparer`, `oto-mcp
    migrer`, la garde des migrations d'une instance cible) : rend le nom de la variable
    sous laquelle la base est jointe.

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
            f"{REGIME} est posée mais {URL_DES_MIGRATIONS} manque : l'étape des migrations "
            "se joue sous le propriétaire, avec le fichier d'environnement des migrations "
            "(docs/role-applicatif.md)")
    os.environ["DATABASE_URL"] = url
    return URL_DES_MIGRATIONS
