"""`oto-mcp base preparer` — le schéma du démarrage, joué par l'étape des migrations.

Le DDL que le démarrage joue aujourd'hui (`db.init_db` : le schéma assemblé, les ordres
additifs, les index, les extensions, la version d'une base neuve) est le même ici, à
l'ordre près : c'est la même fonction, `db._init.apply_boot_schema`, dans sa transaction
et sous son verrou consultatif. Ce qui change, c'est QUI la joue et QUAND : la livraison,
avant le démarrage de la couleur neuve, sous le propriétaire.

- Régime d'avant la bascule (`OTO_MCP_APP_ROLE` absente) : la commande joue sous
  `DATABASE_URL`, comme le démarrage ; elle n'est appelée par aucune livraison, et le
  démarrage continue de jouer le schéma.
- Rôle applicatif déclaré : la commande joue sous `OTO_MCP_MIGRATION_DATABASE_URL`
  (`role_applicatif.prendre_l_url_des_migrations`), et le démarrage ne joue plus rien.

Sortie : `0` schéma posé ; `1` refus nommé (régime incohérent) ; une erreur de la base
remonte telle quelle (code non nul), la transaction est annulée et rien n'est posé.
Conception : `docs/role-applicatif.md`.
"""
from __future__ import annotations

import logging
import sys

logger = logging.getLogger(__name__)

USAGE = ("usage : oto-mcp base preparer — joue le schéma du démarrage sous le rôle de "
         "l'étape des migrations (docs/role-applicatif.md)")


def preparer() -> int:
    from . import role_applicatif
    try:
        source = role_applicatif.prendre_l_url_des_migrations()
    except role_applicatif.RegimeIncoherent as refus:
        print(f"base preparer : REFUS — {refus}", file=sys.stderr)
        return 1
    from . import db
    db.init_db()
    role = role_applicatif.role_declare()
    print(f"base preparer : schéma posé sous {source}"
          + (f" (rôle applicatif déclaré : {role})" if role else
             " (régime d'avant la bascule : le démarrage le rejoue)"))
    return 0


def main(argv: list[str]) -> int:
    if argv != ["preparer"]:
        print(USAGE, file=sys.stderr)
        return 2
    return preparer()
