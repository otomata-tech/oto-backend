"""Révoquer une clé plateforme dit ce qui a été archivé, même quand la clé a quitté le coffre.

Une arête `grants` survit à la suppression de la ligne de sa clé (`connector_credentials`).
`grants_chain.revoke` partait des seules lignes du coffre : sans ligne, il n'archivait
rien, et `oto_admin_key_grant op=revoke` répondait `ok`. Les arêtes restaient vivantes.
C'était un faux succès.

Désormais, la révocation archive aussi les arêtes vivantes qui désignent une clé du
connecteur absente du coffre, et la réponse porte `revoked` (arêtes archivées) et `denied`
(refus nouveaux). Rien à révoquer et aucune clé plateforme : refus 404 `unknown_key`.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest

from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

CHAINE = "hunter"         # connecteur passé à la chaîne de grants
ANCIEN = "dropcontact"    # ancien chemin (`share_down` dans la ligne du coffre)


def _exec(sql, params=()) -> None:
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute(sql, params)


def _lire(sql, params=()) -> list[dict]:
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return conn.execute(sql, params).fetchall()


@pytest.fixture
def base(live, monkeypatch):
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", "7" * 64)
    _exec("DELETE FROM grant_counters")
    _exec("DELETE FROM grants")
    _exec("DELETE FROM connector_instances")
    _exec("DELETE FROM connector_credentials")


def _revoquer(provider: str, org_id: int = 42) -> dict:
    from oto_mcp.capabilities import admin_console
    return admin_console._key_grant(
        ResolvedCtx(sub="operateur", org_id=None),
        admin_console.KeyGrantInput(op="revoke", scope="org", org_id=org_id,
                                    provider=provider))


def _supprimer_du_coffre(provider: str) -> None:
    _exec("DELETE FROM connector_credentials WHERE entity_type='platform' AND connector=%s",
          (provider,))


def _vivantes(org_id: int = 42) -> list[str]:
    rows = _lire("SELECT resource_id FROM grants WHERE grantee_kind='org' "
                 "AND grantee_id=%s AND revoked_at IS NULL ORDER BY resource_id",
                 (str(org_id),))
    return [r["resource_id"] for r in rows]


def test_avec_la_ligne_du_coffre_l_arete_est_archivee_et_comptee(base):
    from oto_mcp import credentials_store
    from oto_mcp.access.platform_grant import _platform_grant_meta

    credentials_store.set_platform_key("env", CHAINE, "sk-1", set_by="op")
    credentials_store.platform_grant(CHAINE, "org:42", daily_quota=10)
    assert _platform_grant_meta("membre", CHAINE, 42) is not None

    out = _revoquer(CHAINE)

    assert out == {"ok": True, "org_id": 42, "provider": CHAINE, "revoked": 1, "denied": 0}
    assert _vivantes() == []
    assert _platform_grant_meta("membre", CHAINE, 42) is None


def test_les_aretes_orphelines_sont_archivees_et_comptees(base):
    """Le cas vu en prod : la ligne de la clé supprimée, ses arêtes restées vivantes."""
    from oto_mcp import credentials_store

    credentials_store.set_platform_key("ancienne", CHAINE, "sk-1", set_by="op")
    credentials_store.platform_grant(CHAINE, "org:42", daily_quota=10, label="ancienne")
    credentials_store.set_platform_key("env", CHAINE, "sk-2", set_by="op")
    credentials_store.platform_grant(CHAINE, "org:42", daily_quota=10, label="env")
    credentials_store.platform_grant(CHAINE, "org:77", daily_quota=10, label="env")
    _supprimer_du_coffre(CHAINE)
    assert len(_vivantes()) == 2

    out = _revoquer(CHAINE)

    assert out["revoked"] == 2 and out["denied"] == 0
    assert _vivantes() == []
    # Un autre bénéficiaire n'est pas touché.
    assert _vivantes(77) == ["platform:hunter:env"]


def test_une_orpheline_est_archivee_a_cote_d_une_cle_presente(base):
    """Une clé supprimée, une autre encore au coffre : l'arête de la première est
    archivée aussi, pas seulement celle de la clé présente."""
    from oto_mcp import credentials_store

    credentials_store.set_platform_key("ancienne", CHAINE, "sk-1", set_by="op")
    credentials_store.platform_grant(CHAINE, "org:42", daily_quota=10, label="ancienne")
    _exec("DELETE FROM connector_credentials WHERE entity_type='platform' "
          "AND connector=%s AND entity_id='ancienne'", (CHAINE,))
    credentials_store.set_platform_key("env", CHAINE, "sk-2", set_by="op")
    credentials_store.platform_grant(CHAINE, "org:42", daily_quota=10, label="env")

    assert _revoquer(CHAINE)["revoked"] == 2
    assert _vivantes() == []


def test_sans_cle_ni_arete_la_revocation_est_refusee(base):
    with pytest.raises(AuthzDenied) as e:
        _revoquer(CHAINE)
    assert (e.value.status, e.value.code) == (404, "unknown_key")


def test_des_orphelines_deja_archivees_ne_font_pas_un_succes(base):
    """Rejouer la révocation après le ménage : rien de vivant, aucune clé → refus."""
    from oto_mcp import credentials_store

    credentials_store.set_platform_key("env", CHAINE, "sk-1", set_by="op")
    credentials_store.platform_grant(CHAINE, "org:42", daily_quota=10)
    _supprimer_du_coffre(CHAINE)
    assert _revoquer(CHAINE)["revoked"] == 1
    with pytest.raises(AuthzDenied) as e:
        _revoquer(CHAINE)
    assert e.value.code == "unknown_key"


def test_cle_presente_jamais_accordee_le_refus_est_inscrit(base):
    """Comportement inchangé (F-046) : une arête née archivée, comptée dans `denied`.
    Rejouée, la révocation n'écrit plus rien, et c'est vrai : le scope est déjà refusé."""
    from oto_mcp import credentials_store

    credentials_store.set_platform_key("env", CHAINE, "sk-1", set_by="op")
    assert _revoquer(CHAINE) == {"ok": True, "org_id": 42, "provider": CHAINE,
                                 "revoked": 0, "denied": 1}
    assert _revoquer(CHAINE) == {"ok": True, "org_id": 42, "provider": CHAINE,
                                 "revoked": 0, "denied": 0}


def test_ancien_chemin_la_ligne_marquee_est_comptee(base):
    from oto_mcp import credentials_store

    credentials_store.set_platform_key("env", ANCIEN, "dc-1", set_by="op")
    credentials_store.platform_grant(ANCIEN, "org:42", daily_quota=10)
    assert _revoquer(ANCIEN) == {"ok": True, "org_id": 42, "provider": ANCIEN,
                                 "revoked": 0, "denied": 1}


def test_ancien_chemin_sans_cle_la_revocation_est_refusee(base):
    with pytest.raises(AuthzDenied) as e:
        _revoquer(ANCIEN)
    assert e.value.code == "unknown_key"


def test_ancien_chemin_le_rejeu_ne_compte_pas_un_refus_deja_inscrit(base):
    from oto_mcp import credentials_store

    credentials_store.set_platform_key("env", ANCIEN, "dc-1", set_by="op")
    credentials_store.platform_grant(ANCIEN, "org:42", daily_quota=10)
    assert _revoquer(ANCIEN)["denied"] == 1
    assert _revoquer(ANCIEN) == {"ok": True, "org_id": 42, "provider": ANCIEN,
                                 "revoked": 0, "denied": 0}


# ── ce que la révocation ne touche pas ────────────────────────────────────────

def _arete(resource_id: str, org_id: int = 42) -> None:
    from oto_mcp.db import grants as db_grants
    db_grants.insert_grant(resource_id=resource_id, grantor_kind="platform",
                           grantor_id="platform", grantee_kind="org",
                           grantee_id=str(org_id), constraints={})


def test_ni_un_nom_prefixe_ni_un_autre_connecteur_ne_sont_touches(base):
    """`hunter_x` commence par `hunter` ; `serper` est un autre connecteur du même
    bénéficiaire. Leurs arêtes restent vivantes."""
    _arete("platform:hunter:env")
    _arete("platform:hunter_x:env")
    _arete("platform:serper:env")

    assert _revoquer(CHAINE)["revoked"] == 1
    assert _vivantes() == ["platform:hunter_x:env", "platform:serper:env"]


def test_le_souligne_d_un_nom_n_est_pas_un_joker(base):
    """Dans `LIKE`, `_` vaut n'importe quel caractère : `ab_c` ne doit pas archiver
    l'arête de `abxc`."""
    from oto_mcp import grants_chain

    _arete("platform:ab_c:env")
    _arete("platform:abxc:env")

    assert grants_chain.revoke("ab_c", "org:42").archived == 1
    assert _vivantes() == ["platform:abxc:env"]


# ── un libellé explicite sur une clé absente du coffre ────────────────────────

def test_libelle_absent_sans_arete_rien_n_est_ecrit(base):
    """Pas d'arête née archivée sur une clé qui n'existe pas."""
    from oto_mcp import credentials_store, grants_chain

    credentials_store.set_platform_key("env", CHAINE, "sk-1", set_by="op")
    r = grants_chain.revoke(CHAINE, "org:42", label="absente")
    assert (r.archived, r.denied) == (0, 0)
    assert _lire("SELECT 1 FROM grants") == []


def test_libelle_absent_ses_aretes_vivantes_sont_archivees(base):
    from oto_mcp import grants_chain

    _arete("platform:hunter:absente")
    assert grants_chain.revoke(CHAINE, "org:42", label="absente").archived == 1
    assert _vivantes() == []


# ── la route REST servie ──────────────────────────────────────────────────────

def _servir_delete(cle_capacite: str, chemin: str, params: dict):
    """La route DELETE servie par l'adaptateur REST réel ; seules l'authentification et
    la règle d'autz sont doublées."""
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    from oto_mcp.capabilities import _rest_adapter, registry

    cap = next(c for c in registry.CAPABILITIES if c.key == cle_capacite)
    binding = next(b for b in cap.rest_bindings() if b.path == chemin)
    cap = dataclasses.replace(
        cap, authz=lambda raw, inp=None: ResolvedCtx(sub=raw.sub, org_id=None,
                                                     role="super_admin"))

    async def _auth(_req, _verifier, **_kw):
        return "operateur", None

    handler = _rest_adapter._make_handler(
        cap, binding, None, _auth,
        lambda _req, payload, status=200: JSONResponse(payload, status_code=status),
        lambda _req, status, code, message=None, **kw: JSONResponse(
            {"error": code, "detail": message}, status_code=status))

    async def _receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    requete = Request({"type": "http", "method": "DELETE", "path": chemin, "headers": [],
                       "query_string": b"", "path_params": params}, receive=_receive)
    reponse = asyncio.run(handler(requete))
    return reponse.status_code, json.loads(reponse.body)


_ROUTES = [
    ("platform.key.revoke", "/api/admin/users/{sub}/grants/{provider}",
     {"sub": "membre", "provider": CHAINE}),
    ("platform.org.revoke_key", "/api/admin/orgs/{id}/grants/{provider}",
     {"id": "42", "provider": CHAINE}),
]


@pytest.mark.parametrize("cle_capacite, chemin, params", _ROUTES,
                         ids=["user", "org"])
def test_la_route_rest_rend_404_quand_il_n_y_a_rien_a_revoquer(
        base, cle_capacite, chemin, params):
    statut, corps = _servir_delete(cle_capacite, chemin, params)
    assert statut == 404, corps
    assert corps["error"] == "unknown_key"


@pytest.mark.parametrize("cle_capacite, chemin, params", _ROUTES,
                         ids=["user", "org"])
def test_la_route_rest_compte_les_aretes_orphelines(base, cle_capacite, chemin, params):
    scope = "user:membre" if "sub" in params else "org:42"
    from oto_mcp.db import grants as db_grants
    kind, ident = scope.split(":")
    db_grants.insert_grant(resource_id="platform:hunter:env", grantor_kind="platform",
                           grantor_id="platform", grantee_kind=kind, grantee_id=ident,
                           constraints={})
    statut, corps = _servir_delete(cle_capacite, chemin, params)
    assert statut == 200, corps
    assert (corps["revoked"], corps["denied"]) == (1, 0)
