"""Les révisions `20261218_1000_abo_comptes` (lot A) et `20261218_1005_abo_comptes_pk`
(lot B) : plusieurs comptes d'abonnement par personne et par famille.

Joué sur une vraie base ramenée à la forme d'AVANT (clé `(sub, famille)`, prêts et
ouvertures sans `subscription_id`) :

1. le lot A numérote chaque compte, remplit `subscription_id` des prêts et ouvertures,
   et laisse l'ANCIEN code écrire comme avant (`ON CONFLICT (sub, famille)`, un prêt
   sans `subscription_id`, que le déclencheur remplit) ; son retour arrière retire tout ;
2. le lot B fait de `id` la clé, de `(subscription_id, org_id)` celle des prêts et
   ouvertures, retire déclencheur et fonction — et un second compte devient possible ;
3. rejoué, rien ne bouge (idempotence) ; la forme finale est celle d'une base neuve.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261217_1500_apps_arbres"
_LOT_A = "20261218_1000_abo_comptes"
_LOT_B = "20261218_1005_abo_comptes_pk"
_F = "claude_subscription"
_LIEES = ("user_model_subscription_loans", "user_model_subscription_orgs")


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _forme(dsn):
    """Les clés et colonnes qui changent, lues au catalogue."""
    import psycopg
    with psycopg.connect(dsn) as c:
        cles = dict(c.execute(
            "SELECT conrelid::regclass::text, conname FROM pg_constraint "
            "WHERE contype = 'p' AND conrelid::regclass::text = ANY(%s)",
            (["user_model_subscriptions", *_LIEES],)).fetchall())
        colonnes = {(t, col) for t, col in c.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE (table_name = 'user_model_subscriptions' "
            "       AND column_name IN ('id', 'label', 'servi_at')) "
            "   OR (table_name = ANY(%s) AND column_name = 'subscription_id')",
            (list(_LIEES),)).fetchall()}
        fonction = c.execute("SELECT 1 FROM pg_proc WHERE proname = "
                             "'oto_compte_d_abonnement'").fetchone() is not None
    return cles, colonnes, fonction


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée (forme finale), ramenée à la forme d'avant, avec deux personnes
    abonnées, un prêt et une ouverture — estampillée à la révision précédente."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("ALTER TABLE user_model_subscriptions "
                  "DROP CONSTRAINT user_model_subscriptions_compte_pkey")
        c.execute("DROP INDEX IF EXISTS idx_user_model_subscriptions_sub")
        c.execute("ALTER TABLE user_model_subscriptions DROP COLUMN id, "
                  "DROP COLUMN label, DROP COLUMN servi_at")
        c.execute("ALTER TABLE user_model_subscriptions "
                  "ADD CONSTRAINT user_model_subscriptions_pkey PRIMARY KEY (sub, famille)")
        for t in _LIEES:
            c.execute(f"ALTER TABLE {t} DROP CONSTRAINT {t}_compte_pkey")
            c.execute(f"ALTER TABLE {t} DROP COLUMN subscription_id")
            c.execute(f"ALTER TABLE {t} ADD CONSTRAINT {t}_pkey "
                      "PRIMARY KEY (sub, famille, org_id)")
        for org in (8801, 8802):
            c.execute("INSERT INTO orgs (id, name) VALUES (%s, 'o') ON CONFLICT DO NOTHING",
                      (org,))
        for sub in ("mig-a", "mig-b"):
            c.execute("INSERT INTO user_model_subscriptions (sub, famille, sandbox_id, "
                      "statut) VALUES (%s, %s, %s, 'connected')", (sub, _F, f"sb-{sub}"))
        c.execute("INSERT INTO user_model_subscription_loans (sub, famille, org_id) "
                  "VALUES ('mig-a', %s, 8801)", (_F,))
        c.execute("INSERT INTO user_model_subscription_orgs (sub, famille, org_id) "
                  "VALUES ('mig-b', %s, 8801)", (_F,))
        # Un prêt ORPHELIN (sans abonnement) : inerte, le lot B le retire.
        c.execute("INSERT INTO user_model_subscription_loans (sub, famille, org_id) "
                  "VALUES ('mig-sans', %s, 8801)", (_F,))
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_lot_A_puis_B_et_l_ancien_code_entre_les_deux(base_d_avant):
    import psycopg
    from alembic import command

    cles, colonnes, _ = _forme(base_d_avant)
    assert cles["user_model_subscriptions"] == "user_model_subscriptions_pkey"
    assert not colonnes

    # ── lot A ────────────────────────────────────────────────────────────────
    command.upgrade(_alembic(), _LOT_A)
    with psycopg.connect(base_d_avant) as c:
        ids = dict(c.execute("SELECT sub, id FROM user_model_subscriptions").fetchall())
        assert all(ids.values()), "chaque compte d'avant a son identifiant"
        assert c.execute("SELECT sandbox_id FROM user_model_subscriptions "
                         "WHERE sub = 'mig-a'").fetchone()[0] == "sb-mig-a", \
            "un compte d'avant GARDE son sandbox"
        assert c.execute("SELECT subscription_id FROM user_model_subscription_loans "
                         "WHERE sub = 'mig-a'").fetchone()[0] == ids["mig-a"]
        assert c.execute("SELECT subscription_id FROM user_model_subscription_orgs "
                         "WHERE sub = 'mig-b'").fetchone()[0] == ids["mig-b"]
        # L'ANCIEN code, sous le lot A : son arbitre tient, son prêt se remplit.
        c.execute("INSERT INTO user_model_subscriptions (sub, famille, sandbox_id) "
                  "VALUES ('mig-a', %s, 'sb-x') ON CONFLICT (sub, famille) "
                  "DO UPDATE SET sandbox_id = EXCLUDED.sandbox_id", (_F,))
        c.execute("INSERT INTO user_model_subscription_loans (sub, famille, org_id) "
                  "VALUES ('mig-a', %s, 8802)", (_F,))
        assert c.execute("SELECT subscription_id FROM user_model_subscription_loans "
                         "WHERE org_id = 8802").fetchone()[0] == ids["mig-a"], \
            "le déclencheur remplit le prêt que l'ancien code écrit sans compte"
        c.execute("UPDATE user_model_subscriptions SET sandbox_id = 'sb-mig-a' "
                  "WHERE sub = 'mig-a'")

    command.downgrade(_alembic(), _PRECEDENTE)
    assert _forme(base_d_avant)[1:] == (set(), False), "le retour arrière retire tout"
    command.upgrade(_alembic(), _LOT_A)
    command.upgrade(_alembic(), _LOT_A)

    # ── lot B ────────────────────────────────────────────────────────────────
    command.upgrade(_alembic(), _LOT_B)
    cles, colonnes, fonction = _forme(base_d_avant)
    assert cles == {"user_model_subscriptions": "user_model_subscriptions_compte_pkey",
                    "user_model_subscription_loans": "user_model_subscription_loans_compte_pkey",
                    "user_model_subscription_orgs": "user_model_subscription_orgs_compte_pkey"}
    assert not fonction, "déclencheur et fonction partent avec la bascule"
    with psycopg.connect(base_d_avant) as c:
        assert c.execute("SELECT count(*) FROM user_model_subscription_loans "
                         "WHERE sub = 'mig-sans'").fetchone()[0] == 0, "l'orphelin part"
        assert c.execute("SELECT count(*) FROM user_model_subscription_loans "
                         "WHERE subscription_id IS NULL").fetchone()[0] == 0
        c.execute("INSERT INTO user_model_subscriptions (sub, famille, statut) "
                  "VALUES ('mig-a', %s, 'disconnected')", (_F,))
        assert c.execute("SELECT count(*) FROM user_model_subscriptions "
                         "WHERE sub = 'mig-a'").fetchone()[0] == 2, \
            "un SECOND compte de la même famille"
        c.rollback()

    # Rejouée : rien ne bouge. Et la forme est celle d'une base neuve.
    command.stamp(_alembic(), _LOT_A)
    command.upgrade(_alembic(), _LOT_B)
    assert _forme(base_d_avant)[0] == cles


def test_le_retour_arriere_du_lot_B_leve(base_d_avant):
    from alembic import command
    with pytest.raises(RuntimeError, match="irréversible"):
        command.downgrade(_alembic(), _LOT_A)
