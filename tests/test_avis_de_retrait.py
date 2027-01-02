"""Débrancher une connexion faite par « Connecter » dit que l'autorisation reste chez le
fournisseur ; une clé collée n'en dit rien. Les cartes le disent aussi."""
from __future__ import annotations

import importlib
import types

import pytest

from oto_mcp import credentials_store
from oto_mcp.capabilities._avis_de_retrait import avis_de_retrait
from oto_mcp.connectors import docs_reader


@pytest.mark.parametrize("provider,nom", [("sellsy", "Sellsy"), ("posthog", "PostHog")])
def test_avis_selon_la_facon_de_poser(monkeypatch, provider, nom):
    meta = {"auth": "oauth"}
    monkeypatch.setattr(credentials_store, "get_credential_with_meta",
                        lambda *a, **k: {"meta": meta})
    assert f"stays at {nom}" in avis_de_retrait(provider, "org", "1", "")
    meta.clear()
    assert avis_de_retrait(provider, "org", "1", "") is None


@pytest.mark.parametrize("provider", ["sellsy", "posthog"])
def test_la_carte_dit_la_portee_et_le_retrait(provider):
    texte = (docs_reader._DIR / f"{provider}.md").read_text(encoding="utf-8")
    assert "gives its members what the person who signs in sees" in texte
    assert "leaves the authorization at" in texte


@pytest.mark.parametrize("module,magasin,retrait,palier", [
    ("orgs", "org_store", "delete_org_secret", "org_id"),
    ("groups", "group_store", "delete_group_secret", "group_id"),
])
def test_le_retrait_partage_sert_l_avis_lu_avant_d_effacer(monkeypatch, module, magasin,
                                                           retrait, palier):
    cap = importlib.import_module(f"oto_mcp.capabilities.{module}.secrets")
    ligne = {"meta": {"auth": "oauth"}}
    monkeypatch.setattr(credentials_store, "get_credential_with_meta",
                        lambda *a, **k: dict(ligne) if ligne else None)
    monkeypatch.setattr(getattr(cap, magasin), retrait,
                        lambda *a, **k: ligne.clear() or True)
    sortie = cap._delete_secret(None, types.SimpleNamespace(
        provider="sellsy", account="", **{palier: 1}))
    assert sortie["deleted"] is True and "stays at Sellsy" in sortie["warning"]


def test_le_retrait_personnel_sert_l_avis(monkeypatch):
    from oto_mcp.capabilities import me_credentials as cap

    monkeypatch.setattr(cap, "_org_of", lambda sub: None)
    monkeypatch.setattr(cap, "_scoped_entity", lambda ctx, scope, org: ("member", "1:u"))
    monkeypatch.setattr(credentials_store, "get_credential_with_meta",
                        lambda *a, **k: {"meta": {"auth": "oauth"}})
    monkeypatch.setattr(credentials_store, "clear_credential", lambda *a, **k: True)
    sortie = cap._clear(types.SimpleNamespace(sub="u"),
                        cap.CredentialClearInput(provider="posthog"))
    assert "stays at PostHog" in sortie["warning"]
