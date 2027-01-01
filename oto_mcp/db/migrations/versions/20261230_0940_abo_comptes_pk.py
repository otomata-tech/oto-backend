"""Plusieurs COMPTES d'abonnement par personne et par famille — lot B, la BASCULE de clé.

Le lot A (`20261230_0935_abo_comptes`) a posé l'identifiant de chaque compte et rempli
`subscription_id` sur les prêts et les ouvertures. Ce lot retire ce qui empêchait une
personne d'avoir plus d'un compte par famille :

- `user_model_subscriptions` : la PK `(sub, famille)` tombe ; `id` devient la clé
  (`user_model_subscriptions_compte_pkey`, à la place de la contrainte unique du lot A) ;
  un index NON unique `idx_user_model_subscriptions_sub (sub, famille)` sert les lectures par
  personne ;
- `user_model_subscription_loans` / `user_model_subscription_orgs` : le déclencheur du
  lot A et sa fonction partent ; un retardataire sans `subscription_id` est rempli depuis
  `(sub, famille)`, un orphelin (aucun abonnement, donc inerte) est supprimé ;
  `subscription_id` passe NOT NULL ; la clé devient `(subscription_id, org_id)`
  (`<table>_compte_pkey`), et un index `idx_<table>_sub (sub)` remplace l'ancienne clé
  pour la fusion de comptes.

Idempotente : chaque ordre se juge au catalogue, rien n'est pris là où c'est fait (une
base née après ce lot naît dans cet état, `db/schema/runs.py`).

**Verrous.** `AccessExclusiveLock` bref sur les trois tables (petites), `lock_timeout` 5 s.

**Ordre avec le code : APRÈS le tag qui porte le lot A (`20261230_0935_abo_comptes`), une fois
qu'il est seul servi, et AVANT le tag qui porte ce lot-ci.** Le code d'avant le lot A
arbitre sur `ON CONFLICT (sub, famille)` (`upsert_sandbox`) et écrit des prêts sans
`subscription_id` : il lèverait sous cette clé, et y revenir n'est plus possible une fois
ce lot joué. Le code du lot A tourne sous les deux clés ; tant que ce lot n'est pas joué,
un second compte se refuse (la PK `(sub, famille)`), et la connexion sans identifiant
reconnecte le compte existant. Le code de ce lot-ci repointe les comptes d'une fusion
sans dédoublonner (`migrate_sub`) : l'ancienne clé la ferait échouer.

Retour arrière : lève (irréversible dès qu'une personne a deux comptes d'une famille).

Révision : 20261230_0940_abo_comptes_pk
Précédente : 20261230_0935_abo_comptes
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "20261230_0940_abo_comptes_pk"
down_revision = "20261230_0935_abo_comptes"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"

_FONCTION = "oto_compte_d_abonnement"
_LIEES = (("user_model_subscription_loans", "trg_loans_compte"),
          ("user_model_subscription_orgs", "trg_orgs_compte"))


def _contrainte(nom: str) -> bool:
    return op.get_bind().execute(
        text("SELECT 1 FROM pg_constraint WHERE conname = :nom"), {"nom": nom}
    ).first() is not None


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    # 1. Le compte : `id` devient la clé, `(sub, famille)` un simple index.
    if _contrainte("user_model_subscriptions_pkey"):
        op.execute("ALTER TABLE user_model_subscriptions "
                   "DROP CONSTRAINT user_model_subscriptions_pkey")
    if not _contrainte("user_model_subscriptions_compte_pkey"):
        op.execute("ALTER TABLE user_model_subscriptions "
                   "ADD CONSTRAINT user_model_subscriptions_compte_pkey PRIMARY KEY (id)")
    if _contrainte("user_model_subscriptions_id_key"):
        op.execute("ALTER TABLE user_model_subscriptions "
                   "DROP CONSTRAINT user_model_subscriptions_id_key")
    op.execute("CREATE INDEX IF NOT EXISTS idx_user_model_subscriptions_sub "
               "ON user_model_subscriptions (sub, famille)")
    # 2. Les prêts et les ouvertures : la clé passe au compte.
    for table, declencheur in _LIEES:
        op.execute(f"DROP TRIGGER IF EXISTS {declencheur} ON {table}")
        op.execute(f"""UPDATE {table} t
                          SET subscription_id = (SELECT MIN(ab.id)
                                                   FROM user_model_subscriptions ab
                                                  WHERE ab.sub = t.sub
                                                    AND ab.famille = t.famille)
                        WHERE t.subscription_id IS NULL""")
        op.execute(f"DELETE FROM {table} WHERE subscription_id IS NULL")
        op.execute(f"ALTER TABLE {table} ALTER COLUMN subscription_id SET NOT NULL")
        if _contrainte(f"{table}_pkey"):
            op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {table}_pkey")
        if not _contrainte(f"{table}_compte_pkey"):
            op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {table}_compte_pkey "
                       "PRIMARY KEY (subscription_id, org_id)")
        # La PK `(sub, famille, org_id)` servait aussi la fusion de comptes
        # (`migrate_sub` réécrit `sub` d'un bloc) : un index par personne la remplace.
        op.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_sub ON {table} (sub)")
    op.execute(f"DROP FUNCTION IF EXISTS {_FONCTION}()")


def downgrade() -> None:
    raise RuntimeError(
        "20261230_0940_abo_comptes_pk est irréversible : une personne peut avoir "
        "plusieurs comptes d'une même famille, que la clé (sub, famille) refuserait")
