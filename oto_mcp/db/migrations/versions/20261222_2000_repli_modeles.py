"""VERS QUEL MODÈLE chaque modèle d'abonnement se replie : le réglage de l'org
(`org_model_subscription_modes.repli_modeles`, qui l'a posé et quand).

⚠️ **ELLE SE JOUE AVANT LE TAG** qui porte ce code, après la révision qui la précède. Le code neuf lit ses
trois colonnes à CHAQUE lecture du réglage d'une org (`db/org_subscription_pool.py:62`,
`get_mode`), interrupteur `OTO_REPLI_CLE_PLATEFORME_PERMIS` éteint compris : servi sans
elles, il répondrait `UndefinedColumn` sur les abonnements de toutes les orgs. L'ancien code
les ignore : la jouer d'abord est sûr. Une instance cible la joue à sa montée, avant de
démarrer le code neuf.

Des colonnes NEUVES sur une table déjà posée — le DDL est le fragment
`db/schema/runs.py::MODEL_SUBSCRIPTION_REPLI_MODELES`, exécuté tel quel
(`ADD COLUMN IF NOT EXISTS`).

`repli_modeles JSONB` (`{modèle d'abonnement: modèle de repli}`), `repli_modeles_by` (une
colonne de compte, repointée par `migrate_sub`) et `repli_modeles_at` sont nullables, sans
défaut : toute org d'avant lit NULL, la règle d'avant à l'identique.

**Verrous.** `AccessExclusiveLock` bref sur `org_model_subscription_modes`, que la
réservation des travaux d'abonnement lit à chaque sondage : `lock_timeout` 5 s, un échec
net qu'on rejoue plutôt qu'une attente qui bloquerait la file.

Là où le démarrage joue encore le schéma, il pose les mêmes colonnes ; sous un rôle
applicatif, il ne le fait plus.

Retour arrière : retire les colonnes, APRÈS être revenu à l'ancien code (le choix des orgs
se perd, leurs replis repartent au même palier chez Anthropic).

Révision : 20261222_2000_repli_modeles
Précédente : 20261222_1200_lect_purge_definer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.runs import MODEL_SUBSCRIPTION_REPLI_MODELES

revision = "20261222_2000_repli_modeles"
down_revision = "20261222_1200_lect_purge_definer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"
_COLONNES = ("repli_modeles", "repli_modeles_by", "repli_modeles_at")


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(MODEL_SUBSCRIPTION_REPLI_MODELES)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    for col in _COLONNES:
        op.execute(f"ALTER TABLE org_model_subscription_modes DROP COLUMN IF EXISTS {col}")
