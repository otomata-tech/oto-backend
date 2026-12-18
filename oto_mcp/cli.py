"""Le point d'entrée `oto-mcp` — le serveur par défaut, le reste sur demande.

Sans argument, c'est le serveur : `oto-mcp` démarre uvicorn, exactement comme avant
(l'unit systemd l'appelle nu, elle n'a pas changé). Avec `maintenance <travail>`, ce
sont les travaux de l'ADR 0065 (`oto_mcp.maintenance`) ; avec `migrer <args alembic>`,
Alembic sur la configuration du dépôt (`oto_mcp.migrer`).

⚠️ **L'aiguillage est là, et pas dans `server.main`** : importer `oto_mcp.server`
charge toute la surface du serveur (outils, capacités, connecteurs, instructions
rendues), dont un timer de maintenance n'a que faire. L'instance MCP, elle, n'est
construite qu'au démarrage (`server.main` → `_build_mcp`). Ici, `import oto_mcp.server`
n'a lieu que sur le chemin du serveur.
"""
from __future__ import annotations

import sys


def _configurer_le_journal() -> None:
    """Pose les handlers AVANT tout import qui journalise — et c'est le point.

    ⚠️ Une part du démarrage se passe **à l'import** d'`oto_mcp.server` (la surface du
    serveur se charge et journalise). Tant que `logging.basicConfig` vivait dans
    `server.main`, tout ce que l'import journalisait en INFO tombait dans le vide : sans
    handler, le `lastResort` de la stdlib n'émet qu'à partir de WARNING. Constaté en
    production le 2026-08-28 — les lignes `boot: <étape> <n> ms` que l'ADR 0065 demande
    n'apparaissaient **nulle part** dans le journal de la box, alors que le code les
    émettait.

    Une instrumentation qui ne journalise pas est pire que pas d'instrumentation : on
    la croit posée, et on mesure en croyant avoir mesuré.

    Pose aussi la règle des journaux (`journal_erreurs.configurer` : niveau, trace sans
    message). Rappelable : `basicConfig` ne fait rien si la racine a déjà des handlers,
    et `server.main` la rappelle une fois fastmcp importé pour y ramener son journal.
    """
    from . import journal_erreurs
    journal_erreurs.configurer()


def main() -> None:
    argv = sys.argv[1:]
    if argv and argv[0] == "maintenance":
        _configurer_le_journal()
        from . import maintenance
        raise SystemExit(maintenance.main(argv[1:]))
    if argv and argv[0] == "migrer":
        # `env.py` ne pose aucun journal : sans handler, les lignes `Running upgrade …`
        # d'Alembic (INFO) tomberaient dans le vide.
        _configurer_le_journal()
        from . import migrer
        raise SystemExit(migrer.main(argv[1:]))
    if argv and argv[0] == "base":
        # L'étape des migrations de la livraison : le schéma du démarrage, sous le
        # propriétaire quand le rôle applicatif est déclaré (docs/role-applicatif.md).
        _configurer_le_journal()
        from . import preparer_base
        raise SystemExit(preparer_base.main(argv[1:]))
    if argv and argv[0] == "perimetre":
        _configurer_le_journal()
        from .export_perimetre import commande
        raise SystemExit(commande.main(argv[1:]))
    if argv and argv[0] == "runner":
        _configurer_le_journal()
        from . import secret_du_runner
        raise SystemExit(secret_du_runner.main(argv[1:]))
    if argv:
        raise SystemExit(
            f"oto-mcp : argument inconnu {argv[0]!r}.\n"
            "  oto-mcp                        démarre le serveur\n"
            "  oto-mcp maintenance <travail>  joue un travail de maintenance "
            "(--help pour la liste)\n"
            "  oto-mcp migrer <args alembic>  Alembic avec la configuration du dépôt "
            "(upgrade head, current…)\n"
            "  oto-mcp base preparer          joue le schéma du démarrage (étape des "
            "migrations de la livraison)\n"
            "  oto-mcp perimetre export|naitre|import|journal  export par périmètre de "
            "propriétaire (docs/export-perimetre.md)\n"
            "  oto-mcp runner secret --fichier F --label L  garde ou crée le secret de "
            "machine du runner de l'instance (docs/instance-cible.md)")
    # AVANT l'import : cet import EST déjà du démarrage, et il journalise.
    _configurer_le_journal()
    from .server import main as serve
    serve()


if __name__ == "__main__":
    main()
