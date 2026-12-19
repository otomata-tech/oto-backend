"""Le verrou d'app (`capabilities/apps_verrou.py`) sur une vraie base : une autre
connexion tient la clé de l'app (un autre processus), la prise rend 409 `conflict` à
l'échéance ; la fermeture de cette connexion rend le verrou. Dans un même processus,
la seconde requête attend sur le verrou local, puis prend la clé une fois rendue."""
from __future__ import annotations

import random
import threading
import time

import pytest


@pytest.fixture
def exige(live, monkeypatch):
    from oto_mcp.capabilities import apps as A
    from oto_mcp.capabilities import apps_verrou as V
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    porte = V._PorteVerrous()
    monkeypatch.setattr(V, "_PORTE", porte)
    yield random.randint(10**8, 2 * 10**8)
    if porte.conn is not None:
        porte.conn.close()


def _tenus_par(conn_pid: int, cles) -> set[int]:
    """Les clés d'app que la session `conn_pid` tient, lues dans `pg_locks`."""
    from oto_mcp import db
    from oto_mcp.capabilities import apps_verrou as V
    with db._connect() as c:
        lignes = c.execute(
            "SELECT objid FROM pg_locks WHERE locktype = 'advisory' AND classid = %s "
            "AND objsubid = 2 AND pid = %s AND granted", (V._FAMILLE, conn_pid)).fetchall()
    return {int(r["objid"]) for r in lignes} & set(cles)


def test_une_autre_connexion_tient_l_app_conflit_a_l_echeance_puis_fermeture(exige):
    from oto_mcp.capabilities import apps_verrou as V
    from oto_mcp.capabilities._types import AuthzDenied
    app_id = exige
    autre = V._connexion()
    autre.execute("SELECT pg_advisory_lock(%s, %s)", (V._FAMILLE, app_id))
    try:
        debut = time.monotonic()
        with pytest.raises(AuthzDenied) as e:
            with V.tenir(app_id):
                pass
        attendu = time.monotonic() - debut
        assert (e.value.status, e.value.code) == (409, "conflict")
        assert V.ATTENTE_S - 0.5 <= attendu < V.ATTENTE_S + 5, attendu
    finally:
        autre.close()                  # ferme sans relâcher : la base rend le verrou
    with V.tenir(app_id):
        pass


def test_dans_le_processus_la_seconde_requete_passe_apres_la_premiere(exige):
    from oto_mcp.capabilities import apps_verrou as V
    app_id = exige
    ordre: list[str] = []
    tenue = threading.Event()

    def premiere():
        with V.tenir(app_id):
            tenue.set()
            time.sleep(0.5)
            ordre.append("premiere")

    t = threading.Thread(target=premiere)
    t.start()
    assert tenue.wait(10)
    with V.tenir(app_id):
        ordre.append("seconde")
    t.join(10)
    assert ordre == ["premiere", "seconde"]


def test_le_verrou_de_transaction_du_passage_et_celui_d_un_geste_s_excluent(exige,
                                                                             monkeypatch):
    """`apps-lecteurs-actifs --appliquer` tient l'app par un verrou de TRANSACTION
    (`_tenir_les_apps`) sous la même clé que le verrou de SESSION d'un geste : l'un
    tenu, l'autre attend ; la fin de la transaction rend la clé."""
    import psycopg

    from oto_mcp import apps_lecteurs_actifs as L
    from oto_mcp import db
    from oto_mcp.capabilities import apps_verrou as V
    from oto_mcp.capabilities._types import AuthzDenied
    app_id = exige
    monkeypatch.setattr(V, "ATTENTE_S", 0.5)
    # Le passage tient l'app : le geste rend 409 à l'échéance.
    with db._connect() as conn:
        with conn.transaction():
            L._tenir_les_apps(conn, {app_id})
            with pytest.raises(AuthzDenied) as e:
                with V.tenir(app_id):
                    pass
            assert e.value.code == "conflict"
    with V.tenir(app_id):                 # transaction finie : la clé est rendue
        pass
    # Le geste tient l'app : le passage attend (borné ici, pour le constater).
    with V.tenir(app_id):
        with db._connect() as conn:
            with pytest.raises(psycopg.errors.LockNotAvailable):
                with conn.transaction():
                    conn.execute("SET LOCAL lock_timeout = '300ms'")
                    L._tenir_les_apps(conn, {app_id})


def test_plusieurs_apps_sur_la_seule_connexion_porte_verrous(exige):
    from oto_mcp.capabilities import apps_verrou as V
    a, b = exige, exige + 1
    with V.tenir(a), V.tenir(b):
        pid = V._PORTE.conn.info.backend_pid
        assert _tenus_par(pid, {a, b}) == {a, b}
    assert _tenus_par(pid, {a, b}) == set()


def test_connexion_perdue_le_verrou_est_repris(exige):
    from oto_mcp import db
    from oto_mcp.capabilities import apps_verrou as V
    app_id = exige
    with V.tenir(app_id):
        ancien = V._PORTE.conn.info.backend_pid
        with db._connect() as c:
            c.execute("SELECT pg_terminate_backend(%s)", (ancien,))
        V.confirmer()                                  # rouverte, verrou repris
        nouveau = V._PORTE.conn.info.backend_pid
        assert nouveau != ancien and _tenus_par(nouveau, {app_id}) == {app_id}
    assert _tenus_par(nouveau, {app_id}) == set()


def test_connexion_perdue_et_verrou_pris_ailleurs_le_geste_est_refuse(exige):
    from oto_mcp import db
    from oto_mcp.capabilities import apps_verrou as V
    from oto_mcp.capabilities._types import AuthzDenied
    app_id = exige
    autre = V._connexion()
    try:
        with V.tenir(app_id):
            with db._connect() as c:
                c.execute("SELECT pg_terminate_backend(%s)",
                          (V._PORTE.conn.info.backend_pid,))
            for _ in range(50):                        # la base a rendu le verrou
                if autre.execute("SELECT pg_try_advisory_lock(%s, %s) AS t",
                                 (V._FAMILLE, app_id)).fetchone()["t"]:
                    break
                time.sleep(0.1)
            with pytest.raises(AuthzDenied) as e:
                V.confirmer()
            assert e.value.code == "conflict"
        assert app_id not in V._PORTE.tenus and app_id not in V._PORTE.perdus
    finally:
        autre.close()
    with V.tenir(app_id):                              # l'autre parti : de nouveau libre
        pass
