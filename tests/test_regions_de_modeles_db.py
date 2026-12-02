"""Where OpenRouter routes an org's open models, IN THE DATABASE: the column's default
(`global`), the org setting that changes it, and the catalogue that then hides the models
OpenRouter does not serve in the region.
"""
from __future__ import annotations

import pytest


@pytest.fixture
def org(live):
    from oto_mcp.db._conn import _connect
    with _connect() as c:
        return c.execute("INSERT INTO orgs (name) VALUES ('banc-regions') "
                         "RETURNING id").fetchone()["id"]


def _reglage(op, org_id, **champs):
    from oto_mcp.capabilities import org_console as oc
    from oto_mcp.capabilities._types import ResolvedCtx
    return oc._org_settings(ResolvedCtx(sub="admin", org_id=org_id, role="org_admin"),
                            oc.OrgSettingsInput(op=op, domain="model_regions",
                                                org_id=org_id, **champs))


def test_globale_par_defaut_puis_routee(org, monkeypatch):
    from oto_mcp import db
    from oto_mcp.capabilities import _cle_exigee, _modele
    from oto_mcp.capabilities._types import AuthzDenied
    monkeypatch.setattr(_cle_exigee, "manquantes", lambda *a, **k: [])
    assert _reglage("get", org) == {"org_id": org, "openrouter_region": "global"}
    assert not _modele.region_bloquee(org, "minimax/minimax-m3")
    assert _reglage("set", org, openrouter_region="eu") == {
        "org_id": org, "openrouter_region": "eu"}
    assert db.regions_de_modeles.route_openrouter(org) == "eu"
    etat = _modele.etat_servi({"families": ["openrouter"]}, org)
    minimax = next(m for m in etat["models"] if m["id"] == "minimax/minimax-m3")
    assert minimax["allowed"] is False
    assert _modele.region_bloquee(org, "minimax/minimax-m3")
    assert not _modele.region_bloquee(org, "deepseek/deepseek-v4.1-flash-1017")
    assert not _modele.region_bloquee(org, "claude-sonnet-5")
    with pytest.raises(AuthzDenied) as e:
        _reglage("set", org)
    assert e.value.code == "missing_openrouter_region"
    with pytest.raises(ValueError):
        db.regions_de_modeles.poser_route_openrouter(org, "cn")


def test_la_route_rest_lit_et_pose(org):
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.capabilities.orgs import model_regions as mr
    ctx = ResolvedCtx(sub="admin", org_id=org, role="org_admin")
    assert mr._get(ctx, mr.GetRegionsInput(org_id=org)) == {
        "org_id": org, "openrouter_region": "global"}
    assert mr._set(ctx, mr.SetRegionsInput(org_id=org, openrouter_region="us")) == {
        "org_id": org, "openrouter_region": "us"}


def test_la_revision_range_en_us_les_orgs_qui_ecartaient_la_chine(org):
    """Le réglage qu'elles avaient choisi tient : aucun de leurs modèles ouverts ne
    tourne en Chine sur la route `us`."""
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    from oto_mcp.db.regions_de_modeles import COLONNE_CN, COLONNE_ROUTE
    with _connect() as c:
        autre = c.execute("INSERT INTO orgs (name) VALUES ('banc-regions-2') "
                          "RETURNING id").fetchone()["id"]
        c.execute(f"UPDATE orgs SET {COLONNE_CN} = FALSE WHERE id = %s", (org,))
        c.execute(f"UPDATE orgs SET {COLONNE_CN} = FALSE, {COLONNE_ROUTE} = 'eu' "
                  "WHERE id = %s", (autre,))
        c.execute(f"UPDATE orgs SET {COLONNE_ROUTE} = 'us' "
                  f"WHERE {COLONNE_CN} IS FALSE AND {COLONNE_ROUTE} = 'global'")
    assert db.regions_de_modeles.route_openrouter(org) == "us"
    assert db.regions_de_modeles.route_openrouter(autre) == "eu"
