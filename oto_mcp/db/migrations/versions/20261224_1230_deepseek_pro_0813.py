"""Les agents posés sur DeepSeek V4 Pro 0423 passent à la version finale, 0813.

Au 24/12/2026, un seul hébergeur admis sert encore `deepseek/deepseek-v4-pro` (0423) ;
quatre servent `deepseek/deepseek-v4-pro-0813` (`runner_models.routage`).

**Ce qui change.** `runner_triggers.model` et `runner_fleets.model` passent d'un id à
l'autre ; `updated_at`/`updated_by` ne bougent pas : personne n'a retouché l'agent. Une org
qui a ÉTEINT 0423 (`orgs.disabled_models`) voit 0813 éteint aussi : un modèle refusé ne
revient pas sous un autre id. 0423 reste dans sa liste, il est encore au catalogue.

**Ce qui ne change PAS : `runner_jobs`.** Un travail enfilé et la suite d'un run gardent le
modèle avec lequel ils sont partis ; 0423 reste servi.

**Verrous.** `RowExclusiveLock` et le verrou des seules lignes visées ; `lock_timeout` 5 s :
un échec net, qu'on rejoue.

⚠️ **Ordre avec le code : APRÈS LE TAG** (`docs/migrations-versionnees.md` §5.1). Prod et
préprod partagent la base : jouée avant que la prod serve ce catalogue, chaque livraison de
ces agents serait refusée (modèle inconnu). Fusion -> tag de prod ->
`oto-mcp migrer upgrade head` -> comptage (plus aucun agent sur 0423).

**Retour arrière.** La correspondance inverse, AVANT de ramener un code qui ne connaîtrait
pas 0813. Un agent posé sur 0813 après la révision redescend lui aussi, et une org qui
éteignait les deux ne garde que 0423 éteint.

Révision : 20261224_1230_deepseek_pro_0813
Précédente : 20261222_1200_lect_purge_definer
"""
from __future__ import annotations

from alembic import op

revision = "20261224_1230_deepseek_pro_0813"
down_revision = "20261222_1200_lect_purge_definer"
branch_labels = None
depends_on = None

_AVANT = "deepseek/deepseek-v4-pro"
_APRES = "deepseek/deepseek-v4-pro-0813"


def _agents(de: str, vers: str) -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for table in ("runner_triggers", "runner_fleets"):
        op.execute(f"UPDATE {table} SET model = '{vers}' WHERE model = '{de}'")


def upgrade() -> None:
    _agents(_AVANT, _APRES)
    op.execute(f"UPDATE orgs SET disabled_models = array_append(disabled_models, '{_APRES}') "
               f"WHERE '{_AVANT}' = ANY(disabled_models) "
               f"AND NOT '{_APRES}' = ANY(disabled_models)")


def downgrade() -> None:
    _agents(_APRES, _AVANT)
    op.execute(f"UPDATE orgs SET disabled_models = array_remove(disabled_models, '{_APRES}') "
               f"WHERE '{_APRES}' = ANY(disabled_models)")
