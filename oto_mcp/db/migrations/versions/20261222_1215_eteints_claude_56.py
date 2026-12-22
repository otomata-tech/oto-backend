"""Une org qui a éteint un modèle Claude 5.5 a aussi son successeur 5.6 éteint.

`orgs.disabled_models` (`db/modeles_eteints.py`) ne nomme que des ids : `claude-opus-5-6`
naît allumé partout, y compris là où un admin avait éteint `claude-opus-5-5`. Cette
révision AJOUTE le successeur à côté de l'id éteint (une fois), pour Opus et Sonnet.
L'id 5.5 reste dans la liste : il est encore au catalogue, le retirer le rallumerait.
Éteindre les seuls ids d'avant (`claude-opus-5`…) ne dit rien de la 5.6 : ces lignes ne
bougent pas (leurs agents : `20261222_1220_modeles_claude_56`).

Pas une règle de lecture (« la 5.6 suit la 5.5 ») : la liste ne dit que ce qui est éteint,
une org ne pourrait plus allumer la 5.6 en gardant la 5.5 éteinte.

⚠️ **Ordre avec le code : AVANT LA FUSION**, seule (`oto-mcp migrer upgrade
20261222_1215_eteints_claude_56`, depuis l'arbre de cette branche). Prod et préprod
partagent la base : dès que l'une sert le catalogue 5.6, un modèle éteint serait proposé,
et servirait d'arrivée au repli d'un abonnement. Le code d'avant ne connaît pas ces ids :
sans effet sur lui. Une org qui éteint une 5.5 entre ce geste et le tag n'est pas couverte :
rejouer l'ordre d'`upgrade()`, idempotent, juste avant le tag. Une instance cible joue les
deux révisions à sa montée, avant de démarrer le code neuf.

**Verrous.** `RowExclusiveLock` et le verrou des seules lignes visées ; `lock_timeout` 5 s.

**Retour arrière : aucun ordre.** Pour le code d'avant, l'id 5.6 est inconnu et sans
effet ; le retirer effacerait aussi le choix d'un admin fait depuis.

Révision : 20261222_1215_eteints_claude_56
Précédente : 20261222_1200_lect_purge_definer
"""
from __future__ import annotations

from alembic import op

revision = "20261222_1215_eteints_claude_56"
down_revision = "20261222_1200_lect_purge_definer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"

#: Écrit en dur : une révision rejoue ce qu'elle a fait, pas ce que le code dira demain.
_SUCCESSEURS = (
    ("claude-sonnet-5-5", "claude-sonnet-5-6"),
    ("claude-opus-5-5", "claude-opus-5-6"),
)


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    for de, vers in _SUCCESSEURS:
        op.execute(f"UPDATE orgs SET disabled_models = array_append(disabled_models, '{vers}') "
                   f"WHERE '{de}' = ANY(disabled_models) "
                   f"AND NOT ('{vers}' = ANY(disabled_models))")


def downgrade() -> None:
    """Rien à défaire (en-tête)."""
