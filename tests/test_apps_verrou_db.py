"""Le verrou d'app (`capabilities/apps_verrou.py`) sur une vraie base : deux connexions
sur la même app, la seconde rend 409 `conflict` au délai ; le verrou se rend à la sortie
du bloc, et à la fermeture d'une connexion qui ne l'a pas relâché."""
from __future__ import annotations

import random
import threading
import time

import pytest


def test_la_seconde_prise_rend_un_conflit_au_delai_et_la_fermeture_rend_le_verrou(
        live, monkeypatch):
    from oto_mcp.capabilities import apps as A
    from oto_mcp.capabilities import apps_verrou as V
    from oto_mcp.capabilities._types import AuthzDenied
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    app_id = random.randint(10**8, 2 * 10**8)
    tenue, fin = threading.Event(), threading.Event()

    def tenir():
        with V.tenir(app_id):
            tenue.set()
            fin.wait(30)

    t = threading.Thread(target=tenir)
    t.start()
    try:
        assert tenue.wait(15)
        debut = time.monotonic()
        with pytest.raises(AuthzDenied) as e:
            with V.tenir(app_id):
                pass
        attendu = time.monotonic() - debut
        assert (e.value.status, e.value.code) == (409, "conflict")
        assert 2.0 <= attendu < 15, attendu
    finally:
        fin.set()
        t.join(15)
    with V.tenir(app_id):           # rendu à la sortie du bloc
        pass
    conn = V._connexion()           # une connexion qui le prend et ferme sans le rendre
    conn.execute("SELECT pg_advisory_lock(%s, %s)", (V._FAMILLE, app_id))
    conn.close()
    with V.tenir(app_id):
        pass
