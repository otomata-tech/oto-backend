"""Révoquer une clé plateforme dit ce qui a été archivé, même quand la clé a quitté le coffre.

Une arête `grants` survit à la suppression de la ligne de sa clé (`connector_credentials`).
`grants_chain.revoke` partait des seules lignes du coffre : sans ligne, il n'archivait
rien, et `oto_admin_key_grant op=revoke` répondait `ok`. Les arêtes restaient vivantes.
C'était un faux succès.

Désormais, la révocation archive aussi les arêtes vivantes qui désignent une clé du
connecteur absente du coffre, et la réponse porte `revoked` (arêtes archivées) et `denied`
(refus inscrits). Rien à révoquer et aucune clé plateforme : refus 404 `unknown_key`.
"""
from __future__ import annotations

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
