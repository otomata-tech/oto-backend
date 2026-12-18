"""Le rôle applicatif (docs/role-applicatif.md) : deux régimes déclarés par
`OTO_MCP_APP_ROLE`. Absente, rien ne change — le démarrage joue le schéma. Posée, le
démarrage ne joue plus aucun DDL, et l'étape des migrations (`oto-mcp base preparer`,
`oto-mcp migrer`) se joue sous l'URL du propriétaire."""
from __future__ import annotations

import os

import pytest

from oto_mcp import preparer_base, role_applicatif, server

ROLE, URL = role_applicatif.REGIME, role_applicatif.URL_DES_MIGRATIONS


@pytest.fixture(autouse=True)
def _environnement(monkeypatch):
    monkeypatch.delenv(ROLE, raising=False)
    monkeypatch.delenv(URL, raising=False)
    monkeypatch.setattr(server, "_PREPARED", False, raising=False)


# --- l'URL des migrations ---------------------------------------------------------------

def test_sans_role_rien_ne_change(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://service.invalid/b")
    assert role_applicatif.role_declare() is None
    assert role_applicatif.prendre_l_url_des_migrations() == "DATABASE_URL"
    assert os.environ["DATABASE_URL"] == "postgresql://service.invalid/b"


def test_role_declare_l_url_du_proprietaire_remplace_celle_du_service(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid/b")
    monkeypatch.setenv(ROLE, "oto_app")
    monkeypatch.setenv(URL, "postgresql://proprietaire.invalid/b")
    assert role_applicatif.prendre_l_url_des_migrations() == URL
    assert os.environ["DATABASE_URL"] == "postgresql://proprietaire.invalid/b"


@pytest.mark.parametrize("valeur", [None, "", "  "])
def test_role_declare_sans_url_du_proprietaire_refuse(monkeypatch, valeur):
    monkeypatch.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid/b")
    monkeypatch.setenv(ROLE, "oto_app")
    if valeur is not None:
        monkeypatch.setenv(URL, valeur)
    with pytest.raises(role_applicatif.RegimeIncoherent, match=URL):
        role_applicatif.prendre_l_url_des_migrations()
    assert os.environ["DATABASE_URL"] == "postgresql://role-applicatif.invalid/b"


def test_un_role_vide_est_le_regime_d_avant(monkeypatch):
    monkeypatch.setenv(ROLE, "  ")
    assert role_applicatif.role_declare() is None


# --- le démarrage -----------------------------------------------------------------------

def _compter_init_db(monkeypatch) -> list[int]:
    appels: list[int] = []
    monkeypatch.setattr(server.db, "init_db", lambda: appels.append(1))
    return appels


def test_sans_role_le_demarrage_joue_le_schema(monkeypatch):
    appels = _compter_init_db(monkeypatch)
    server._prepare_database()
    assert appels == [1]


def test_role_declare_le_demarrage_ne_joue_aucun_ddl(monkeypatch, caplog):
    monkeypatch.setenv(ROLE, "oto_app")
    appels = _compter_init_db(monkeypatch)
    with caplog.at_level("INFO", logger="oto_mcp"):
        server._prepare_database()
    assert appels == []
    assert "boot: schéma non joué" in caplog.text


@pytest.mark.parametrize("role", [None, "oto_app"])
def test_l_url_du_proprietaire_dans_le_service_refuse_le_demarrage(monkeypatch, role):
    if role:
        monkeypatch.setenv(ROLE, role)
    monkeypatch.setenv(URL, "postgresql://proprietaire.invalid/b")
    appels = _compter_init_db(monkeypatch)
    with pytest.raises(role_applicatif.RegimeIncoherent, match="environnement du service"):
        server._prepare_database()
    assert appels == []


# --- `oto-mcp base preparer` ------------------------------------------------------------

def test_preparer_refuse_un_regime_a_moitie_pose(monkeypatch, capsys):
    monkeypatch.setenv(ROLE, "oto_app")
    assert preparer_base.main(["preparer"]) == 1
    assert "REFUS" in capsys.readouterr().err


def test_preparer_exige_sa_sous_commande(capsys):
    assert preparer_base.main([]) == 2
    assert preparer_base.main(["autre"]) == 2


def test_preparer_joue_le_schema_du_demarrage_sous_le_proprietaire(pg_module_dsn, monkeypatch):
    """Sur une vraie base neuve : la commande pose le schéma ENTIER du démarrage (la tête
    Alembic comprise), sous l'URL du propriétaire, alors que `DATABASE_URL` désigne une
    base injoignable — celle du service, qui n'est jamais lue."""
    import psycopg

    monkeypatch.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid:1/nope")
    monkeypatch.setenv(ROLE, "oto_app")
    monkeypatch.setenv(URL, pg_module_dsn)
    assert preparer_base.main(["preparer"]) == 0
    with psycopg.connect(pg_module_dsn) as conn:
        tables = conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname = "
                              "current_schema()").fetchone()[0]
        version = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    assert tables > 100 and len(version) == 1
