"""Les formulaires PUBLICS d'un tableau (`datastore_forms`) et leurs liens
(`datastore_form_links`) — `docs/datastore.md` §Formulaires publics.

Deux tables NEUVES, nées entières : `db/schema/datastore.py::FORMULAIRES` — posées aussi
par le démarrage (`CREATE TABLE IF NOT EXISTS` de l'assemblage), même DDL. Clés
étrangères vers `orgs`, `user_datastores` et, pour les liens, `datastore_forms`, toutes en
cascade.

**Verrous.** Aucun sur une table existante au-delà du `SHARE ROW EXCLUSIVE` bref que
prend une clé étrangère sur `orgs` et `user_datastores` (sans réécriture).

**Ordre avec le code : indifférent.** L'ancien code ignore ces tables ; le nouveau les
trouve posées par le démarrage si la révision n'a pas encore joué.

Retour arrière : retire les deux tables. Les formulaires et leurs liens se perdent ; les
lignes déjà reçues restent dans leurs tableaux.

Révision : 20261217_1200_formulaires
Précédente : 20261216_1105_triggers_recette
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.datastore import FORMULAIRES

revision = "20261217_1200_formulaires"
down_revision = "20261216_1105_triggers_recette"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(FORMULAIRES)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS datastore_form_links")
    op.execute("DROP TABLE IF EXISTS datastore_forms")
