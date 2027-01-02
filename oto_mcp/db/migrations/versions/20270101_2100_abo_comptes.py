"""Plusieurs COMPTES d'abonnement par personne et par famille — lot A, ADDITIF.

Jusqu'ici, une personne n'avait qu'un abonnement par famille (`user_model_subscriptions`,
PK `(sub, famille)`). Elle peut désormais en connecter plusieurs (dix au plus) : chaque
COMPTE a son bac à sable, son état, son plafond, ses prêts et ses orgs. Ce lot pose ce
qui l'identifie, sans rien retirer — l'ancien code, servi par la production sur la même
base, continue de tourner tel quel :

- `user_model_subscriptions.id BIGSERIAL` (rempli pour chaque ligne existante ; la
  forme des autres identifiants de la base), sous la contrainte unique
  `user_model_subscriptions_id_key` ;
  `label TEXT` (le nom que la personne donne au compte) et `servi_at TIMESTAMPTZ` (le
  tourniquet de la voie personnelle), nullables sans défaut. Le nom est unique par
  personne, sans casse (index partiel `uq_user_model_subscriptions_label`). La PK `(sub, famille)`
  RESTE : l'ancien code arbitre dessus (`ON CONFLICT (sub, famille)`) — un second compte
  ne s'ouvre qu'au lot B ;
- `subscription_id BIGINT` sur `user_model_subscription_loans` et
  `user_model_subscription_orgs`, rempli depuis `(sub, famille)` ; un déclencheur
  le remplit aussi pour les lignes que l'ancien code écrit sans lui
  (`oto_compte_d_abonnement`), et le corrige quand l'ancien code fusionne deux personnes
  abonnées : il efface un des deux comptes, puis repointe `sub`, et la ligne désignerait
  sinon le compte effacé. Un prêt ou une ouverture sans abonnement reste NULL :
  inerte avant comme après (la réservation joint l'abonnement).

Rejouable : chaque ordre est sans effet sur une base qui le porte déjà.

**Verrous.** `AccessExclusiveLock` sur les trois tables (petites : une ligne par personne
connectée) — l'ajout d'une colonne à défaut volatil (`nextval`) RÉÉCRIT `user_model_subscriptions`.
`lock_timeout` 5 s.

**Ordre avec le code : AVANT le tag** (seul un tag déploie). Le code de ce lot lit `id`,
`label`, `servi_at` et `subscription_id` à chaque réservation. L'ancien code les ignore.

Une base neuve naît sous cette forme (`db/schema/runs.py`), sans le déclencheur : aucun
ancien code n'y écrit.

Retour arrière : retire le déclencheur, sa fonction, les colonnes et l'index (les
libellés se perdent). Impossible après le lot B, la bascule de clé, qui part dans sa
propre révision, jouée une fois ce code servi.

Révision : 20270101_2100_abo_comptes
Précédente : 20270101_1200_jobs_claimed_at
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.user_subscriptions import DDL_COLONNE_LABEL, DDL_INDEX_LABEL

revision = "20270101_2100_abo_comptes"
down_revision = "20270101_1200_jobs_claimed_at"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"

#: Le déclencheur du lot A : le compte d'une ligne de prêt ou d'ouverture que l'ancien
#: code écrit sans `subscription_id` — le PLUS ANCIEN compte de la personne (le seul,
#: tant que la PK `(sub, famille)` tient). Retiré par le lot B.
FONCTION = "oto_compte_d_abonnement"
_DECLENCHEURS = (("user_model_subscription_loans", "trg_loans_compte"),
                 ("user_model_subscription_orgs", "trg_orgs_compte"))


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute("ALTER TABLE user_model_subscriptions "
               "ADD COLUMN IF NOT EXISTS id BIGSERIAL "
               "CONSTRAINT user_model_subscriptions_id_key UNIQUE")
    op.execute(DDL_COLONNE_LABEL)
    op.execute(DDL_INDEX_LABEL)
    op.execute("ALTER TABLE user_model_subscriptions "
               "ADD COLUMN IF NOT EXISTS servi_at TIMESTAMPTZ")
    for table, _ in _DECLENCHEURS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS subscription_id BIGINT")
        op.execute(f"""UPDATE {table} t SET subscription_id = ab.id
                         FROM user_model_subscriptions ab
                        WHERE t.subscription_id IS NULL
                          AND ab.sub = t.sub AND ab.famille = t.famille""")
    op.execute(f"""
        CREATE OR REPLACE FUNCTION {FONCTION}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.subscription_id IS NULL OR (TG_OP = 'UPDATE' AND NOT EXISTS (
                    SELECT 1 FROM user_model_subscriptions c
                     WHERE c.id = NEW.subscription_id)) THEN
                SELECT MIN(ab.id) INTO NEW.subscription_id
                  FROM user_model_subscriptions ab
                 WHERE ab.sub = NEW.sub AND ab.famille = NEW.famille;
            END IF;
            RETURN NEW;
        END $$""")
    for table, nom in _DECLENCHEURS:
        op.execute(f"DROP TRIGGER IF EXISTS {nom} ON {table}")
        op.execute(f"CREATE TRIGGER {nom} BEFORE INSERT OR UPDATE OF sub ON {table} "
                   f"FOR EACH ROW EXECUTE FUNCTION {FONCTION}()")


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    for table, nom in _DECLENCHEURS:
        op.execute(f"DROP TRIGGER IF EXISTS {nom} ON {table}")
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS subscription_id")
    op.execute(f"DROP FUNCTION IF EXISTS {FONCTION}()")
    op.execute("ALTER TABLE user_model_subscriptions DROP COLUMN IF EXISTS servi_at")
    op.execute("ALTER TABLE user_model_subscriptions DROP COLUMN IF EXISTS label")
    op.execute("ALTER TABLE user_model_subscriptions DROP COLUMN IF EXISTS id")
