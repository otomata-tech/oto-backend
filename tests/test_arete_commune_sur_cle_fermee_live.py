"""L'arête « tout le monde » restée sur une clé lue fermée : les deux chemins s'accordent.

L'arête dit que la ligne est ouverte à tous. Lue fermée (`credentials_store._mode_lu`), la
ligne ne sert plus que les accordés ; la chaîne lisait encore l'arête seule et désignait la
plateforme, d'où une divergence `inconnu` à chaque appel sans clé. Sur une vraie base, par
le résolveur réel, que l'ancien chemin ou la chaîne décide.
"""
from __future__ import annotations

import json

import pytest

from oto_mcp import credentials_store
from oto_mcp.access import chain_shadow
from oto_mcp.mcp_errors import McpError
from test_cle_plateforme_restee_ouverte_live import (  # noqa: F401 — `base` est une fixture
    ORG, SUB, _ligne_restee_ouverte, _resoudre, base)


@pytest.fixture
def classes(monkeypatch):
    """Les classes que la comparaison verse au relevé, dans l'ordre."""
    vues: list[str] = []
    monkeypatch.setattr(chain_shadow, "FLUSH_SECONDS", 0)
    monkeypatch.setattr(chain_shadow, "_accords", {})
    monkeypatch.setattr(chain_shadow, "_dernier_versement", {})
    monkeypatch.setattr(chain_shadow.db_shadow, "bump_shadow",
                        lambda connecteur, org, classe, n, ech=None: vues.append(classe))
    return vues


def _sql(requete: str, *params) -> None:
    from oto_mcp.db import _connect

    with _connect() as conn:
        conn.execute(requete, params)


def test_apollo_sans_accord_ne_diverge_pas(base, classes):  # noqa: F811
    _ligne_restee_ouverte("apollo")
    with pytest.raises(McpError):
        _resoudre("apollo")
    assert classes == [chain_shadow.ACCORD]


def test_une_ligne_fermee_au_coffre_ne_diverge_pas(base, classes):  # noqa: F811
    _ligne_restee_ouverte("serper")
    _sql("UPDATE connector_credentials SET share_mode = 'closed' WHERE connector = 'serper'")
    with pytest.raises(McpError):
        _resoudre("serper")
    assert classes == [chain_shadow.ACCORD]


def test_une_cle_ouverte_sert_par_l_arete_commune(base, classes):  # noqa: F811
    _ligne_restee_ouverte("serper")
    assert _resoudre("serper").is_platform
    assert classes == [chain_shadow.ACCORD]


@pytest.mark.parametrize("colonne", ["share_down", "share_side"])
@pytest.mark.parametrize("scope", [f"org:{ORG}", f"user:{SUB}"])
def test_qui_la_ligne_nomme_reste_servi(base, classes, monkeypatch, colonne, scope):  # noqa: F811
    from oto_mcp import roles

    monkeypatch.setattr(roles, "is_org_member", lambda sub, org: (sub, org) == (SUB, ORG))
    _ligne_restee_ouverte("apollo")
    credentials_store.set_instance_sharing("platform", "env", "apollo", **{colonne: [scope]})
    assert _resoudre("apollo").is_platform
    assert classes == [chain_shadow.ACCORD]


def test_une_vraie_divergence_est_toujours_signalee(base, classes, caplog):  # noqa: F811
    """Un refus inscrit au coffre que l'arête « tout le monde » ignore : les deux chemins
    ne lisent pas la même chose, et la comparaison le dit."""
    _ligne_restee_ouverte("serper")
    _sql("UPDATE connector_credentials SET meta = %s::jsonb WHERE connector = 'serper'",
         json.dumps({"share_denied": [f"org:{ORG}"]}))
    with pytest.raises(McpError):
        _resoudre("serper")
    assert classes == [chain_shadow.INCONNU]
    assert "UNKNOWN divergence on serper" in caplog.text
