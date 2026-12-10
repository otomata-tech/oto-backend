"""Alma : plusieurs comptes marchands NOMMÉS dans une même org (une clé par site).

Contre un VRAI PostgreSQL, par la vraie chaîne : le connecteur fermé tant que son org ne l'a
pas ouvert, deux clés posées au palier org par la route REST de l'admin d'org
(`PUT /api/orgs/{id}/secrets/alma`, avec `account`), la résolution par le walker unique,
l'outil `alma` lancé comme `oto_call` le lance (`executer_cible` : axes d'appel lus,
épinglés puis retirés), et la sonde par compte (`POST /api/me/connectors/alma/verify`),
contre un faux Alma (la session du moteur, montée sur un adaptateur, sans réseau).

Ce qui est prouvé :
- sans ouverture, l'org ne voit pas `alma` ; ouvert pour elle seule, une autre org non ;
- deux clés nommées coexistent au palier org, et `_account` choisit la bonne ;
- sans `_account`, l'appel refuse en nommant les comptes, jamais un secret ;
- une pose sans nom, là où des comptes nommés existent, est refusée (409) ;
- la sonde teste le compte nommé, et lui seul.
"""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from _datastore_rest import call

import _decrit_d_essai as essai

pytestmark = pytest.mark.exige_pin_oto_core   # la description d'alma vient de la lib

CONNECTEUR = "alma"
CLES = {"site-a": "CLE-DU-SITE-A", "site-b": "CLE-DU-SITE-B"}


@pytest.fixture
def vendeur(monkeypatch):
    from oto.connectors import engine
    v = essai.Vendeur()
    monkeypatch.setattr(engine.run, "_session", v.session)
    monkeypatch.setattr(engine.transport, "_sleep", lambda s: None)
    return v


@pytest.fixture
def monde(live, vendeur, monkeypatch):
    """Une org (un admin, un membre simple), alma ouvert pour ELLE seule ; une autre org.

    L'instance est dans l'état d'une base qui précède alma : aucune ligne de plateforme pour
    lui. Une base NEUVE ouvre tout le registre d'un coup (`activation.seed_initial`) ; une
    base en service ne reçoit aucune ligne pour un connecteur arrivé après, il y est donc
    fermé (refus par défaut : absence de ligne = coupé)."""
    from oto_mcp import access, call_axes, db, org_store
    from oto_mcp.auth import hooks
    from oto_mcp.connectors import activation
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", "4" * 64)
    with db._connect() as conn:
        conn.execute("DELETE FROM connector_availability WHERE connector = %s", (CONNECTEUR,))
    u = uuid.uuid4().hex[:8]
    admin, membre = f"admin_{u}", f"membre_{u}"
    for s in (admin, membre):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"org_{u}", created_by=admin)
    autre = org_store.create_org(f"autre_{u}", created_by=admin)
    org_store.add_org_member(org, admin, "org_admin")
    org_store.add_org_member(org, membre)
    for s in (admin, membre):
        org_store.set_active_org(s, org)
    fermee = activation.is_exposed(CONNECTEUR, org)
    activation.set_activation(CONNECTEUR, True, org_id=org, set_by=admin)
    for mod in (access, hooks, call_axes):
        monkeypatch.setattr(mod, "current_user_sub_from_token", lambda: membre, raising=False)
    monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: membre)
    return SimpleNamespace(org=org, autre=autre, admin=admin, membre=membre,
                           ouverte_avant=fermee, vendeur=vendeur)


@pytest.fixture
def outil(monde):
    from fastmcp import FastMCP
    from oto_mcp.connectors import descriptions
    from oto_mcp.connectors import verify as connector_verify
    from oto_mcp.tools import decrits
    outils = {t.name: t for t in decrits.monter(FastMCP("t"), CONNECTEUR, descriptions.charger(CONNECTEUR))}
    yield outils[CONNECTEUR]
    connector_verify._REGISTRY.pop(CONNECTEUR, None)
    connector_verify._COUVERTURE.pop(CONNECTEUR, None)


def _poser(m, compte: str, cle: str):
    return call("org.secret.set", path_params={"id": str(m.org), "provider": CONNECTEUR},
                body={"api_key": cle, "account": compte}, sub=m.admin)


def _deux_cles(m):
    for compte, cle in CLES.items():
        code, out = _poser(m, compte, cle)
        assert code == 200, out
        assert out == {"ok": True, "org_id": m.org, "provider": CONNECTEUR}


def _alma(outil, arguments: dict):
    """`alma` lancé comme `oto_call` le lance : axes lus et retirés, puis l'outil."""
    from oto_mcp.tools import meta
    return asyncio.run(meta.executer_cible(outil, None, CONNECTEUR, CONNECTEUR, dict(arguments)))


def _cle_envoyee(m, i: int = -1) -> str:
    return essai.envoyee(m.vendeur.requests[i])["headers"]["authorization"]


def test_alma_est_ferme_tant_que_son_org_ne_l_a_pas_ouvert(monde):
    from oto_mcp.connectors import activation
    assert monde.ouverte_avant is False
    assert activation.is_exposed(CONNECTEUR, monde.org)
    assert not activation.is_exposed(CONNECTEUR, monde.autre)


def test_deux_comptes_nommes_coexistent_et_l_appel_choisit_par_account(monde, outil):
    _deux_cles(monde)
    from oto_mcp import credentials_store as cs
    assert sorted(r["account"] for r in cs.list_accounts(cs.ORG, str(monde.org), CONNECTEUR)) == sorted(CLES)
    for compte in ("site-b", "site-a"):
        monde.vendeur.answers.append((200, {"data": [{"id": f"payment_{compte[-1]}"}], "has_more": False}))
        issue = _alma(outil, {"op": "list_payments", "_account": compte})
        assert issue.ok, issue.message
        assert _cle_envoyee(monde) == f"Alma-Auth {CLES[compte]}"
        assert issue.result.structured_content["items"] == [{"id": f"payment_{compte[-1]}"}]


def test_sans_compte_l_appel_refuse_en_nommant_les_comptes(monde, outil):
    _deux_cles(monde)
    issue = _alma(outil, {"op": "list_payments"})
    assert not issue.ok
    assert "`site-a`" in issue.message and "`site-b`" in issue.message
    assert not any(cle in issue.message for cle in CLES.values())
    assert monde.vendeur.requests == []


def test_une_pose_sans_nom_parmi_des_comptes_nommes_est_refusee(monde):
    _deux_cles(monde)
    code, out = _poser(monde, "", "CLE-SANS-NOM")
    assert (code, out["error"]) == (409, "account_required")


def test_la_sonde_teste_le_compte_nomme(monde, outil):
    _deux_cles(monde)
    monde.vendeur.answers.append((200, {"data": [], "has_more": False}))
    code, out = call("connectors.verify", path_params={"provider": CONNECTEUR},
                     body={"level": "org", "account": "site-b"}, sub=monde.admin)
    assert code == 200, out
    assert (out["ok"], out["level"]) == (True, "org"), out
    assert _cle_envoyee(monde) == f"Alma-Auth {CLES['site-b']}"
