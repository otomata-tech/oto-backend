"""Plusieurs COMPTES d'abonnement par personne et par famille — lot B, la BASCULE de clé.

Le lot A (`20270101_2100_abo_comptes`) a posé l'identifiant de chaque compte et rempli
`subscription_id` sur les prêts et les ouvertures. Ce lot retire ce qui empêchait une
personne d'avoir plus d'un compte par famille :

- `user_model_subscriptions` : la PK `(sub, famille)` tombe ; `id` devient la clé
  (`user_model_subscriptions_compte_pkey`, à la place de la contrainte unique du lot A) ;
  un index NON unique `idx_user_model_subscriptions_sub (sub, famille)` sert les lectures
  par personne ;
- `user_model_subscription_loans` / `user_model_subscription_orgs` : le déclencheur du
  lot A et sa fonction partent ; `subscription_id` passe NOT NULL ; la clé devient
  `(subscription_id, org_id)` (`<table>_compte_pkey`), et un index `idx_<table>_sub (sub)`
  remplace l'ancienne clé pour la fusion de personnes.

**Ce qui est retiré.** Les prêts et les ouvertures qui ne désignent aucun compte de leur
personne dans la famille ; le journal en donne le nombre. Le lot A a déjà rattaché ceux
qui pouvaient l'être, et son déclencheur ceux que l'ancien code a écrits depuis. Les
autres ne servaient rien et ne serviront pas plus tard : réservation, pool, pose et écran
passent tous par `subscription_id`, et se connecter n'ouvre ni ne prête rien. Les
rattacher ici ferait revivre un prêt que l'écran dit absent.

Idempotente : chaque ordre se juge au catalogue, rien n'est pris là où c'est fait (une
base née après ce lot naît dans cet état, `db/schema/runs.py`).

**Verrous.** `AccessExclusiveLock` sur les trois tables, pris d'un coup, le temps de la
révision (une ligne par personne connectée, quelques-unes par prêt). `lock_timeout` 5 s :
si une réservation les tient plus longtemps, la révision échoue sans rien changer, et se
rejoue. `runner_jobs` n'est pas touchée.

**Ordre avec le code : avant ou après le tag qui porte ce lot, indifféremment**, tant que
`OTO_ABONNEMENT_COMPTES_PAR_PERSONNE` vaut 1 (le défaut) : ce code tourne sous les deux
clés. APRÈS vaut mieux : le code du lot A, lui, ouvrirait un second compte à qui se
reconnecte sous la nouvelle clé. Jamais pendant qu'un code d'AVANT le lot A sert : il
arbitre sur `ON CONFLICT (sub, famille)`. Le réglage ne se monte qu'une fois les deux en
place.

**Retour arrière** : rend l'ancienne clé, la contrainte unique, la colonne facultative, la
fonction et les deux déclencheurs, tels que le lot A les pose. Il REFUSE, sans rien
changer, si une personne a plusieurs comptes d'une famille : l'ancienne clé n'en admet
qu'un, et choisir lequel effacer revient à la personne. À jouer avant de resservir un code
d'avant ce lot. Les lignes retirées ci-dessus ne reviennent pas.

Révision : 20270101_2200_abo_comptes_pk
Précédente : 20270101_2100_abo_comptes
"""
from __future__ import annotations

import logging

from alembic import op
from sqlalchemy import text

revision = "20270101_2200_abo_comptes_pk"
down_revision = "20270101_2100_abo_comptes"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

_FONCTION = "oto_compte_d_abonnement"
_LIEES = (("user_model_subscription_loans", "trg_loans_compte"),
          ("user_model_subscription_orgs", "trg_orgs_compte"))


def _verrouiller() -> None:
    """Les trois tables d'un coup : rien ne s'écrit entre ce qu'on vérifie et ce qu'on
    change."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE user_model_subscriptions, "
               + ", ".join(t for t, _ in _LIEES) + " IN ACCESS EXCLUSIVE MODE")


def _contrainte(table: str, nom: str) -> bool:
    return op.get_bind().execute(
        text("SELECT 1 FROM pg_constraint WHERE conname = :nom "
             "AND conrelid = CAST(:t AS regclass)"), {"nom": nom, "t": table}
    ).first() is not None


def _retirer_contrainte(table: str, nom: str) -> None:
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {nom}")


def _poser_contrainte(table: str, nom: str, forme: str) -> None:
    if not _contrainte(table, nom):
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {nom} {forme}")


def upgrade() -> None:
    _verrouiller()
    # 1. Le compte : `id` devient la clé, `(sub, famille)` un simple index.
    abo = "user_model_subscriptions"
    _retirer_contrainte(abo, f"{abo}_pkey")
    _poser_contrainte(abo, f"{abo}_compte_pkey", "PRIMARY KEY (id)")
    _retirer_contrainte(abo, f"{abo}_id_key")
    op.execute(f"CREATE INDEX IF NOT EXISTS idx_{abo}_sub ON {abo} (sub, famille)")
    # 2. Les prêts et les ouvertures : la clé passe au compte.
    for table, declencheur in _LIEES:
        op.execute(f"DROP TRIGGER IF EXISTS {declencheur} ON {table}")
        if not _contrainte(table, f"{table}_compte_pkey"):
            _retirer_les_inertes(table)
            op.execute(f"ALTER TABLE {table} ALTER COLUMN subscription_id SET NOT NULL")
            _retirer_contrainte(table, f"{table}_pkey")
            _poser_contrainte(table, f"{table}_compte_pkey",
                              "PRIMARY KEY (subscription_id, org_id)")
        # La PK `(sub, famille, org_id)` servait aussi la fusion de personnes, qui réécrit
        # `sub` d'un bloc : un index par personne la remplace.
        op.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_sub ON {table} (sub)")
    op.execute(f"DROP FUNCTION IF EXISTS {_FONCTION}()")


def _retirer_les_inertes(table: str) -> None:
    n = op.get_bind().execute(text(
        f"DELETE FROM {table} t WHERE NOT EXISTS ("
        "SELECT 1 FROM user_model_subscriptions c WHERE c.id = t.subscription_id "
        "AND c.sub = t.sub AND c.famille = t.famille)")).rowcount
    logger.info("%s : %s — %d ligne(s) sans abonnement retirée(s)", revision, table, n)


def downgrade() -> None:
    _verrouiller()
    n = op.get_bind().execute(text(
        "SELECT COUNT(DISTINCT sub) FROM (SELECT sub FROM user_model_subscriptions "
        "GROUP BY sub, famille HAVING COUNT(*) > 1) plusieurs")).scalar()
    if n:
        raise RuntimeError(
            f"{revision} ne se défait pas : {n} personne(s) ont plusieurs comptes d'une "
            "même famille, et l'ancienne clé n'en admet qu'un. Rien n'a été changé. Chacune "
            "doit d'abord effacer ses comptes en trop.")
    abo = "user_model_subscriptions"
    _retirer_contrainte(abo, f"{abo}_compte_pkey")
    _poser_contrainte(abo, f"{abo}_id_key", "UNIQUE (id)")
    _poser_contrainte(abo, f"{abo}_pkey", "PRIMARY KEY (sub, famille)")
    op.execute(f"DROP INDEX IF EXISTS idx_{abo}_sub")
    # La fonction et les déclencheurs du lot A, à l'identique.
    op.execute(f"""
        CREATE OR REPLACE FUNCTION {_FONCTION}() RETURNS trigger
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
    for table, declencheur in _LIEES:
        _retirer_contrainte(table, f"{table}_compte_pkey")
        op.execute(f"ALTER TABLE {table} ALTER COLUMN subscription_id DROP NOT NULL")
        _poser_contrainte(table, f"{table}_pkey", "PRIMARY KEY (sub, famille, org_id)")
        op.execute(f"DROP INDEX IF EXISTS idx_{table}_sub")
        op.execute(f"DROP TRIGGER IF EXISTS {declencheur} ON {table}")
        op.execute(f"CREATE TRIGGER {declencheur} BEFORE INSERT OR UPDATE OF sub "
                   f"ON {table} FOR EACH ROW EXECUTE FUNCTION {_FONCTION}()")
