"""La messagerie hébergée côté membre, en capacité : mêmes chemins, MÊMES REPLIS.

Les quatre routes `/api/me/unipile*` ont quitté `api/connectors.py` pour
`capabilities/unipile_me.py` (27/08). Le webhook, lui, RESTE écrit à la main : Unipile
l'appelle sans en-tête d'auth, et l'adaptateur REST authentifie toujours.

Quatre comportements qu'une migration naïve « nettoie » par erreur :

1. **Le refus 409/502 sert sa PROSE dans `error`**, pas son code machine. C'est laid et
   c'est ce qui est servi : le front affiche `error` tel quel, et pour ces deux-là le
   message est actionnable (« ce compte est déjà connecté ailleurs »). Les autres codes
   exposent bien leur jeton.
2. **Le `connect` a DEUX formes de succès** : `{url}` d'ordinaire, `{adopted, channel,
   account_name}` **sans url** quand le compte a été rattaché sans wizard.
3. **Le `GET` réconcilie avant de répondre**, et l'échec de cette réconciliation ne doit
   JAMAIS faire échouer le statut (le webhook v2 n'est pas livré, ce self-heal est ce
   qui fait apparaître un compte fraîchement connecté).
4. **Le `DELETE` est par-ORG et par-CANAL**, canal mis en majuscules, `linkedin` par
   défaut — y compris sur `?channel=` vide.
"""
from __future__ import annotations

import pytest

from _datastore_rest import call, stub_authz

from oto_mcp import unipile_connect
from oto_mcp.capabilities import unipile_me as um
from oto_mcp.tools import unipile as tunipile

_VRAIE_RECONCILIATION = unipile_connect.reconcile_pending

_STATUT = {
    "subscribed": True, "mode": "platform", "byo": False,
    "channels": {"linkedin": {"connected": True, "account_id": "a1",
                              "account_name": "Zoé", "connected_at": "2026-08-01"}},
    "elsewhere": {"whatsapp": {"account_id": "a2", "account_name": "Zoé", "org_id": 12}},
    "multi_account": False,
}


@pytest.fixture()
def socle(monkeypatch):
    vus: list = []

    async def _hosted(sub, channel, force=False, premium=None, app=None,
                      add_account=False):
        vus.append(("hosted", sub, channel, force, premium, app)
                   + (("add_account",) if add_account else ()))
        return {"url": "https://unipile/auth/xyz", "channel": channel}

    def _reconcile(sub):
        vus.append(("reconcile", sub))
        return {"bound": True, "accounts": [{"account_id": "a1"}]}

    monkeypatch.setattr(unipile_connect, "hosted_auth_url", _hosted)
    monkeypatch.setattr(unipile_connect, "reconcile_pending", _reconcile)
    monkeypatch.setattr(tunipile, "status_for", lambda sub: dict(_STATUT))
    monkeypatch.setattr(um.access, "current_org", lambda sub: 35)
    monkeypatch.setattr(um.db, "clear_unipile_account",
                        lambda sub, org, prov, account_id=None:
                        vus.append(("clear", sub, org, prov)
                                   + ((account_id,) if account_id else ())))
    # No platform seat by default: deleting at the provider is tested on its own below.
    monkeypatch.setattr(um.db, "list_unipile_accounts", lambda sub: [])
    # The channel's accounts HERE, read through `list_unipile_accounts` (so that a test
    # overriding it below sees them here too), main account first.
    monkeypatch.setattr(um.db, "live_unipile_accounts", lambda sub, org, prov="LINKEDIN": [
        a for a in um.db.list_unipile_accounts(sub)
        if a.get("org_id") == org and a.get("provider") == prov])
    monkeypatch.setattr(um.db, "get_operated_account", lambda sub, prov: None)
    return vus


def _refus(monkeypatch, status, code, message):
    async def _boum(*a, **kw):
        raise unipile_connect.ConnectRefused(status, code, message)
    monkeypatch.setattr(unipile_connect, "hosted_auth_url", _boum)


# --- Connecter --------------------------------------------------------------

def test_connect_rend_l_url_de_consentement(monkeypatch, socle):
    stub_authz(monkeypatch)
    code, out = call("me.unipile.connect")
    assert (code, out) == (200, {"url": "https://unipile/auth/xyz"})


def test_les_options_du_wizard_arrivent_au_seam(monkeypatch, socle):
    """`premium` est normalisé (trim + minuscules) : sans lui, le produit LinkedIn n'est
    pas activé à la connexion et ses APIs répondent 403. `app` fait revenir l'utilisateur
    chez SON front, pas chez oto-dashboard."""
    stub_authz(monkeypatch)
    call("me.unipile.connect", body={"channel": "whatsapp", "premium": " Recruiter ",
                                     "force": True, "app": "acme"})
    assert socle[0] == ("hosted", "u-1", "whatsapp", True, "recruiter", "acme")


def test_sans_corps_le_canal_par_defaut_est_linkedin(monkeypatch, socle):
    stub_authz(monkeypatch)
    call("me.unipile.connect")
    assert socle[0] == ("hosted", "u-1", "linkedin", False, None, None)


def test_l_adoption_rend_un_corps_SANS_url(monkeypatch, socle):
    """Deuxième forme de succès : le compte était déjà connecté sous cette identité dans
    une autre org, il vient d'être rattaché ici. Il n'y a AUCUN consentement à donner —
    un front qui attend `url` ouvrirait une fenêtre vide."""
    stub_authz(monkeypatch)

    async def _adopte(*a, **kw):
        return {"adopted": True, "channel": "linkedin", "account_name": "Zoé"}

    monkeypatch.setattr(unipile_connect, "hosted_auth_url", _adopte)
    code, out = call("me.unipile.connect")
    assert code == 200
    assert out == {"adopted": True, "channel": "linkedin", "account_name": "Zoé"}
    assert "url" not in out


@pytest.mark.parametrize("status", [409, 502])
def test_les_refus_409_et_502_servent_leur_MESSAGE_dans_error(monkeypatch, socle, status):
    """⚠️ Forme historique, volontairement conservée : pour ces deux-là, `error` porte de
    la PROSE et non le jeton machine. Le front l'affiche tel quel, et le message est ce
    qui est actionnable. « Normaliser » enverrait `already_linked` à l'écran."""
    stub_authz(monkeypatch)
    _refus(monkeypatch, status, "already_linked", "Ce compte est déjà connecté ailleurs.")
    code, out = call("me.unipile.connect")
    assert code == status
    # `detail` est None : la vraie fabrique `_json_error` l'OMET alors, le corps servi
    # est donc `{"error": "<prose>"}` seul (le helper de test, lui, garde la clé).
    assert out["error"] == "Ce compte est déjà connecté ailleurs."
    assert out["detail"] is None


@pytest.mark.parametrize("status", [400, 403])
def test_les_autres_refus_servent_leur_CODE(monkeypatch, socle, status):
    stub_authz(monkeypatch)
    _refus(monkeypatch, status, "option_required", "Souscris l'option messagerie.")
    code, out = call("me.unipile.connect")
    assert code == status
    # Le code dans `error`, et la phrase dans `detail` (oto#108) : elle dit qui lève
    # l'obstacle et où — `option_required` seul ne le disait pas.
    assert out["error"] == "option_required"
    assert out["detail"] == "Souscris l'option messagerie."


# --- Réconcilier ------------------------------------------------------------

def test_reconcile_lie_ce_qui_vient_d_etre_connecte(monkeypatch, socle):
    stub_authz(monkeypatch)
    code, out = call("me.unipile.reconcile")
    assert (code, out) == (200, {"bound": True, "accounts": [{"account_id": "a1"}]})


def test_rien_a_lier_n_est_pas_une_panne(monkeypatch, socle):
    stub_authz(monkeypatch)
    monkeypatch.setattr(unipile_connect, "reconcile_pending",
                        lambda sub: {"bound": False, "accounts": []})
    code, out = call("me.unipile.reconcile")
    assert (code, out) == (200, {"bound": False, "accounts": []})


def test_un_etat_inconnu_se_repond_en_clair_et_non_en_erreur_interne(monkeypatch, socle):
    """La vraie réconciliation derrière la route, sonde sans réponse : 200 et la phrase."""
    import types

    import oto.tools.unipile as core
    stub_authz(monkeypatch)

    def _sonde(aid):
        raise core.UnipileError("Unipile 503", status_code=503)

    compte = {"id": "a1", "provider": "LINKEDIN", "created_at": "2026-07-16 12:50:00+00"}
    demande = {"nonce": "N", "org_id": 35, "provider": "LINKEDIN",
               "created_at": "2026-07-16 12:00:00+00"}
    for nom, valeur in (("list_unipile_pending_for_sub", [demande]), ("bound_unipile_account_ids", set()),
                        ("foreign_unipile_account_ids", set()), ("dead_unipile_account_ids_for", set())):
        monkeypatch.setattr(unipile_connect.db, nom, lambda *a, _v=valeur: _v)
    monkeypatch.setattr(unipile_connect.access, "resolve_credential",
                        lambda *a, **k: types.SimpleNamespace(key="K", is_platform=True, config={}))
    monkeypatch.setattr(core, "make_unipile_client", lambda **k: types.SimpleNamespace(
        list_accounts=lambda: [compte], account_alive=_sonde))
    monkeypatch.setattr(unipile_connect, "reconcile_pending", _VRAIE_RECONCILIATION)
    code, out = call("me.unipile.reconcile", body={"account_id": "a1"})
    assert code == 200 and out["bound"] is False
    assert out["reason"] == "provider_unreachable" and "Try again" in out["detail"]


def test_reconcile_transmet_lindice_de_retour(monkeypatch, socle):
    """Le front relit l'`account_id` qu'Unipile ajoute au retour : il voyage jusqu'à la
    réconciliation, qui restreint la liaison à ce compte."""
    stub_authz(monkeypatch)
    vus = []
    monkeypatch.setattr(unipile_connect, "reconcile_pending",
                        lambda sub, account_id=None: vus.append((sub, account_id))
                        or {"bound": False, "accounts": []})
    call("me.unipile.reconcile", body={"account_id": " acc_1 "})
    call("me.unipile.reconcile")
    assert [a for _, a in vus] == ["acc_1", None]


# --- Lire le statut ---------------------------------------------------------

def test_le_statut_reconcilie_avant_de_repondre(monkeypatch, socle):
    """Self-heal : le webhook hosted-auth v2 n'est pas livré, donc sans cette passe un
    compte fraîchement connecté n'apparaîtrait jamais. No-op sans pending."""
    stub_authz(monkeypatch)
    code, out = call("me.unipile.status")
    assert code == 200 and out == _STATUT
    assert ("reconcile", "u-1") in socle


def test_un_self_heal_en_echec_ne_casse_PAS_le_statut(monkeypatch, socle):
    """Best-effort, jamais fatal : le statut est lisible même quand l'amont est muet.
    L'inverse rendrait la page connecteurs inaccessible sur une panne Unipile."""
    stub_authz(monkeypatch)

    def _boum(sub):
        raise RuntimeError("amont muet")

    monkeypatch.setattr(unipile_connect, "reconcile_pending", _boum)
    code, out = call("me.unipile.status")
    assert code == 200 and out == _STATUT


def test_le_statut_declare_tout_ce_qu_il_sert(monkeypatch, socle):
    stub_authz(monkeypatch)
    _, out = call("me.unipile.status")
    assert set(out) == set(um.UnipileStatusView.model_fields)


# --- Délier -----------------------------------------------------------------

@pytest.mark.parametrize("query,attendu", [
    (b"", "LINKEDIN"),
    (b"channel=whatsapp", "WHATSAPP"),
    (b"channel=", "LINKEDIN"),          # vide ⇒ défaut, pas une chaîne vide
])
def test_le_canal_delie_est_mis_en_majuscules(monkeypatch, socle, query, attendu):
    stub_authz(monkeypatch)
    code, out = call("me.unipile.disconnect", query=query)
    assert (code, out["ok"], out["channel"]) == (200, True, attendu.lower())
    assert out.get("seat") is None      # aucun siège plateforme lié ici
    assert socle[0] == ("clear", "u-1", 35, attendu)


def test_la_deconnexion_est_bornee_a_l_org_courante(monkeypatch, socle):
    """Anti-résurgence cross-org (ex-#221) : l'affichage ne montre que les bindings de
    l'org courante, donc ce qu'on voit doit être exactement ce qu'on délie."""
    stub_authz(monkeypatch)
    monkeypatch.setattr(um.access, "current_org", lambda sub: 77)
    call("me.unipile.disconnect")
    assert socle[0][2] == 77


# --- Ce qui CHANGE pour un appelant -----------------------------------------

def test_un_champ_inconnu_est_desormais_refuse(monkeypatch, socle):
    stub_authz(monkeypatch)
    code, out = call("me.unipile.connect", body={"chanel": "linkedin"})
    assert code == 400
    assert out["error"] == "unknown_fields" and "chanel" in out["detail"]


# --- Délier rend le siège plateforme (le compte cesse d'être facturé) -------

class _Plateforme:
    def __init__(self, boum=False):
        self.deleted: list = []
        self.boum = boum

    def delete_account(self, account_id):
        if self.boum:
            raise RuntimeError("unipile 503")
        self.deleted.append(account_id)


def _siege(monkeypatch, socle, *, platform_seat=True, ailleurs=False, raison=None,
           boum=False):
    """`a1` = le LinkedIn de u-1 dans l'org 35. `ailleurs` = le même compte reste branché
    (adopté) dans une autre org après la déconnexion. `raison` = la clé du siège n'est
    pas nommable (`client_for_seat` rend `(None, raison)`)."""
    from oto_mcp.capabilities import unipile_seats
    plat = _Plateforme(boum=boum)
    monkeypatch.setattr(um.db, "list_unipile_accounts", lambda sub: [
        {"provider": "LINKEDIN", "account_id": "a1", "org_id": 35,
         "platform_seat": platform_seat}])
    monkeypatch.setattr(um.db, "unipile_account_in_service", lambda account_id: ailleurs)
    monkeypatch.setattr(unipile_seats, "client_for_seat",
                        lambda: (None, raison) if raison else (plat, None))
    signaux: list = []
    monkeypatch.setattr(um.db, "insert_usage_signal", lambda **kw: signaux.append(kw))
    plat.signaux = signaux
    return plat


def test_delier_un_siege_plateforme_le_supprime_chez_unipile(monkeypatch, socle):
    stub_authz(monkeypatch)
    plat = _siege(monkeypatch, socle)
    code, out = call("me.unipile.disconnect")
    assert code == 200
    assert out == {"ok": True, "channel": "linkedin", "account_id": "a1",
                   "seat": "deleted", "detail": um._DELETED}
    assert "new account id" in out["detail"] and "not carried over" in out["detail"]
    assert plat.deleted == ["a1"]
    assert socle[0][0] == "clear"          # délier AVANT de supprimer
    assert plat.signaux == []


def test_un_compte_encore_branche_dans_une_autre_org_reste(monkeypatch, socle):
    stub_authz(monkeypatch)
    plat = _siege(monkeypatch, socle, ailleurs=True)
    code, out = call("me.unipile.disconnect")
    assert code == 200
    assert (out["seat"], out["reason"]) == ("alive", "in_use_elsewhere")
    assert plat.deleted == [] and plat.signaux == []


def test_un_compte_byo_n_est_jamais_supprime(monkeypatch, socle):
    """Il vit sur l'abonnement Unipile de l'org : ce n'est pas à nous de le supprimer."""
    stub_authz(monkeypatch)
    plat = _siege(monkeypatch, socle, platform_seat=False)
    code, out = call("me.unipile.disconnect")
    assert (code, out.get("seat")) == (200, None)
    assert plat.deleted == [] and plat.signaux == []


def test_un_autre_canal_ne_supprime_pas_le_linkedin(monkeypatch, socle):
    stub_authz(monkeypatch)
    plat = _siege(monkeypatch, socle)
    code, out = call("me.unipile.disconnect", query=b"channel=whatsapp")
    assert (code, out["channel"], out.get("seat")) == (200, "whatsapp", None)
    assert plat.deleted == []


def test_une_panne_amont_signale_et_dit_le_siege_encore_vivant(monkeypatch, socle):
    """La déconnexion tient ; la réponse dit que le siège vit encore, et les admins
    reçoivent un signal `gap`/`billing` sur CE siège — sans secret."""
    stub_authz(monkeypatch)
    plat = _siege(monkeypatch, socle, boum=True)
    code, out = call("me.unipile.disconnect")
    assert code == 200
    assert (out["ok"], out["seat"], out["reason"]) == (True, "alive", "provider_failed")
    assert socle[0][0] == "clear"
    [sig] = plat.signaux
    assert (sig["signal"], sig["kind"], sig["target"]) == ("gap", "billing",
                                                           "unipile_seat:a1")
    assert (sig["sub"], sig["org_id"]) == ("u-1", 35)
    assert "provider_failed" in sig["body"]


@pytest.mark.parametrize("raison", ["no_platform_key", "platform_key_ambiguous"])
def test_une_cle_introuvable_ne_tente_rien_et_signale(monkeypatch, socle, raison):
    stub_authz(monkeypatch)
    plat = _siege(monkeypatch, socle, raison=raison)
    code, out = call("me.unipile.disconnect")
    assert (code, out["seat"], out["reason"]) == (200, "alive", raison)
    assert plat.deleted == []
    assert [s["target"] for s in plat.signaux] == ["unipile_seat:a1"]


def test_sans_org_courante_la_deconnexion_est_refusee(monkeypatch, socle):
    """Rien à délier : un refus nommé, jamais un `ok` qui n'a rien fait."""
    stub_authz(monkeypatch)
    monkeypatch.setattr(um.access, "current_org", lambda sub: None)
    code, out = call("me.unipile.disconnect")
    assert (code, out["error"]) == (400, "no_org_context")
    assert socle == []


# --- La clé du siège : nommée, ou rien n'est tenté ---------------------------

@pytest.mark.parametrize("instances,raison", [
    ([], "no_platform_key"),
    ([{"label": "k1"}, {"label": "k2"}], "platform_key_ambiguous"),
])
def test_client_for_seat_ne_choisit_jamais_une_cle_a_l_aveugle(monkeypatch, instances,
                                                              raison):
    """Une ligne ne dit pas quelle clé plateforme a créé son compte : nommable seulement
    si la plateforme n'en a qu'une. Sinon aucun client, donc aucun appel."""
    from oto_mcp import credentials_store
    from oto_mcp.capabilities import unipile_seats
    monkeypatch.setattr(credentials_store, "list_platform_instances",
                        lambda provider: list(instances))

    def _jamais(label):
        raise AssertionError(f"aucun client ne doit être construit (clé {label})")
    monkeypatch.setattr(unipile_seats, "_client_on", _jamais)
    assert unipile_seats.client_for_seat() == (None, raison)


def test_client_for_seat_vise_la_cle_unique(monkeypatch):
    from oto_mcp import credentials_store
    from oto_mcp.capabilities import unipile_seats
    monkeypatch.setattr(credentials_store, "list_platform_instances",
                        lambda provider: [{"label": "seule"}])
    monkeypatch.setattr(unipile_seats, "_client_on", lambda label: ("client", label))
    assert unipile_seats.client_for_seat() == (("client", "seule"), None)
