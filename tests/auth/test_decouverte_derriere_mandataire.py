"""La découverte OAuth de `/mcp` derrière un mandataire (reverse proxy), et les noms que
la plateforme se réserve — tests seuls, aucun changement de comportement.

Ce que la découverte tient aujourd'hui, et que ces tests figent :

- **Le `Host` fait foi, jamais `X-Forwarded-*`.** Le mandataire de la plateforme transmet
  le `Host` d'origine ; la métadonnée de ressource protégée (RFC 9728) et le `WWW-Authenticate`
  du 401 se calculent sur lui. Un en-tête `X-Forwarded-Host` écrit par un client ne doit
  JAMAIS faire annoncer l'émetteur d'un autre tenant ni une autre audience : le host décide
  vers quel annuaire on envoie l'utilisateur.
- **L'URL publique est celle que l'instance déclare** (`OTO_MCP_PUBLIC_URL`), pas celle
  qu'elle devine de la socket (`127.0.0.1:8000`, `http`) : derrière un mandataire, tout
  document annonce du `https` sur le host public.

Les noms réservés : le préfixe d'outils d'un tenant ne peut pas valoir un namespace
existant, et `_org` est le nom d'un paramètre de contexte que l'adaptateur MCP injecte.
"""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from oto_mcp import tenancy

_PUBLIC = "https://mcp.oto.cx"
_EMETTEUR_PRIMAIRE = "https://auth.oto.cx/oidc"
_EMETTEUR_TENANT = "https://auth.acme.test/oidc"
_CHEMINS = ("/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/mcp")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", _PUBLIC)
    monkeypatch.setenv("LOGTO_ENDPOINT", "https://auth.oto.cx")


@pytest.fixture
def partenaire():
    avant = tenancy.current()
    tenancy.install(tenancy.IssuerRegistry(tenancy.build(
        "https://auth.oto.cx/oidc",
        tenants=[{"slug": "acme", "name": "Acme", "issuer": _EMETTEUR_TENANT,
                  "jwks_uri": f"{_EMETTEUR_TENANT}/jwks",
                  "hosts": ["mcp.acme.test"]}])))
    yield
    tenancy.install(avant)


def _prm(chemin: str, **entetes) -> dict:
    from oto_mcp.auth import decouverte
    app = Starlette(routes=decouverte.make_routes(_PUBLIC))
    with TestClient(app) as client:
        r = client.get(chemin, headers=entetes)
        assert r.status_code == 200, r.text
        return r.json()


# --- la métadonnée de ressource derrière le mandataire ---------------------------

@pytest.mark.parametrize("chemin", _CHEMINS)
def test_les_en_tetes_du_mandataire_ne_changent_pas_un_octet_du_document(chemin):
    """Le mandataire ajoute `X-Forwarded-*` à chaque requête : le document servi est
    celui que le même `Host` reçoit sans eux."""
    nu = _prm(chemin, host="mcp.oto.cx")
    derriere = _prm(chemin, host="mcp.oto.cx", **{
        "x-forwarded-host": "mcp.oto.cx", "x-forwarded-proto": "https",
        "x-forwarded-port": "443", "x-forwarded-for": "203.0.113.7"})
    assert derriere == nu
    assert nu["resource"] == f"{_PUBLIC}/mcp"
    assert nu["authorization_servers"] == [_EMETTEUR_PRIMAIRE]


@pytest.mark.parametrize("chemin", _CHEMINS)
def test_un_x_forwarded_proto_http_ne_fait_pas_annoncer_du_http(chemin):
    """L'audience annoncée est toujours `https` : un schéma lu de la socket (le
    mandataire parle `http` à l'instance) ferait demander un jeton pour une ressource
    que personne ne sert."""
    doc = _prm(chemin, host="mcp.oto.cx", **{"x-forwarded-proto": "http"})
    assert doc["resource"] == f"{_PUBLIC}/mcp"


def test_un_host_avec_port_et_majuscules_se_lit_comme_le_host_nu():
    """Un mandataire qui ne normalise pas le `Host` le passe tel que le client l'a écrit."""
    doc = _prm(_CHEMINS[0], host="MCP.OTO.CX:443")
    assert doc["resource"] == f"{_PUBLIC}/mcp"


def test_un_host_de_tenant_derriere_le_mandataire_annonce_son_emetteur(partenaire):
    """Le host du tenant, transmis tel quel par le mandataire, vaut sans `X-Forwarded-*`
    comme avec."""
    for plus in ({}, {"x-forwarded-host": "mcp.acme.test", "x-forwarded-proto": "https"}):
        doc = _prm(_CHEMINS[1], host="mcp.acme.test", **plus)
        assert doc["authorization_servers"] == [_EMETTEUR_TENANT]
        assert doc["resource"] == "https://mcp.acme.test/mcp"
        assert doc["resource_name"] == "Acme"


def test_un_x_forwarded_host_ecrit_par_un_client_ne_designe_aucun_tenant(partenaire):
    """Le cran qui compte : sans lui, un client ferait annoncer l'émetteur d'un
    partenaire (ou une audience) en nommant son host dans un en-tête qu'il écrit."""
    doc = _prm(_CHEMINS[0], host="mcp.oto.cx",
               **{"x-forwarded-host": "mcp.acme.test"})
    assert doc["authorization_servers"] == [_EMETTEUR_PRIMAIRE]
    assert doc["resource"] == f"{_PUBLIC}/mcp"
    assert doc["resource_name"] == "oto MCP"


def test_un_host_reecrit_en_interne_retombe_sur_l_adresse_publique_declaree(partenaire):
    """Un mandataire qui réécrit le `Host` (`127.0.0.1:8000`) et ne porte le host public
    que dans `X-Forwarded-Host` n'est pas suivi : le document annonce l'adresse déclarée
    de l'instance, jamais l'adresse interne — et jamais un tenant déduit de l'en-tête.
    (Choix de conception : le mandataire de la plateforme conserve le `Host`.)"""
    doc = _prm(_CHEMINS[0], host="127.0.0.1:8000",
               **{"x-forwarded-host": "mcp.acme.test", "x-forwarded-proto": "https"})
    assert doc["resource"] == f"{_PUBLIC}/mcp"
    assert doc["authorization_servers"] == [_EMETTEUR_PRIMAIRE]
    assert "127.0.0.1" not in str(doc)


# --- le 401 : le pointeur de découverte derrière le mandataire -------------------

def _app_401():
    """Le vrai serveur d'authentification, comme `main` l'assemble (cf. test_mcp_401_accueil)."""
    from fastmcp.server.auth import AccessToken, TokenVerifier

    from oto_mcp import server
    from oto_mcp.auth import decouverte

    class _Rien(TokenVerifier):
        async def verify_token(self, token: str) -> "AccessToken | None":
            return None

    app = server._build_mcp("streamable_http", _Rien()).http_app()
    for route in reversed(decouverte.make_routes(_PUBLIC)):
        app.router.routes.insert(0, route)
    app.add_middleware(server.TenantChallengeMiddleware)
    return app


_INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "banc", "version": "0"}}}
_MCP = {"accept": "application/json, text/event-stream",
        "content-type": "application/json"}


def _challenge(**entetes) -> str:
    with TestClient(_app_401()) as c:
        r = c.post("/mcp", json=_INIT, headers={**_MCP, **entetes})
    assert r.status_code == 401
    return r.headers["www-authenticate"]


def test_le_401_pointe_la_metadonnee_de_l_adresse_publique_derriere_le_mandataire():
    for plus in ({}, {"x-forwarded-host": "mcp.oto.cx", "x-forwarded-proto": "https"}):
        assert ('resource_metadata="https://mcp.oto.cx/.well-known/'
                'oauth-protected-resource') in _challenge(host="mcp.oto.cx", **plus)


def test_le_401_d_un_host_de_tenant_pointe_la_metadonnee_de_ce_host(partenaire):
    assert ('resource_metadata="https://mcp.acme.test/.well-known/'
            'oauth-protected-resource') in _challenge(host="mcp.acme.test")


def test_un_x_forwarded_host_de_tenant_ne_reecrit_pas_le_challenge(partenaire):
    """Le challenge suit le `Host`, comme le document qu'il pointe : les deux ne peuvent
    pas diverger, ni se laisser guider par un en-tête que le client écrit."""
    c = _challenge(host="mcp.oto.cx", **{"x-forwarded-host": "mcp.acme.test"})
    assert "acme.test" not in c
    assert 'resource_metadata="https://mcp.oto.cx/' in c


# --- les noms réservés ------------------------------------------------------------

def test_aucun_namespace_du_registre_n_est_un_prefixe_permis():
    """`<ns>_x` désignerait à la fois l'alias et l'outil réel du connecteur : tout
    namespace DÉCLARÉ est refusé, pas seulement le témoin de `test_tool_alias_par_tenant`.
    Population dérivée du registre : un connecteur neuf y entre tout seul."""
    from oto_mcp import providers, tool_alias
    namespaces = sorted(providers._NS_INDEX)
    assert namespaces, "registre vide : le test ne prouverait rien"
    permis = [ns for ns in namespaces if tool_alias.normalize_prefix(ns)]
    assert not permis, f"préfixes permis alors qu'un connecteur porte ce namespace : {permis}"


def test_aucun_namespace_d_outil_servi_n_est_un_prefixe_permis():
    """Même garde, côté OUTILS servis : le premier token de chaque capacité MCP."""
    from oto_mcp import tool_alias
    from oto_mcp.capabilities import registry
    from oto_mcp.tool_visibility import namespace_of
    noms = {namespace_of(c.mcp) for c in registry.CAPABILITIES if c.mcp}
    assert "oto" in noms, "aucun outil de la plateforme servi : le test ne prouverait rien"
    permis = sorted(ns for ns in noms if tool_alias.normalize_prefix(ns))
    assert not permis, f"namespaces d'outils servis permis comme préfixe : {permis}"


def test_org_est_un_nom_de_parametre_reserve_que_toute_capacite_mcp_laisse_libre():
    """`_org` est injecté sur toute capacité exposée en MCP : une capacité qui le
    déclarerait elle-même est exclue de la liste (le paramètre serait dupliqué), et
    aucune capacité réelle ne le fait."""
    from oto_mcp.capabilities import _mcp_adapter, registry
    reserves = _mcp_adapter.reserved_org_tool_names(registry.CAPABILITIES)
    exposees = {c.mcp for c in registry.CAPABILITIES if c.mcp}
    assert reserves == exposees, "une capacité déclare `_org` elle-même"
    assert all("_org" not in c.Input.model_fields for c in registry.CAPABILITIES if c.mcp)
