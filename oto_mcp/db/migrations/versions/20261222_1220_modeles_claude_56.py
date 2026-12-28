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

**Aucun agent ne repart, aucun ne s'arrête.** Un agent dont l'org a ÉTEINT le modèle
(`orgs.disabled_models`) ne tourne pas. La ligne n'est donc réécrite que si l'ancien et le
nouveau modèle sont TOUS DEUX allumés, ou TOUS DEUX éteints. Ancien éteint, nouveau allumé :
la réécrire relancerait un agent sans que personne l'ait demandé. Ancien allumé, nouveau
éteint : elle arrêterait un agent qui tourne, chaque occurrence sautée. Dans les deux cas la
ligne garde son modèle, toujours servi. ⚠️ `20261222_1215_eteints_claude_56` éteint la 5.6 là
où la 5.5 l'était : un agent resté sur la 5, allumée, y garde donc la 5.

**Ce qui ne change PAS : `runner_jobs`.** Un travail enfilé porte déjà sa charge et se
route par `model_family` ; Anthropic sert toujours les ids d'avant. Un `continue` reprend
À DESSEIN le modèle du départ de son run (`runner_jobs.modele_du_run`).

**Verrous.** `RowExclusiveLock` et le verrou des seules lignes visées ; le tick lit et
écrit `runner_triggers` en continu, d'où `lock_timeout` 5 s : un échec net, qu'on rejoue.

⚠️ **Ordre avec le code : APRÈS LE TAG** qui porte le catalogue 5.6
(`docs/migrations-versionnees.md` §5.1) : jouée sur une base dont le code servi ne connaît pas
la 5.6, elle lui ferait lire des ids inconnus, et chaque livraison de ces agents serait refusée
(`motif_sans_famille`). ⚠️ Une fois fusionnée, elle part avec le premier `migrer upgrade head`,
et une instance cible la joue d'office à sa montée : la fusionner, c'est décider de changer
les agents en place.

**Le modèle d'avant est gardé.** La même écriture pose `modele_avant` (colonne de
`20261222_1215_eteints_claude_56`) : ce que la ligne nommait, `model` et
`forfait_prete_model`. Une ligne non réécrite garde NULL, un agent déjà sur la 5.6 compris.

**Retour arrière.** Chaque ligne réécrite retrouve EXACTEMENT ce qu'elle nommait : la 5
revient en 5, la 5.5 en 5.5, `claude-haiku-4-5` en `claude-haiku-4-5`. Un choix fait à la
main ne redescend jamais : fait avant, la ligne n'a pas de `modele_avant` ; fait après, le
code l'a effacé (`runner_triggers.update_trigger`), même s'il renomme la 5.6. Une autre
retouche (horaire, consigne) ne l'efface pas. Un prêt retiré depuis reste retiré.
Même garde qu'à l'aller, dans les deux sens : ni l'agent arrêté parce que son org a éteint la
5.6 depuis (l'ancien, allumé, le relancerait), ni celui qui tourne en 5.6 quand elle a éteint
l'ancien depuis (il s'arrêterait) ne bougent. ⚠️ Il se joue AVANT de ramener un code qui ne
connaîtrait pas la 5.6 : ce code-là n'efface pas `modele_avant`, et les choix 5.6 faits à la
main, laissés en place, y sont à reprendre un par un.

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

def _cas(colonne: str, paires) -> str:
    branches = " ".join(f"WHEN '{de}' THEN '{vers}'" for de, vers in paires)
    return f"CASE {colonne} {branches} ELSE {colonne} END"


def _liste(ids) -> str:
    return ", ".join(f"'{i}'" for i in ids)


def _meme_etat(table: str, arrivee: str) -> str:
    """L'org a allumé le modèle de la ligne ET `arrivee` (celui qu'on va écrire, en SQL), ou
    éteint les deux : la réécriture ne relance ni n'arrête l'agent."""
    return (f"NOT EXISTS (SELECT 1 FROM orgs o WHERE o.id = {table}.org_id "
            f"AND ({table}.model = ANY(o.disabled_models)) "
            f"IS DISTINCT FROM ({arrivee} = ANY(o.disabled_models)))")


def _aller() -> list[str]:
    de = _liste(d for d, _ in _REMPLACES)
    return [
        "UPDATE runner_triggers SET "
        "modele_avant = jsonb_build_object('model', model, "
        "'forfait_prete_model', forfait_prete_model), "
        f"model = {_cas('model', _REMPLACES)}, "
        f"forfait_prete_model = {_cas('forfait_prete_model', _REMPLACES)} "
        f"WHERE (model IN ({de}) OR forfait_prete_model IN ({de})) "
        f"AND {_meme_etat('runner_triggers', _cas('runner_triggers.model', _REMPLACES))}",
        "UPDATE runner_fleets SET modele_avant = jsonb_build_object('model', model), "
        f"model = {_cas('model', _REMPLACES)} WHERE model IN ({de}) "
        f"AND {_meme_etat('runner_fleets', _cas('runner_fleets.model', _REMPLACES))}",
    ]


def _retour() -> list[str]:
    """Rend `modele_avant` aux lignes qui portent encore ce que l'aller a écrit, et l'efface."""
    avant, pret = "(modele_avant->>'model')", "(modele_avant->>'forfait_prete_model')"

    def encore(table: str) -> str:
        return ("modele_avant IS NOT NULL "
                f"AND model IS NOT DISTINCT FROM {_cas(avant, _REMPLACES)} "
                f"AND {_meme_etat(table, avant)}")

    return [
        f"UPDATE runner_triggers SET model = {avant}, forfait_prete_model = "
        f"CASE WHEN forfait_prete_model = {_cas(pret, _REMPLACES)} THEN {pret} "
        "ELSE forfait_prete_model END, modele_avant = NULL "
        f"WHERE {encore('runner_triggers')}",
        f"UPDATE runner_fleets SET model = {avant}, modele_avant = NULL "
        f"WHERE {encore('runner_fleets')}",
    ]


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    for ordre in _aller():
        op.execute(ordre)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    for ordre in _retour():
        op.execute(ordre)
