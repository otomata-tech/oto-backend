"""Plus aucun partage d'agent posé d'office : le réglage d'org perd sa clé d'agent.

Règle du 01/12/2026 : partager un agent, c'est laisser d'autres agir avec les connecteurs
de son propriétaire ; seul un geste nommé le fait. Le code ne partage plus aucun agent à
sa naissance (ni le réglage d'org `partage_par_defaut`, clé `agent`, ni le préréglage
personnel `oto_trigger op=default_sharing`).

**La clé `agent` du réglage d'org, et la porte des préréglages (`preset_agent`), sortent
de `orgs.default_sharing`** ; la clé `app` reste. Un réglage qui n'a plus rien devient
NULL (le défaut). Le code de ce lot ignore ces clés à la lecture (l'ancien code a pu en
reposer une entre la révision et la montée) ; les retirer garde le réglage propre. Une
valeur stockée qui n'est pas un objet n'est pas touchée : elle lève déjà.

**Aucun partage n'est touché** (décision du 03/12/2026, la révision retouchée avant
d'avoir tourné sur une base vivante) : un partage d'agent posé d'office encore en
écriture — celui de la révision 0035 sur chaque agent d'avant le 02/10/2026, celui de
l'ancien réglage d'org à la naissance — le reste, permission et marque (`granted_by`)
intactes. Les marques sont ce qui les distingue d'un partage voulu ; leur sort se règle
plus tard, avec le réglage d'org. Le compte à blanc (`db/agents_sans_office.py`,
`oto-mcp maintenance agents-sans-office`) les chiffre.

Ce qui ne part pas ici : `org_members.agent_preset_shared`, le préréglage personnel. Ce
lot retire tout code qui la lit ou l'écrit (démarrage compris) ; l'ancien code la lit
encore à chaque création d'agent, et une instance cible migre avant de démarrer le code
neuf. Sa suppression attend une révision d'un lot suivant, une fois ce code servi
partout (`docs/live-migrations.md`, la danse en N lots).

**Verrous.** `RowExclusiveLock` sur `orgs`, sur les seules lignes visées ; aucun DDL.
`lock_timeout` 5 s : la table est lue à chaque requête, un échec net, qu'on rejoue,
plutôt qu'une file de lectures bloquées.

**Ordre avec le code : indifférent.** L'ancien code lit sans broncher un réglage sans ces
clés (un agent naît privé, les préréglages restent permis) ; le code de ce lot ignore une
clé encore stockée. Ce que l'ancien code repose entre la révision et la montée se voit au
compte à blanc rejoué après la montée (`reglages=` non nul) : la révision, idempotente,
se rejoue alors SEULE — `alembic stamp 20261129_1200_lectures_sensibles`, `alembic upgrade
20261201_1720_agents_sans_office`, puis `alembic stamp` de la révision que portait la base
(un `upgrade head` rejouerait aussi les révisions qui la suivent).

**Retour arrière : refusé.** Les clés retirées ne se reconstituent pas, et le code de ce
lot les ignore. `downgrade` lève.

Révision : 20261201_1720_agents_sans_office
Précédente : 20261129_1200_lectures_sensibles
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.agents_sans_office import RETIRER_LES_CLES_D_AGENT

revision = "20261201_1720_agents_sans_office"
down_revision = "20261129_1200_lectures_sensibles"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(RETIRER_LES_CLES_D_AGENT)


def downgrade() -> None:
    raise RuntimeError(
        "20261201_1720_agents_sans_office est irréversible : les clés `agent` et "
        "`preset_agent` retirées des réglages d'org ne se reconstituent pas (le code les "
        "ignore). Pour descendre sous elle, `alembic stamp "
        "20261129_1200_lectures_sensibles` (aucune révision antérieure ne lit ces clés).")
