"""Les révisions `20270101_2100_abo_comptes` (lot A) et `20270101_2200_abo_comptes_pk`
(lot B) : plusieurs comptes d'abonnement par personne et par famille.

Joué sur une vraie base ramenée à la forme d'AVANT (clé `(sub, famille)`, ni `id`, ni
`subscription_id`) :

1. le lot A numérote chaque compte, remplit `subscription_id` des prêts et ouvertures,
   et laisse l'ANCIEN code écrire comme avant (`ON CONFLICT (sub, famille)`, un prêt
   sans `subscription_id`, que le déclencheur remplit) ; son retour arrière retire tout ;
2. entre les deux lots, un second compte se refuse par un refus nommé (`UnSeulCompte`) ;
3. le lot B fait de `id` la clé, de `(subscription_id, org_id)` celle des prêts et
   ouvertures, retire déclencheur et fonction ; la base montée a la forme d'une base
   neuve ; rejoué, rien ne bouge ;
4. son retour arrière rend le lot A à l'identique, et refuse dès qu'une personne a deux
   comptes d'une famille.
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
        for org in (8801, 8802, 8803):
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


@pytest.fixture
def deux_comptes_permis(monkeypatch):
    monkeypatch.setenv("OTO_ABONNEMENT_COMPTES_PAR_PERSONNE", "2")


def _definitions(dsn):
    """Le TEXTE de la fonction et des déclencheurs, tel que la base le rend."""
    import psycopg
    with psycopg.connect(dsn) as c:
        fonction = c.execute("SELECT pg_get_functiondef(oid) FROM pg_proc "
                             "WHERE proname = 'oto_compte_d_abonnement'").fetchall()
        declencheurs = c.execute(
            "SELECT pg_get_triggerdef(oid) FROM pg_trigger WHERE NOT tgisinternal "
            "AND tgrelid::regclass::text = ANY(%s) ORDER BY 1", (_TABLES,)).fetchall()
    return fonction, declencheurs


def _donnees(dsn):
    import psycopg
    with psycopg.connect(dsn) as c:
        return {t: sorted(c.execute(f"SELECT to_jsonb(t)::text FROM {t} t").fetchall())
                for t in _TABLES}


def test_le_lot_B_bascule_la_cle_et_REVIENT(base_d_avant, forme_neuve, caplog,
                                            deux_comptes_permis):
    """Aller, retour, aller, avec des données ; l'ancien code écrit après le retour."""
    import logging

    import psycopg
    from alembic import command

    from oto_mcp.db import user_subscriptions as US

    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _LOT_A)
    with psycopg.connect(base_d_avant, autocommit=True) as c:
        b = c.execute("SELECT id FROM user_model_subscriptions "
                      "WHERE sub = 'mig-b'").fetchone()[0]
        c.execute("INSERT INTO user_model_subscriptions (sub, famille, sandbox_id, statut, "
                  "label) VALUES ('mig-a', %s, 'sb-a2', 'connected', 'Pro') "
                  "ON CONFLICT (sub, famille) DO UPDATE SET label = 'Pro'", (_F,))
        # Une ouverture qui désigne un compte effacé : inerte, elle ne revit pas, même si
        # sa personne a un compte.
        c.execute("INSERT INTO user_model_subscription_orgs (sub, famille, org_id, "
                  "subscription_id) VALUES ('mig-b', %s, 8802, 999999)", (_F,))
    forme_a, textes_a = _forme(base_d_avant), _definitions(base_d_avant)
    assert len(textes_a[0]) == 1 and len(textes_a[1]) == 2
    with pytest.raises(US.UnSeulCompte):
        US.ouvrir_compte("mig-a", _F)

    with caplog.at_level(logging.INFO, logger="alembic.runtime.migration"):
        command.upgrade(_alembic(), _LOT_B)
    assert "user_model_subscription_loans — 1 ligne(s) sans abonnement" in caplog.text
    assert "user_model_subscription_orgs — 1 ligne(s) sans abonnement" in caplog.text
    assert "mig-" not in caplog.text, "un nombre, aucune identité"
    assert _forme(base_d_avant) == forme_neuve, "une base montée = une base neuve"
    assert _declencheurs(base_d_avant) == (set(), False)
    with psycopg.connect(base_d_avant) as c:
        assert c.execute("SELECT count(*) FROM user_model_subscription_loans "
                         "WHERE sub = 'mig-sans'").fetchone()[0] == 0
        assert c.execute("SELECT org_id, subscription_id FROM user_model_subscription_orgs "
                         "WHERE sub = 'mig-b' ORDER BY org_id").fetchall() == [
                             (8801, b)]

    # Rejouée : rien ne bouge.
    donnees = _donnees(base_d_avant)
    command.stamp(_alembic(), _LOT_A)
    command.upgrade(_alembic(), _LOT_B)
    assert (_forme(base_d_avant), _donnees(base_d_avant)) == (forme_neuve, donnees)

    # Le retour : la forme, les textes et les données du lot A.
    command.downgrade(_alembic(), _LOT_A)
    assert _forme(base_d_avant) == forme_a
    assert _definitions(base_d_avant) == textes_a
    assert _donnees(base_d_avant) == donnees
    with psycopg.connect(base_d_avant, autocommit=True) as c:
        # L'ancien code : son arbitre, son prêt sans compte, sa fusion.
        c.execute("INSERT INTO user_model_subscriptions (sub, famille, sandbox_id) "
                  "VALUES ('mig-c', %s, 'sb-c') ON CONFLICT (sub, famille) "
                  "DO UPDATE SET sandbox_id = EXCLUDED.sandbox_id", (_F,))
        c.execute("INSERT INTO user_model_subscriptions (sub, famille, sandbox_id) "
                  "VALUES ('mig-c', %s, 'sb-c2') ON CONFLICT (sub, famille) "
                  "DO UPDATE SET sandbox_id = EXCLUDED.sandbox_id", (_F,))
        c.execute("INSERT INTO user_model_subscription_loans (sub, famille, org_id) "
                  "VALUES ('mig-c', %s, 8803)", (_F,))
        cid, bac = c.execute("SELECT id, sandbox_id FROM user_model_subscriptions "
                             "WHERE sub = 'mig-c'").fetchone()
        lu = lambda: c.execute("SELECT sub, subscription_id FROM "
                               "user_model_subscription_loans WHERE famille = %s AND "
                               "sub IN ('mig-c', 'mig-b')", (_F,)).fetchall()
        assert bac == "sb-c2" and ("mig-c", cid) in lu()
        c.execute("DELETE FROM user_model_subscriptions WHERE sub = 'mig-c'")
        c.execute("UPDATE user_model_subscription_loans SET sub = 'mig-b' "
                  "WHERE sub = 'mig-c'")
        assert set(lu()) == {("mig-b", b)}, "la fusion d'avant suit le compte qui reste"

    command.upgrade(_alembic(), _LOT_B)
    assert _forme(base_d_avant) == forme_neuve


def test_le_retour_REFUSE_des_qu_une_personne_a_deux_comptes(base_d_avant, forme_neuve,
                                                             deux_comptes_permis):
    from alembic import command

    from oto_mcp.db import user_subscriptions as US

    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _LOT_B)
    US.upsert_sandbox("mig-deux", _F, "sb-un")
    second = US.ouvrir_compte("mig-deux", _F)
    US.upsert_sandbox("mig-deux", _F, "sb-deux", compte_id=second["id"])
    avant = (_forme(base_d_avant), _definitions(base_d_avant), _donnees(base_d_avant))
    with pytest.raises(RuntimeError, match=r"1 personne\(s\) ont plusieurs comptes") as e:
        command.downgrade(_alembic(), _LOT_A)
    assert "mig-deux" not in str(e.value)
    assert avant == (_forme(base_d_avant), _definitions(base_d_avant),
                     _donnees(base_d_avant)), "le refus ne change rien"

    # Le compte en trop effacé, le retour passe.
    US.oublier("mig-deux", _F, second["id"])
    command.downgrade(_alembic(), _LOT_A)
    command.upgrade(_alembic(), _LOT_B)
    assert _forme(base_d_avant) == forme_neuve
