"""Les révisions `20270101_2100_abo_comptes` (lot A) et `20270101_2200_abo_comptes_pk`
(lot B) : plusieurs comptes d'abonnement par personne et par famille.

Joué sur une vraie base ramenée à la forme d'AVANT (clé `(sub, famille)`, ni `id`, ni
`subscription_id`) :

1. le lot A numérote chaque compte, remplit `subscription_id` des prêts et ouvertures,
   et laisse l'ANCIEN code écrire comme avant (`ON CONFLICT (sub, famille)`, un prêt
   sans `subscription_id`, que le déclencheur remplit) ; son retour arrière retire tout ;
2. entre les deux lots, un second compte se refuse par un refus nommé (`UnSeulCompte`) ;
3. le lot B fait de `id` la clé, de `(subscription_id, org_id)` celle des prêts et
   ouvertures, retire déclencheur et fonction — et un second compte devient possible ;
4. la base montée a la forme d'une base neuve ; rejoué, rien ne bouge ; son retour
   arrière lève.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261230_0900_don_a_allumer"
_LOT_A = "20270101_2100_abo_comptes"
_LOT_B = "20270101_2200_abo_comptes_pk"
_F = "claude_subscription"
_LIEES = ("user_model_subscription_loans", "user_model_subscription_orgs")
_TABLES = ["user_model_subscriptions", *_LIEES]


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _forme(dsn):
    """Colonnes, contraintes et index des trois tables, lus au catalogue."""
    import psycopg
    with psycopg.connect(dsn) as c:
        colonnes = set(c.execute(
            "SELECT table_name, column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = ANY(%s)", (_TABLES,)).fetchall())
        contraintes = set(c.execute(
            "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) "
            "FROM pg_constraint WHERE conrelid::regclass::text = ANY(%s)",
            (_TABLES,)).fetchall())
        index = set(c.execute(
            "SELECT tablename, indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = current_schema() AND tablename = ANY(%s)",
            (_TABLES,)).fetchall())
    return colonnes, contraintes, index


def _declencheurs(dsn):
    import psycopg
    with psycopg.connect(dsn) as c:
        noms = {r[0] for r in c.execute(
            "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal "
            "AND tgrelid::regclass::text = ANY(%s)", (_TABLES,)).fetchall()}
        fonction = c.execute("SELECT 1 FROM pg_proc WHERE proname = "
                             "'oto_compte_d_abonnement'").fetchone() is not None
    return noms, fonction


@pytest.fixture(scope="module")
def forme_neuve(live, pg_module_dsn):
    """La forme d'une base NEUVE, lue avant que ce module ne la défasse."""
    assert _declencheurs(pg_module_dsn) == (set(), False)
    return _forme(pg_module_dsn)


@pytest.fixture(scope="module")
def base_d_avant(forme_neuve, pg_module_dsn):
    """La base ramenée à la forme d'avant, avec deux personnes abonnées, un prêt et une
    ouverture — estampillée à la révision précédente."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("ALTER TABLE user_model_subscriptions DROP COLUMN id, "
                  "DROP COLUMN label, DROP COLUMN servi_at")
        c.execute("DROP INDEX idx_user_model_subscriptions_sub")
        c.execute("ALTER TABLE user_model_subscriptions "
                  "ADD CONSTRAINT user_model_subscriptions_pkey PRIMARY KEY (sub, famille)")
        for t in _LIEES:
            # La clé `(subscription_id, org_id)` part avec sa colonne.
            c.execute(f"ALTER TABLE {t} DROP COLUMN subscription_id")
            c.execute(f"DROP INDEX idx_{t}_sub")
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


def test_le_lot_A_numerote_et_laisse_l_ancien_code_ecrire(base_d_avant):
    import psycopg
    from alembic import command

    avant = _forme(base_d_avant)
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
        assert c.execute("SELECT subscription_id FROM user_model_subscription_loans "
                         "WHERE sub = 'mig-sans'").fetchone()[0] is None
        # L'ANCIEN code, sous le lot A : son arbitre tient, son prêt se remplit.
        c.execute("INSERT INTO user_model_subscriptions (sub, famille, sandbox_id) "
                  "VALUES ('mig-a', %s, 'sb-x') ON CONFLICT (sub, famille) "
                  "DO UPDATE SET sandbox_id = EXCLUDED.sandbox_id", (_F,))
        c.execute("INSERT INTO user_model_subscription_loans (sub, famille, org_id) "
                  "VALUES ('mig-a', %s, 8802)", (_F,))
        assert c.execute("SELECT subscription_id FROM user_model_subscription_loans "
                         "WHERE org_id = 8802").fetchone()[0] == ids["mig-a"], \
            "le déclencheur remplit le prêt que l'ancien code écrit sans compte"

        # L'ANCIEN code fusionne deux abonnés : il efface l'un, puis repointe `sub`. Le prêt
        # repris ne doit pas garder l'identifiant du compte effacé.
        c.execute("DELETE FROM user_model_subscriptions WHERE sub = 'mig-a'")
        c.execute("UPDATE user_model_subscription_loans SET sub = 'mig-b' "
                  "WHERE sub = 'mig-a'")
        assert {r[0] for r in c.execute(
            "SELECT subscription_id FROM user_model_subscription_loans "
            "WHERE sub = 'mig-b'")} == {ids["mig-b"]}

    montee = _forme(base_d_avant)
    assert _declencheurs(base_d_avant) == ({"trg_loans_compte", "trg_orgs_compte"}, True)

    # Rejouée : rien ne bouge.
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _LOT_A)
    assert _forme(base_d_avant) == montee

    command.downgrade(_alembic(), _PRECEDENTE)
    assert _forme(base_d_avant) == avant, "le retour arrière retire tout"
    assert _declencheurs(base_d_avant) == (set(), False)


def test_le_lot_B_bascule_la_cle_et_ouvre_le_second_compte(base_d_avant, forme_neuve):
    import psycopg
    from alembic import command

    from oto_mcp.db import user_subscriptions as US

    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _LOT_A)
    with pytest.raises(US.UnSeulCompte):
        US.ouvrir_compte("mig-a", _F)
    ancien = US.get_subscription("mig-a", _F)

    command.upgrade(_alembic(), _LOT_B)
    assert _forme(base_d_avant) == forme_neuve, "une base montée = une base neuve"
    assert _declencheurs(base_d_avant) == (set(), False), \
        "déclencheur et fonction partent avec la bascule"
    with psycopg.connect(base_d_avant) as c:
        assert c.execute("SELECT count(*) FROM user_model_subscription_loans "
                         "WHERE sub = 'mig-sans'").fetchone()[0] == 0, "l'orphelin part"
        assert c.execute("SELECT count(*) FROM user_model_subscription_loans "
                         "WHERE sub = 'mig-a' AND subscription_id = %s",
                         (ancien["id"],)).fetchone()[0] == 2
    second = US.ouvrir_compte("mig-a", _F)
    assert [c["id"] for c in US.comptes("mig-a", _F)] == [ancien["id"], second["id"]]
    assert US.get_subscription("mig-a", _F)["sandbox_id"] == ancien["sandbox_id"]

    # Rejouée : rien ne bouge.
    command.stamp(_alembic(), _LOT_A)
    command.upgrade(_alembic(), _LOT_B)
    assert _forme(base_d_avant) == forme_neuve

    with pytest.raises(RuntimeError, match="irréversible"):
        command.downgrade(_alembic(), _LOT_A)
