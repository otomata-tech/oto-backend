"""Les favoris d'une org acceptent les apps : `kind = 'app'` entre dans `org_favorites`.

Une app (`ref_id` = `apps.id`) s'épingle comme une page ou un tableau, pour l'org ou
pour soi (`capabilities/orgs/favoris.py`). Le CHECK `org_favorites_kind_check` (posé
INLINE par le `CREATE TABLE`, nommé par PostgreSQL) s'ÉLARGIT : retiré puis reposé sous
le même nom, `NOT VALID` puis validé hors transaction (toutes les lignes existantes y
répondent déjà ; la validation ne prend qu'un `ShareUpdateExclusiveLock`, qui laisse lire
et écrire). Une base neuve le reçoit tel quel du `CREATE TABLE`
(`db/schema/orgs.py::ORG_FAVORITES`), sous le même nom et la même forme.

**Verrous.** `AccessExclusiveLock` bref sur `org_favorites` (catalogue seul) pour le
retrait et la pose `NOT VALID`. `lock_timeout` 5 s : un échec net, qu'on rejoue.

**Ordre avec le code : la révision d'abord.** Le code d'avant tourne sur le CHECK élargi
sans rien voir (il n'écrit jamais `app`). ⚠️ Le code neuf sur l'ancien CHECK annonce
déjà `app` dans `kinds` (les trois routes), mais l'épingle d'une app y lève une violation
de contrainte (une erreur serveur) : le front, qui remet au serveur les épingles d'app
gardées sur l'appareil dès que `kinds` nomme `app`, les verrait refusées. D'où un geste
`avant`, et non le `migrer upgrade head` d'après le tag : `oto-mcp migrer upgrade head`
depuis un arbre du SHA du tag, juste avant la bascule (trailer `Geste-exploitation` du
commit, `docs/deploiement.md` §Gestes d'exploitation) — sans effet sur le code d'avant.

Retour arrière : retire les favoris d'app (toutes orgs, toutes portées), puis le CHECK
retrouve sa forme d'avant.

Révision : 20261128_2210_favoris_apps
Précédente : 20261125_1700_responsables
"""
from __future__ import annotations

from alembic import op

revision = "20261128_2210_favoris_apps"
down_revision = "20261125_1700_responsables"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"
_NOM = "org_favorites_kind_check"


def _poser(kinds: tuple[str, ...]) -> None:
    liste = ", ".join(f"'{k}'" for k in kinds)
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE org_favorites DROP CONSTRAINT IF EXISTS {_NOM}")
    op.execute(f"ALTER TABLE org_favorites ADD CONSTRAINT {_NOM} "
               f"CHECK (kind IN ({liste})) NOT VALID")
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE org_favorites VALIDATE CONSTRAINT {_NOM}")


def upgrade() -> None:
    _poser(("doc", "table", "app"))


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute("DELETE FROM org_favorites WHERE kind = 'app'")
    _poser(("doc", "table"))
