"""Toute source, sans code : la porte d'un webhook DÉCRITE par des paramètres.

1. **Le schéma `hmac`** (`signature_hmac`) : chaque fournisseur connu (`github`,
   `stripe`, `slack_signature`, `shopify`) est un jeu de paramètres, et toute autre
   source se décrit (`hmac` + `hook_auth_params`). Chaque forme vérifie une bonne
   signature et refuse une mauvaise ; une signature valide mais vieille se nomme.
2. **Les vecteurs viennent d'AILLEURS que notre code** : ceux de GitHub et de Slack
   sont les exemples publiés de leur documentation ; les autres sont calculés avec
   `openssl dgst -sha256 -hmac …` (ou `-mac HMAC -macopt hexkey:…` pour une clé
   Standard Webhooks), jamais avec `signature_hmac` lui-même.
3. **Une source « Standard Webhooks » au format réel** (événement d'appel traité, en-têtes
   `webhook-id` / `webhook-timestamp` / `webhook-signature: v1,<base64>`, secret `whsec_`
   que la source génère) passe par le préréglage historique ET par les paramètres
   génériques qui le décrivent — même verdict.
4. **`static_header` et `query_token`** : notre `otoh_` dans un en-tête nommé, ou dans
   `?token=` ; chacun sa porte.
5. **La fenêtre d'installation** : l'essai d'une source avant que son secret soit collé
   répond 200 et ne lance RIEN ; par l'id numérique, jamais.
"""
from __future__ import annotations

import asyncio
import base64

import pytest

from oto_mcp import runner_hook, signature_hmac
from oto_mcp.capabilities import runner_triggers as RT
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

pytestmark = pytest.mark.usefixtures("procedures_connues")

ORG = 77
MAINTENANT = 1765800000

# ── Les vecteurs, calculés HORS de notre code ─────────────────────────────────
# GitHub, exemple publié (docs « Validating webhook deliveries ») :
GH_SECRET, GH_CORPS = "It's a Secret to Everybody", b"Hello, World!"
GH_SIG = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
# Slack, exemple publié (« Verifying requests from Slack ») :
SL_SECRET, SL_TS = "8f742231b10e8888abcd99yyyzzz85a5", "1531420618"
SL_CORPS = (b"token=xyzz0WbapA4vBCDEFasx0q6G&team_id=T1DC2JH3J&team_domain=testteamnow"
            b"&channel_id=G8PSS9T3V&channel_name=foobar&user_id=U2CERLKJA&user_name="
            b"roadrunner&command=%2Fwebhook-collect&text=&response_url=https%3A%2F%2F"
            b"hooks.slack.com%2Fcommands%2FT1DC2JH3J%2F397700885554%2F96rGlfmibIGlgcZR"
            b"skXaIFfN&trigger_id=398738663015.47445629121.803a0bc887a14d10d2c447fce8b6703c")
SL_SIG = "v0=a2114d57b48eac39b9ad189dd8316235a7b4a8d21a10bd27519666489c69b503"
# Stripe : printf '%s' '1765800000.<corps>' | openssl dgst -sha256 -hmac '<secret>'
ST_SECRET, ST_CORPS = "whsec_synthetic_stripe_secret", b'{"id":"evt_1","type":"invoice.paid"}'
ST_SIG = "6601f57a92f1b27ffa27c4b013d7b4e1953211242569a1ab0da0d852a7fc7eab"
# Shopify : printf '%s' '<corps>' | openssl dgst -sha256 -hmac '<secret>' -binary | base64
SH_SECRET = "shpss_synthetic_shopify_secret"
SH_CORPS = b'{"id":820982911946154500,"topic":"orders/create"}'
SH_SIG = "vaHGIKOsQgvLTlb7USmrWTXb97IOTtqf4QQIhR9SW8c="
# Standard Webhooks au format d'une source d'appels (`call.processed`), secret SYNTHÉTIQUE :
# clé = 'synthetic-standard-webhooks-key!' ; printf '%s' 'msg_….1765800000.<corps>' |
# openssl dgst -sha256 -mac HMAC -macopt hexkey:<hex de la clé> -binary | base64
SW_SECRET = "whsec_" + base64.b64encode(b"synthetic-standard-webhooks-key!").decode()
SW_ID, SW_TS = "msg_2abcSynthetic", "1765800000"
SW_CORPS = (b'{"event":"call.processed","data":{"uuid":"5f0c6a1e-0000-4000-8000-'
            b'000000000001","title":"Discovery call","duration":1834,"participants":'
            b'[{"name":"A","email":"a@example.com"}]}}')
SW_SIG = "v1,OvPQNSAnYjYU/bTWlnK1Z1R0Qx+UQjlgjvqSVjseIeo="


def _faux(sig: str) -> str:
    """La même signature, un caractère changé (dans la partie encodée)."""
    dernier = sig[-2] if sig.endswith("=") else sig[-1]
    remplace = "0" if dernier != "0" else "1"
    return (sig[:-2] + remplace + "=") if sig.endswith("=") else sig[:-1] + remplace


CAS = {
    "github": (GH_SECRET, GH_CORPS, {"x-hub-signature-256": GH_SIG,
                                     "x-github-delivery": "d-1"}, None),
    "shopify": (SH_SECRET, SH_CORPS, {"x-shopify-hmac-sha256": SH_SIG,
                                      "x-shopify-webhook-id": "w-1"}, None),
    "stripe": (ST_SECRET, ST_CORPS, {"stripe-signature": f"t={MAINTENANT},v1={ST_SIG}"},
               MAINTENANT),
    "slack_signature": (SL_SECRET, SL_CORPS, {"x-slack-signature": SL_SIG,
                                              "x-slack-request-timestamp": SL_TS},
                        int(SL_TS)),
}


# ── 1. le schéma générique, préréglage par préréglage ─────────────────────────

@pytest.mark.parametrize("nom", sorted(CAS))
def test_chaque_preset_VERIFIE_une_bonne_signature(nom):
    secret, corps, entetes, ts = CAS[nom]
    verdict, _ = signature_hmac.verifier(secret, signature_hmac.PRESETS[nom], entetes,
                                         corps, maintenant=ts or MAINTENANT)
    assert verdict == "ok"


@pytest.mark.parametrize("nom", sorted(CAS))
def test_chaque_preset_REFUSE_une_mauvaise_signature(nom):
    secret, corps, entetes, ts = CAS[nom]
    p = signature_hmac.PRESETS[nom]
    faux = dict(entetes)
    faux[p.header] = _faux(entetes[p.header])
    assert signature_hmac.verifier(secret, p, faux, corps, maintenant=ts or MAINTENANT)[0] \
        == "invalid"
    # Le bon en-tête, un AUTRE secret ; puis un corps retouché d'un octet.
    assert signature_hmac.verifier(secret + "x", p, entetes, corps,
                                   maintenant=ts or MAINTENANT)[0] == "invalid"
    assert signature_hmac.verifier(secret, p, entetes, corps + b" ",
                                   maintenant=ts or MAINTENANT)[0] == "invalid"
    # Sans l'en-tête : rien ne se vérifie.
    assert signature_hmac.verifier(secret, p, {}, corps)[0] == "invalid"


@pytest.mark.parametrize("nom", ["stripe", "slack_signature"])
def test_une_signature_VALIDE_mais_VIEILLE_est_stale(nom):
    secret, corps, entetes, ts = CAS[nom]
    assert signature_hmac.verifier(secret, signature_hmac.PRESETS[nom], entetes, corps,
                                   maintenant=ts + 301)[0] == "stale"


def test_stripe_un_horodatage_REECRIT_casse_la_signature():
    """L'horodatage est SIGNÉ (`{t}.{corps}`) : le rajeunir pour passer la fenêtre
    rend la signature fausse — le rejeu tardif ne se répare pas."""
    secret, corps, _, _ = CAS["stripe"]
    entetes = {"stripe-signature": f"t={MAINTENANT + 600},v1={ST_SIG}"}
    assert signature_hmac.verifier(secret, signature_hmac.PRESETS["stripe"], entetes,
                                   corps, maintenant=MAINTENANT + 600)[0] == "invalid"


def test_stripe_plusieurs_v1_une_seule_suffit():
    secret, corps, _, _ = CAS["stripe"]
    entetes = {"stripe-signature": f"t={MAINTENANT},v1={'0' * 64},v1={ST_SIG},v0=abc"}
    assert signature_hmac.verifier(secret, signature_hmac.PRESETS["stripe"], entetes,
                                   corps, maintenant=MAINTENANT)[0] == "ok"


def test_l_identifiant_de_livraison_n_est_rendu_qu_a_une_signature_VALIDE():
    secret, corps, entetes, _ = CAS["github"]
    p = signature_hmac.PRESETS["github"]
    assert signature_hmac.verifier(secret, p, entetes, corps) == ("ok", "d-1")
    faux = {**entetes, p.header: _faux(entetes[p.header])}
    assert signature_hmac.verifier(secret, p, faux, corps) == ("invalid", None)


def test_un_hmac_DECRIT_par_le_proprietaire_verifie_comme_un_preset():
    """Aucune ligne de code pour une source inconnue : GitHub décrit à la main."""
    p = signature_hmac.depuis_dict({"header": "X-My-Signature", "prefix": "sha256=",
                                    "id_header": "X-My-Delivery"})
    entetes = {"x-my-signature": GH_SIG, "x-my-delivery": "z"}
    assert signature_hmac.verifier(GH_SECRET, p, entetes, GH_CORPS) == ("ok", "z")
    sha1 = signature_hmac.depuis_dict({"header": "x-sig", "algorithm": "sha1"})
    assert signature_hmac.verifier(GH_SECRET, sha1, {"x-sig": GH_SIG[7:]}, GH_CORPS)[0] \
        == "invalid"


@pytest.mark.parametrize("params, morceau", [
    ({}, "header"),
    ({"header": "x-sig", "algorithm": "md5"}, "algorithm"),
    ({"header": "content-type"}, "cannot be"),
    ({"header": "x-sig", "signed": "timestamp.body"}, "timestamp_header"),
    ({"header": "x-sig", "signed": "id.timestamp.body", "timestamp_header": "x-ts"},
     "id_header"),
    ({"header": "x-sig", "header_format": "key_value"}, "signature_key"),
    ({"header": "x-sig", "tolerance_s": 99999}, "tolerance_s"),
    ({"header": "x-sig", "template": "{body}"}, "unknown key"),
    # Un horodatage présent mais NON signé se réécrit : il ne prouve aucune fraîcheur,
    # et laisserait l'agent sans plafond alors qu'il est rejouable.
    ({"header": "x-sig", "timestamp_header": "x-ts"}, "rewritten"),
    ({"header": "x-sig", "header_format": "key_value", "signature_key": "v1",
      "timestamp_key": "t"}, "rewritten"),
])
def test_une_description_INCOHERENTE_est_refusee_en_disant_quoi_corriger(params, morceau):
    with pytest.raises(signature_hmac.ParametresInvalides) as e:
        signature_hmac.depuis_dict(params)
    assert morceau in str(e.value)


# ── 2. Standard Webhooks au format réel : préréglage historique ET générique ───

SW_ENTETES = {"webhook-id": SW_ID, "webhook-timestamp": SW_TS,
              "webhook-signature": SW_SIG}


def test_standard_webhooks_format_reel_par_le_PREREGLAGE_historique():
    recue = runner_hook.signature_des_entetes(SW_ENTETES, SW_CORPS)
    assert runner_hook.verifier_signature(SW_SECRET, recue, maintenant=MAINTENANT) == "ok"
    faux = runner_hook.signature_des_entetes({**SW_ENTETES,
                                              "webhook-signature": _faux(SW_SIG)}, SW_CORPS)
    assert runner_hook.verifier_signature(SW_SECRET, faux, maintenant=MAINTENANT) \
        == "invalid"


def test_standard_webhooks_format_reel_par_les_PARAMETRES_generiques():
    p = signature_hmac.STANDARD_WEBHOOKS
    assert signature_hmac.verifier(SW_SECRET, p, SW_ENTETES, SW_CORPS,
                                   maintenant=MAINTENANT) == ("ok", SW_ID)
    # Les mêmes paramètres, déclarés par un propriétaire, donnent le même verdict.
    decrit = signature_hmac.depuis_dict(p.en_dict())
    assert decrit == p
    assert signature_hmac.verifier(SW_SECRET, decrit, SW_ENTETES, SW_CORPS,
                                   maintenant=MAINTENANT + 301)[0] == "stale"
    # L'identifiant est SIGNÉ ici : le changer casse la signature.
    assert signature_hmac.verifier(SW_SECRET, p, {**SW_ENTETES, "webhook-id": "msg_x"},
                                   SW_CORPS, maintenant=MAINTENANT)[0] == "invalid"


# ── 3. la ROUTE : `declencher` sur des agents de chaque mode ───────────────────

class _Conn:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def porte(monkeypatch):
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", "4" * 64)
    vu = {"livraisons": [], "enfile": None}
    t = {"id": 5, "org_id": ORG, "sub": "jane-example", "procedure": "appels",
         "tools": ["a"], "input": "go", "enabled": True, "kind": "webhook",
         "payload_mode": "ignore", "payload_fields": None, "max_per_hour": None,
         "fraicheur_s": None, "model": "claude-sonnet-5", "project_id": None,
         "max_steps": None, "label": None, "hook_auth": "github", "max_per_day": 50,
         "hook_slug": "h_privee", "hook_auth_config": None, "secret": GH_SECRET,
         "hache": None, "installation": False}
    vu["t"] = t

    def _hmac(i, modes):
        if i != 5 or t["hook_auth"] not in modes:
            return None
        enc = (runner_hook.chiffrer_secret_de_signature(5, t["secret"])
               if t["secret"] else None)
        return {**t, "hook_signing_secret_enc": enc}

    def _par_secret(i, h, hook_auth="bearer"):
        ok = i == 5 and t["hache"] == h and t["hook_auth"] == hook_auth
        return dict(t) if ok else None

    def _installation(i, modes):
        ok = (i == 5 and t["hook_auth"] in modes and not t["secret"]
              and t["hook_slug"] and t["installation"])
        return dict(t) if ok else None

    monkeypatch.setattr(runner_hook.db, "trigger_hmac", _hmac)
    monkeypatch.setattr(runner_hook.db, "trigger_signe", lambda i, m="standard_webhooks": None)
    monkeypatch.setattr(runner_hook.db, "trigger_par_secret", _par_secret)
    monkeypatch.setattr(runner_hook.db, "trigger_sans_preuve", lambda i: None)
    monkeypatch.setattr(runner_hook.db, "trigger_en_installation", _installation)
    monkeypatch.setattr(runner_hook.db, "_connect", lambda: _Conn())
    monkeypatch.setattr(runner_hook.db, "verrouiller_le_declencheur", lambda c, i: None)
    monkeypatch.setattr(runner_hook.db, "retard_de_lissage", lambda c, t_, d, f: 0)
    monkeypatch.setattr(runner_hook.db, "acceptees_sur_24h", lambda c, i: (0, 3600))
    monkeypatch.setattr(runner_hook.db, "livraison_acceptee", lambda c, t_, e: None)
    monkeypatch.setattr(
        runner_hook.db, "enregistrer",
        lambda c, t_, o, outcome, job_id=None, source=None, due_at=None,
        external_id=None: vu["livraisons"].append((outcome, external_id)) or 1)
    monkeypatch.setattr(runner_hook.db, "enqueue_job",
                        lambda org, kind, **kw: vu.update(enfile=kw) or {"id": 900})
    return vu


def _tirer(entetes, brut, *, jeton=None, par_adresse_privee=True):
    import json
    corps = None
    try:
        corps = json.loads(brut) if brut else None
    except ValueError:
        corps = None
    return runner_hook.declencher(
        5, runner_hook.secret_du_porteur(entetes.get("authorization")), corps, "src",
        signature=runner_hook.signature_des_entetes(entetes, brut),
        par_adresse_privee=par_adresse_privee,
        requete=runner_hook.RequeteRecue(entetes, brut, jeton))


def test_route_github_bonne_signature_ENFILE_et_garde_l_identifiant(porte):
    out = _tirer(CAS["github"][2], GH_CORPS)
    assert out["job_id"] == 900 and porte["livraisons"] == [("queued", "d-1")]


def test_route_github_mauvaise_signature_404_commun_rien_d_enfile(porte):
    entetes = {**CAS["github"][2], "x-hub-signature-256": _faux(GH_SIG)}
    with pytest.raises(runner_hook.HookRefus) as e:
        _tirer(entetes, GH_CORPS)
    assert (e.value.statut, e.value.message) == (404, runner_hook.HOOK_INCONNU)
    assert porte["enfile"] is None and porte["livraisons"] == []


# Slack, événement JSON (Events API), secret de l'exemple publié :
# printf '%s' 'v0:1765800000:<corps>' | openssl dgst -sha256 -hmac '<secret>'
SL_JSON = (b'{"type":"event_callback","team_id":"T1","event_id":"Ev01SYNTHETIC",'
           b'"event_time":1765800000,"event":{"type":"app_mention","text":"hi"}}')
SL_JSON_SIG = "v0=98486019b82bbd970314c0ab07753b9f037caed28b74cf477223d38870b36e2e"


@pytest.mark.parametrize("nom,secret,brut,entetes,identifiant", [
    ("stripe", ST_SECRET, ST_CORPS,
     {"stripe-signature": f"t={MAINTENANT},v1={ST_SIG}"}, "evt_1"),
    ("slack_signature", SL_SECRET, SL_JSON,
     {"x-slack-signature": SL_JSON_SIG, "x-slack-request-timestamp": str(MAINTENANT)},
     "Ev01SYNTHETIC"),
])
def test_route_sans_en_tete_d_identifiant_DEDUPLIQUE_par_le_corps(
        porte, monkeypatch, nom, secret, brut, entetes, identifiant):
    """Stripe et Slack ne posent aucun identifiant de livraison en en-tête : celui du
    corps SIGNÉ le remplace. Un second envoi identique, dans la fenêtre, n'enfile
    rien."""
    monkeypatch.setattr(signature_hmac, "time",
                        type("H", (), {"time": staticmethod(lambda: MAINTENANT)}))
    monkeypatch.setattr(
        runner_hook.db, "livraison_acceptee",
        lambda c, t_, e: ({"job_id": 900} if ("queued", e) in porte["livraisons"]
                          else None))
    porte["t"].update(hook_auth=nom, secret=secret)
    assert _tirer(entetes, brut)["job_id"] == 900
    assert porte["livraisons"] == [("queued", identifiant)]
    porte["enfile"] = None
    out = _tirer(entetes, brut)
    assert out["duplicate"] is True and out["job_id"] == 900
    assert porte["enfile"] is None
    assert porte["livraisons"] == [("queued", identifiant)]


def test_route_l_identifiant_du_corps_n_est_pas_lu_sans_signature_VALIDE(porte, monkeypatch):
    monkeypatch.setattr(signature_hmac, "time",
                        type("H", (), {"time": staticmethod(lambda: MAINTENANT)}))
    porte["t"].update(hook_auth="stripe", secret=ST_SECRET)
    with pytest.raises(runner_hook.HookRefus) as e:
        _tirer({"stripe-signature": f"t={MAINTENANT},v1={_faux(ST_SIG)}"}, ST_CORPS)
    assert e.value.statut == 404 and porte["livraisons"] == []


def test_route_hmac_DECRIT_s_ouvre_avec_les_parametres_de_l_agent(porte):
    porte["t"].update(hook_auth="hmac", hook_auth_config={
        "params": {"header": "x-my-signature", "prefix": "sha256="}})
    assert _tirer({"x-my-signature": GH_SIG}, GH_CORPS)["job_id"] == 900


def test_route_hmac_aux_parametres_ILLISIBLES_ne_s_ouvre_jamais(porte):
    porte["t"].update(hook_auth="hmac", hook_auth_config={"params": {"header": ""}})
    with pytest.raises(runner_hook.HookRefus) as e:
        _tirer({"x-my-signature": GH_SIG}, GH_CORPS)
    assert e.value.statut == 404 and porte["enfile"] is None


def test_route_la_signature_d_un_AUTRE_preset_n_ouvre_pas(porte):
    """Un agent `shopify` ne s'ouvre pas avec une signature GitHub valide."""
    porte["t"].update(hook_auth="shopify", secret=GH_SECRET)
    with pytest.raises(runner_hook.HookRefus):
        _tirer(CAS["github"][2], GH_CORPS)


def test_route_static_header_dans_SON_en_tete(porte):
    jeton = "otoh_jeton_statique"
    porte["t"].update(hook_auth="static_header", hache=runner_hook.hacher(jeton),
                      hook_auth_config={"params": {"header": "x-api-key"}})
    assert _tirer({"x-api-key": jeton}, b"{}")["job_id"] == 900
    with pytest.raises(runner_hook.HookRefus):
        _tirer({"x-autre": jeton}, b"{}")
    with pytest.raises(runner_hook.HookRefus):
        # Le même jeton en `Authorization` : c'est la porte `bearer`, pas celle-ci.
        _tirer({"authorization": f"Bearer {jeton}"}, b"{}")


def test_route_query_token(porte):
    jeton = "otoh_jeton_url"
    porte["t"].update(hook_auth="query_token", hache=runner_hook.hacher(jeton))
    assert _tirer({}, b"{}", jeton=jeton)["job_id"] == 900
    with pytest.raises(runner_hook.HookRefus):
        _tirer({}, b"{}", jeton="otoh_faux")
    with pytest.raises(runner_hook.HookRefus):
        # Un jeton de query n'ouvre pas un agent au porteur d'en-tête.
        porte["t"]["hook_auth"] = "bearer"
        _tirer({}, b"{}", jeton=jeton)


# ── 4. la fenêtre d'INSTALLATION ───────────────────────────────────────────────

def test_l_ESSAI_pendant_la_fenetre_repond_200_SANS_rien_lancer(porte):
    """La source crée son webhook, envoie un essai signé d'un secret que nous n'avons
    pas encore : 200, `setup_ping` journalisé, AUCUN travail."""
    porte["t"].update(hook_auth="standard_webhooks", secret=None, installation=True)
    out = _tirer(SW_ENTETES, SW_CORPS)
    assert out["setup"] is True and out["job_id"] is None
    assert getattr(out, "statut_http") == 200
    assert porte["enfile"] is None
    assert porte["livraisons"] == [("setup_ping", None)]


def test_la_fenetre_ne_s_ouvre_JAMAIS_par_l_id_numerique(porte):
    porte["t"].update(hook_auth="standard_webhooks", secret=None, installation=True)
    with pytest.raises(runner_hook.HookRefus) as e:
        _tirer(SW_ENTETES, SW_CORPS, par_adresse_privee=False)
    assert e.value.statut == 404 and porte["livraisons"] == []


def test_hors_fenetre_l_agent_sans_secret_refuse_tout(porte):
    porte["t"].update(hook_auth="standard_webhooks", secret=None, installation=False)
    with pytest.raises(runner_hook.HookRefus):
        _tirer(SW_ENTETES, SW_CORPS)
    assert porte["enfile"] is None


def test_un_secret_COLLE_ferme_la_fenetre_et_la_signature_decide(porte):
    """Fenêtre encore ouverte en base mais secret collé : seule la signature ouvre
    (la garde SQL exige `hook_signing_secret_enc IS NULL`)."""
    porte["t"].update(hook_auth="stripe", secret=ST_SECRET, installation=True)
    with pytest.raises(runner_hook.HookRefus):
        _tirer({"stripe-signature": "t=1,v1=00"}, ST_CORPS)
    assert porte["enfile"] is None


# ── 5. la POSE (`PUT …/hook-auth`) ─────────────────────────────────────────────

def _ctx():
    return ResolvedCtx(sub="jane-example", org_id=ORG)


def _auth(**kw):
    return asyncio.run(RT._hook_auth(_ctx(), RT.HookAuthInput(trigger_id=5, **kw)))


@pytest.fixture
def base(monkeypatch):
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", "4" * 64)
    monkeypatch.setattr("oto_mcp.db.connector_settings.get_connector_setting",
                        lambda portee, ident, fournisseur, cle: None)
    monkeypatch.setattr(RT.db, "comptage_livraisons",
                        lambda t, o: {"recues_24h": 0, "refusees_24h": 0, "derniere": None})
    monkeypatch.setattr(RT.db, "file_du_declencheur", lambda t, o: {"pending": 0, "held": 0})
    monkeypatch.setattr(RT.db, "derniers_travaux", lambda org, ids: {int(i): {} for i in ids})
    monkeypatch.setattr(RT.db, "comptage_perime",
                        lambda o, t: {"expired_count": 0, "expired_since": None,
                                      "expired_last": None})
    ligne = {"id": 5, "org_id": ORG, "sub": "jane-example", "kind": "webhook",
             "procedure": "veille", "tools": ["a"], "enabled": True,
             "payload_mode": "ignore", "payload_fields": None,
             "model": "claude-sonnet-5", "hook_auth": "bearer",
             "signing_secret_set": False, "hook_slug": None, "max_per_day": 20,
             "hook_auth_config": None}
    etat = {"ligne": ligne, "hash": "h0", "enc": None}

    def _poser_auth(tid, org, mode, secret_enc=None, effacer_le_secret=False):
        ligne["hook_auth"] = mode
        if effacer_le_secret:
            etat["enc"] = None
        elif secret_enc is not None:
            etat["enc"] = secret_enc
        ligne["signing_secret_set"] = etat["enc"] is not None
        return True

    monkeypatch.setattr(RT.db, "get_trigger", lambda t, o: dict(ligne))
    monkeypatch.setattr(RT.db, "poser_auth_de_hook", _poser_auth)
    monkeypatch.setattr(RT.db, "poser_secret_de_hook",
                        lambda t, o, h: etat.update(hash=h) or True)
    monkeypatch.setattr(RT.db, "poser_adresse_de_hook",
                        lambda t, o, slug: ligne.update(hook_slug=slug) or True)
    monkeypatch.setattr(RT.db, "poser_config_de_hook",
                        lambda t, o, c: ligne.update(hook_auth_config=c) or True)
    return etat


def test_pose_hmac_SANS_parametres_est_refusee(base):
    with pytest.raises(AuthzDenied) as e:
        _auth(hook_auth="hmac", signing_secret="s3cret")
    assert e.value.code == "missing_hook_auth_params"


def test_pose_hmac_parametres_INVALIDES_refuses_en_le_disant(base):
    with pytest.raises(AuthzDenied) as e:
        _auth(hook_auth="hmac", signing_secret="s3cret",
              hook_auth_params={"header": "x-sig", "algorithm": "md5"})
    assert e.value.code == "invalid_hook_auth_params" and "algorithm" in e.value.message


def test_pose_hmac_stocke_les_parametres_et_CHIFFRE_le_secret(base):
    out = _auth(hook_auth="hmac", signing_secret="s3cret",
                hook_auth_params={"header": "X-Sig", "timestamp_header": "X-Ts",
                                  "signed": "timestamp.body"})
    t = out["trigger"]
    assert t["hook_auth"] == "hmac" and t["signing_secret_set"] is True
    assert t["hook_auth_params"] == {"header": "x-sig", "signed": "timestamp.body",
                                     "timestamp_header": "x-ts"}
    assert "s3cret" not in repr(out) and "hook_auth_config" not in t
    assert base["enc"] and "s3cret" not in base["enc"]
    assert base["hash"] is None  # le porteur est effacé


def test_pose_d_un_PRESET_refuse_des_parametres(base):
    with pytest.raises(AuthzDenied) as e:
        _auth(hook_auth="github", signing_secret="s", hook_auth_params={"header": "x"})
    assert e.value.code == "hook_auth_params_not_accepted"


def test_github_sans_horodatage_EXIGE_un_plafond(base):
    base["ligne"]["max_per_day"] = None
    with pytest.raises(AuthzDenied) as e:
        _auth(hook_auth="github", signing_secret="s")
    assert e.value.code == "daily_cap_required"
    # Stripe signe un horodatage : pas exigé.
    assert _auth(hook_auth="stripe", signing_secret="whsec_x")["trigger"]["hook_auth"] \
        == "stripe"


def test_hmac_decrit_SANS_horodatage_exige_un_plafond_AVEC_non(base):
    base["ligne"]["max_per_day"] = None
    with pytest.raises(AuthzDenied):
        _auth(hook_auth="hmac", signing_secret="s", hook_auth_params={"header": "x-sig"})
    _auth(hook_auth="hmac", signing_secret="s",
          hook_auth_params={"header": "x-sig", "timestamp_header": "x-ts",
                            "signed": "timestamp.body"})


def test_la_FENETRE_permet_d_entrer_en_signature_sans_secret(base):
    """Le parcours d'une source qui teste AVANT de montrer son secret : mode posé,
    fenêtre ouverte, adresse privée émise ; puis le secret collé FERME la fenêtre."""
    out = _auth(hook_auth="standard_webhooks", setup_window_minutes=15)
    t = out["trigger"]
    assert t["hook_auth"] == "standard_webhooks" and t["signing_secret_set"] is False
    assert t["setup_window_until"] and t["private_address"] is True
    assert "/api/hooks/h_" in t["hook_url"]
    out = _auth(hook_auth="standard_webhooks", signing_secret=SW_SECRET)
    assert out["trigger"]["signing_secret_set"] is True
    assert out["trigger"]["setup_window_until"] is None


def test_sans_fenetre_le_secret_reste_EXIGE(base):
    with pytest.raises(AuthzDenied) as e:
        _auth(hook_auth="standard_webhooks")
    assert e.value.code == "missing_signing_secret"


def test_la_fenetre_est_refusee_hors_des_secrets_de_la_source(base):
    with pytest.raises(AuthzDenied) as e:
        _auth(hook_auth="static_header", setup_window_minutes=10)
    assert e.value.code == "setup_window_not_applicable"
    with pytest.raises(AuthzDenied) as e:
        _auth(hook_auth="github", signing_secret="s", setup_window_minutes=10)
    assert e.value.code == "setup_window_with_secret"
    with pytest.raises(Exception):
        _auth(hook_auth="github", setup_window_minutes=61)


def test_static_header_EMET_un_porteur_neuf_et_garde_son_en_tete(base):
    out = _auth(hook_auth="static_header", hook_auth_params={"header": "X-Api-Key"})
    assert out["hook_secret"].startswith("otoh_")
    assert base["hash"] == runner_hook.hacher(out["hook_secret"])
    assert out["trigger"]["hook_auth_params"] == {"header": "x-api-key"}
    with pytest.raises(AuthzDenied) as e:
        _auth(hook_auth="static_header", hook_auth_params={"header": "Authorization"})
    assert e.value.code == "invalid_hook_auth_params"


def test_query_token_EXIGE_un_plafond_et_refuse_un_secret_colle(base):
    base["ligne"]["max_per_day"] = None
    with pytest.raises(AuthzDenied) as e:
        _auth(hook_auth="query_token")
    assert e.value.code == "daily_cap_required"
    base["ligne"]["max_per_day"] = 10
    with pytest.raises(AuthzDenied) as e:
        _auth(hook_auth="query_token", signing_secret="choisi_par_moi")
    assert e.value.code == "not_signature_mode"
    assert _auth(hook_auth="query_token")["hook_secret"].startswith("otoh_")


def test_ouvrir_une_fenetre_EFFACE_un_secret_deja_pose(base):
    """Un agent `minari` débranché passe en `stripe` avec une fenêtre : le secret de
    Minari ne doit ni fermer la fenêtre ni servir à vérifier Stripe."""
    _auth(hook_auth="stripe", signing_secret="whsec_ancien")
    assert base["enc"]
    out = _auth(hook_auth="stripe", setup_window_minutes=5)
    assert base["enc"] is None and out["trigger"]["signing_secret_set"] is False
    assert out["trigger"]["setup_window_until"]
