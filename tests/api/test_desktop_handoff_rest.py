"""La connexion d'un client de bureau par le navigateur, SUR LES ROUTES SERVIES et une
vraie base (l'anti-rejeu du code est une ligne `upload_tokens_used`, partagée entre
processus).

`POST /api/desktop/handoff` (capacité, session interactive) émet le code ;
`POST /api/desktop/exchange` (sans auth) l'échange contre un one-time token minté à
l'instant pour l'email primaire du compte du code. L'annuaire est bouchonné : aucun
appel ne sort.

Le faux jeton du banc est `<sub>` (session du tableau de bord, `azp` = `DASHBOARD`),
`<sub>~<client>` (session d'une autre application), `<sub>~cid:<client>` (claim
`client_id` seul) ou `<sub>~` (aucun des deux).
"""
from __future__ import annotations

import base64
import hashlib

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from oto_mcp import desktop_handoff as noyau

HANDOFF = "/api/desktop/handoff"
EXCHANGE = "/api/desktop/exchange"
STATE = "S" * 40
VERIFIER = "verifier-" + "x" * 40
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(
    b"=").decode()
RETOUR = "http://127.0.0.1:49152/callback"
SUB = "usr_bureau"
EMAIL = "bureau@desktop.invalid"
DASHBOARD = "spa-tableau-de-bord"


class _Claims:
    def __init__(self, token: str):
        sub, sep, client = token.partition("~")
        self.claims = {"sub": sub, "email": f"{sub}@desktop.invalid", "name": sub}
        if not sep:
            self.claims["azp"] = DASHBOARD
        elif client.startswith("cid:"):
            self.claims["client_id"] = client[4:]
        elif client:
            self.claims["azp"] = client


class _Verifier:
    async def verify_token(self, token: str):
        return _Claims(token)


def _h(sub: str = SUB) -> dict:
    return {"Authorization": f"Bearer {sub}"}


@pytest.fixture(scope="module")
def live(pg_module_dsn):
    import os
    avant = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = pg_module_dsn
    try:
        from oto_mcp.db import init_db
        init_db()
        yield pg_module_dsn
    finally:
        if avant is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = avant


@pytest.fixture(scope="module")
def client(live):
    from oto_mcp.api import routes as api_routes
    return TestClient(Starlette(routes=api_routes.make_routes(_Verifier(),
                                                              mcp_instance=None)))


@pytest.fixture
def annuaire(monkeypatch, live):
    """L'annuaire bouchonné : l'email de chaque compte, et un carnet des mints."""
    from oto_mcp import email_templates
    from oto_mcp.api import desktop as route
    from oto_mcp.auth import annuaire as A
    monkeypatch.setenv("DATABASE_URL", live)
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-banc")
    monkeypatch.setenv("OTO_DESKTOP_HANDOFF_CLIENT_IDS", f"autre-spa, {DASHBOARD}")
    etat = {"emails": {SUB: EMAIL}, "mints": [], "mint": "ott-de-banc", "panne": False,
            "evenements": [], "avis": []}

    def _email(sub, *, strict=False):
        if etat["panne"]:
            raise A.AnnuaireIndisponible("ConnectError")
        return etat["emails"].get(sub)

    def _mint(email, *, expires_in=None, interaction_event=None):
        etat["mints"].append((email, expires_in))
        etat["evenements"].append(interaction_event)
        return etat["mint"]

    def _avis(to, **kw):
        etat["avis"].append((to, kw))
        return True

    monkeypatch.setattr(A, "logto_user_primary_email", _email)
    monkeypatch.setattr(A, "mint_one_time_token", _mint)
    monkeypatch.setattr(email_templates, "send_desktop_signin_email", _avis)
    monkeypatch.setattr(route, "_lancer", lambda f, *a: f(*a))
    noyau.vider_seaux()
    yield etat
    noyau.vider_seaux()


def _demande(**kw) -> dict:
    corps = {"state": STATE, "code_challenge": CHALLENGE, "code_challenge_method": "S256",
             "redirect_uri": RETOUR}
    corps.update(kw)
    return corps


def _code(client) -> str:
    r = client.post(HANDOFF, json=_demande(), headers=_h())
    assert r.status_code == 200, r.text
    assert r.json()["expires_in"] == 60
    return r.json()["code"]


def _echange(client, code, **kw):
    corps = {"code": code, "code_verifier": VERIFIER, "state": STATE,
             "redirect_uri": RETOUR}
    corps.update(kw)
    return client.post(EXCHANGE, json=corps)


# ── chemin heureux ────────────────────────────────────────────────────────────

def test_chemin_heureux(client, annuaire):
    r = _echange(client, _code(client))
    assert r.status_code == 200, r.text
    assert r.json() == {"one_time_token": "ott-de-banc", "login_hint": EMAIL,
                        "expires_in": 120}
    assert annuaire["mints"] == [(EMAIL, 120)], "minté À L'ÉCHANGE, 120 s"
    assert annuaire["evenements"] == ["SignIn"], "borné à la connexion"
    assert r.headers["cache-control"] == "no-store"
    assert [to for to, _ in annuaire["avis"]] == [EMAIL], "un avis par connexion"
    assert set(annuaire["avis"][0][1]) == {"quand", "ip", "user_agent", "locale"}


def test_un_avis_en_echec_ne_change_pas_la_reponse(client, annuaire, monkeypatch):
    from oto_mcp import email_templates

    def _panne(*a, **k):
        raise RuntimeError("aucun transport")

    monkeypatch.setattr(email_templates, "send_desktop_signin_email", _panne)
    r = _echange(client, _code(client))
    assert r.status_code == 200 and r.json()["one_time_token"] == "ott-de-banc"


def test_le_mint_attend_l_echange(client, annuaire):
    _code(client)
    assert annuaire["mints"] == [], "rien n'est minté à l'émission du code"


def test_la_duree_du_token_se_regle(client, annuaire, monkeypatch):
    monkeypatch.setenv("OTO_DESKTOP_OTT_TTL_S", "90")
    r = _echange(client, _code(client))
    assert r.json()["expires_in"] == 90 and annuaire["mints"] == [(EMAIL, 90)]


def test_l_email_vient_du_serveur_jamais_de_la_requete(client, annuaire):
    r = _echange(client, _code(client), login_hint="autre@desktop.invalid")
    assert r.status_code == 400 and r.json() == {"error": "invalid_request"}
    assert annuaire["mints"] == []


# ── un seul refus pour tout problème de code ──────────────────────────────────

def test_code_rejoue(client, annuaire):
    code = _code(client)
    assert _echange(client, code).status_code == 200
    r = _echange(client, code)
    assert r.status_code == 400 and r.json() == {"error": "invalid_grant"}
    assert len(annuaire["mints"]) == 1


def test_code_echu(client, annuaire, monkeypatch):
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-banc")
    code, _ = noyau.emettre_code(SUB, state=STATE, code_challenge=CHALLENGE,
                                 redirect_uri=RETOUR, maintenant=1_000)
    r = _echange(client, code)
    assert r.status_code == 400 and r.json() == {"error": "invalid_grant"}
    assert annuaire["mints"] == []


@pytest.mark.parametrize("champ,valeur", [
    ("state", "T" * 40),
    ("redirect_uri", "http://127.0.0.1:49153/callback"),
    ("code_verifier", "verifier-" + "y" * 40),
])
def test_liaison_fausse_puis_bon_essai(client, annuaire, champ, valeur):
    code = _code(client)
    r = _echange(client, code, **{champ: valeur})
    assert r.status_code == 400 and r.json() == {"error": "invalid_grant"}
    # Le code est brûlé : le bon essai suivant échoue aussi.
    r = _echange(client, code)
    assert r.status_code == 400 and r.json() == {"error": "invalid_grant"}
    assert annuaire["mints"] == []


def test_code_inconnu(client, annuaire):
    code = _code(client)
    p, s = code.split(".")
    r = _echange(client, p + "." + s[::-1])
    assert r.status_code == 400 and r.json() == {"error": "invalid_grant"}


# ── formes ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("corps", [
    _demande(code_challenge_method="plain"),
    _demande(state="court"),
    _demande(code_challenge="x" * 42),
    _demande(redirect_uri="http://localhost:49152/callback"),
    _demande(redirect_uri="http://127.0.0.1:80/callback"),
    _demande(redirect_uri="http://127.0.0.1:70000/callback"),
    _demande(redirect_uri="http://127.0.0.1:49152/callback?next=x"),
    _demande(redirect_uri="https://front.test/callback"),
    {k: v for k, v in _demande().items() if k != "state"},
    _demande(state=["a" * 40]),
])
def test_handoff_refuse_une_forme(client, annuaire, corps):
    r = client.post(HANDOFF, json=corps, headers=_h())
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"


@pytest.mark.parametrize("corps", [
    {},
    {"code": "a.b", "code_verifier": VERIFIER, "state": STATE, "redirect_uri": RETOUR},
    {"code": "x" * 20 + "." + "y" * 20, "code_verifier": "court", "state": STATE,
     "redirect_uri": RETOUR},
    {"code": "x" * 20 + "." + "y" * 20, "code_verifier": VERIFIER, "state": STATE},
    {"code": 1, "code_verifier": VERIFIER, "state": STATE, "redirect_uri": RETOUR},
])
def test_exchange_refuse_une_forme(client, annuaire, corps):
    r = client.post(EXCHANGE, json=corps)
    assert r.status_code == 400 and r.json() == {"error": "invalid_request"}


def test_exchange_refuse_un_corps_illisible(client, annuaire):
    r = client.post(EXCHANGE, content=b"{pas du json",
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 400 and r.json() == {"error": "invalid_request"}


# ── qui peut émettre un code ──────────────────────────────────────────────────

def test_handoff_sans_jeton(client, annuaire):
    assert client.post(HANDOFF, json=_demande()).status_code == 401


def test_handoff_refuse_un_jeton_d_api(client, annuaire):
    r = client.post(HANDOFF, json=_demande(), headers=_h("oto_" + "a" * 40))
    assert r.status_code == 403 and r.json()["error"] == "api_token_forbidden"


def test_handoff_refuse_en_tant_que(annuaire):
    """Sous « voir en tant que », le sub servi est celui du compte CONSULTÉ : un code
    ouvrirait une session à son nom."""
    from oto_mcp import session_org
    from oto_mcp.auth import hooks
    from oto_mcp.capabilities import desktop_handoff as cap
    from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
    jeton = session_org.set_view_user(SUB)
    porteur = hooks.poser_porteur_rest({"token_kind": None, "client_id": DASHBOARD})
    try:
        with pytest.raises(AuthzDenied) as e:
            cap._handoff(ResolvedCtx(sub=SUB, org_id=None), cap.HandoffInput(**_demande()))
    finally:
        hooks.retirer_porteur_rest(porteur)
        session_org.reset_view_user(jeton)
    assert (e.value.status, e.value.code) == (403, "view_as_forbidden")


# ── quelle APPLICATION peut émettre un code (liste positive) ──────────────────

def _refus_client(r):
    assert r.status_code == 403, r.text
    assert r.json()["error"] == "client_forbidden"


def test_handoff_refuse_un_client_dcr(client, annuaire):
    """Un client MCP inscrit par DCR : sa propre paire PKCE ne lui rapporte rien."""
    _refus_client(client.post(HANDOFF, json=_demande(),
                              headers=_h(f"{SUB}~dcr-client-mcp-tiers")))


def test_handoff_refuse_un_jeton_sans_azp(client, annuaire):
    _refus_client(client.post(HANDOFF, json=_demande(), headers=_h(f"{SUB}~")))


def test_handoff_accepte_le_tableau_de_bord_par_client_id(client, annuaire):
    """Sans `azp`, le claim `client_id` du jeton fait foi (mêmes ids)."""
    r = client.post(HANDOFF, json=_demande(), headers=_h(f"{SUB}~cid:{DASHBOARD}"))
    assert r.status_code == 200, r.text


def test_liste_vide_refuse_tout_meme_le_tableau_de_bord(client, annuaire, monkeypatch):
    monkeypatch.delenv("OTO_DESKTOP_HANDOFF_CLIENT_IDS")
    _refus_client(client.post(HANDOFF, json=_demande(), headers=_h()))
    monkeypatch.setenv("OTO_DESKTOP_HANDOFF_CLIENT_IDS", " , ")
    _refus_client(client.post(HANDOFF, json=_demande(), headers=_h()))


def test_le_refus_de_client_ne_brule_ni_debit_ni_annuaire(client, annuaire):
    """Jugé en PREMIER : 20 refus d'un client tiers n'entament pas le seau du compte
    et n'interrogent jamais l'annuaire."""
    annuaire["panne"] = True
    for _ in range(20):
        _refus_client(client.post(HANDOFF, json=_demande(), headers=_h(f"{SUB}~tiers")))
    annuaire["panne"] = False
    assert client.post(HANDOFF, json=_demande(), headers=_h()).status_code == 200


@pytest.fixture(scope="module")
def client_avec_vue(live):
    """L'app servie AVEC `ViewAsMiddleware` : un en-tête `X-Oto-Org` (que le tableau de
    bord pose partout) fait authentifier la requête une première fois par le middleware,
    puis par la route (options différentes : `allow_api_token=False`)."""
    from oto_mcp.api import routes as api_routes
    v = _Verifier()
    app = Starlette(routes=api_routes.make_routes(v, mcp_instance=None))
    return TestClient(api_routes.ViewAsMiddleware(app, verifier=v))


def test_porteur_memorise_garde_son_client(client_avec_vue, annuaire):
    entetes = {**_h(), "X-Oto-Org": "0"}
    assert client_avec_vue.post(HANDOFF, json=_demande(), headers=entetes).status_code == 200
    entetes = {**_h(f"{SUB}~dcr-client-mcp-tiers"), "X-Oto-Org": "0"}
    _refus_client(client_avec_vue.post(HANDOFF, json=_demande(), headers=entetes))


def test_la_reprise_du_porteur_memorise_garde_son_client(live):
    """Second `_authenticate` aux MÊMES options sur la même requête : il reprend le
    porteur mémorisé, et republie son client — sans quoi le tableau de bord, repris,
    serait refusé."""
    import anyio
    from starlette.requests import Request

    from oto_mcp.api import base

    scope = {"type": "http", "method": "POST", "path": HANDOFF, "query_string": b"",
             "headers": [(b"authorization", f"Bearer {SUB}".encode())]}
    requete = Request(scope)

    async def _deux_fois():
        for _ in range(2):
            scope.pop(base.CLE_PRINCIPAL, None)
            sub, err = await base._authenticate(requete, _Verifier(),
                                                allow_api_token=False)
            assert err is None and sub == SUB
            assert scope[base.CLE_PRINCIPAL]["client_id"] == DASHBOARD

    anyio.run(_deux_fois)
    assert scope[base.CLE_PORTEUR]["client_id"] == DASHBOARD


# ── compte sans token possible, annuaire en panne ─────────────────────────────

def test_compte_sans_email_409_au_handoff(client, annuaire):
    annuaire["emails"].pop(SUB)
    r = client.post(HANDOFF, json=_demande(), headers=_h())
    assert r.status_code == 409 and r.json()["error"] == "ott_unavailable"


def test_compte_d_un_tenant_tiers_409(client, annuaire, monkeypatch):
    from oto_mcp import tenancy

    def _tiers(sub, action):
        raise tenancy.ForeignTenantDirectory("tenant tiers")

    monkeypatch.setattr(tenancy, "require_primary_tenant", _tiers)
    r = client.post(HANDOFF, json=_demande(), headers=_h())
    assert r.status_code == 409 and r.json()["error"] == "ott_unavailable"


def test_annuaire_en_panne_au_handoff_503(client, annuaire):
    annuaire["panne"] = True
    r = client.post(HANDOFF, json=_demande(), headers=_h())
    assert r.status_code == 503 and r.json()["error"] == "directory_unavailable"


def test_email_retire_entre_handoff_et_echange_409(client, annuaire):
    code = _code(client)
    annuaire["emails"].pop(SUB)
    r = _echange(client, code)
    assert r.status_code == 409 and r.json() == {"error": "ott_unavailable"}


def test_mint_en_echec_503(client, annuaire):
    code = _code(client)
    annuaire["mint"] = None
    r = _echange(client, code)
    assert r.status_code == 503 and r.json() == {"error": "ott_mint_failed"}


def test_annuaire_en_panne_a_l_echange_503(client, annuaire):
    code = _code(client)
    annuaire["panne"] = True
    r = _echange(client, code)
    assert r.status_code == 503 and r.json() == {"error": "ott_mint_failed"}


# ── débit ─────────────────────────────────────────────────────────────────────

def test_handoff_429_par_compte(client, annuaire):
    for _ in range(10):
        assert client.post(HANDOFF, json=_demande(), headers=_h()).status_code == 200
    r = client.post(HANDOFF, json=_demande(), headers=_h())
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"
    assert int(r.headers["retry-after"]) >= 1
    # Un autre compte, depuis la même adresse, passe encore.
    annuaire["emails"]["usr_voisin"] = "voisin@desktop.invalid"
    assert client.post(HANDOFF, json=_demande(), headers=_h("usr_voisin")).status_code == 200


def test_handoff_429_par_adresse(client, annuaire):
    for i in range(30):
        sub = f"usr_nat_{i // 10}"
        annuaire["emails"][sub] = f"{sub}@desktop.invalid"
        assert client.post(HANDOFF, json=_demande(), headers=_h(sub)).status_code == 200
    annuaire["emails"]["usr_nat_x"] = "x@desktop.invalid"
    r = client.post(HANDOFF, json=_demande(), headers=_h("usr_nat_x"))
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"


def test_exchange_429_par_adresse(client, annuaire):
    corps = {"code": "x" * 20 + "." + "y" * 20, "code_verifier": VERIFIER,
             "state": STATE, "redirect_uri": RETOUR}
    for _ in range(30):
        assert client.post(EXCHANGE, json=corps).status_code == 400
    r = client.post(EXCHANGE, json=corps)
    assert r.status_code == 429 and r.json() == {"error": "rate_limited"}
    assert int(r.headers["retry-after"]) >= 1


# ── le one-time token part bien à l'annuaire avec SA durée ────────────────────

def test_le_mint_envoie_120_s_a_l_annuaire(monkeypatch):
    """Le vrai `mint_one_time_token`, le fil bouchonné (même banc que
    `tests/test_invitation_duree.py`) : c'est `expiresIn` qui fait foi."""
    import requests

    from oto_mcp.auth import annuaire as A
    vus: dict = {}

    class _Rep:
        def raise_for_status(self):
            pass

        def json(self):
            return {"token": "OTT"}

    monkeypatch.setattr(A, "_logto_base", lambda: "https://annuaire.test")
    monkeypatch.setattr(A, "_mgmt_token", lambda: "m2m")
    monkeypatch.setattr(requests, "post", lambda url, json, **kw: vus.update(json) or _Rep())
    assert A.mint_one_time_token(EMAIL, expires_in=noyau.ttl_ott(),
                                 interaction_event="SignIn") == "OTT"
    assert vus == {"email": EMAIL, "expiresIn": 120,
                   "context": {"interactionEvent": "SignIn"}}
    vus.clear()
    # Le lien d'invitation, lui, reste sans borne : il peut créer le compte.
    assert A.mint_one_time_token(EMAIL, expires_in=60) == "OTT"
    assert vus == {"email": EMAIL, "expiresIn": 60}


def test_lecture_stricte_distingue_la_panne(monkeypatch):
    import requests

    from oto_mcp.auth import annuaire as A
    monkeypatch.setattr(A, "_logto_base", lambda: "https://annuaire.test")
    monkeypatch.setattr(A, "_mgmt_token", lambda: "m2m")

    def _panne(*a, **k):
        raise requests.ConnectionError("injoignable")

    monkeypatch.setattr(requests, "get", _panne)
    assert A.logto_user_primary_email(SUB) is None
    with pytest.raises(A.AnnuaireIndisponible):
        A.logto_user_primary_email(SUB, strict=True)


@pytest.mark.parametrize("locale", [None, "en"])
def test_l_avis_de_connexion_dit_quand_d_ou_et_echappe(monkeypatch, locale):
    from oto_mcp import email as mailer, email_templates
    partis = []
    monkeypatch.setattr(mailer, "_send",
                        lambda to, subject, html, **kw: partis.append((to, subject, html))
                        or True)
    assert email_templates.send_desktop_signin_email(
        EMAIL, quand="2026-12-12 10:00 UTC", ip="203.0.113.7",
        user_agent="Mozilla/5.0 <script>x</script>", locale=locale)
    [(to, sujet, html)] = partis
    assert to == EMAIL
    assert ("signed in on a new computer" if locale == "en"
            else "connecté sur un nouvel ordinateur") in sujet
    assert "2026-12-12 10:00 UTC" in html and "203.0.113.7" in html
    assert "<script>" not in html and "&lt;script&gt;" in html
