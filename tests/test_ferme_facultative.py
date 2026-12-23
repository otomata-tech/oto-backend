"""Une instance SANS ferme ne propose pas l'abonnement personnel ; une instance qui a la
sienne ne voit rien changer (08/12/2026).

`OTO_FERME_URL` et `OTO_FERME_TOKEN` sont facultatives. Toutes deux absentes, chaque
geste qui dépend de la ferme refuse D'EMBLÉE en `subscription_not_offered` — sans un
appel réseau, au lieu d'attendre une ferme qui n'existe pas puis de rendre un 502 — et
`/api/me` rend `claude_subscription: false` (même source : `_abonnement.ouvert`). Toutes
deux posées, rien ne change : connexion par la ferme, 502 `farm_unavailable` quand elle
ne répond pas. L'une sans l'autre lève.

Sans base : la ligne d'abonnement et l'option sont doublées.
"""
from __future__ import annotations

import pytest
import requests

from oto_mcp import ferme
from oto_mcp.capabilities import _abonnement, me_abonnements
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.capabilities.registry import CAPABILITIES

_FAMILLE = "claude_subscription"
_MOI = "usr_ferme_facultative"
_CTX = ResolvedCtx(sub=_MOI)


@pytest.fixture
def reseau(monkeypatch):
    """Chaque requête vers la ferme, notée ; `reponse` dit ce qu'elle rend."""
    appels: list = []
    etat: dict = {"reponse": None}

    def requete(methode, url, **kw):
        appels.append((methode, url))
        r = etat["reponse"]
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(ferme.requests, "request", requete)
    return {"appels": appels, "etat": etat}


@pytest.fixture
def sans_ferme(monkeypatch):
    monkeypatch.delenv("OTO_FERME_URL", raising=False)
    monkeypatch.delenv("OTO_FERME_TOKEN", raising=False)


@pytest.fixture
def option_ouverte(monkeypatch):
    monkeypatch.setattr(_abonnement.access, "has_option", lambda sub, option: True)


@pytest.fixture
def ligne(monkeypatch):
    """Ma ligne d'abonnement, connectée, avec son sandbox ; les écritures notées."""
    from oto_mcp.db import user_subscriptions as US
    ecrit: list = []
    l = {"id": 1, "famille": _FAMILLE, "statut": US.CONNECTE, "sandbox_id": "sandbox-moi"}
    monkeypatch.setattr(US, "get_subscription",
                        lambda sub, fam, compte_id=None: dict(l))
    monkeypatch.setattr(US, "marquer_statut",
                        lambda sub, fam, statut, **kw: ecrit.append(("statut", statut)) or l)
    monkeypatch.setattr(US, "oublier",
                        lambda sub, fam, compte_id=None: ecrit.append(("oublier",)))
    return ecrit


def _refus(geste) -> AuthzDenied:
    with pytest.raises(AuthzDenied) as e:
        geste()
    return e.value


# ── la configuration ─────────────────────────────────────────────────────────────

def test_les_deux_posees_c_est_une_ferme():
    assert ferme.configuree() and _abonnement.propose()


def test_aucune_posee_pas_de_ferme(sans_ferme):
    assert not ferme.configuree() and not _abonnement.propose()


@pytest.mark.parametrize("retiree", ["OTO_FERME_URL", "OTO_FERME_TOKEN"])
def test_l_une_sans_l_autre_leve_en_nommant_la_manquante(monkeypatch, retiree):
    monkeypatch.delenv(retiree)
    with pytest.raises(ferme.FermeMalConfiguree, match=f"sans {retiree}"):
        ferme.configuree()


def test_sans_ferme_le_client_refuse_sans_appel_reseau(sans_ferme, reseau):
    with pytest.raises(ferme.FermeNonConfiguree):
        ferme.creer("sandbox-moi")
    assert reseau["appels"] == []


# ── sans ferme : refus immédiat, nommé, sans réseau ──────────────────────────────

def test_sans_ferme_personne_n_a_le_chemin_meme_ouvert_a_tous(sans_ferme, option_ouverte,
                                                               monkeypatch):
    """`/api/me` rend `claude_subscription` = `_abonnement.ouvert` : le front masque."""
    monkeypatch.setenv(_abonnement.ENV_OUVERT_A_TOUS, "1")
    assert not _abonnement.ouvert(_MOI)


@pytest.mark.parametrize("geste", [
    lambda: me_abonnements._connecter(_CTX, me_abonnements.ConnexionInput(family=_FAMILLE)),
    lambda: me_abonnements._valider_code(
        _CTX, me_abonnements.CodeInput(family=_FAMILLE, code="abc#def")),
    lambda: _abonnement.exiger_a_la_pose(_MOI, None, _FAMILLE),
])
def test_sans_ferme_se_connecter_ou_poser_refuse_d_emblee(sans_ferme, option_ouverte,
                                                         reseau, geste):
    e = _refus(geste)
    assert (e.status, e.code) == (403, "subscription_not_offered")
    assert "ferme" in e.message
    assert reseau["appels"] == []


def test_sans_ferme_le_refus_passe_avant_celui_de_l_option(sans_ferme, monkeypatch):
    """Renvoyer à une option que personne ne peut ouvrir ici serait faux : l'instance
    le dit avant de lire l'option."""
    def interdit(*a):
        raise AssertionError("l'option ne se lit pas sur une instance sans ferme")
    monkeypatch.setattr(_abonnement.access, "has_option", interdit)
    assert _refus(lambda: _abonnement.exiger_ouvert(_MOI, _FAMILLE)).code == \
        "subscription_not_offered"


def test_sans_ferme_un_modele_ordinaire_se_pose_toujours(sans_ferme):
    _abonnement.exiger_a_la_pose(_MOI, None, "anthropic")


def test_sans_ferme_effacer_son_sandbox_refuse_sans_rien_couper(sans_ferme, ligne, reseau):
    e = _refus(lambda: me_abonnements._retirer(
        _CTX, me_abonnements.AbonnementInput(family=_FAMILLE, destroy=True)))
    assert (e.status, e.code) == (403, "subscription_not_offered")
    assert ligne == [] and reseau["appels"] == []


def test_sans_ferme_se_deconnecter_reste_possible(sans_ferme, ligne, reseau):
    """Ne touche que la base : aucune raison de le refuser."""
    r = me_abonnements._retirer(_CTX, me_abonnements.AbonnementInput(family=_FAMILLE))
    assert r == {"ok": True, "family": _FAMILLE, "subscription_id": 1,
                 "sandbox_destroyed": False}
    assert reseau["appels"] == []


def test_le_refus_est_declare_sur_chaque_geste_de_la_ferme():
    par_cle = {c.key: c for c in CAPABILITIES}
    for cle in ("me.model_subscriptions.connect", "me.model_subscriptions.login_code",
                "me.model_subscriptions.remove", "me.model_subscriptions.set_limit"):
        assert ("subscription_not_offered", 403) in {
            (d.code, d.status) for d in par_cle[cle].errors}, cle


# ── avec ferme : rien ne change ──────────────────────────────────────────────────

class _Reponse:
    def __init__(self, corps: dict, statut: int = 200):
        self.status_code, self._corps, self.text = statut, corps, ""

    def json(self):
        return self._corps


@pytest.fixture
def compte_neuf(monkeypatch):
    """Se connecter sans identifiant ouvre un compte NEUF (18/12/2026), sans base ici."""
    from oto_mcp.db import user_subscriptions as US
    monkeypatch.setattr(US, "ouvrir_compte", lambda sub, fam, label=None: {
        "id": 2, "famille": fam, "statut": US.DECONNECTE, "sandbox_id": None})


def test_avec_ferme_se_connecter_passe_par_la_ferme(option_ouverte, reseau, compte_neuf):
    reseau["etat"]["reponse"] = _Reponse({"url": "https://fournisseur.exemple.test/login"})
    r = me_abonnements._connecter(_CTX, me_abonnements.ConnexionInput(family=_FAMILLE))
    assert r == {"url": "https://fournisseur.exemple.test/login", "subscription_id": 2}
    sandbox = ferme.sandbox_de(_MOI, 2)
    assert reseau["appels"] == [
        ("PUT", f"http://ferme.exemple.test:8190/api/sandboxes/{sandbox}"),
        ("POST", f"http://ferme.exemple.test:8190/api/sandboxes/{sandbox}/login")]


def test_avec_ferme_injoignable_c_est_toujours_le_502(option_ouverte, reseau, compte_neuf):
    reseau["etat"]["reponse"] = requests.ConnectionError("injoignable")
    e = _refus(lambda: me_abonnements._connecter(
        _CTX, me_abonnements.ConnexionInput(family=_FAMILLE)))
    assert (e.status, e.code) == (502, "farm_unavailable")


def test_avec_ferme_le_chemin_reste_celui_de_l_option(monkeypatch):
    monkeypatch.delenv(_abonnement.ENV_OUVERT_A_TOUS, raising=False)
    monkeypatch.setattr(_abonnement.access, "has_option", lambda sub, option: False)
    assert not _abonnement.ouvert(_MOI)
    assert _refus(lambda: _abonnement.exiger_ouvert(_MOI, _FAMILLE)).code == \
        "subscription_not_enabled"
    monkeypatch.setattr(_abonnement.access, "has_option", lambda sub, option: True)
    assert _abonnement.ouvert(_MOI)
