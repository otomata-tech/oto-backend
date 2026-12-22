"""Le journal des lectures sensibles : la fonction de purge du propriétaire, les valeurs
imposées à l'insertion, le délai d'une baisse de la conservation.

- `lectures_sensibles_purger()` : SECURITY DEFINER, sans aucun paramètre. Elle lit la
  durée en vigueur pour chaque org, un an sans durée posée, jamais moins de 180 jours, et
  n'efface que les lignes au-delà. `search_path` fixé au schéma de l'application, EXECUTE
  retiré à PUBLIC (`db/lectures_sensibles.FONCTION_PURGE`).
- Un déclencheur `BEFORE INSERT` sur `lectures_sensibles` impose `id`, `lu_le` et
  `xact_id` à toute insertion hors du propriétaire (`FONCTION_VALEURS_IMPOSEES`).
- `lectures_sensibles_conservation` reçoit `jours_avant` et `baisse_effective_le`
  (fragment `db/schema/lectures_sensibles.py::DELAI_DE_BAISSE`) et un déclencheur
  (`FONCTION_CONSERVATION`) : une durée plus courte ne prend effet qu'après 30 jours.

Le démarrage pose les mêmes objets (`poser_ajout_seul`, et le fragment). La table des
droits est rejouée après la révision (`oto-mcp migrer`, `oto-mcp base preparer`) : le rôle
du service reçoit EXECUTE sur la fonction, et garde ses droits sur le journal.

**Verrous.** `AccessExclusiveLock` bref sur `lectures_sensibles_conservation` (colonnes
nullables sans défaut, aucune réécriture), `SHARE ROW EXCLUSIVE` bref pour chaque
`CREATE TRIGGER`, posé seulement s'il manque. `lock_timeout` 5 s : un échec propre se
rejoue.

**Ordre avec le code : la révision d'abord.** Le code neuf appelle la fonction de purge ;
l'ancien code purge par son propre DELETE, sous le drapeau de purge, et ses droits sur le
journal restent accordés : il continue de purger. Les valeurs imposées et le délai de
baisse ne changent rien à ce que l'ancien code écrit.

Retour arrière : retire les déclencheurs, les fonctions et les deux colonnes.

Révision : 20261222_1200_lect_purge_definer
Précédente : 20261221_2330_transcr_cle_videe
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.lectures_sensibles import (DECLENCHEUR_CONSERVATION_SI_ABSENT,
                                           DECLENCHEUR_VALEURS_IMPOSEES_SI_ABSENT,
                                           FONCTION_CONSERVATION, FONCTION_PURGE,
                                           FONCTION_VALEURS_IMPOSEES,
                                           NOM_DECLENCHEUR_CONSERVATION,
                                           NOM_DECLENCHEUR_VALEURS_IMPOSEES,
                                           NOM_FONCTION_CONSERVATION, NOM_FONCTION_PURGE,
                                           NOM_FONCTION_VALEURS_IMPOSEES)
from oto_mcp.db.schema.lectures_sensibles import DELAI_DE_BAISSE

revision = "20261222_1200_lect_purge_definer"
down_revision = "20261221_2330_transcr_cle_videe"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(DELAI_DE_BAISSE)
    op.execute(FONCTION_PURGE)
    op.execute(FONCTION_VALEURS_IMPOSEES)
    op.execute(DECLENCHEUR_VALEURS_IMPOSEES_SI_ABSENT)
    op.execute(FONCTION_CONSERVATION)
    op.execute(DECLENCHEUR_CONSERVATION_SI_ABSENT)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"DROP TRIGGER IF EXISTS {NOM_DECLENCHEUR_CONSERVATION} "
               "ON lectures_sensibles_conservation")
    op.execute(f"DROP FUNCTION IF EXISTS {NOM_FONCTION_CONSERVATION}()")
    op.execute(f"DROP TRIGGER IF EXISTS {NOM_DECLENCHEUR_VALEURS_IMPOSEES} "
               "ON lectures_sensibles")
    op.execute(f"DROP FUNCTION IF EXISTS {NOM_FONCTION_VALEURS_IMPOSEES}()")
    op.execute(f"DROP FUNCTION IF EXISTS {NOM_FONCTION_PURGE}()")
    for col in ("jours_avant", "baisse_effective_le"):
        op.execute(f"ALTER TABLE lectures_sensibles_conservation DROP COLUMN IF EXISTS {col}")
