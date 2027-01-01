"""La révision `20270102_0300_eteints_claude_56`, jouée sur une vraie base : une 5.5 éteinte
éteint aussi la 5.6, sans rien rallumer ; les agents en place ne bougent pas ; la colonne
`modele_avant` naît et part, et un modèle choisi par une personne l'efface.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20270102_0200_repli_modeles"
_ETEINTS = "20270102_0300_eteints_claude_56"
O5, O55, O56 = "claude-opus-5", "claude-opus-5-5", "claude-opus-5-6"
S55, S56, H45 = "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-haiku-4-5"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _monter():
    from alembic import command
    command.upgrade(_alembic(), _ETEINTS)


def _redescendre():
    from alembic import command
    command.downgrade(_alembic(), _PRECEDENTE)


@pytest.fixture
def base(live, pg_module_dsn):
    import psycopg
    from alembic import command
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        for t in ("runner_fleets", "runner_triggers"):
            c.execute(f"DELETE FROM {t}")
        command.stamp(_alembic(), _PRECEDENTE)
        yield c


def _org(c, *eteints):
    return c.execute("INSERT INTO orgs (name, disabled_models) VALUES ('banc-56', %s) "
                     "RETURNING id", (list(eteints),)).fetchone()[0]


def _eteints(c, org):
    return c.execute("SELECT disabled_models FROM orgs WHERE id = %s", (org,)).fetchone()[0]


def _agent(c, org, model):
    return c.execute(
        "INSERT INTO runner_triggers (org_id, sub, procedure, tools, tz, model, enabled) VALUES "
        "(%s, 'proprio', 'veille', '[]'::jsonb, 'UTC', %s, false) RETURNING id",
        (org, model)).fetchone()[0]


def test_une_5_5_eteinte_eteint_la_5_6_sans_rien_rallumer(base):
    opus, les_deux, deja, d_avant, vierge = (
        _org(base, O55), _org(base, S55, O55), _org(base, O55, O56), _org(base, O5, H45),
        _org(base))
    _monter()
    assert _eteints(base, opus) == [O55, O56]
    assert _eteints(base, les_deux) == [S55, O55, S56, O56]
    assert _eteints(base, deja) == [O55, O56], "une seule fois"
    assert _eteints(base, d_avant) == [O5, H45], "la 5 éteinte ne dit rien de la 5.6"
    assert _eteints(base, vierge) == []


def test_les_agents_en_place_gardent_leur_modele(base):
    org = _org(base)
    ids = {m: _agent(base, org, m) for m in (O5, O55, S55, H45)}
    _monter()
    lus = dict(base.execute("SELECT id, model FROM runner_triggers WHERE org_id = %s",
                            (org,)).fetchall())
    assert lus == {i: m for m, i in ids.items()}


def test_les_colonnes_du_modele_d_avant_naissent_et_partent(base):
    def types():
        return dict(base.execute(
            "SELECT table_name, data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND column_name = 'modele_avant'"
        ).fetchall())
    _monter()
    _redescendre()
    assert types() == {}
    _monter()
    assert types() == {"runner_triggers": "jsonb", "runner_fleets": "jsonb"}


def test_un_modele_choisi_efface_le_modele_d_avant_une_autre_retouche_non(base):
    from oto_mcp import db
    _monter()
    org = _org(base)
    choisi, renomme = _agent(base, org, S56), _agent(base, org, S56)
    base.execute("UPDATE runner_triggers SET modele_avant = '{\"model\": \"claude-sonnet-5-5\"}'")
    db.update_trigger(choisi, org, {"model": S56}, par="proprio")
    db.update_trigger(renomme, org, {"label": "renommé"}, par="proprio")
    lus = dict(base.execute("SELECT id, modele_avant FROM runner_triggers").fetchall())
    assert lus == {choisi: None, renomme: {"model": S55}}


def test_aller_retour_aller_sans_toucher_aux_choix_d_un_admin(base):
    """Le retour ne rallume que ce que la révision a éteint : ni un modèle déjà éteint,
    ni un modèle qu'un admin a éteint (ou re-éteint) depuis."""
    from oto_mcp import db
    ajoute, deja, depuis, repris = (_org(base, O55), _org(base, O55, O56), _org(base),
                                    _org(base, O55))
    _monter()
    assert _eteints(base, ajoute) == [O55, O56]
    db.modeles_eteints.poser(depuis, O56, False)
    db.modeles_eteints.poser(repris, O56, False)     # déjà éteint : désormais son choix
    _redescendre()
    assert _eteints(base, ajoute) == [O55]
    assert _eteints(base, deja) == [O55, O56]
    assert _eteints(base, depuis) == [O56]
    assert _eteints(base, repris) == [O55, O56]
    _monter()
    assert _eteints(base, ajoute) == [O55, O56]
    assert _eteints(base, deja) == [O55, O56]
    from alembic import command
    command.stamp(_alembic(), _PRECEDENTE)
    _monter()                                        # ses ordres rejoués : rien de plus
    assert _eteints(base, ajoute) == [O55, O56]
    _redescendre()
    assert _eteints(base, ajoute) == [O55]
    _monter()
