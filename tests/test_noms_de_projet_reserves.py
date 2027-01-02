"""Un nom public de projet reste réservé au projet qui l'a porté (`db/noms_de_projet.py`).

Sur une vraie base : changement de nom, reprise, noms du journal d'avant la réservation,
empreintes laissées par l'effacement d'une org. La dépublication, l'archivage et le
transfert ont leurs bancs (`test_partage_archivage.py`, `test_partage_transfert.py`).
"""
from __future__ import annotations

import json
import threading
import uuid

import pytest

from oto_mcp import db, org_store
from oto_mcp.auth import annuaire
from oto_mcp.capabilities import projects as P
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.db import noms_de_projet as noms
from oto_mcp.db._conn import _connect

pytestmark = pytest.mark.usefixtures("cle_maitre", "session_de_personne")

PROPRIO = "u-noms-proprio"


@pytest.fixture(scope="module")
def org(live):
    db.upsert_user(PROPRIO, email=f"{PROPRIO}@exemple.test", name=PROPRIO)
    o = org_store.create_org("Org", created_by=PROPRIO)
    org_store.add_org_member(o, PROPRIO, "org_admin")
    return o


@pytest.fixture
def monde(org, monkeypatch):
    monkeypatch.setattr(annuaire, "ensure_api_resource", lambda *a, **k: None)
    m = uuid.uuid4().hex[:8]
    return {"org": org, "x": f"nom-{m}", "y": f"autre-{m}",
            "a": int(db.create_project("org", str(org), "A", created_by=PROPRIO)),
            "b": int(db.create_project("org", str(org), "B", created_by=PROPRIO))}


def _publier(m, projet, nom, mode="org"):
    return P._project(ResolvedCtx(sub=PROPRIO, org_id=m["org"], channel="rest"),
                      P.ProjectInput(op="publish_mcp", project_id=m[projet], mcp_access=mode,
                                     mcp_slug=nom, mcp_tools=["fr_search"]))


def _refuse(m, projet, nom):
    with pytest.raises(AuthzDenied) as e:
        _publier(m, projet, nom)
    assert (e.value.status, e.value.code) == (409, "slug_taken")


@pytest.mark.parametrize("mode", ["org", "anonymous"])
def test_changer_de_nom_garde_l_ancien_et_son_projet_le_reprend(monde, mode):
    _publier(monde, "a", monde["x"], mode)
    _publier(monde, "a", monde["y"], mode)
    assert db.get_project_by_mcp_slug(monde["x"]) is None
    _refuse(monde, "b", monde["x"])
    _refuse(monde, "b", monde["y"])
    assert _publier(monde, "a", monde["x"], mode)["mcp_slug"] == monde["x"]
    # Et le second, quitté à son tour, reste à lui aussi.
    _refuse(monde, "b", monde["y"])


def test_depublier_puis_republier_sous_un_autre_nom_garde_l_ancien(monde):
    _publier(monde, "a", monde["x"])
    db.set_project_mcp_publication(monde["a"], slug=None, access="off", tools=[])
    _publier(monde, "a", monde["y"])
    _refuse(monde, "b", monde["x"])


def test_l_ancien_nom_se_lit_au_journal_du_projet(monde):
    _publier(monde, "a", monde["x"])
    _publier(monde, "a", monde["x"])               # le même nom : rien à garder
    assert [r for r in db.list_project_activity(monde["a"])
            if r["action"] == noms.ACTION_NOM_GARDE] == []
    _publier(monde, "a", monde["y"])
    assert [r["detail"] for r in db.list_project_activity(monde["a"])
            if r["action"] == noms.ACTION_NOM_GARDE] == [monde["x"]]


def test_la_reservation_part_avec_le_changement_ou_pas_du_tout(monde, monkeypatch):
    """L'ancien nom gardé et le nouveau posé sont dans la même transaction."""
    _publier(monde, "a", monde["x"])

    class _Conn:
        def __init__(self, conn):
            self._c = conn

        def __getattr__(self, nom):
            return getattr(self._c, nom)

        def execute(self, sql, *a):
            if sql.startswith("UPDATE projects SET mcp_slug"):
                raise RuntimeError("coupée")
            return self._c.execute(sql, *a)

    from contextlib import contextmanager

    from oto_mcp.db import projects as dbp
    vrai = dbp._connect

    @contextmanager
    def _coupee():
        with vrai() as conn:
            yield _Conn(conn)
    monkeypatch.setattr(dbp, "_connect", _coupee)
    with pytest.raises(RuntimeError):
        db.set_project_mcp_publication(monde["a"], slug=monde["y"], access="org", tools=["t"])
    monkeypatch.undo()
    with _connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM project_activity WHERE project_id = %s "
                            "AND action = %s", (monde["a"], noms.ACTION_NOM_GARDE)
                            ).fetchone()["n"] == 0


def test_un_nom_quitte_avant_la_reservation_est_au_dernier_qui_l_a_publie(monde):
    """Le journal d'avant : `project.publish_mcp` seul."""
    with _connect() as conn:
        for projet in ("a", "b"):
            conn.execute("INSERT INTO project_activity (project_id, action, detail) "
                         "VALUES (%s, 'project.publish_mcp', %s)",
                         (monde[projet], f"org:{monde['x']}"))
    _refuse(monde, "a", monde["x"])
    _publier(monde, "b", monde["x"])


def test_un_nom_genere_du_mode_secret_ne_se_garde_pas(monde):
    secret = f"p-{uuid.uuid4().hex}"
    db.set_project_mcp_publication(monde["a"], slug=secret, access="secret", tools=[])
    _publier(monde, "a", monde["y"])
    assert all(secret not in (r["detail"] or "") for r in db.list_project_activity(monde["a"]))


def test_un_nom_se_prend_un_projet_a_la_fois(monde):
    """La lecture du nom et son écriture se tiennent : un second changement attend."""
    fini = threading.Event()

    def _prendre():
        try:
            db.set_project_mcp_publication(monde["b"], slug=monde["x"], access="org",
                                           tools=["t"])
        finally:
            fini.set()
    with _connect() as conn, conn.transaction():
        noms.verrouiller(conn)
        fil = threading.Thread(target=_prendre, daemon=True)
        fil.start()
        assert not fini.wait(0.5)
    assert fini.wait(10)
    fil.join(10)


# --- après l'effacement d'une org ------------------------------------------------------

def test_les_empreintes_couvrent_les_noms_portes_et_quittes(monde):
    _publier(monde, "a", monde["x"])
    _publier(monde, "a", monde["y"])
    db.set_project_mcp_publication(monde["b"], slug=f"p-{uuid.uuid4().hex}", access="secret",
                                   tools=[])
    with _connect() as conn:
        rendu = noms.empreintes(conn, "id = ANY(%(ids)s)", {"ids": [monde["a"], monde["b"]]})
    assert rendu == sorted(noms.empreinte(n) for n in (monde["x"], monde["y"]))


def test_un_nom_au_recu_d_un_effacement_n_est_plus_a_personne(monde):
    with _connect() as conn:
        conn.execute(
            "INSERT INTO org_erasures (org_id, state, via, requested_by, token_hash, "
            " token_expires_at, receipt) VALUES (%s, 'done', 'owner', 'x', %s, NOW(), %s)",
            (monde["org"], uuid.uuid4().hex,
             json.dumps({noms.RECU: [noms.empreinte(monde["x"])]})))
    _refuse(monde, "a", monde["x"])
    _refuse(monde, "b", monde["x"])
    _publier(monde, "a", monde["y"])
