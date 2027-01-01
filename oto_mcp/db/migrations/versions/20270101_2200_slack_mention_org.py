"""Le choix Slack de l'org, ou rien (`orgs.slack_mention_only_choice`).

Une colonne NEUVE, nullable, sans défaut — le DDL est
`db/slack_reglage.py::DDL_COLONNE_CHOIX`, exécuté tel quel. NULL = l'org n'a rien choisi :
elle suit le défaut de l'instance (`OTO_SLACK_MENTION_ONLY`), qui, non posé, garde « l'app
ne répond qu'à qui la tague ». Aucune ligne n'est réécrite, et `slack_mention_only` garde
ses valeurs et son défaut : ce qu'elle dit encore est décrit dans `db/slack_reglage.py`.

**Verrous.** `AccessExclusiveLock` bref sur `orgs` (colonne nullable sans défaut :
catalogue seul, aucune réécriture). `lock_timeout` 5 s : `orgs` est lue à chaque requête ;
un échec net, qu'on rejoue, plutôt qu'une attente qui bloquerait ses lectures.

**Ordre avec le code : indifférent.** Le code de ce lot lit la colonne, mais le démarrage
la pose avant de servir (même DDL, sous garde de catalogue). L'ancien code l'ignore.

Idempotente. Retour arrière : retire la colonne. Un choix posé depuis reste dans
`slack_mention_only`, écrite en même temps.

Révision : 20270101_2200_slack_mention_org
Précédente : 20261230_0900_don_a_allumer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.slack_reglage import COLONNE_CHOIX, DDL_COLONNE_CHOIX

revision = "20270101_2200_slack_mention_org"
down_revision = "20261230_0900_don_a_allumer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(DDL_COLONNE_CHOIX)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE orgs DROP COLUMN IF EXISTS {COLONNE_CHOIX}")
