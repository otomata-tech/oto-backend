"""Blocages de dépense : la CAUSE d'un blocage, posée par le commerce qui le pousse.

Un DDL, posé aussi par le démarrage (même texte, `db/schema/credits.py`) :

- `spend_blocks.cause TEXT NOT NULL DEFAULT 'daily_limit'` (`CAUSE_DES_BLOCAGES`), avec
  sa contrainte `CHECK (cause IN ('daily_limit', 'credits_exhausted'))` : une colonne
  NEUVE. Toute ligne d'avant prend `daily_limit`, ce qui est vrai : jusqu'ici un
  blocage ne pouvait être qu'une limite du jour atteinte (`docs/limites-de-depense.md`).

**Verrous.** `AccessExclusiveLock` bref sur `spend_blocks` : le défaut constant ne
réécrit pas la table (catalogue seul) ; la contrainte la parcourt pour se valider —
une petite table (une ligne par personne bloquée aujourd'hui). Seule la relecture
périodique de la liste (toutes les 30 s par processus) la lit. `lock_timeout` 5 s : un
échec net, qu'on rejoue, plutôt qu'une attente.

**Ordre avec le code : indifférent.** Le démarrage pose la colonne avant de servir ;
l'ancien code l'ignore (il n'écrit pas la colonne, le défaut la remplit).

Retour arrière : retire la colonne — **seulement APRÈS le retour du code d'avant**. Le
code de ce lot lit la colonne : sans elle, la lecture de la liste des blocages échoue.
Un processus qui tourne garde alors la dernière liste lue ; un processus qui (re)démarre
n'en a aucune et REFUSE tous les appels payants (`spend_blocks_unavailable`, 503) tant
que la lecture échoue (`access/limite_du_jour`, classe `jamais_lue`, alerte Sentry).
Sous le code d'avant, les blocages restent posés et leur refus redevient celui d'une
limite du jour.

Révision : 20261202_1148_cause_blocages
Précédente : 20261202_1132_file_expiry
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.credits import CAUSE_DES_BLOCAGES

revision = "20261202_1148_cause_blocages"
down_revision = "20261202_1132_file_expiry"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(CAUSE_DES_BLOCAGES)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute("ALTER TABLE spend_blocks DROP COLUMN IF EXISTS cause")
