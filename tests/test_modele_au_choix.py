"""Claude Opus 5.6 sur la clé PROPRE d'une org : jamais sans le choix d'un admin
(`db/modeles_eteints.py`, « AVERTISSEMENT »). Un essai par chemin : l'agent intégré, le
repli d'un abonnement, le défaut proposé, la pose, et le réglage lui-même."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from oto_mcp import runner_models
from oto_mcp.db import modeles_eteints as M

_F = "claude_subscription"
NEUF, AVANT = "claude-opus-5-6", "claude-opus-5-5"


@pytest.fixture(scope="module", autouse=True)
def _cle_maitre():
    avant = os.environ.get("OTO_MCP_MASTER_KEY")
    os.environ["OTO_MCP_MASTER_KEY"] = "7" * 64
    yield
    if avant is None:
        os.environ.pop("OTO_MCP_MASTER_KEY", None)
    else:
        os.environ["OTO_MCP_MASTER_KEY"] = avant


def _org(sa_cle=True):
    from oto_mcp import credentials_store, org_store
    from oto_mcp.db._conn import _connect
    sub = f"choix-{uuid.uuid4().hex[:8]}"
    with _connect() as conn:
        conn.execute("INSERT INTO users (sub) VALUES (%s)", (sub,))
    oid = org_store.create_org(f"Org {sub}", created_by=sub)
    org_store.add_org_member(oid, sub, "org_admin")
    if sa_cle:
        credentials_store.set_credential("org", str(oid), "anthropic", "sk-test")
    return oid, sub


# ── le réglage ─────────────────────────────────────────────────────────────

def test_sur_sa_cle_le_neuf_attend_le_choix_et_l_avertissement_est_servi(live):
    from oto_mcp.capabilities.orgs import models as C
    oid, sub = _org()
    lu = C.lire(oid)
    assert lu["awaiting_choice"] == [NEUF] and lu["disabled"] == []
    assert lu["notices"] == {NEUF: M.AVERTISSEMENT}
    assert M.est_eteint(oid, NEUF) and not M.est_eteint(oid, "claude-sonnet-5-6")

    choisi = C.basculer(oid, NEUF, True, sub)
    assert choisi["awaiting_choice"] == [] and choisi["notices"] == {NEUF: M.AVERTISSEMENT}
    assert not M.est_eteint(oid, NEUF)
    assert M.sans_choix(oid, NEUF) == NEUF

    C.basculer(oid, NEUF, False, sub)
    assert M.est_eteint(oid, NEUF)
    assert M.a_choisir(oid), "éteindre reprend le choix"


def test_sur_la_cle_de_la_plateforme_rien_ne_change(live):
    from oto_mcp.capabilities.orgs import models as C
    oid, sub = _org(sa_cle=False)
    lu = C.lire(oid)
    assert lu["awaiting_choice"] == [] and lu["notices"] == {}
    assert M.sans_choix(oid, NEUF) == NEUF and not M.est_eteint(oid, NEUF)
    # Un « allumé » sans clé n'a rien montré : il ne vaut pas choix pour plus tard.
    C.basculer(oid, NEUF, True, sub)
    from oto_mcp import credentials_store
    credentials_store.set_credential("org", str(oid), "anthropic", "sk-test")
    assert M.a_choisir(oid)


def test_la_pose_est_refusee_avec_l_avertissement(live):
    from oto_mcp.capabilities import _modele
    from oto_mcp.capabilities._types import AuthzDenied
    oid, _ = _org()
    with pytest.raises(AuthzDenied) as e:
        _modele.exige_modele_permis(oid, NEUF)
    assert e.value.code == "model_disabled" and M.AVERTISSEMENT in e.value.message


def test_le_defaut_propose_n_est_jamais_le_neuf(live):
    from oto_mcp.capabilities import _modele
    from oto_mcp.capabilities.orgs import models as C
    oid, sub = _org()
    M.poser(oid, "claude-sonnet-5-6", False)      # le suivant au catalogue est l'Opus neuf
    modeles = _modele.etat_servi({"armed": True, "families": ["anthropic"]}, oid,
                                 sub)["models"]
    assert next(m["id"] for m in modeles if m["default"]) == "claude-haiku-5-5"
    assert next(m for m in modeles if m["id"] == NEUF)["allowed"] is False


# ── l'agent intégré ────────────────────────────────────────────────────────

def _fil(oid):
    return {"id": "thr_x", "org_id": oid, "model": "claude-sonnet-5-6"}


def test_l_agent_integre_monte_sur_l_opus_d_avant(live):
    from oto_mcp.capabilities.copilot import palier
    oid, sub = _org()
    fil = _fil(oid)
    assert palier.monter(fil, "refus") and fil["model"] == AVANT
    M.poser(oid, NEUF, True)
    fil = _fil(oid)
    assert palier.monter(fil, "refus") and fil["model"] == NEUF
    assert _org(sa_cle=False) and palier.fort_pour(_org(sa_cle=False)[0]) == NEUF


def test_l_opus_d_avant_eteint_le_modele_ordinaire(live):
    from oto_mcp.capabilities.copilot import palier
    oid, _ = _org()
    M.poser(oid, AVANT, False)
    assert palier.fort_pour(oid) == "claude-sonnet-5-6"


def test_un_defaut_d_instance_sur_le_neuf_ne_s_applique_pas(live, monkeypatch):
    from oto_mcp.capabilities.copilot import palier
    oid, _ = _org()
    monkeypatch.setenv("OTO_COPILOT_MODEL", NEUF)
    assert palier.defaut_pour(oid) == "claude-sonnet-5-6"


def test_un_fil_deja_sur_le_neuf_attend_le_choix(live):
    from oto_mcp.capabilities.copilot import palier
    oid, _ = _org()
    fil = {"id": "thr_y", "org_id": oid, "model": NEUF}
    assert palier.attend_un_choix(fil)
    assert not palier.monter(fil, "refus") and fil["model"] == NEUF, "pas de descente"
    M.poser(oid, NEUF, True)
    assert not palier.attend_un_choix(fil)


# ── le repli d'un abonnement ───────────────────────────────────────────────

def _org_au_plafond(sa_cle=True):
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    from oto_mcp.db._conn import _connect
    oid, dem = _org(sa_cle)
    P.set_repli_api(oid, _F, True, dem)
    US.upsert_sandbox(dem, _F, f"sandbox-{dem}")
    US.marquer_statut(dem, _F, "paused_limit",
                      limit_reset_at=datetime.now(timezone.utc) + timedelta(hours=1),
                      ok=False, epuise=True)
    with _connect() as conn:
        conn.execute("INSERT INTO user_model_subscription_orgs "
                     "(sub, famille, org_id, subscription_id) "
                     "SELECT ab.sub, ab.famille, %s, ab.id FROM user_model_subscriptions ab "
                     "WHERE ab.sub = %s AND ab.famille = %s ON CONFLICT DO NOTHING",
                     (oid, dem, _F))
    return oid, dem


def _repli(oid, dem):
    from oto_mcp import db
    from oto_mcp.capabilities import _abonnement
    jid = db.enqueue_job(oid, "start", sub=dem, payload={
        "procedure": "p", "model": "sub:opus", "model_family": _F})["id"]
    row = db.repli_disponible(oid, None, "w-api", "anthropic",
                              _abonnement.DEFAUT_LIMITE_PCT, lease_seconds=60)
    assert row is not None and row["id"] == jid
    return row["payload"]["model"]


@pytest.mark.parametrize("interrupteur", ["0", "1"])
def test_le_repli_sur_sa_cle_va_a_l_opus_d_avant(live, monkeypatch, interrupteur):
    """Les deux écritures de l'arrivée : en Python (interrupteur d'instance éteint) et
    en SQL (allumé)."""
    from oto_mcp.db import org_subscription_pool as P
    monkeypatch.setenv("OTO_REPLI_CLE_PLATEFORME_PERMIS", interrupteur)
    assert P.repli_cle_plateforme_permis() is (interrupteur == "1")
    assert _repli(*_org_au_plafond()) == AVANT
    oid, dem = _org_au_plafond()
    M.poser(oid, NEUF, True)
    assert _repli(oid, dem) == NEUF


def test_le_repli_evite_aussi_l_opus_d_avant_eteint(live, monkeypatch):
    monkeypatch.setenv("OTO_REPLI_CLE_PLATEFORME_PERMIS", "1")
    oid, dem = _org_au_plafond()
    M.poser(oid, AVANT, False)
    assert _repli(oid, dem) == "claude-sonnet-5-6"


def test_l_ecran_du_repli_montre_la_meme_arrivee(live):
    from oto_mcp.capabilities.orgs import model_subscriptions as S
    oid, _ = _org()
    assert AVANT in runner_models.arrivees_de_repli("anthropic")
    assert S._repli_modeles_servi(oid, _F)["same_tier_models"]["sub:opus"] == AVANT
    M.poser(oid, NEUF, True)
    assert S._repli_modeles_servi(oid, _F)["same_tier_models"]["sub:opus"] == NEUF
