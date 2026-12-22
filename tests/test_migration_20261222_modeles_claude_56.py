"""Les révisions `20261222_1215_eteints_claude_56` puis `20261222_1220_modeles_claude_56`,
jouées sur une vraie base : une 5.5 éteinte éteint aussi la 5.6 ; les agents et campagnes
posés sur la 5 ou la 5.5 passent au modèle courant ; aucun agent arrêté par un modèle
éteint ne repart ; les travaux ne bougent pas ; le retour arrière rend la 5.5.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261222_1200_lect_purge_definer"
_ETEINTS = "20261222_1215_eteints_claude_56"
_REVISION = "20261222_1220_modeles_claude_56"
O5, O55, O56 = "claude-opus-5", "claude-opus-5-5", "claude-opus-5-6"
S5, S55, S56 = "claude-sonnet-5", "claude-sonnet-5-5", "claude-sonnet-5-6"
H45, H55 = "claude-haiku-4-5", "claude-haiku-5-5"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


class Base:
    """Une base à l'état d'avant, et ce qu'il faut pour y poser et y relire."""

    def __init__(self, c):
        self.c, self._fid = c, 0

    def org(self, *eteints):
        return self.c.execute("INSERT INTO orgs (name, disabled_models) VALUES ('banc-56', %s)"
                              " RETURNING id", (list(eteints),)).fetchone()[0]

    def eteints(self, org):
        return self.c.execute("SELECT disabled_models FROM orgs WHERE id = %s",
                              (org,)).fetchone()[0]

    def agent(self, org, model, prete=None):
        return self.c.execute(
            "INSERT INTO runner_triggers (org_id, sub, procedure, tools, tz, model, enabled, "
            "forfait_prete_model) VALUES (%s, 'proprio', 'veille', '[]'::jsonb, 'UTC', %s, "
            "false, %s) RETURNING id", (org, model, prete)).fetchone()[0]

    def flotte(self, org, model):
        self._fid += 1
        fid = 560000 + self._fid
        self.c.execute("INSERT INTO runner_fleets (id, org_id, sub, label, procedure, tools, "
                       "model) VALUES (%s, %s, 'proprio', 'f', 'p', '[]'::jsonb, %s)",
                       (fid, org, model))
        return fid

    def modeles(self, tid):
        return self.c.execute("SELECT model, forfait_prete_model FROM runner_triggers "
                              "WHERE id = %s", (tid,)).fetchone()

    def modele_flotte(self, fid):
        return self.c.execute("SELECT model FROM runner_fleets WHERE id = %s",
                              (fid,)).fetchone()[0]


@pytest.fixture
def base(live, pg_module_dsn):
    import psycopg
    from alembic import command
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        for t in ("runner_fleets", "runner_triggers"):
            c.execute(f"DELETE FROM {t}")
        command.stamp(_alembic(), _PRECEDENTE)
        yield Base(c)


def _monter(cible=_REVISION):
    from alembic import command
    command.upgrade(_alembic(), cible)


def _redescendre(cible=_PRECEDENTE):
    from alembic import command
    command.downgrade(_alembic(), cible)


@pytest.mark.parametrize("avant,apres", [(S5, S56), (S55, S56), (O5, O56), (O55, O56),
                                         (H45, H55)])
def test_chaque_id_d_avant_devient_le_courant_pret_compris(base, avant, apres):
    org = base.org()
    seul, prete, flotte = (base.agent(org, avant), base.agent(org, avant, prete=avant),
                           base.flotte(org, avant))
    _monter()
    assert base.modeles(seul) == (apres, None)
    assert base.modeles(prete) == (apres, apres), "les deux ensemble : le prêt reste vivant"
    assert base.modele_flotte(flotte) == apres


def test_le_reste_ne_bouge_pas(base):
    org = base.org()
    ids = {m: base.agent(org, m) for m in ("mistral-small-2603", None, S56, O56, H55)}
    abonnement = base.agent(org, "sub:opus", prete="sub:opus")
    charge = {"procedure": "p", "model": O55, "model_family": "anthropic"}
    travail = base.c.execute("INSERT INTO runner_jobs (org_id, kind, status, payload) VALUES "
                             "(%s, 'start', 'pending', %s::jsonb) RETURNING id",
                             (org, json.dumps(charge))).fetchone()[0]
    _monter()
    assert {m: base.modeles(i)[0] for m, i in ids.items()} == {m: m for m in ids}
    assert base.modeles(abonnement) == ("sub:opus", "sub:opus")
    assert base.c.execute("SELECT payload FROM runner_jobs WHERE id = %s",
                          (travail,)).fetchone()[0] == charge


def test_une_5_5_eteinte_eteint_la_5_6_sans_rien_rallumer(base):
    opus, les_deux, deja, d_avant, vierge = (
        base.org(O55), base.org(S55, O55), base.org(O55, O56), base.org(O5, H45), base.org())
    _monter(_ETEINTS)
    assert base.eteints(opus) == [O55, O56]
    assert base.eteints(les_deux) == [S55, O55, S56, O56]
    assert base.eteints(deja) == [O55, O56], "une seule fois"
    assert base.eteints(d_avant) == [O5, H45], "la 5 éteinte ne dit rien de la 5.6"
    assert base.eteints(vierge) == []


def test_un_agent_arrete_reste_arrete(base):
    """Successeur éteint aussi : l'agent bouge et reste arrêté. Successeur allumé : le
    réécrire le relancerait, il ne bouge pas."""
    from oto_mcp.capabilities import _modele
    eteinte_55, eteinte_5 = base.org(O55), base.org(O5, H45)
    suit = base.agent(eteinte_55, O55)
    reste, reste_h = base.agent(eteinte_5, O5, prete=O5), base.agent(eteinte_5, H45)
    tourne, campagne = base.agent(eteinte_5, O55), base.flotte(eteinte_5, O5)
    _monter()
    assert base.modeles(suit)[0] == O56
    assert base.modeles(reste) == (O5, O5) and base.modeles(reste_h)[0] == H45
    assert base.modele_flotte(campagne) == O5
    assert base.modeles(tourne)[0] == O56
    for org, tid, arrete in ((eteinte_55, suit, True), (eteinte_5, reste, True),
                             (eteinte_5, reste_h, True), (eteinte_5, tourne, False)):
        assert _modele.modele_eteint(org, base.modeles(tid)[0]) is arrete


def test_un_agent_de_l_ancienne_5_eteinte_et_de_la_5_5_eteinte_suit(base):
    org = base.org(O5, O55)
    tid = base.agent(org, O5)
    _monter()
    assert base.modeles(tid)[0] == O56 and O56 in base.eteints(org)


def test_le_retour_arriere_rend_la_5_5_et_se_rejoue(base):
    org, eteinte = base.org(), base.org(O55)
    de_5, de_55 = base.agent(org, S5), base.agent(org, O55, prete=O55)
    haiku, campagne = base.agent(org, H45), base.flotte(org, S55)
    arrete = base.agent(eteinte, O55)
    _monter()
    _redescendre()
    assert base.modeles(de_5)[0] == S55, "plusieurs ids vers un : la 5 revient en 5.5"
    assert base.modeles(de_55) == (O55, O55)
    assert base.modeles(haiku)[0] == H55
    assert base.modele_flotte(campagne) == S55
    assert base.modeles(arrete)[0] == O55 and O55 in base.eteints(eteinte)
    _monter()
    assert base.modeles(de_5)[0] == S56 and base.modeles(arrete)[0] == O56
    assert base.eteints(eteinte) == [O55, O56]


def test_ce_que_la_revision_ecrit_le_catalogue_le_sert():
    from alembic.script import ScriptDirectory
    from oto_mcp import runner_models
    module = ScriptDirectory.from_config(_alembic()).get_revision(_REVISION).module
    for _ancien, neuf in module._REMPLACES:
        assert runner_models.famille(neuf) == "anthropic", neuf
