"""Des identifiants devant l'hôte : admis pour l'adresse d'une carte, là où ils servent.

Une instance derrière une authentification HTTP les reçoit à côté de la clé. Ils quittent
l'adresse avant tout envoi : aucune erreur ni aucun journal ne les porte, aucun autre hôte
ne les reçoit. Aucun réseau : l'envoi est remplacé sous l'adaptateur gardé.
"""
from __future__ import annotations

import asyncio
import json
import logging
from base64 import b64encode
from http.client import HTTPMessage
from io import BytesIO
from types import SimpleNamespace

import pytest
import requests
from fastmcp import FastMCP
from requests.adapters import HTTPAdapter
from urllib3 import HTTPResponse

from oto_mcp import access, egress, egress_transport, file_source as fs
from oto_mcp.connectors import api_apps, api_mcp, api_operations, api_session
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import api as api_tool, n8n as n8n_tool, web

LIGNE = ("org", "7", "")
MOT = "mot-de-test"
CARTE = f"https://compte:{MOT}@carte.example"
JETONS = f"https://compte:{MOT}@jetons.example/token"


def _basic(compte: str, mot: str) -> str:
    return "Basic " + b64encode(f"{compte}:{mot}".encode()).decode()


PORTE = _basic("compte", MOT)


@pytest.fixture
def amont(monkeypatch):
    """`envois` : `(url, en-têtes)` partis ; `reponses` : hôte + chemin → (statut, corps,
    en-têtes), un 200 `{}` par défaut, ou une exception à lever."""
    etat = SimpleNamespace(envois=[], reponses={})
    monkeypatch.setattr(egress, "resolved_addresses", lambda h, p: {"93.184.216.34"})

    def envoyer(self, demande, **k):
        etat.envois.append((demande.url, dict(demande.headers)))
        cle = demande.url.split("://", 1)[1].split("?")[0]
        prevue = etat.reponses.get(cle, (200, "{}", {}))
        if isinstance(prevue, Exception):
            raise prevue
        r = requests.Response()
        r.status_code, corps, entetes = prevue
        r._content, r.url, r.request, r.connection = corps.encode(), demande.url, demande, self
        r.headers.update({"Content-Type": "application/json", **entetes})
        lus = HTTPMessage()
        for nom, valeur in entetes.items():
            lus[nom] = valeur
        r.raw = HTTPResponse(body=BytesIO(corps.encode()), preload_content=False)
        r.raw._original_response = SimpleNamespace(msg=lus, isclosed=lambda: True)
        return r
    monkeypatch.setattr(HTTPAdapter, "send", envoyer)
    return etat


def _client(**champs):
    return api_tool.client_for({"base_url": CARTE, "token": "K", **champs}, row=LIGNE)


# ── ils servent, à côté de la clé, et l'URL envoyée ne les porte pas ─────────

@pytest.mark.parametrize("mode,champs", [
    ("header", {"header_name": "x-api-key"}), ("query", {"query_param": "cle"}), ("none", {}),
])
def test_api_les_envoie_a_cote_de_la_cle(amont, mode, champs):
    _client(auth_mode=mode, **champs).request("GET", "/x")
    (url, entetes), = amont.envois
    assert url.split("?")[0] == "https://carte.example/x"
    assert entetes["Authorization"] == PORTE
    if mode == "header":
        assert entetes["x-api-key"] == "K"
    if mode == "query":
        assert url.endswith("?cle=K")


@pytest.mark.parametrize("mode", ["bearer", "oauth2", "oauth2_user", "session", ""])
def test_api_les_refuse_dans_les_autres_modes(amont, mode):
    with pytest.raises(egress.EgressRefused) as e:
        egress.check_url(
            api_session.without_identifiers({"auth_mode": mode, "base_url": CARTE},
                                            "base_url")[0],
            connector="api", titulaire=egress.AUCUN)
    assert "identifiants" in str(e.value) and MOT not in str(e.value)
    if mode:
        with pytest.raises(egress.EgressRefused):
            _client(auth_mode=mode)
    assert amont.envois == []


def test_api_en_mode_basic_les_retire_sans_les_envoyer(amont):
    _client(auth_mode="basic", username="a", password="b").request("GET", "/x")
    (url, entetes), = amont.envois
    assert (url, entetes["Authorization"]) == ("https://carte.example/x", _basic("a", "b"))


OAUTH2 = {"base_url": "https://carte.example", "auth_mode": "oauth2", "token_url": JETONS,
          "client_id": "c", "client_secret": "d"}


def _jeton(amont):
    amont.reponses["jetons.example/token"] = (200, json.dumps({"access_token": "T"}), {})


def test_le_serveur_de_jetons_du_mode_oauth2_les_recoit(amont):
    _jeton(amont)
    _client(**OAUTH2).request("GET", "/x")
    assert [(u, h["Authorization"]) for u, h in amont.envois] == [
        ("https://jetons.example/token", PORTE), ("https://carte.example/x", "Bearer T")]


def test_le_serveur_de_jetons_les_refuse_en_connexion_par_membre(amont):
    with pytest.raises(egress.EgressRefused) as e:
        _client(**{**OAUTH2, "auth_mode": "oauth2_user"})
    assert "`token_url`" in str(e.value) and MOT not in str(e.value)
    assert amont.envois == []


def test_le_serveur_de_jetons_d_un_serveur_mcp_les_recoit(amont):
    _jeton(amont)
    with api_mcp._session(OAUTH2, LIGNE) as s:
        assert s.headers["Authorization"] == "Bearer T"
    (url, entetes), = amont.envois
    assert (url, entetes["Authorization"]) == ("https://jetons.example/token", PORTE)


def test_le_serveur_de_jetons_ne_les_fait_pas_suivre_ni_citer(amont):
    amont.reponses["jetons.example/token"] = (
        307, "", {"Location": "https://autre.example/token"})
    amont.reponses["autre.example/token"] = (401, "{}", {})
    with pytest.raises(Exception) as e:
        _client(**OAUTH2).request("GET", "/x")
    assert "Authorization" not in amont.envois[1][1]
    assert MOT not in str(e.value)
    amont.reponses["jetons.example/token"] = (401, "{}", {})
    with pytest.raises(requests.HTTPError) as e:
        _client(**OAUTH2).request("GET", "/x")
    assert "jetons.example" in str(e.value) and MOT not in str(e.value)


@pytest.fixture
def pot(monkeypatch):
    """Le pot de cookies de la carte, en mémoire : `(champs lus, textes écrits)`."""
    lus, ecrits = [], []
    monkeypatch.setattr(api_session, "read_jar", lambda row, fields: lus.append(fields))
    monkeypatch.setattr(api_session, "jar_writer", lambda row, fields: ecrits.append)
    return lus, ecrits


SAUTS = {"login": {"path": "/entree", "method": "GET"}, "hosts": ["autre.example"]}


@pytest.mark.parametrize("suite,porte", [
    ("/fin", True), ("https://autre.example/fin", False), ("http://carte.example/fin", False)])
def test_le_mode_visitor_ne_les_porte_que_sur_la_carte(amont, pot, suite, porte):
    amont.reponses["carte.example/entree"] = (
        302, "", {"Location": suite, "Set-Cookie": "s=1"})
    _client(auth_mode="visitor", session=json.dumps(SAUTS)).request("GET", "/x")
    entree, fin, lecture = amont.envois
    assert entree[1]["Authorization"] == lecture[1]["Authorization"] == PORTE
    assert fin[1].get("Authorization") == (PORTE if porte else None)
    assert all("@" not in u for u, _ in amont.envois)
    assert pot[1] and MOT not in "".join(pot[1])


def test_n8n_les_envoie_a_cote_de_sa_cle(amont):
    n8n_tool._verify({"api_key": "K", "base_url": CARTE}, instance=LIGNE)
    (url, entetes), = amont.envois
    assert url.startswith("https://carte.example/api/v1/workflows")
    assert (entetes["Authorization"], entetes["X-N8N-API-KEY"]) == (PORTE, "K")


def test_un_compte_sans_mot_de_passe_n_envoie_rien(amont):
    # Comme `requests` : une adresse `compte@hôte` n'a jamais porté d'authentification.
    n8n_tool._verify({"api_key": "K", "base_url": f"https://{MOT}@carte.example"},
                     instance=LIGNE)
    (url, entetes), = amont.envois
    assert "Authorization" not in entetes and MOT not in url


@pytest.mark.parametrize("mode,attendu", [("header", PORTE), ("basic", _basic("a", "b"))])
def test_un_serveur_mcp_les_recoit(amont, mode, attendu):
    amont.reponses["carte.example/"] = (
        200, json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}), {})
    api_mcp._ouvrir({"base_url": CARTE + "/", "auth_mode": mode, "header_name": "x-api-key",
                     "token": "K", "username": "a", "password": "b"}, LIGNE)
    assert {(u, h["Authorization"]) for u, h in amont.envois} == {
        ("https://carte.example/", attendu)}


def test_le_refus_du_mode_session_dit_quoi_faire(amont):
    with pytest.raises(egress.EgressRefused) as e:
        _client(auth_mode="session", username="a", password="b", session="{}")
    assert "`username` et `password`" in str(e.value) and MOT not in str(e.value)


def _nue(url):
    return egress_transport.sans_identifiants(url, connector="n8n", field="base_url")


def test_l_adresse_sans_identifiants_reste_telle_quelle():
    assert _nue("https://a.example:8443/x?y=1") == ("https://a.example:8443/x?y=1", None)
    nue, auth = _nue("https://compte:a%40b@a.example:8443/x?y=1")
    assert (nue, auth.username, auth.password) == (
        "https://a.example:8443/x?y=1", "compte", "a@b")


# ── ils ne partent vers aucun autre hôte ─────────────────────────────────────

def test_une_redirection_ne_les_emporte_pas(amont):
    amont.reponses["carte.example/x"] = (302, "", {"Location": "https://autre.example/y"})
    with pytest.raises(ValueError) as e:
        _client(auth_mode="none").request("GET", "/x")
    assert MOT not in str(e.value)
    amont.reponses["carte.example/api/v1/workflows"] = amont.reponses["carte.example/x"]
    with pytest.raises(ValueError) as e:
        n8n_tool._verify({"api_key": "K", "base_url": CARTE}, instance=LIGNE)
    assert MOT not in str(e.value)
    assert [u.split("/")[2] for u, _ in amont.envois] == ["carte.example"] * 2


@pytest.mark.parametrize("adresse,porte", [
    ("https://carte.example/fin", True),
    ("https://CARTE.example:443/fin", True),
    ("https://autre.example/fin", False),
    ("http://carte.example/fin", False),
    ("https://carte.example:8443/fin", False),
])
def test_la_session_ne_les_porte_que_vers_la_carte(amont, adresse, porte):
    nue, auth = _nue(CARTE)
    s = requests.Session()
    s.auth = auth
    s.get(adresse)
    amont.reponses["carte.example/suite"] = (302, "", {"Location": adresse})
    s.get(nue + "/suite")
    directe, _, suivie = (h for _, h in amont.envois)
    assert ("Authorization" in directe) is ("Authorization" in suivie) is porte


@pytest.mark.parametrize("schema", ["https", "http"])
def test_la_session_compare_aussi_le_schema_sur_un_port_nomme(amont, schema):
    _, auth = _nue(CARTE.replace("carte.example", "carte.example:8443"))
    s = requests.Session()
    s.auth = auth
    s.get(f"{schema}://carte.example:8443/fin")
    assert ("Authorization" in amont.envois[0][1]) is (schema == "https")


# ── aucune erreur, aucun journal ne les cite ─────────────────────────────────

@pytest.mark.parametrize("panne", [
    (401, "{}", {}), (500, "{}", {}), (302, "", {"Location": "/ailleurs"}),
    requests.ConnectionError("coupé"), requests.Timeout("trop long"),
])
@pytest.mark.parametrize("outil", ["api_get", "n8n_list_workflows"])
def test_ni_l_erreur_ni_le_journal_ne_les_citent(amont, monkeypatch, caplog, capfd, outil,
                                                panne):
    caplog.set_level(logging.DEBUG)
    amont.reponses.update({"carte.example/x": panne, "carte.example/api/v1/workflows": panne})
    monkeypatch.setattr(api_tool, "current_user_sub_from_token", lambda: "u-1")
    monkeypatch.setattr(api_tool, "_resolve", lambda: SimpleNamespace(
        fields={"base_url": CARTE, "auth_mode": "none"}, entity_type="org", entity_id="7",
        account=""))
    monkeypatch.setattr(access, "resolve_credential_fields",
                        lambda nom, *a: {"api_key": "K", "base_url": CARTE})
    m = FastMCP("t")
    (api_tool if outil == "api_get" else n8n_tool).register(m)
    with pytest.raises(Exception) as e:
        asyncio.run(m.call_tool(outil, {"path": "/x"} if outil == "api_get" else {}))
    assert amont.envois
    dit, cause = "", e.value
    while cause is not None:
        dit += str(cause) + repr(cause)
        cause = cause.__cause__ or cause.__context__
    sorties = capfd.readouterr()
    dit += caplog.text + sorties.out + sorties.err
    assert dit.strip()
    assert MOT not in dit and PORTE.split()[1] not in dit


# ── la forme admise, et le refus par défaut ──────────────────────────────────

@pytest.mark.parametrize("url", [
    f"https://compte:{MOT}@autre@carte.example/",
    "https://@carte.example/",
    f"https://compte:{MOT}\\@carte.example/",
    f"https://compte:{MOT}\t@carte.example/",
    f"https://compte:{MOT}/@carte.example/",
    f"https://compte:{MOT}?@carte.example/",
    f"https://compte:{MOT}#@carte.example/",
])
def test_une_forme_douteuse_est_refusee_meme_pour_une_carte(amont, url):
    with pytest.raises(egress.EgressRefused) as e:
        n8n_tool._guarded("K", url, egress.AUCUN)
    assert MOT not in str(e.value)
    assert amont.envois == []


def test_deux_arobases_disent_comment_ecrire_l_adresse(amont):
    with pytest.raises(egress.EgressRefused, match="%40"):
        n8n_tool._guarded("K", f"https://compte:{MOT}@autre@carte.example/", egress.AUCUN)


@pytest.mark.parametrize("mode", ["n8n", "header", "visitor"])
def test_ils_ont_quitte_l_adresse_avant_la_garde(monkeypatch, mode):
    lues = []

    def lire(url, **k):
        lues.append(url)
        raise egress.EgressRefused("stop")
    monkeypatch.setattr(egress, "check_url", lire)
    with pytest.raises(egress.EgressRefused):
        n8n_tool._guarded("K", CARTE, egress.AUCUN) if mode == "n8n" \
            else _client(auth_mode=mode)
    assert lues == ["https://carte.example"]


def test_l_hote_juge_est_celui_de_la_connexion(monkeypatch):
    vus = []
    monkeypatch.setattr(egress, "resolved_addresses",
                        lambda h, p: vus.append((h, p)) or {"10.0.0.7"})
    with pytest.raises(egress.EgressRefused):
        n8n_tool._guarded("K", f"https://public.example:{MOT}@c%61rte.example:8443/",
                          egress.AUCUN)
    assert vus == [("carte.example", 8443)]


def test_une_adresse_d_agent_les_refuse(amont):
    with pytest.raises(McpError) as e:
        web.check_url_public(CARTE)
    refus = [str(e.value)]
    with pytest.raises(fs.FileSourceError) as e:
        fs.resolve({"kind": "url", "url": CARTE})
    refus.append(str(e.value))
    with pytest.raises(api_operations.ImportFailed) as e:
        api_operations.fetch_public_document(CARTE)
    refus.append(str(e.value))
    assert all("identifiants" in r and MOT not in r for r in refus)
    assert amont.envois == []
