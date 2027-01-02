"""Hunter, SerpApi, FullEnrich (21/12/2026), Apollo, Kaspr (01/2027) : le client apporte sa clé.

Plus de palier gratuit pour ces connecteurs : `platform_key_open` est éteint.
Ce banc le tient sur une vraie base, par le résolveur réel
(`resolve._resolve_credential_impl`) :
1. le registre ne les ouvre plus, et le catalogue n'annonce plus de palier gratuit ;
2. sans clé du membre, de son équipe ou de son org, l'appel est refusé proprement
   (« No `<connecteur>` key configured for you… » et le lien de la carte) ;
3. une clé plateforme posée par la console naît FERMÉE : elle ne sert pas un membre
   sans accord, l'appel est refusé de la même façon, sans repli ;
4. la clé du membre sert ;
5. un accord nominatif sur la clé plateforme sert.
"""
from __future__ import annotations

import os

import pytest

from _base_jetable import base_jetable
from oto_mcp.mcp_errors import McpError

ORG = 42
SUB = "membre-sans-cle"
FERMES = ("hunter", "serpapi", "fullenrich", "apollo", "kaspr")


@pytest.fixture
def base(pg_dsn, monkeypatch):
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", os.urandom(32).hex())
    with base_jetable(pg_dsn):
        from oto_mcp.db import init_db
        init_db()
        yield


@pytest.fixture
def membre_de_l_org(monkeypatch):
    from oto_mcp import access

    monkeypatch.setattr(access, "current_org", lambda sub: ORG)


def _resoudre(provider: str):
    from oto_mcp.access import resolve

    return resolve._resolve_credential_impl(provider, "auto", SUB, check_usage=False)


def _refus(provider: str) -> str:
    from oto_mcp import links

    with pytest.raises(McpError) as e:
        _resoudre(provider)
    msg = str(e.value)
    assert f"No `{provider}` key configured for you" in msg, msg
    lien = links.ou_poser_la_cle(SUB, org=ORG, connecteur=provider)
    assert lien, "l'instance de test déclare une page des connecteurs"
    assert lien in msg, msg
    return msg


@pytest.mark.parametrize("provider", FERMES)
def test_le_registre_et_le_catalogue_n_ouvrent_plus_la_cle(provider):
    from oto_mcp import providers

    assert providers.REGISTRY[provider].platform_key_open is False
    fiche = next(r for r in providers.public_catalog() if r["name"] == provider)
    assert fiche["free_tier"] is None


@pytest.mark.parametrize("provider", FERMES)
def test_sans_cle_le_refus_pointe_la_carte(base, membre_de_l_org, provider):
    from oto_mcp import credentials_store

    assert not credentials_store.list_platform_instances(provider)
    msg = _refus(provider)
    if provider in credentials_store.OUVERTURE_IGNOREE:
        # Only « bring your own » there: no loan proposed, nothing said of the key.
        assert "platform key" not in msg, msg
    else:
        assert f"oto does not provide a `{provider}` platform key" in msg, msg


@pytest.mark.parametrize("provider", FERMES)
def test_une_cle_plateforme_posee_ne_sert_pas_sans_accord(base, membre_de_l_org,
                                                          provider):
    from oto_mcp import credentials_store

    credentials_store.set_platform_key("env", provider, "cle-plateforme", set_by="admin")
    [inst] = credentials_store.list_platform_instances(provider)
    assert inst["share_mode"] == "closed" and not inst["share_down"]
    _refus(provider)


@pytest.mark.parametrize("provider", FERMES)
def test_la_cle_du_membre_sert(base, membre_de_l_org, provider):
    from oto_mcp import credentials_store

    credentials_store.set_platform_key("env", provider, "cle-plateforme", set_by="admin")
    credentials_store.set_credential("member", f"{ORG}:{SUB}", provider, "cle-perso",
                                     set_by=SUB)
    servi = _resoudre(provider)
    assert not servi.is_platform and servi.secret == "cle-perso"


@pytest.mark.parametrize("provider", FERMES)
def test_un_accord_sur_la_cle_plateforme_sert(base, membre_de_l_org, provider):
    from oto_mcp import credentials_store

    credentials_store.set_platform_key("env", provider, "cle-plateforme", set_by="admin")
    _refus(provider)
    credentials_store.platform_grant(provider, f"org:{ORG}")
    servi = _resoudre(provider)
    assert servi.is_platform and servi.secret == "cle-plateforme"
