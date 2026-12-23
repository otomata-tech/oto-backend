"""L'agent donné que son nouveau propriétaire n'a pas encore allumé.

Une colonne NEUVE, nullable, sans défaut — le DDL est
`db/runner_triggers.py::DDL_COLONNE_DON_A_ALLUMER`, exécuté tel quel :
`runner_triggers.don_a_allumer_at TIMESTAMPTZ`. La date du don (`oto_trigger op=give`)
tant que le destinataire n'a pas allumé l'agent : lui seul l'allume la première fois.
NULL = rien à attendre, l'état de TOUS les agents d'avant : la révision ne remplit rien,
un agent déjà donné ne change pas.

**Verrous.** `AccessExclusiveLock` bref sur `runner_triggers` (colonne nullable sans
défaut : catalogue seul, aucune réécriture). `lock_timeout` 5 s : le tick lit la table en
continu ; un échec net, qu'on rejoue, plutôt qu'une attente qui bloquerait ses lectures.

**Ordre avec le code : indifférent.** Le code de ce lot lit la colonne (`_COLS`), mais le
démarrage la pose avant de servir (`ADD COLUMN IF NOT EXISTS`, même DDL, sous garde de
catalogue). L'ancien code l'ignore : il lit et écrit la table comme avant. Un agent qu'il
allume pendant la bascule garde sa date, sans effet : l'attente ne vaut que pour un agent
ÉTEINT, et son extinction suivante l'efface.

Retour arrière : retire la colonne. Les agents donnés et pas encore allumés suivent de
nouveau les droits ordinaires.

Révision : 20261222_1205_don_a_allumer
Précédente : 20261222_1200_lect_purge_definer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.runner_triggers import COLONNE_DON_A_ALLUMER, DDL_COLONNE_DON_A_ALLUMER

revision = "20261222_1205_don_a_allumer"
down_revision = "20261222_1200_lect_purge_definer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(DDL_COLONNE_DON_A_ALLUMER)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE runner_triggers DROP COLUMN IF EXISTS {COLONNE_DON_A_ALLUMER}")
