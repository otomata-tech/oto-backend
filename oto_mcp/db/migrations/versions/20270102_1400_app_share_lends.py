"""Partager une app prête ses données : la coupure du prêt, et les lectures prêtées.

- `apps.acts_as_off` : le prêt coupé exprès (`oto_apps op=act_as enabled=false`), qu'un
  partage ne rallume pas. NULL sur toute ligne existante : jamais touché. Le DDL est
  celui du fragment `PRET` (`db/schema/apps.py`), que le démarrage joue aussi.
- `resource_grants.app_sans_pret`, `org_invitations.resource_sans_pret` : ce partage, fait
  ou en attente, l'a été sans les données de l'app. NULL sur toute ligne existante : elle
  garde ce qu'elle montrait.
- `apps.manifest_by`, `html_by` et leur date, ceux du brouillon et des révisions : qui a
  écrit le manifeste en ligne, de qui vient son HTML (fragment `ECRIVAINS`). NULL sur
  toute ligne existante : pas su.
- `app_reads.access` admet `lent` : une lecture servie par l'accès que l'app prête,
  notée `own` jusqu'ici. Le CHECK `app_reads_access_check` est retiré puis reposé sous le
  même nom, `NOT VALID` puis validé hors transaction. Les lignes existantes ne sont pas
  relues : rien ne dit après coup lesquelles étaient prêtées.

**Verrous.** `AccessExclusiveLock` bref sur `apps`, `app_revisions` puis sur `app_reads` (catalogue seul) ;
la validation ne prend qu'un `ShareUpdateExclusiveLock`. `lock_timeout` 5 s.

**Ordre avec le code : la révision d'abord.** Le code d'avant tourne sur le schéma élargi
sans rien voir : il n'écrit ni `lent` ni la coupure — couper par lui retire le prêt sans
retenir la coupure ; il écrit une app sans toucher aux noms, que leur date périme alors.
Le code neuf sur l'ancien CHECK sert ses lectures et perd leur ligne
de journal (échec journalisé, `apps_appel._call_journalise`).

Retour arrière : les compteurs `lent` rejoignent la ligne `own` du même jour (ce que le
code d'avant aurait écrit), le CHECK retrouve sa forme, la colonne part : une coupure
retenue est oubliée, les noms aussi.

Révision : 20270102_1400_app_share_lends
Précédente : 20270101_1200_jobs_claimed_at
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.apps import ECRIVAINS, PRET

revision = "20270102_1400_app_share_lends"
down_revision = "20270101_1200_jobs_claimed_at"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"
_NOM = "app_reads_access_check"
_NOMS = {"apps": ("manifest_by", "html_by", "writers_at", "draft_manifest_by",
                  "draft_html_by", "draft_writers_at"),
         "app_revisions": ("manifest_by", "html_by")}


def _poser(acces: tuple[str, ...]) -> None:
    liste = ", ".join(f"'{a}'" for a in acces)
    op.execute(f"ALTER TABLE app_reads DROP CONSTRAINT IF EXISTS {_NOM}")
    op.execute(f"ALTER TABLE app_reads ADD CONSTRAINT {_NOM} "
               f"CHECK (access IN ({liste})) NOT VALID")
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TABLE app_reads VALIDATE CONSTRAINT {_NOM}")


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(PRET)
    op.execute(ECRIVAINS)
    _poser(("own", "app", "run", "lent"))


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute("ALTER TABLE apps DROP COLUMN IF EXISTS acts_as_off")
    op.execute("ALTER TABLE resource_grants DROP COLUMN IF EXISTS app_sans_pret")
    op.execute("ALTER TABLE org_invitations DROP COLUMN IF EXISTS resource_sans_pret")
    for table, colonnes in _NOMS.items():
        for c in colonnes:
            op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {c}")
    op.execute(
        "INSERT INTO app_reads AS r (app_id, day, ns_id, sub, access, row_reads, "
        "aggregate_reads, rows_served, first_at, last_at) "
        "SELECT app_id, day, ns_id, sub, 'own', row_reads, aggregate_reads, rows_served, "
        "first_at, last_at FROM app_reads WHERE access = 'lent' "
        "ON CONFLICT (app_id, day, ns_id, sub, access) DO UPDATE SET "
        "row_reads = r.row_reads + EXCLUDED.row_reads, "
        "aggregate_reads = r.aggregate_reads + EXCLUDED.aggregate_reads, "
        "rows_served = r.rows_served + EXCLUDED.rows_served, "
        "first_at = LEAST(r.first_at, EXCLUDED.first_at), "
        "last_at = GREATEST(r.last_at, EXCLUDED.last_at)")
    op.execute("DELETE FROM app_reads WHERE access = 'lent'")
    _poser(("own", "app", "run"))
