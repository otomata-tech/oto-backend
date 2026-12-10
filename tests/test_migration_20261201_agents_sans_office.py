"""La révision `20261201_1720_agents_sans_office`, jouée sur une vraie base.

Décision du 03/12/2026 : l'existant n'est pas rabattu.

1. Aucun partage n'est touché : un partage d'org d'un agent posé d'office en écriture
   (marque de la révision 0035, marque de l'ancien réglage d'org) le reste, permission,
   rôle et MARQUE (`granted_by`) intacts — la suite a besoin de la marque pour le
   reconnaître ; les autres partages (nommé, d'équipe, en lecture, d'une app, reposé par
   un admin) non plus. Le compte à blanc (`db.agents_sans_office.compter_a_blanc`) les
   chiffre, et rend les mêmes nombres avant et après, `reglages` mis à part.
2. Les clés `agent` et `preset_agent` sortent de `orgs.default_sharing` ; `app` reste ;
   un réglage vidé devient NULL ; une valeur qui n'est pas un objet n'est pas touchée.
3. Rejouée, elle ne change plus rien ; son retour arrière lève.
"""
from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261129_1200_lectures_sensibles"
_REVISION = "20261201_1720_agents_sans_office"
_M0035 = "migration:0035_agents_partages_a_l_org"
_REGLAGE = "reglage:partage_par_defaut"

#: (type, id, type de principal, principal, rôle, posé par) — l'état d'avant.
_AVANT = [
    ("runner_trigger", "9101", "org", "10", "editor", _M0035),      # d'office, écriture
    ("runner_trigger", "9102", "org", "20", "editor", _M0035),      # d'office, écriture
    ("runner_trigger", "9103", "org", "20", "editor", _REGLAGE),    # d'office, écriture
    ("runner_trigger", "9104", "org", "20", "editor", "u-proprio"),  # nommé
    ("runner_trigger", "9105", "group", "7", "editor", _M0035),     # équipe
    ("runner_trigger", "9106", "org", "30", "viewer", _REGLAGE),    # lecture
    ("app", "9107", "org", "30", "editor", _REGLAGE),               # une app
    ("runner_trigger", "9108", "org", "30", "editor", "u-admin"),   # reposé par un admin
]
#: Les agents (id, propriétaire, forfait prêté) : 9101 posé d'office et prêté ; 9104
#: partagé à l'org par son propriétaire, 9108 par un admin.
_AGENTS = [(9101, "u-proprio", "claude-sonnet-5"), (9102, "u-proprio", None),
           (9103, "u-proprio", None), (9104, "u-proprio", None), (9108, "u-proprio", None)]
_D_OFFICE = {"9101": _M0035, "9102": _M0035, "9103": _REGLAGE}

#: (réglage stocké avant, réglage attendu après).
_REGLAGES = [
    ({"agent": "lecture"}, None),
    ({"agent": "lecture", "app": "ecriture"}, {"app": "ecriture"}),
    ({"preset_agent": "refuse"}, None),
    ({"agent": "aucun", "preset_agent": "refuse", "app": "lecture"}, {"app": "lecture"}),
    ({"app": "lecture"}, {"app": "lecture"}),
    (None, None),
    ("lecture", "lecture"),
]

#: Le compte à blanc de cette base : 3 partages d'office en écriture (3 agents, 2 orgs,
#: 1 prêté), 4 réglages qui portent une clé d'agent, et 9104 (le propriétaire) et 9108
#: (un admin) en écriture sans marque.
_COMPTE_AVANT = {"office_en_ecriture": 3, "agents": 3, "orgs": 2, "pretes": 1,
                 "reglages": 4, "sans_marque_proprietaire": 1, "sans_marque_autres": 1}


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _connexion(dsn):
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


def _partages(c) -> dict:
    return {r["resource_id"]: (r["resource_type"], r["principal_type"], r["principal_id"],
                               r["role"], r["permission"], r["granted_by"])
            for r in c.execute("SELECT * FROM resource_grants "
                               "WHERE resource_id LIKE '91__'").fetchall()}


def _reglages(c, orgs: list[int]) -> list:
    lus = {r["id"]: r["default_sharing"] for r in c.execute(
        "SELECT id, default_sharing FROM orgs WHERE id = ANY(%s)", (orgs,)).fetchall()}
    return [lus[o] for o in orgs]


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    from alembic import command
    with _connexion(pg_module_dsn) as c:
        c.execute("DELETE FROM resource_grants WHERE resource_id LIKE '91__'")
        c.execute("DELETE FROM runner_triggers WHERE id BETWEEN 9100 AND 9199")
        for tid, proprio, prete in _AGENTS:
            c.execute("INSERT INTO runner_triggers (id, org_id, sub, procedure, tools, "
                      "forfait_prete_model) VALUES (%s, 1, %s, 'veille', '[]'::jsonb, %s)",
                      (tid, proprio, prete))
        for rt, rid, pt, pid, role, par in _AVANT:
            c.execute(
                "INSERT INTO resource_grants (resource_type, resource_id, principal_type, "
                "principal_id, permission, role, granted_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (rt, rid, pt, pid, "read" if role == "viewer" else "write", role, par))
        orgs = [c.execute("INSERT INTO orgs (name, default_sharing) "
                          "VALUES ('Réglage', %s::jsonb) RETURNING id",
                          (None if avant is None else json.dumps(avant),)
                          ).fetchone()["id"]
                for avant, _ in _REGLAGES]
        avant = _partages(c)
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn, orgs, avant


def test_les_partages_d_office_gardent_ecriture_et_marque_les_cles_d_agent_sortent(
        base_d_avant):
    from alembic import command
    from oto_mcp.db import agents_sans_office
    dsn, orgs, avant = base_d_avant
    # La prémisse : les trois partages d'office sont bien en écriture et marqués.
    for rid, marque in _D_OFFICE.items():
        assert avant[rid][3:] == ("editor", "write", marque), rid
    # Le compte à blanc, avant — rien n'est écrit.
    assert agents_sans_office.compter_a_blanc() == _COMPTE_AVANT
    with _connexion(dsn) as c:
        assert _partages(c) == avant
    command.upgrade(_alembic(), _REVISION)
    with _connexion(dsn) as c:
        apres = _partages(c)
        reglages = _reglages(c, orgs)
    # Aucun partage n'a bougé : permission, rôle et marque intacts, ceux d'office compris.
    assert apres == avant
    for rid, marque in _D_OFFICE.items():
        assert apres[rid][3:] == ("editor", "write", marque), rid
    assert reglages == [apres for _, apres in _REGLAGES]
    # Rejoué après : plus aucun réglage à nettoyer ; les partages d'office encore en
    # écriture sont toujours là, reconnus par leur marque.
    assert agents_sans_office.compter_a_blanc() == {**_COMPTE_AVANT, "reglages": 0}

    # Rejouée, elle ne change plus rien.
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)
    with _connexion(dsn) as c:
        assert _partages(c) == avant
        assert _reglages(c, orgs) == reglages


def test_le_retour_arriere_leve(base_d_avant):
    from alembic import command
    command.stamp(_alembic(), _REVISION)
    with pytest.raises(RuntimeError, match="irréversible"):
        command.downgrade(_alembic(), _PRECEDENTE)


def test_la_commande_a_blanc_n_imprime_que_des_nombres(monkeypatch, capsys):
    """`oto-mcp maintenance agents-sans-office` : des nombres seuls, dans l'ordre
    déclaré ; une lecture en échec sort en 2."""
    from oto_mcp import maintenance
    from oto_mcp.db import agents_sans_office
    monkeypatch.setattr(agents_sans_office, "compter_a_blanc",
                        lambda: {"office_en_ecriture": 120, "agents": 101, "orgs": 7,
                                 "pretes": 3, "reglages": 2,
                                 "sans_marque_proprietaire": 5, "sans_marque_autres": 1})
    assert maintenance.main(["agents-sans-office"]) == maintenance.AGENTS_SANS_OFFICE_FAIT
    assert capsys.readouterr().out == (
        "office_en_ecriture=120 agents=101 orgs=7 pretes=3 reglages=2 "
        "sans_marque_proprietaire=5 sans_marque_autres=1\n")

    def _panne():
        raise RuntimeError("base injoignable")
    monkeypatch.setattr(agents_sans_office, "compter_a_blanc", _panne)
    assert maintenance.main(["agents-sans-office"]) == maintenance.AGENTS_SANS_OFFICE_ERREUR


def test_la_revision_ne_touche_que_les_reglages_d_org():
    """La révision n'écrit que `RETIRER_LES_CLES_D_AGENT`, sur `orgs`, du même critère que
    le compte ; rien d'elle ne vise `resource_grants`, ni ne crée de table : les marques
    des partages d'office survivent par construction (le banc sur base le prouve)."""
    from alembic.script import ScriptDirectory
    from oto_mcp.db import agents_sans_office as aso
    rev = ScriptDirectory.from_config(_alembic()).get_revision(_REVISION).module
    assert rev.RETIRER_LES_CLES_D_AGENT is aso.RETIRER_LES_CLES_D_AGENT
    assert aso.RETIRER_LES_CLES_D_AGENT.lstrip().startswith("UPDATE orgs ")
    assert aso.REGLAGES_A_NETTOYER in aso.RETIRER_LES_CLES_D_AGENT
    assert aso.REGLAGES_A_NETTOYER in aso.COMPTER
    source = inspect.getsource(rev)
    code = source[source.index('"""', 3) + 3:]   # hors de l'en-tête
    for interdit in ("resource_grants", "granted_by", "CREATE TABLE", "DELETE"):
        assert interdit not in code, interdit
