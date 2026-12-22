"""transcription_jobs.api_key_enc : NULL sur un travail fini.

La clé chiffrée d'un travail de transcription ne sert qu'au worker, le temps d'un appel
au fournisseur. Une fois le travail fini (`done`, `failed`), elle n'a plus d'usage : la
fin la vide dans la même écriture que le statut (`db/transcription.py`). La colonne doit
donc accepter NULL. Le DDL est `db/transcription.py::DDL_CLE_NULLABLE`, exécuté tel quel.

**Elle ne purge rien.** Les travaux finis avant le code neuf gardent leur clé ; les
vider est un geste à part, à blanc par défaut : `oto-mcp maintenance
cles-transcription-finies` (`--apply` pour écrire).

**Ordre avec le code : indifférent.** Le démarrage pose le même relâchement (même DDL,
sous le garde des DDL qui ne le rejoue pas sur une base à jour) ; l'ancien code écrit
toujours une clé, une colonne nullable ne le gêne pas.

**Verrous.** `AccessExclusiveLock` bref sur `transcription_jobs`, aucun parcours :
relâcher un NOT NULL ne relit pas les lignes. `lock_timeout` 5 s : un échec net, qu'on
rejoue, plutôt qu'une attente qui bloquerait la file derrière elle.

**Retour arrière** : repose le NOT NULL tant qu'aucune clé n'a été vidée ; sinon il
refuse en le disant (`ClesDejaVidees`) — une clé vidée ne se restitue pas, et l'ancien
code fonctionne sur une colonne nullable. ⚠️ **Ne le lancer qu'une fois l'ANCIEN code
resservi** (le code qui ne vide pas la clé) : sous le code neuf, le NOT NULL reposé ferait
échouer chaque fin de travail (l'écriture du statut final vide la clé), et les travaux
resteraient `running` jusqu'au ménage des orphelins, qui échouerait aussi.

Révision : 20261221_2330_transcr_cle_videe
Précédente : 20261219_0130_retrait_ds_bkey
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.transcription import COLONNE_CLE, DDL_CLE_NULLABLE

revision = "20261221_2330_transcr_cle_videe"
down_revision = "20261219_0130_retrait_ds_bkey"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


class ClesDejaVidees(RuntimeError):
    """Des travaux n'ont plus de clé : le NOT NULL ne peut pas être reposé."""


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(DDL_CLE_NULLABLE)


def downgrade() -> None:
    vides = op.get_bind().exec_driver_sql(
        f"SELECT count(*) FROM transcription_jobs WHERE {COLONNE_CLE} IS NULL").scalar()
    if vides:
        raise ClesDejaVidees(
            f"{vides} travail(aux) de transcription sans clé : une clé vidée ne se "
            "restitue pas, le NOT NULL ne peut pas être reposé. L'ancien code fonctionne "
            "sur la colonne nullable : laisser la colonne telle quelle.")
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE transcription_jobs ALTER COLUMN {COLONNE_CLE} SET NOT NULL")
