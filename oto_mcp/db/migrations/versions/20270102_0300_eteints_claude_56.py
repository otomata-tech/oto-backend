"""Une org qui a éteint un modèle Claude 5.5 a aussi son successeur 5.6 éteint ; et la
colonne où une révision à venir gardera le modèle d'avant de chaque agent.

`orgs.disabled_models` (`db/modeles_eteints.py`) ne nomme que des ids : `claude-opus-5-6`
naît allumé partout, y compris là où un admin avait éteint `claude-opus-5-5`. Cette
révision AJOUTE le successeur à côté de l'id éteint (une fois), pour Opus et Sonnet.
L'id 5.5 reste dans la liste : il est encore au catalogue, le retirer le rallumerait.
Éteindre les seuls ids d'avant (`claude-opus-5`…) ne dit rien de la 5.6 : ces lignes ne
bougent pas. Les agents en place non plus : leur modèle change dans une PR à part.

Pas une règle de lecture (« la 5.6 suit la 5.5 ») : la liste ne dit que ce qui est éteint,
une org ne pourrait plus allumer la 5.6 en gardant la 5.5 éteinte.

**Le modèle d'avant** : `runner_triggers.modele_avant` et `runner_fleets.modele_avant`
(JSONB, nullables, sans défaut), même DDL que le démarrage. La révision qui réécrira les
agents en place les remplira, et son retour arrière les relira. Posées ICI : le code neuf
efface la valeur dès qu'une personne choisit un modèle (`runner_triggers.update_trigger`),
et sans la colonne cette retouche échouerait. L'ancien code les ignore.

⚠️ **Ordre avec le code : AVANT LE TAG** qui porte ce catalogue (`oto-mcp migrer upgrade
20270102_0300_eteints_claude_56`). Seul un tag déploie la prod : dès qu'elle sert la 5.6, un
modèle éteint serait proposé, et servirait d'arrivée au repli d'un abonnement. Le code
d'avant ne connaît pas ces ids : sans effet sur lui. Une org qui éteint une 5.5 entre ce
geste et le tag n'est pas couverte : rejouer l'ordre d'`upgrade()`, idempotent, juste avant
le tag. Une instance cible joue la révision à sa montée, avant de démarrer le code neuf.

**Verrous.** `AccessExclusiveLock` bref sur `runner_triggers` puis `runner_fleets` (colonne
nullable sans défaut : catalogue seul, aucune réécriture) ; `RowExclusiveLock` et le verrou
des seules lignes visées sur `orgs`. `lock_timeout` 5 s : un échec net, qu'on rejoue.

**Ce qu'elle ajoute est noté** dans `orgs.disabled_models_added` (des ids de modèles) :
seuls ceux qu'elle a réellement ajoutés. Une bascule d'un admin en retire le modèle
(`modeles_eteints.poser`).

**Retour arrière**, APRÈS être revenu au code d'avant (le code neuf écrit ces colonnes) :
rallume les seuls ids encore notés, puis retire la colonne et les deux `modele_avant`. Ce
qu'un admin a éteint, avant ou depuis, reste éteint. Rejouable dans les deux sens.

Révision : 20270102_0300_eteints_claude_56
Précédente : 20270102_0200_repli_modeles
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db import runner_fleets, runner_triggers
from oto_mcp.db.modeles_eteints import DDL_AJOUTS

revision = "20270102_0300_eteints_claude_56"
down_revision = "20270102_0200_repli_modeles"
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
    op.execute(runner_triggers.DDL_COLONNE_MODELE_AVANT)
    op.execute(runner_fleets.DDL_COLONNE_MODELE_AVANT)
    op.execute(DDL_AJOUTS)
    for de, vers in _SUCCESSEURS:
        op.execute(f"UPDATE orgs SET disabled_models = array_append(disabled_models, '{vers}'), "
                   "disabled_models_added = "
                   f"array_append(array_remove(disabled_models_added, '{vers}'), '{vers}') "
                   f"WHERE '{de}' = ANY(disabled_models) "
                   f"AND NOT ('{vers}' = ANY(disabled_models))")


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    # La colonne peut déjà être partie (retour rejoué).
    op.execute(DDL_AJOUTS)
    op.execute("UPDATE orgs SET disabled_models = ARRAY("
               "SELECT m FROM unnest(disabled_models) WITH ORDINALITY AS u(m, rang) "
               "WHERE m <> ALL(disabled_models_added) ORDER BY rang) "
               "WHERE disabled_models_added <> '{}'")
    op.execute("ALTER TABLE orgs DROP COLUMN IF EXISTS disabled_models_added")
    for table in ("runner_fleets", "runner_triggers"):
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS modele_avant")
