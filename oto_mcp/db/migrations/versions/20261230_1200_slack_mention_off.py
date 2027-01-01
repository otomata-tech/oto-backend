"""Une org NEUVE : répondre dans le fil d'un agent Slack le relance sans taguer l'app
(`orgs.slack_mention_only`, défaut FALSE, `db/slack_reglage.py`).

Décision du 30/12/2026, qui renverse pour les orgs neuves celle du 19/11/2026
(`20261119_1200_slack_mention_dflt`). Le réglage d'org reste : un admin qui veut que l'app
ne réponde qu'à qui la tague le pose (`oto_org_settings domain=slack op=set
mention_only=true`). Les DM ne changent jamais.

**Ce qui change.** `ALTER COLUMN … SET DEFAULT FALSE`, et rien d'autre : AUCUNE org
existante ne bouge, ni celle qui a choisi, ni celle qui n'a rien choisi. Les faire passer
est un geste à part, joué seulement sur l'installation qui le demande
(`scripts/slack_sans_tag.py`, à blanc par défaut).

**Avant de la jouer, sur chaque installation** : l'app Slack publiée doit être abonnée à
`message.channels`, `message.groups` et `message.mpim`. Sans « mention seule », c'est
l'événement `message` qui relance l'agent, et la mention est jetée
(`slack_events.traiter`, `agent_thread`) : sans ces abonnements, une org neuve ne relance
plus rien dans un fil d'agent, réponse TAGUÉE comprise.

**Verrous.** `AccessExclusiveLock` bref sur `orgs` (catalogue seul). `lock_timeout` 5 s :
`orgs` est lue à chaque requête ; un échec net, qu'on rejoue.

**Ordre avec le code : indifférent ; avec l'écran : APRÈS lui.** Une org créée ensuite naît
à FALSE, quel que soit le code qui sert ; son admin doit pouvoir revenir en arrière. Or
`migrer upgrade head` joue toute la chaîne : ne pas fusionner ce lot avant l'écran.

Idempotente. Retour arrière : rend le défaut TRUE, sans toucher une seule org.

Révision : 20261230_1200_slack_mention_off
Précédente : 20261230_0900_don_a_allumer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.slack_reglage import COLONNE

revision = "20261230_1200_slack_mention_off"
down_revision = "20261230_0900_don_a_allumer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE orgs ALTER COLUMN {COLONNE} SET DEFAULT FALSE")


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE orgs ALTER COLUMN {COLONNE} SET DEFAULT TRUE")
