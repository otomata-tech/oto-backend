"""Une clé plateforme posée du temps d'un palier gratuit reste `open` au coffre.

Pour les connecteurs nommés dans `credentials_store.OUVERTURE_IGNOREE`, le code ferme
cette ligne à la lecture, sans l'écrire : seuls un accord, ou la clé de l'appelant,
servent. Les autres connecteurs gardent la lecture de la ligne telle qu'elle est
(`serpapi` en témoin). Sur une vraie base, par le résolveur réel, que l'ancien chemin
ou la chaîne décide (`OTO_L7_DECIDE`).
"""
from __future__ import annotations

import os

import pytest

from _base_jetable import base_jetable
from oto_mcp.mcp_errors import McpError

ORG = 42
SUB = "membre-sans-cle"


@pytest.fixture(params=["legacy", "chain"])
def base(pg_dsn, monkeypatch, request):
    from oto_mcp import access

    monkeypatch.setenv("OTO_MCP_MASTER_KEY", os.urandom(32).hex())
    monkeypatch.setenv("OTO_L7_DECIDE", request.param)
    monkeypatch.setattr(access, "current_org", lambda sub: ORG)
    with base_jetable(pg_dsn):
        from oto_mcp.db import init_db
        init_db()
        yield


def _ligne_restee_ouverte(provider: str) -> None:
    """La ligne telle qu'un palier gratuit l'a laissée, arête « tout le monde » comprise."""
    from oto_mcp import credentials_store, grants_chain
    from oto_mcp.db import _connect
    from oto_mcp.db import grants as db_grants

    credentials_store.set_platform_key("env", provider, "cle-plateforme", set_by="admin")
    with _connect() as conn:
        conn.execute(
            "UPDATE connector_credentials SET share_mode = 'open' "
            "WHERE entity_type = 'platform' AND connector = %s", (provider,))
    db_grants.insert_grant(
        resource_id=grants_chain.instance_ref("env", provider),
        grantor_kind="platform", grantor_id="platform",
        grantee_kind=grants_chain.EVERYONE[0], grantee_id=grants_chain.EVERYONE[1],
        constraints={}, source="manual", created_by="admin")


def _resoudre(provider: str):
    from oto_mcp.access import resolve

    return resolve._resolve_credential_impl(provider, "auto", SUB, check_usage=False)


def test_apollo_sans_accord_est_refuse(base):
    _ligne_restee_ouverte("apollo")
    with pytest.raises(McpError, match="No `apollo` key configured for you"):
        _resoudre("apollo")


def test_apollo_accorde_est_servi(base):
    from oto_mcp import credentials_store

    _ligne_restee_ouverte("apollo")
    credentials_store.platform_grant("apollo", f"org:{ORG}")
    servi = _resoudre("apollo")
    assert servi.is_platform and servi.secret == "cle-plateforme"


def test_apollo_avec_sa_cle_est_servi(base):
    from oto_mcp import credentials_store

    _ligne_restee_ouverte("apollo")
    credentials_store.set_credential("member", f"{ORG}:{SUB}", "apollo", "cle-perso",
                                     set_by=SUB)
    servi = _resoudre("apollo")
    assert not servi.is_platform and servi.secret == "cle-perso"


def test_serpapi_garde_sa_ligne_ouverte(base):
    _ligne_restee_ouverte("serpapi")
    servi = _resoudre("serpapi")
    assert servi.is_platform and servi.secret == "cle-plateforme"


def test_les_vues_disent_apollo_fermee_sans_ecrire_la_ligne(base):
    from oto_mcp import credentials_store
    from oto_mcp.db import _connect

    _ligne_restee_ouverte("apollo")
    [inst] = credentials_store.list_platform_instances("apollo")
    assert inst["share_mode"] == "closed"
    cle = ("platform", "env", "apollo", "")
    assert credentials_store.sharing_for_vault_rows([cle])[cle][0] == "closed"
    with _connect() as conn:
        row = conn.execute(
            "SELECT share_mode FROM connector_credentials "
            "WHERE entity_type = 'platform' AND connector = 'apollo'").fetchone()
    assert row["share_mode"] == "open"


def test_apollo_accorde_par_share_down_reste_servi(base):
    from oto_mcp import credentials_store

    _ligne_restee_ouverte("apollo")
    credentials_store.set_instance_sharing("platform", "env", "apollo",
                                           share_down=[f"org:{ORG}"])
    assert _resoudre("apollo").is_platform


def test_le_refus_dit_seulement_d_apporter_sa_cle(base):
    from oto_mcp import links

    _ligne_restee_ouverte("apollo")
    with pytest.raises(McpError) as e:
        _resoudre("apollo")
    lien = links.ou_poser_la_cle(SUB, org=ORG, connecteur="apollo")
    assert str(e.value).startswith(
        f"No `apollo` key configured for you. Set your own key{lien}.")
    assert "lend" not in str(e.value)


def test_la_fiche_ne_propose_pas_de_pret(base):
    from oto_mcp import links
    from oto_mcp.connectors import readiness

    _ligne_restee_ouverte("apollo")
    diag = readiness.diagnose(SUB, "apollo", org=ORG, group=None)
    lien = links.ou_poser_la_cle(SUB, org=ORG, connecteur="apollo")
    assert diag.next_step == (
        f"No `apollo` key resolves for you in this org: set your own{lien}.")


def test_un_autre_connecteur_a_cle_plateforme_propose_toujours_le_pret(base):
    from oto_mcp import credentials_store
    from oto_mcp.connectors import readiness

    credentials_store.set_platform_key("env", "firecrawl", "cle-plateforme",
                                       set_by="admin")
    with pytest.raises(McpError, match="admins to lend your org the `firecrawl` "
                                       "platform key"):
        _resoudre("firecrawl")
    diag = readiness.diagnose(SUB, "firecrawl", org=ORG, group=None)
    assert "ask an admin to lend you the platform key." in diag.next_step
