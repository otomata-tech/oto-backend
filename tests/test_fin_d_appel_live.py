"""Un appel coupé en vol laisse sa ligne et son règlement (`fin_d_appel`, `docs/monitoring.md`).

Le parcours entier, contre une vraie base : un compte connecté (jeton vérifié), la face
authentifiée servie en HTTP, une clé plateforme résolue par le vrai résolveur, le débit lu
dans `usage` et les lignes dans `tool_calls`. Seul le fournisseur est doublé.

Ce que ce fichier tient, en direct et par `oto_call`, outil synchrone et asynchrone :

- coupé APRÈS la résolution de la clé : les `units` dites, au moins 1, une seule fois ;
- coupé AVANT : rien ;
- la ligne dit `cancelled`, sous l'org et le run de l'appel, avec sa clé ;
- un outil synchrone va au bout malgré l'annulation : sa ligne et son règlement disent ce
  qu'il a rendu ou levé ;
- la clé résolue par un fil APRÈS la coupure compte aussi ;
- la réservation d'unités est soldée une fois, son échéance ne la règle pas une seconde.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import inspect
import io
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import anyio
import httpx
import pytest
import requests
import urllib3
from fastmcp.server.auth import AccessToken, TokenVerifier
from oto.tools.common.errors import UpstreamHTTPError

from oto_mcp import bornes_processus, error_taxonomy, fin_d_appel, server
from oto_mcp.connectors import selection
from oto_mcp.db.journal_calls import ARG_KEYS_SQL
from oto_mcp.tools.lecture import LECTURE

SUB = "compte-connecte"
_ENTETES = {"accept": "application/json, text/event-stream", "host": "mcp.oto.cx",
            "content-type": "application/json", "authorization": "Bearer jeton"}


class _Verificateur(TokenVerifier):
    async def verify_token(self, token: str) -> AccessToken:
        return AccessToken(token=token, client_id="banc", scopes=[], expires_at=None,
                           claims={"sub": SUB})


class _Fournisseur:
    """Le travail en vol : dit qu'il a commencé, tient jusqu'à `lacher`."""

    def __init__(self) -> None:
        self.parti, self.lacher = threading.Event(), threading.Event()

    def tenir(self) -> None:
        self.parti.set()
        assert self.lacher.wait(10)


@pytest.fixture(scope="module")
def monde(live):
    from oto_mcp import credentials_store, db, org_store
    mp = pytest.MonkeyPatch()
    mp.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.oto.cx")
    mp.setenv("OTO_MCP_MASTER_KEY", base64.b64encode(b"0" * 32).decode())
    mp.setenv("LOGTO_ENDPOINT", "https://auth.oto.cx")
    db.upsert_user(SUB, email=f"{SUB}@acme.test", name=SUB)
    org = org_store.create_org("Acme", created_by=SUB)
    org_store.add_org_member(org, SUB, "org_admin")
    org_store.set_active_org(SUB, org)
    credentials_store.set_platform_key("serper", "serper", "cle-plateforme")
    selection.set_state(SUB, "serper", selection.ACTIVE, org)
    mcp = server._build_mcp("streamable_http", _Verificateur())
    yield mcp, org
    mp.undo()


@pytest.fixture
def outils(monde, monkeypatch):
    """Deux outils qui résolvent la clé plateforme `serper` (`apres`) ou pas encore
    (`avant`), disent `units` ou non, puis tiennent."""
    from oto_mcp import access, session_org
    mcp, _ = monde
    en_vol = _Fournisseur()

    def _resoudre(moment: str, units: int) -> None:
        if moment == "apres":
            access.resolve_api_key("serper")
            if units:
                session_org.note_call_trace(units=units)

    @mcp.tool(annotations=LECTURE)
    def serper_synchrone(moment: str = "apres", units: int = 0, erreur: str = "") -> dict:
        _resoudre(moment, units)
        en_vol.tenir()
        session_org.note_call_trace(quantity=units or None)
        if erreur:
            raise UpstreamHTTPError(401, erreur) if "clé" in erreur else RuntimeError(erreur)
        return {"fini": True}

    @mcp.tool(annotations=LECTURE)
    async def serper_asynchrone(moment: str = "apres", units: int = 0) -> dict:
        await asyncio.to_thread(_resoudre, moment, units)
        en_vol.parti.set()
        while not en_vol.lacher.is_set():
            await asyncio.sleep(0.01)
        return {"fini": True}

    yield en_vol
    for nom in ("serper_synchrone", "serper_asynchrone"):
        mcp.local_provider.remove_tool(nom)


def _sql(requete: str, *params) -> list[dict]:
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return [dict(r) for r in conn.execute(requete, params).fetchall()]


def _debite() -> int:
    return int(_sql("SELECT coalesce(sum(count), 0) AS n FROM usage WHERE sub = %s", SUB)[0]["n"])


async def _attendre(evenement: threading.Event) -> None:
    for _ in range(1000):
        if evenement.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("l'outil n'est jamais parti")


def _jouer(monde, en_vol, outil: str, arguments: dict, *, par_oto_call: bool,
           coupure: str | None, run: str | None = None, fin=contextlib.nullcontext,
           attente: float = 5) -> list[dict]:
    """Un appel d'outil dans une session du compte, coupé en vol par `coupure` ; rend ses
    lignes, dans l'ordre d'écriture. `fin` : le contexte (asynchrone) où l'appel finit,
    de la coupure à sa réponse, attendue `attente` secondes au plus."""
    mcp, _ = monde
    params = ({"name": "oto_call", "arguments": {"name": outil, "arguments": arguments,
                                                 **({"_run_id": run} if run else {})}}
              if par_oto_call else {"name": outil, "arguments": arguments})
    depuis = _sql("SELECT coalesce(max(id), 0) AS n FROM tool_calls")[0]["n"]

    async def scene() -> None:
        app = mcp.http_app()
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://mcp.oto.cx", timeout=30) as c:
                r = await c.post("/mcp", headers=_ENTETES, json={
                    "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                        "protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "banc", "version": "0"}}})
                entetes = {**_ENTETES, "mcp-session-id": r.headers["mcp-session-id"]}
                await c.post("/mcp", headers=entetes, json={
                    "jsonrpc": "2.0", "method": "notifications/initialized"})
                appel = asyncio.create_task(c.post("/mcp", headers=entetes, json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": params}))
                await _attendre(en_vol.parti)
                async with fin():
                    if coupure == "annulation":
                        await c.post("/mcp", headers=entetes, json={
                            "jsonrpc": "2.0", "method": "notifications/cancelled",
                            "params": {"requestId": 2, "reason": "banc"}})
                    elif coupure == "session fermée":
                        await c.delete("/mcp", headers=entetes)
                    elif coupure == "arrêt":
                        # Le transport se ferme sous l'appel ; un fil, lui, finit son travail.
                        if outil == "serper_synchrone":
                            asyncio.get_running_loop().call_later(0.1, en_vol.lacher.set)
                        return
                    await asyncio.sleep(0.6 if coupure == "délai" else 0.05)
                    en_vol.lacher.set()
                    await asyncio.wait([appel], timeout=attente)
                appel.cancel()

    async def tout() -> None:
        await scene()
        await fin_d_appel.vider()

    asyncio.run(tout())
    return _sql("SELECT tool, ok, error, error_kind, org_id, run_id, key_mode, call_uid, "
                "quantity, args->'_cancelled' AS annule "
                "FROM tool_calls WHERE id > %s AND kind = 'mcp' ORDER BY id", depuis)


_OUTILS = ("serper_synchrone", "serper_asynchrone")
_VOIES = pytest.mark.parametrize("par_oto_call", [False, True], ids=["direct", "oto_call"])


@_VOIES
@pytest.mark.parametrize("outil", _OUTILS)
def test_un_appel_servi_laisse_sa_ligne_et_un_seul_debit(monde, outils, outil, par_oto_call):
    avant = _debite()
    lignes = _jouer(monde, outils, outil, {"units": 3}, par_oto_call=par_oto_call, coupure=None)
    assert _debite() == avant + 3
    assert {(x["tool"], x["ok"], x["error_kind"]) for x in lignes} == {
        (n, True, None) for n in ([outil, "oto_call"] if par_oto_call else [outil])}


_COUPURES = pytest.mark.parametrize("coupure", ["annulation", "session fermée", "arrêt"])


@_VOIES
@_COUPURES
@pytest.mark.parametrize("erreur,genre", [
    ("", None), ("panne du fournisseur", "internal"), ("clé refusée", "not_authorized")],
    ids=["succes", "erreur", "cle_refusee"])
@pytest.mark.parametrize("moment,units", [("apres", 3), ("apres", 0), ("avant", 0)],
                         ids=["units_dites", "units_tues", "sans_cle"])
def test_un_outil_alle_au_bout_malgre_l_annulation_dit_son_issue(
        monde, outils, par_oto_call, coupure, erreur, genre, moment, units):
    """Une seule ligne pour l'outil, celle de son issue réelle, et un seul débit : celui
    du même appel non annulé."""
    outil = "serper_synchrone"
    avant, run = _debite(), uuid.uuid4().hex if par_oto_call else None
    lignes = _jouer(monde, outils, outil,
                    {"moment": moment, "units": units, "erreur": erreur},
                    par_oto_call=par_oto_call, coupure=coupure, run=run)
    assert _debite() == avant + (0 if erreur else units)
    (cible,) = [x for x in lignes if x["tool"] == outil]
    assert (cible["ok"], cible["error_kind"]) == (not erreur, genre)
    assert erreur in (cible["error"] or "")
    assert (cible["quantity"], cible["key_mode"], cible["annule"]) == (
        units or None, "platform" if moment == "apres" else None, True)
    assert (cible["org_id"], cible["run_id"]) == (monde[1], run) and cible["call_uid"]
    (cles,) = _sql(f"SELECT {ARG_KEYS_SQL} AS noms FROM tool_calls l WHERE call_uid = %s",
                   cible["call_uid"])
    assert {"erreur", "moment", "units"} <= set(cles["noms"])
    assert "_cancelled" not in cles["noms"], "la trace n'est pas un argument"
    enveloppes = [(x["tool"], x["ok"], x["error_kind"]) for x in lignes if x is not cible]
    assert enveloppes == ([("oto_call", False, "cancelled")] if par_oto_call else [])
    assert _comptes("PALMARES_ANNULES") == {}


def test_seule_une_annulation_cede_la_place_a_l_issue_notee():
    """Une panne survenue après l'outil se règle telle quelle ; une annulation, selon ce
    que l'outil a rendu ou levé, s'il l'a fait."""
    from oto_mcp import session_org
    panne, echec, coupe = RuntimeError("après"), ValueError("outil"), asyncio.CancelledError()
    releve: dict = {}
    jeton = session_org.set_call_trace(releve)
    try:
        assert fin_d_appel.issue_reelle(releve, coupe) is coupe
        fin_d_appel.noter_issue(None)
        assert fin_d_appel.issue_reelle(releve, coupe) is None
        assert fin_d_appel.issue_reelle(releve, panne) is panne
        fin_d_appel.noter_issue(echec)
        assert fin_d_appel.issue_reelle(releve, coupe) is echec
    finally:
        session_org.reset_call_trace(jeton)


@_VOIES
@_COUPURES
@pytest.mark.parametrize("arguments,debit", [
    ({"moment": "apres", "units": 3}, 3), ({"moment": "apres"}, 1), ({"moment": "avant"}, 0)],
    ids=["units_dites", "units_tues", "avant_la_cle"])
def test_un_appel_coupe_laisse_sa_ligne_et_debite_ce_qu_il_a_engage(
        monde, outils, par_oto_call, coupure, arguments, debit):
    outil = "serper_asynchrone"
    avant, run = _debite(), uuid.uuid4().hex if par_oto_call else None
    lignes = _jouer(monde, outils, outil, arguments, par_oto_call=par_oto_call,
                    coupure=coupure, run=run)
    assert _debite() == avant + debit
    attendues = [outil, "oto_call"] if par_oto_call else [outil]
    assert sorted(x["tool"] for x in lignes) == sorted(attendues), "une ligne par appel"
    for x in lignes:
        assert (x["ok"], x["error"], x["error_kind"], x["org_id"]) == (
            False, error_taxonomy.CANCELLED_TEXT, "cancelled", monde[1]), x
        assert x["annule"] is None
    (cible,) = [x for x in lignes if x["tool"] == outil]
    assert cible["key_mode"] == ("platform" if debit else None)
    assert cible["call_uid"] and cible["run_id"] == run


@_VOIES
def test_un_outil_du_catalogue_alle_au_bout_debite_sa_cle(monde, outils, monkeypatch, par_oto_call):
    """`serper_search`, son client doublé au bord HTTP : la réponse arrive après la coupure."""
    def repondre(self, method, url, **k):
        outils.tenir()
        reponse = requests.Response()
        reponse.status_code, reponse._content = 200, b'{"organic": [], "credits": 2}'
        return reponse

    monkeypatch.setattr(requests.Session, "request", repondre)
    avant = _debite()
    lignes = _jouer(monde, outils, "serper_search", {"query": "x"},
                    par_oto_call=par_oto_call, coupure="annulation")
    assert _debite() == avant + 2
    (cible,) = [x for x in lignes if x["tool"] == "serper_search"]
    assert (cible["ok"], cible["error_kind"], cible["key_mode"], cible["annule"]) == (
        True, None, "platform", True)


def _au_dela(monkeypatch, delai: float) -> None:
    """Le délai du processus, en application."""
    reglages = bornes_processus.reglages()
    monkeypatch.setattr(bornes_processus, "reglages", lambda: dataclasses.replace(
        reglages, mode=bornes_processus.ENFORCE, outil_s=delai))


@_VOIES
@pytest.mark.parametrize("outil", _OUTILS)
def test_un_appel_au_dela_du_delai_debite_une_fois(monde, outils, monkeypatch, outil,
                                                   par_oto_call):
    """En application, le délai coupe l'appel : la ligne de l'appel reçu garde
    `tool_timeout`, celle d'une cible dit `cancelled`."""
    _au_dela(monkeypatch, 0.3)
    avant = _debite()
    lignes = _jouer(monde, outils, outil, {"units": 3}, par_oto_call=par_oto_call,
                    coupure="délai")
    assert _debite() == avant + 3
    recu = "oto_call" if par_oto_call else outil
    attendu = {recu: "tool_timeout", **({outil: "cancelled"} if par_oto_call else {})}
    assert {x["tool"]: x["error_kind"] for x in lignes} == attendu
    assert len(lignes) == len(attendu) and not any(x["ok"] for x in lignes)


def test_le_serveur_attend_les_fins_d_appel_apres_le_transport():
    """À l'arrêt normal (`server.main`, son lifespan) : `vider`, une fois sorti du transport
    qui annule les appels restants."""
    source = inspect.getsource(server.main)
    assert source.index("async with _prev_lifespan(app_)") < source.index(
        "await fin_d_appel.vider()")


# ── Ce qui ne s'écrit pas se voit ─────────────────────────────────────────────

@_VOIES
def test_une_ligne_perdue_se_compte_et_se_dit(monde, outils, monkeypatch, caplog,
                                              par_oto_call):
    from oto_mcp import db, limite_refus_top as top

    def panne(row):
        raise RuntimeError("base indisponible")

    monkeypatch.setattr(db, "insert_tool_call", panne)
    outils.lacher.set()
    assert _jouer(monde, outils, "serper_asynchrone", {}, par_oto_call=par_oto_call,
                  coupure=None) == []
    perdues = {"serper_asynchrone", *(["oto_call"] if par_oto_call else [])}
    comptees = {classe: n for (classe, _), (n, *_) in top.PALMARES_JOURNAL.compteurs.items()}
    assert {o: comptees.get(o) for o in perdues} == dict.fromkeys(perdues, 1)
    dites = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert all(any(f"({o})" in m for m in dites) for o in perdues)
    assert top.PALMARES_JOURNAL in top.palmares_du_processus()


def _comptes(palmares: str = "PALMARES_JOURNAL") -> dict:
    from oto_mcp import limite_refus_top as top
    return {cle: n for cle, (n, *_) in getattr(top, palmares).compteurs.items()}


@_VOIES
@pytest.mark.parametrize("moment,compte", [("apres", True), ("avant", False)])
def test_un_appel_annule_sous_cle_partagee_se_compte_par_org_et_connecteur(
        monde, outils, par_oto_call, moment, compte):
    from oto_mcp.limite_refus_top import empreinte
    _jouer(monde, outils, "serper_asynchrone", {"moment": moment}, par_oto_call=par_oto_call,
           coupure="annulation")
    assert _comptes("PALMARES_ANNULES") == (
        {("serper", empreinte(f"org:{monde[1]}")): 1} if compte else {})


@_VOIES
def test_un_appel_servi_ne_se_compte_pas_annule(monde, outils, par_oto_call):
    _jouer(monde, outils, "serper_asynchrone", {}, par_oto_call=par_oto_call, coupure=None)
    assert _comptes("PALMARES_ANNULES") == {}


@_VOIES
def test_un_reglement_perdu_se_compte(monde, outils, monkeypatch, caplog, par_oto_call):
    from oto_mcp import access
    from oto_mcp.limite_refus_top import empreinte

    def panne(*a):
        raise RuntimeError("base indisponible")

    monkeypatch.setattr(access, "debiter_plateforme", panne)
    outils.lacher.set()
    _jouer(monde, outils, "serper_synchrone", {"units": 1}, par_oto_call=par_oto_call,
           coupure=None)
    assert _comptes() == {("settlement:serper_synchrone", empreinte("instance")): 1}


@_VOIES
@pytest.mark.parametrize("coupure", [None, "délai"])
def test_tous_les_fils_pris_l_appel_est_regle_et_sa_ligne_ecrite(
        monde, outils, monkeypatch, par_oto_call, coupure):
    """Les fils que se partagent les outils synchrones (anyio) et `asyncio.to_thread` sont
    tous pris au moment où l'appel finit, plus longtemps que la borne d'une écriture. La
    rédaction d'un résultat, qui en prend un avant le règlement d'un appel direct, est
    jouée sur place."""
    from oto_mcp.middleware import field_redaction

    async def sur_place(f, *a):
        return f(*a)

    monkeypatch.setattr(field_redaction, "run_in_threadpool", sur_place)
    monkeypatch.setattr(fin_d_appel, "DUREE_MAX_S", 0.5)
    if coupure:
        _au_dela(monkeypatch, 0.3)
    avant, vus = _debite(), []

    @contextlib.asynccontextmanager
    async def fils_pris():
        places, liberer = anyio.to_thread.current_default_thread_limiter(), threading.Event()
        preneurs = [object() for _ in range(int(places.available_tokens))]
        for p in preneurs:
            places.acquire_on_behalf_of_nowait(p)
        fils = ThreadPoolExecutor(1)
        asyncio.get_running_loop().set_default_executor(fils)
        fils.submit(liberer.wait, 10)
        try:
            yield
            vus.append((_debite() - avant, len(_sql(
                "SELECT id FROM tool_calls WHERE tool = 'serper_asynchrone' AND id > %s",
                depuis))))
        finally:
            liberer.set()
            for p in preneurs:
                places.release_on_behalf_of(p)

    depuis = _sql("SELECT coalesce(max(id), 0) AS n FROM tool_calls")[0]["n"]
    _jouer(monde, outils, "serper_asynchrone", {"units": 3}, par_oto_call=par_oto_call,
           coupure=coupure, fin=fils_pris, attente=1.5)
    assert vus == [(3, 1)], "réglé et journalisé pendant que les fils sont pris"
    assert _debite() == avant + 3


def test_une_ecriture_est_bornee_pas_l_attente_d_un_fil(monkeypatch, caplog):
    monkeypatch.setattr(fin_d_appel, "DUREE_MAX_S", 0.2)
    monkeypatch.setattr(fin_d_appel, "_PLACES", anyio.CapacityLimiter(1))
    faits: list = []

    async def scene() -> None:
        await asyncio.gather(
            *(fin_d_appel.regler(f"outil_{i}", lambda i=i: (time.sleep(0.1), faits.append(i)))
              for i in range(4)),
            fin_d_appel.regler("bloque", time.sleep, 1))

    asyncio.run(scene())
    assert sorted(faits) == [0, 1, 2, 3]
    assert [c for (c, _) in _comptes()] == ["settlement:bloque"]
    assert "règlement non écrit (bloque)" in caplog.text


def test_l_arret_n_attend_pas_sans_fin(monkeypatch, caplog):
    monkeypatch.setattr(fin_d_appel, "ARRET_MAX_S", 0.05)

    async def scene() -> None:
        tache = fin_d_appel.lancer(asyncio.sleep(5))
        await fin_d_appel.vider()
        assert not tache.done()
        tache.cancel()

    asyncio.run(scene())
    assert "1 fins d'appel abandonnées" in caplog.text


# ── La clé résolue après la coupure ───────────────────────────────────────────

@pytest.fixture
def cles(monde):
    from oto_mcp import credentials_store
    from oto_mcp.capabilities import api_tokens
    api_tokens._keys_create(SimpleNamespace(sub="op"), SimpleNamespace(
        provider="dataforseo", label="prod", api_key="",
        fields={"login": "banc", "password": "secret"}))
    credentials_store.platform_grant("dataforseo", f"org:{monde[1]}")
    for nom in ("dataforseo", "web"):
        selection.set_state(SUB, nom, selection.ACTIVE, monde[1])


@_VOIES
@pytest.mark.parametrize("outil,arguments,reponse,debit", [
    ("web_read", {"url": "https://exemple.test/"},
     {"text": "Une page. " * 80, "markdown": "Une page. " * 80, "credits": 2}, 2),
    # Un outil sans débit de quota (`reglement.SANS_DEBIT`).
    ("dataforseo", {"op": "keyword_overview", "keywords": ["x"], "location_code": 2250,
                    "language_code": "fr"},
     {"status_code": 20000, "cost": 0.1, "tasks": [
         {"status_code": 20000, "cost": 0.1, "result": [{"items": []}]}]}, 0)],
    ids=["web_read", "dataforseo"])
def test_une_cle_resolue_apres_la_coupure_est_vue_du_reglement(
        monde, outils, cles, monkeypatch, outil, arguments, reponse, debit, par_oto_call):
    """L'annulation arrive pendant que le fil résout la clé : l'appel attend sa fin."""
    from oto_mcp import access
    from oto_mcp.tools import web
    monkeypatch.setattr(web, "_fetch_http", lambda url: {"ok": False, "verdict": "banc"})
    monkeypatch.setattr(web, "_cible_avec_repli_www", lambda url: (url, None))
    for nom in ("resolve_api_key", "resolve_credential"):
        def lent(*a, _vrai=getattr(access, nom), **k):
            outils.tenir()
            return _vrai(*a, **k)
        monkeypatch.setattr(access, nom, lent)

    def repondre(self, method, url, **k):
        rendue = requests.Response()
        rendue.status_code = 200
        rendue.raw = urllib3.HTTPResponse(io.BytesIO(json.dumps(reponse).encode()),
                                          preload_content=False)
        return rendue

    monkeypatch.setattr(requests.Session, "request", repondre)
    avant = _debite()
    lignes = _jouer(monde, outils, outil, arguments, par_oto_call=par_oto_call,
                    coupure="annulation")
    (cible,) = [x for x in lignes if x["tool"] == outil]
    assert (cible["ok"], cible["error_kind"], cible["key_mode"], cible["annule"]) == (
        True, None, "platform", True)
    assert _debite() == avant + debit
