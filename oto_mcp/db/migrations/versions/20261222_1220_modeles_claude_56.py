"""Les agents posés sur un modèle Claude d'avant passent au modèle courant de leur tier.

Le catalogue (`runner_models.MODELES`) place depuis le 22/12/2026 `claude-sonnet-5-6` et
`claude-opus-5-6` en tête, avec `claude-haiku-5-5`, le Haiku courant. Les ids d'avant y
restent, servis, jusqu'à ce que plus aucun agent ne les nomme.

**Ce qui change.** Sur `runner_triggers.model`, `runner_triggers.forfait_prete_model` et
`runner_fleets.model`, chaque id d'avant — la 5.5 ET la 5 (posée depuis la révision
`20261116_2220_modeles_claude_55`) — devient le courant (`_REMPLACES`). Les deux colonnes
d'un déclencheur bougent dans la MÊME écriture : un prêt de forfait n'est vivant que si
`forfait_prete_model = model` (`db.runner_triggers._COLS`). `updated_at`/`updated_by` ne
bougent pas : personne n'a retouché l'agent.

**Aucun agent arrêté ne repart.** Un agent dont l'org a ÉTEINT le modèle
(`orgs.disabled_models`) ne tourne pas. Si le successeur est allumé, le réécrire le
relancerait sans que personne l'ait demandé : la ligne ne bouge pas. Si le successeur est
éteint aussi (`20261222_1215_eteints_claude_56`), elle bouge et reste arrêtée.

**Ce qui ne change PAS : `runner_jobs`.** Un travail enfilé porte déjà sa charge et se
route par `model_family` ; Anthropic sert toujours les ids d'avant. Un `continue` reprend
À DESSEIN le modèle du départ de son run (`runner_jobs.modele_du_run`).

**Verrous.** `RowExclusiveLock` et le verrou des seules lignes visées ; le tick lit et
écrit `runner_triggers` en continu, d'où `lock_timeout` 5 s : un échec net, qu'on rejoue.

⚠️ **Ordre avec le code : APRÈS LE TAG** (`docs/migrations-versionnees.md` §5.1). Prod et
préprod partagent la base : jouée avant que la prod serve ce catalogue, elle lui ferait
lire des ids 5.6 inconnus, et chaque livraison de ces agents serait refusée
(`motif_sans_famille`). D'où : fusion -> tag de prod -> `oto-mcp migrer upgrade head` ->
comptage. Une instance cible prend le code et la révision ensemble.

**Retour arrière.** La 5.6 redescend à la 5.5, sur les mêmes colonnes et sous la même
garde. ⚠️ Il ne rend pas l'état d'avant : un agent venu de la 5 redescend à la 5.5, et un
agent venu de `claude-haiku-4-5` reste sur `claude-haiku-5-5` — plusieurs ids d'avant ont
le même successeur, et la 5.5 est servie par le code d'avant. Il se joue avant de ramener
un code qui ne connaîtrait pas la 5.6.

Révision : 20261222_1220_modeles_claude_56
Précédente : 20261222_1215_eteints_claude_56
"""
from __future__ import annotations

from alembic import op

revision = "20261222_1220_modeles_claude_56"
down_revision = "20261222_1215_eteints_claude_56"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"

#: La correspondance au jour de la révision — écrite en dur ici, et nulle part ailleurs :
#: une révision rejoue ce qu'elle a fait, pas ce que le code dira demain.
_REMPLACES = (
    ("claude-sonnet-5", "claude-sonnet-5-6"),
    ("claude-sonnet-5-5", "claude-sonnet-5-6"),
    ("claude-opus-5", "claude-opus-5-6"),
    ("claude-opus-5-5", "claude-opus-5-6"),
    ("claude-haiku-4-5", "claude-haiku-5-5"),
)

#: Plusieurs ids vers un : le retour est écrit, pas déduit.
_RETOUR = (
    ("claude-sonnet-5-6", "claude-sonnet-5-5"),
    ("claude-opus-5-6", "claude-opus-5-5"),
)


def _cas(colonne: str, paires) -> str:
    branches = " ".join(f"WHEN '{de}' THEN '{vers}'" for de, vers in paires)
    return f"CASE {colonne} {branches} ELSE {colonne} END"


def _liste(ids) -> str:
    return ", ".join(f"'{i}'" for i in ids)


def _pas_relance(table: str, paires) -> str:
    """La ligne n'est pas arrêtée par un modèle éteint que son successeur rallumerait."""
    return (f"NOT EXISTS (SELECT 1 FROM orgs o WHERE o.id = {table}.org_id "
            f"AND {table}.model IN ({_liste(d for d, _ in paires)}) "
            f"AND {table}.model = ANY(o.disabled_models) "
            f"AND NOT ({_cas(f'{table}.model', paires)} = ANY(o.disabled_models)))")


def ordres(paires) -> list[str]:
    """Les UPDATE qui portent `paires` (`(de, vers)`) sur les colonnes des agents."""
    de = _liste(d for d, _ in paires)
    return [
        "UPDATE runner_triggers "
        f"SET model = {_cas('model', paires)}, "
        f"forfait_prete_model = {_cas('forfait_prete_model', paires)} "
        f"WHERE (model IN ({de}) OR forfait_prete_model IN ({de})) "
        f"AND {_pas_relance('runner_triggers', paires)}",
        f"UPDATE runner_fleets SET model = {_cas('model', paires)} WHERE model IN ({de}) "
        f"AND {_pas_relance('runner_fleets', paires)}",
    ]


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    for ordre in ordres(_REMPLACES):
        op.execute(ordre)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    for ordre in ordres(_RETOUR):
        op.execute(ordre)
