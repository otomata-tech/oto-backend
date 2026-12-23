"""La révision `20261222_2335_effac_closes` : les demandes d'effacement déjà closes perdent
ce qu'elles gardent d'une personne (docs/effacement-d-org.md, « Ce que garde une demande
close »).

Sur une base d'AVANT, des demandes closes sous l'ancien code, qui portent tout. Jouée comme
la livraison la joue en régime de rôle applicatif (`oto-mcp migrer`, sous le propriétaire,
la table des droits rejouée), puis relue sous le RÔLE, par le code du service : les closes
sont vidées comme à leur clôture ; les vivantes, et celle en échec d'une org qui n'est pas
effacée, gardent tout ; rejouée, elle n'écrit rien ; le retour arrière lève.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261222_1200_lect_purge_definer"
_REVISION = "20261222_2335_effac_closes"
EFFACEE, VIVE, CLOSE = 910001, 910002, 910003

# (org, état) : ce qui se vide, ce qui reste.
VIDEES = [(EFFACEE, "cancelled"), (EFFACEE, "expired"), (EFFACEE, "failed"), (EFFACEE, "done"),
          (CLOSE, "cancelled"), (CLOSE, "expired")]
GARDEES = [(VIVE, "failed"), (VIVE, "requested"), (CLOSE, "scheduled"), (910004, "running")]
_RETIRE = {"org_name": None, "reason": None, "requested_by": "", "confirm_sub": None,
           "confirm_email": None, "cancelled_by": None, "snapshot": None, "token_hash": None,
           "last_error": None}


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _script():
    from alembic.script import ScriptDirectory
    return ScriptDirectory.from_config(_alembic()).get_revision(_REVISION)


def test_la_revision_est_au_registre_et_suit_la_precedente():
    rev = _script()
    assert rev is not None and rev.down_revision == _PRECEDENTE
    assert len(_REVISION) <= 32 and Path(rev.path).stem == _REVISION


@pytest.fixture(scope="module")
def base_d_avant(dsn_role_applicatif, pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        for org, etat in (*VIDEES, *GARDEES):
            c.execute(
                "INSERT INTO org_erasures (org_id, state, via, reason, requested_by, token_hash, "
                "confirm_sub, confirm_email, org_name, cancelled_by, attempts, last_error, "
                "snapshot, plan, receipt, confirmed_at) VALUES (%s, %s, 'operator', "
                "'perso motif', 'perso-demandeur', %s, 'perso-titulaire', 'perso@exemple.test', "
                "'perso org', 'perso-annuleur', 2, 'perso erreur', %s, '{\"n\": 1}', "
                "'{\"n\": 2}', NOW())",
                (org, etat, f"perso-{org}-{etat}", json.dumps({"partants": ["perso-x"]})))
        # Une demande close sous la règle : rien à y retirer.
        c.execute("INSERT INTO org_erasures (org_id, state, via, requested_by) "
                  "VALUES (%s, 'cancelled', 'owner', '')", (VIVE,))
    return dsn_role_applicatif, pg_module_dsn


def _lignes(dsn: str) -> dict:
    with psycopg.connect(dsn, row_factory=dict_row) as c:
        return {(r["org_id"], r["state"]): r for r in c.execute(
            "SELECT * FROM org_erasures WHERE requested_by <> '' OR plan IS NOT NULL")}


def test_les_closes_se_vident_et_les_autres_gardent_tout(base_d_avant, monkeypatch, capsys):
    from alembic import command

    from oto_mcp import migrer, role_applicatif
    from oto_mcp.effacement import demandes

    role_dsn, proprietaire = base_d_avant
    avant = _lignes(role_dsn)
    assert set(avant) == {*VIDEES, *GARDEES}
    retrait = _script().module.RETRAIT
    # Le rôle applicatif sait la même écriture, au même compte : aucun droit de plus.
    with psycopg.connect(role_dsn) as c:
        assert c.execute(retrait).rowcount == len(VIDEES)
        c.rollback()

    with psycopg.connect(role_dsn) as c:
        role = c.execute("SELECT current_user").fetchone()[0]
    with monkeypatch.context() as m:
        m.setenv("DATABASE_URL", proprietaire)
        command.stamp(_alembic(), _PRECEDENTE)
        m.setenv("DATABASE_URL", role_dsn)
        m.setenv(role_applicatif.REGIME, role)
        m.setenv("OTO_MCP_MIGRATION_DATABASE_URL", proprietaire)
        assert migrer.main(["upgrade", _REVISION]) == 0

    apres = _lignes(role_dsn)
    for cle in VIDEES:
        assert {k: apres[cle][k] for k in _RETIRE} == _RETIRE, cle
        assert "perso" not in repr(apres[cle]), cle
        # L'état, l'origine, les dates et les nombres restent.
        assert {k: v for k, v in apres[cle].items() if k not in _RETIRE} == \
               {k: v for k, v in avant[cle].items() if k not in _RETIRE}, cle
    for cle in GARDEES:
        assert apres[cle] == avant[cle], cle
    # Le service relit une demande vidée sous son rôle.
    assert demandes.derniere(EFFACEE)["requested_by"] == ""

    # Rejouée : aucune ligne réécrite.
    with psycopg.connect(proprietaire) as c:
        assert c.execute(retrait).rowcount == 0
    with monkeypatch.context() as m:
        m.setenv("DATABASE_URL", proprietaire)
        with pytest.raises(Exception, match="ne se restituent pas"):
            command.downgrade(_alembic(), _PRECEDENTE)
