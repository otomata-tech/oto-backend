"""Un renouvellement n'écrit, ne sert et ne marque que la ligne du coffre qu'il a lue, sur une
VRAIE base, connecteur par connecteur (`credentials_store.remplacer_secret`)."""
from __future__ import annotations

import base64
import contextlib
import json
import threading
import time
import types

import pytest

from _coffre_relu import (ENTITE, TOUS, Amont, Google, Salesforce, ZohoAnalytics, ZohoCrm,
                          ZohoDesk, ZohoSign)

#: Leur jeton de renouvellement ne tourne pas : deux renouvellements de front ne se gênent
#: pas, et personne n'attend.
ZOHO = (ZohoCrm, ZohoAnalytics, ZohoDesk, ZohoSign)
SANS_FILE = ("google", *(c.connecteur for c in ZOHO))


@pytest.fixture(params=TOUS, ids=lambda c: c.connecteur)
def cas(request, live, monkeypatch):
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", base64.b64encode(b"c" * 32).decode())
    c = request.param(Amont(), monkeypatch)
    c.retirer()
    c.poser("RT1")
    yield c
    c.retirer()


def _ko(ligne) -> bool:
    return bool(ligne["meta"].get("health_ko"))


def test_un_renouvellement_normal(cas):
    assert cas.appeler()
    ligne = cas.lire()
    assert cas.jeton(ligne["secret"]) == ("RT2" if cas.tourne else "RT1") and ligne["set_by"] == "u"
    assert cas.meta().items() <= ligne["meta"].items() and not _ko(ligne)
    assert cas.amont.recus == ["RT1"]


def test_un_refus_marque_la_ligne_lue(cas):
    cas.amont.morts = {"RT1"}
    with pytest.raises(Exception):
        cas.appeler()
    ligne = cas.lire()
    assert _ko(ligne) and cas.jeton(ligne["secret"]) == "RT1"
    assert cas.amont.recus == ["RT1"]


@pytest.mark.parametrize("mort", [False, True], ids=["accepté", "refusé"])
def test_une_ligne_retiree_n_est_pas_recreee(cas, mort):
    cas.amont.morts = {"RT1"} if mort else set()
    cas.amont.pendant = cas.retirer
    with pytest.raises(Exception):
        cas.appeler()
    assert cas.lire() is None and cas.amont.recus == ["RT1"]


@pytest.mark.parametrize("mort", [False, True], ids=["accepté", "refusé"])
def test_une_ligne_d_un_autre_compte_ne_bouge_pas(cas, mort):
    if cas.compte is None:
        pytest.skip("rien n'y désigne le compte")
    cas.amont.morts = {"RT1"} if mort else set()
    cas.amont.pendant = lambda: cas.poser("NEUF", "B", set_by="autre")
    with pytest.raises(Exception, match="changed during the call"):
        cas.appeler()
    ligne = cas.lire()
    assert (cas.jeton(ligne["secret"]), ligne["meta"], ligne["set_by"]) == (
        "NEUF", cas.meta("B"), "autre")
    assert cas.amont.recus == ["RT1"]


@pytest.mark.parametrize("mort", [False, True], ids=["accepté", "refusé"])
def test_une_reconnexion_du_meme_compte_sert_l_appel(cas, mort):
    cas.amont.morts = {"RT1"} if mort else set()
    cas.amont.pendant = lambda: cas.poser("NEUF", set_by="autre")
    if cas.reprend:
        assert cas.appeler()
    else:
        with pytest.raises(Exception, match="changed during the call"):
            cas.appeler()
    ligne = cas.lire()
    # La ligne garde le jeton neuf, ou celui que le renouvellement du jeton neuf a rendu.
    assert cas.jeton(ligne["secret"]) == (
        "RT3" if cas.tourne and "NEUF" in cas.amont.recus else "NEUF")
    assert ligne["set_by"] == "autre" and not _ko(ligne)


def test_une_seule_reprise(cas):
    """Remplacée à chaque appel : le second refus ne relance pas."""
    n = iter(range(1, 100))
    cas.amont.morts = {"RT1", *(f"N{i}" for i in range(1, 100))}
    cas.amont.toujours = lambda: cas.poser(f"N{next(n)}")
    if cas.connecteur == "instagram_meta":
        assert cas.appeler() == "N1"           # sert le jeton de la ligne, sans l'essayer
    else:
        with pytest.raises(Exception):
            cas.appeler()
    assert len(cas.amont.recus) <= 2 and not _ko(cas.lire())


def test_deux_appels_simultanes(cas):
    """Un jeton dépensé est refusé : aucun des deux appels ne doit le renvoyer en vain."""
    entre, suite = threading.Event(), threading.Event()

    def attendre():
        entre.set()
        suite.wait(5)
    cas.amont.pendant = attendre
    demander = cas.amont.demander

    def strict(jeton):
        nouveau = demander(jeton)
        if cas.usage_unique:
            cas.amont.morts.add(jeton)
        return nouveau
    cas.amont.demander = strict
    rendus: list = []

    def appel():
        try:
            rendus.append(cas.appeler())
        except Exception as e:                 # noqa: BLE001 — lu par l'assertion
            rendus.append(e)
    fils = [threading.Thread(target=appel) for _ in range(2)]
    fils[0].start()
    assert entre.wait(5)
    fils[1].start()
    suite.set()
    for f in fils:
        f.join(20)
    assert len(rendus) == 2 and all(isinstance(r, str) and r for r in rendus), rendus
    ligne = cas.lire()
    assert cas.jeton(ligne["secret"]) not in cas.amont.morts and not _ko(ligne)


def test_remplacer_ne_cree_jamais(cas):
    from oto_mcp import credentials_store as cs
    from oto_mcp.db import _connect
    lu = cas.lire()["secret"]
    with _connect() as conn:
        assert not cs.remplacer_secret(conn, *cas.cle, attendu="autre", nouveau="x")
        assert cs.remplacer_secret(conn, *cas.cle, attendu=lu, nouveau=lu)
        with pytest.raises(ValueError):
            cs.remplacer_secret(conn, *cas.cle, attendu=lu, nouveau="")
    cas.retirer()
    with _connect() as conn:
        assert not cs.remplacer_secret(conn, *cas.cle, attendu=lu, nouveau="x")
    assert cas.lire() is None and ENTITE[0] == "member"


@pytest.mark.parametrize("cas", [Salesforce], indirect=True, ids=["salesforce"])
@pytest.mark.parametrize("compte", ["A", "B"], ids=["même compte", "autre compte"])
def test_le_compte_au_second_envoi(cas, compte):
    """Le second envoi d'une requête, selon le compte de la ligne."""
    from oto_mcp.tools import salesforce_session as m

    rc = types.SimpleNamespace(entity_type=ENTITE[0], entity_id=ENTITE[1], account="",
                               fields=json.loads(cas.secret("RT1")))
    session = m.Session(rc)
    envois: list = []

    def request(method, url, headers, **k):
        envois.append(headers["Authorization"])
        premier = len(envois) == 1
        if premier:
            cas.poser("NEUF", compte)
        return types.SimpleNamespace(status_code=401 if premier else 204, headers={},
                                     content=b"", text="", is_redirect=False,
                                     raise_for_status=lambda: None)
    cas.http.request = request
    client = session.brancher(cas.lib.SalesforceClient(
        client_id="ci", client_secret="cs", refresh_token="RT1",
        on_refresh=session.recu, session=cas.http))
    if compte == "A":
        client._request("POST", "sobjects/Account/", json={})
        assert envois == ["Bearer AT-RT1", "Bearer AT-NEUF"]
    else:
        with pytest.raises(m.SalesforceConnectionChanged):
            client._request("POST", "sobjects/Account/", json={})
        assert envois == ["Bearer AT-RT1"] and cas.amont.recus == ["RT1"]


def test_connexions_tenues_pendant_l_appel(cas, monkeypatch):
    """Les connexions à la base tenues pendant l'appel au fournisseur, vingt appels à la fois."""
    from oto_mcp.db import _conn

    pool, prendre = _conn._get_pool(), _conn._get_pool().connection
    garde, tenues, releve = threading.Lock(), [0], []

    @contextlib.contextmanager
    def compter(*a, **k):
        with prendre(*a, **k) as conn:
            with garde:
                tenues[0] += 1
            try:
                yield conn
            finally:
                with garde:
                    tenues[0] -= 1
    monkeypatch.setattr(pool, "connection", compter)

    def pendant():
        time.sleep(1.0)            # les dix-neuf autres ont le temps d'arriver
        releve.append(tenues[0])
    cas.amont.morts = {"RT1"}
    cas.amont.pendant = pendant
    rendus: list = []

    def appel():
        try:
            rendus.append(cas.appeler())
        except Exception as e:                 # noqa: BLE001 — lu par l'assertion
            rendus.append(e)
    fils = [threading.Thread(target=appel) for _ in range(20)]
    for f in fils:
        f.start()
    for f in fils:
        f.join(60)
    assert len(rendus) == 20 and all(isinstance(r, Exception) for r in rendus), rendus
    assert releve and releve[0] <= 2, releve


def test_l_attente_de_la_meme_ligne_est_bornee(cas, monkeypatch):
    """Au-delà de la borne : refus nommé, rien d'envoyé."""
    if cas.connecteur in ("microsoft", "api", *SANS_FILE):
        pytest.skip("rien n'y attend en tenant une connexion")
    from oto_mcp.auth import ligne_relue
    from oto_mcp.mcp_errors import McpError

    monkeypatch.setattr(ligne_relue, "ATTENTE_MAX_S", 0.2)
    entre, suite = threading.Event(), threading.Event()

    def attendre():
        entre.set()
        suite.wait(10)
    cas.amont.pendant = attendre
    premier = threading.Thread(target=cas.appeler)
    premier.start()
    try:
        assert entre.wait(5)
        with pytest.raises(McpError, match="busy being renewed"):
            cas.appeler()
        assert cas.amont.recus == ["RT1"]
    finally:
        suite.set()
        premier.join(20)


def test_le_compte_est_releve_a_l_entree(cas):
    if cas.connecteur in ("microsoft", "api", "instagram_meta", "salesforce", *SANS_FILE):
        pytest.skip("le compte s'y relève ailleurs")
    cas.poser("NEUF", "B")
    with pytest.raises(Exception, match="changed during the call"):
        cas.appeler()
    assert cas.amont.recus == []


def test_les_attentes_d_une_ligne_sont_comptees(monkeypatch):
    """Trois longues, puis des courtes en nombre borné, puis le refus immédiat."""
    from oto_mcp.auth import ligne_relue
    from oto_mcp.mcp_errors import McpError

    monkeypatch.setattr(ligne_relue, "ATTENTE_MAX_S", 10)
    monkeypatch.setattr(ligne_relue, "ATTENTE_COURTE_S", 0.6)
    monkeypatch.setattr(ligne_relue, "ATTENTES_COURTES_MAX", 5)
    suite, rendus = threading.Event(), []

    def appel():
        depart = time.monotonic()
        try:
            with ligne_relue.un_a_la_fois("S", ("comptées",)):
                suite.wait(10)
            rendus.append(("servi", 0.0))
        except McpError as e:
            rendus.append((e.error.data["code"], time.monotonic() - depart))

    def lancer(n):
        fils = [threading.Thread(target=appel) for _ in range(n)]
        for f in fils:
            f.start()
        return fils

    def attendre(n):
        fin = time.monotonic() + 5
        while len(rendus) < n and time.monotonic() < fin:
            time.sleep(0.01)
    fils = lancer(14)                       # 1 servi, 3 longues, 5 courtes, 5 de trop
    attendre(5)
    assert len(rendus) == 5 and all(d < 0.4 for _, d in rendus), rendus
    attendre(10)
    assert len(rendus) == 10 and all(0.5 < d < 3 for _, d in rendus[5:]), rendus
    fils += lancer(2)                       # les places courtes sont rendues
    attendre(12)
    assert all(d > 0.5 for _, d in rendus[10:]), rendus
    suite.set()
    for f in fils:
        f.join(10)
    codes = [c for c, _ in rendus]
    assert codes.count("servi") == 4 and codes.count("connection_renewal_busy") == 12


def test_les_attentes_de_toutes_les_lignes_sont_comptees_ensemble(monkeypatch):
    """Au plafond du processus, refus immédiat ; les places rendues resservent."""
    from oto_mcp.auth import ligne_relue
    from oto_mcp.mcp_errors import McpError

    monkeypatch.setattr(ligne_relue, "ATTENTE_MAX_S", 10)
    monkeypatch.setattr(ligne_relue, "ATTENTES_EN_TOUT", 4)
    suite, rendus = threading.Event(), []

    def appel(ligne):
        try:
            with ligne_relue.un_a_la_fois("S", (ligne,)):
                suite.wait(10)
            rendus.append("servi")
        except McpError as e:
            rendus.append(e.error.message)

    def jusqu_a(condition):
        fin = time.monotonic() + 5
        while not condition() and time.monotonic() < fin:
            time.sleep(0.01)
        assert condition()

    for tour in ("premier", "second"):
        suite.clear()
        rendus.clear()
        lignes = [f"{tour}-{i}" for i in range(3)]
        fils = [threading.Thread(target=appel, args=(ligne,)) for ligne in lignes]
        fils += [threading.Thread(target=appel, args=(lignes[i % 2],)) for i in range(4)]
        for f in fils:
            f.start()
        jusqu_a(lambda: ligne_relue._en_attente == 4)
        depart = time.monotonic()
        appel(lignes[2])                        # la troisième ligne n'a aucune attente
        assert time.monotonic() - depart < 1
        assert "server already has too many calls waiting" in rendus[0], rendus
        with ligne_relue.un_a_la_fois("S", (f"{tour}-libre",)):
            pass                                # une ligne libre ne compte pas
        suite.set()
        for f in fils:
            f.join(10)
        assert rendus.count("servi") == 7 and ligne_relue._en_attente == 0, rendus


def test_dix_appels_de_front_un_seul_renouvellement(cas):
    if cas.connecteur in ("microsoft", *SANS_FILE):
        pytest.skip("aucune attente en mémoire : chacun renouvelle")
    cas.amont.pendant = lambda: time.sleep(0.5)
    rendus: list = []

    def appel():
        try:
            rendus.append(("ok", cas.appeler()))
        except Exception as e:                 # noqa: BLE001 — lu par l'assertion
            rendus.append(("refus", e))
    fils = [threading.Thread(target=appel) for _ in range(10)]
    for f in fils:
        f.start()
    for f in fils:
        f.join(30)
    assert [r for r, _ in rendus] == ["ok"] * 10, rendus
    assert cas.amont.recus == ["RT1"]


def test_un_etat_de_sante_lent_ne_fait_pas_renouveler_deux_fois(cas, monkeypatch):
    """Le jeton neuf se lit dès que la ligne est rendue : qui attendait ne renouvelle pas une
    seconde fois pendant que le premier note l'état de la connexion."""
    from oto_mcp.connectors import health
    note = health.record_health

    def lente(*a, **k):
        time.sleep(0.5)
        return note(*a, **k)
    monkeypatch.setattr(health, "record_health", lente)
    test_dix_appels_de_front_un_seul_renouvellement(cas)


@pytest.mark.parametrize("cas", [Google], indirect=True, ids=["google"])
@pytest.mark.parametrize("reconnecte", [False, True])
def test_un_jeton_d_une_autre_application(cas, reconnecte):
    """L'application servie n'est plus celle qui a émis le jeton : la ligne lue est marquée,
    pas celle qu'une reconnexion vient de poser, et l'appel la reprend."""
    def etranger(row, app):
        if reconnecte and row["refresh_token"] == "RT1":
            cas.poser("NEUF")
        return row["refresh_token"] == "RT1"
    cas.etranger = etranger
    if reconnecte:
        assert cas.appeler() == "AT-NEUF" and not _ko(cas.lire())
    else:
        with pytest.raises(Exception, match="different OAuth app"):
            cas.appeler()
        assert _ko(cas.lire()) and cas.amont.recus == []


@pytest.mark.parametrize("cas", ZOHO, indirect=True, ids=lambda c: c.connecteur)
@pytest.mark.parametrize("remplacee", [False, True])
def test_l_enveloppe_ne_marque_pas_une_seconde_fois(cas, remplacee):
    """Le refus servi mène à la reconnexion sans que l'enveloppe marque la clé : elle le
    ferait sans relire la ligne."""
    from oto_mcp import error_taxonomy
    from oto_mcp.middleware.error_envelope import _reconnexion_demandee
    cas.amont.morts = {"RT1"}
    if remplacee:
        cas.amont.pendant = lambda: cas.poser("NEUF")
    with pytest.raises(Exception) as e:
        cas.appeler()
    assert not error_taxonomy.credential_rejected_in_chain(e.value)
    assert _reconnexion_demandee(e.value) is not remplacee
