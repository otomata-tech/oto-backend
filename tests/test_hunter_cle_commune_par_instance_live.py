"""La clé commune Hunter est un choix d'INSTANCE, pas du produit (30/11/2026).

Le registre déclare le mode `platform` pour `hunter` ; ce qui décide, sur chaque
instance, c'est la présence d'une clé plateforme Hunter dans SON coffre. Ce banc le tient
sur une vraie base, par le résolveur réel (`resolve._resolve_credential_impl`) :
1. le registre déclare `platform`, sans palier gratuit depuis le 21/12/2026 (quota
   quotidien d'un accordé : `default_quota`) ;
2. le coffre accepte de poser une clé plateforme Hunter ;
3. sans clé plateforme au coffre, l'appel sans clé du compte est refusé avec le lien de
   la carte du connecteur, sans proposer de prêt ;
4. avec une clé plateforme ouverte et accordée, elle sert le membre ;
5. la clé du membre ou de l'org passe toujours devant.
"""
from __future__ import annotations

import os

import pytest

from _base_jetable import base_jetable
from oto_mcp.mcp_errors import McpError

ORG = 42
SUB = "membre-hunter"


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


def _cle_plateforme_ouverte_et_accordee(provider: str) -> None:
    """Une clé plateforme OUVERTE et accordée à l'org, écrite en brut (forme stable,
    indépendante du geste de pose et de ses défauts de partage)."""
    from psycopg.types.json import Jsonb

    from oto_mcp import credentials_store, crypto
    from oto_mcp.db._conn import _connect

    aad = credentials_store._aad(credentials_store.PLATFORM, "env", provider)
    with _connect() as conn:
        conn.execute(
            "INSERT INTO connector_credentials (entity_type, entity_id, connector, account, "
            "secret_enc, share_mode, share_down) VALUES (%s, 'env', %s, '', %s, 'open', %s)",
            (credentials_store.PLATFORM, provider, crypto.encrypt("cle-commune", aad),
             Jsonb([f"org:{ORG}"])))


def test_le_registre_declare_le_mode_plateforme_hunter():
    from oto_mcp import grants_chain, providers

    c = providers.REGISTRY["hunter"]
    assert c.auth_modes == {"byo_user", "byo_org", "platform"}
    assert c.platform_key_open is False and c.default_quota == 5
    assert grants_chain.is_chained("hunter")


def test_le_coffre_accepte_une_cle_plateforme_hunter(base):
    from oto_mcp import credentials_store

    credentials_store.set_credential(credentials_store.PLATFORM, "env", "hunter",
                                     "cle-commune", set_by="system")
    assert credentials_store.list_platform_instances("hunter")


def test_sans_cle_plateforme_le_refus_pointe_la_carte(base, membre_de_l_org):
    from oto_mcp import credentials_store, links

    assert not credentials_store.list_platform_instances("hunter")
    with pytest.raises(McpError) as e:
        _resoudre("hunter")
    msg = str(e.value)
    assert "No `hunter` key configured for you" in msg, msg
    assert "oto does not provide a `hunter` platform key" in msg, msg
    assert "lend" not in msg, msg
    lien = links.ou_poser_la_cle(SUB, org=ORG, connecteur="hunter")
    assert lien, "l'instance de test déclare une page des connecteurs"
    assert lien in msg, msg


def test_une_cle_plateforme_au_coffre_sert_le_membre(base, membre_de_l_org):
    _cle_plateforme_ouverte_et_accordee("hunter")
    servi = _resoudre("hunter")
    assert servi.is_platform and servi.secret == "cle-commune"


def test_la_cle_du_membre_passe_devant(base, membre_de_l_org):
    from oto_mcp import credentials_store

    _cle_plateforme_ouverte_et_accordee("hunter")
    credentials_store.set_credential("member", f"{ORG}:{SUB}", "hunter", "cle-perso",
                                     set_by=SUB)
    servi = _resoudre("hunter")
    assert not servi.is_platform and servi.secret == "cle-perso"


def test_la_cle_de_l_org_passe_devant(base, membre_de_l_org):
    from oto_mcp import credentials_store

    _cle_plateforme_ouverte_et_accordee("hunter")
    credentials_store.set_credential("org", str(ORG), "hunter", "cle-org", set_by=SUB)
    servi = _resoudre("hunter")
    assert servi.mode == "org" and servi.secret == "cle-org"
