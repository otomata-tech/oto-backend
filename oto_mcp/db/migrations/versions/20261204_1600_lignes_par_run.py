"""datastore_rows : l'index partiel des lignes que tient un run (`claimed_run`).

`datastore_active_leases_of` (la piste d'adresse #517, et `hors_org.tenu_par_le_run`
à chaque résolution de tableau sous un run) et `datastore_release_by_run`
(`run_finish`, `complete`) filtrent sur `claimed_run = %s`, une colonne qu'aucun index
ne portait : chacun de ces appels parcourait TOUTE la table des lignes. Mesuré en
production : six parcours complets par minute, pour quelques centaines de lignes
réservées sur plusieurs centaines de milliers.

`idx_datastore_rows_claimed_run (claimed_run) WHERE claimed_run IS NOT NULL` : partiel,
il ne pèse que les lignes réservées ; `claimed_run = %s` implique le prédicat, le
planificateur le prend sans que les requêtes changent (`db/rowlock.py::INDEX_PAR_RUN`).

**Posé CONCURRENTLY**, sous le verdict commun (`db/index_concurrent.py`), seuil de
10 000 lignes : la révision construit sur une petite base ; au-delà (la base servie),
elle lève `ConstructionManuelleRequise` et le geste est manuel
(docs/migrations-versionnees.md §5.1) :
`oto-mcp maintenance index-concurrents 20261204_1600_lignes_par_run`, puis
`oto-mcp migrer upgrade head`. Rejouée après le geste, elle constate l'index valide et
ne fait rien. Un index INVALIDE lève `IndexInvalide`, jamais pris pour fait.

**Verrous.** `ShareUpdateExclusiveLock` sur `datastore_rows` seulement : ni lectures ni
écritures bloquées. `lock_timeout` 5 min.

**Ordre avec le code : indifférent.** Sans lui, les requêtes répondent juste, en
parcourant la table.

Retour arrière : `DROP INDEX CONCURRENTLY IF EXISTS`.

Révision : 20261204_1600_lignes_par_run
Précédente : 20261202_1800_large_upload_slots
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db import index_concurrent, rowlock

revision = "20261204_1600_lignes_par_run"
down_revision = "20261202_1800_large_upload_slots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    index_concurrent.poser_par_revision(op, rowlock.INDEX_PAR_RUN)


def downgrade() -> None:
    index_concurrent.retirer_par_revision(op, rowlock.INDEX_PAR_RUN)
