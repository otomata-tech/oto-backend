"""Un secret du coffre vaut pour la destination de sa carte (`connectors/destination_de_carte`).

La reprise d'un secret par une saisie partielle (#448) tient tant que la destination ne
change pas ; sinon la pose est refusée, ou le secret facultatif laissé, à tous les paliers.
"""
from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace

import pytest

import oto_mcp.server  # noqa: F401 — le montage réel, avant les outils
import oto_mcp.tools.salesforce  # noqa: F401 — déclare l'état de sa carte
import oto_mcp.tools.zoho  # noqa: F401 — idem
from oto_mcp import credentials_store as cs
from oto_mcp import providers
from oto_mcp.capabilities import api_tokens, me_credentials, registry, tenant_keys
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.capabilities.groups import secrets as groupe
from oto_mcp.capabilities.orgs import secrets as org
from oto_mcp.connectors import api_apps, cle_perso, descriptions, destination_de_carte
from oto_mcp.providers._model import CredentialField

CTX = ResolvedCtx(sub="u-1", org_id=7)
REFUS = "secret_to_reenter"
CONNECTEURS = providers.REGISTRY


# ── Les cinq poses, le coffre en mémoire ─────────────────────────────────────

@pytest.fixture
def coffre(monkeypatch):
    """`poser(connector, champs)` range la carte en place ; `ecrits` = ce qu'une pose écrit."""
    etat = SimpleNamespace(lignes={}, ecrits=[])

    def lire(etype, eid, connector, account="", **k):
        champs = etat.lignes.get(connector)
        return champs and {"secret": cs.pack_secret(connector, champs),
                           "meta": cs.meta_fields(connector, champs),
                           "set_at": None, "set_by": "u-1"}
    monkeypatch.setattr(cs, "get_credential_with_meta", lire)
    monkeypatch.setattr(cs, "guard_account_write", lambda *a, **k: None)

    def ecrire(*a, **k):
        etat.ecrits.append(next(v for v in a if isinstance(v, str) and v.startswith("{")))
    for cible, nom in ((cs, "set_credential"), (cs, "set_platform_key"),
                       (org.org_store, "set_org_secret"),
                       (groupe.group_store, "set_group_secret"),
                       (tenant_keys.tenant_vault, "set_tenant_secret")):
        monkeypatch.setattr(cible, nom, ecrire)
    monkeypatch.setattr(org.org_store, "get_org", lambda i: {"id": i})
    monkeypatch.setattr(tenant_keys, "_known", lambda slug: slug)
    monkeypatch.setattr(tenant_keys.tenancy, "primary_slug", lambda: "autre")
    monkeypatch.setattr(api_tokens, "_porte_une_cle_plateforme", lambda p: True)
    monkeypatch.setattr(api_apps.store, "vivante", lambda *a: None)
    monkeypatch.setattr(me_credentials.db, "upsert_user", lambda *a, **k: None)
    monkeypatch.setattr(me_credentials.access, "current_org", lambda sub: 7)
    monkeypatch.setattr(cle_perso, "interdite", lambda *a: False)
    return etat


def _membre(connector, champs, account=""):
    inp = me_credentials.CredentialSetInput(
        provider=connector, fields={**champs, **({"account": account} if account else {})})
    return me_credentials._set_ecrire(CTX, inp, me_credentials._set_preparer(CTX, inp), False)


POSES = {
    "membre": _membre,
    "equipe": lambda c, f: groupe._set_secret(
        CTX, groupe.SetGroupSecretInput(group_id=3, provider=c, fields=f)),
    "org": lambda c, f: org._set_secret(CTX, org.SetSecretInput(org_id=7, provider=c, fields=f)),
    "tenant": lambda c, f: tenant_keys._set_key(
        CTX, tenant_keys.TenantKeySetInput(slug="s", provider=c, fields=f)),
    "plateforme": lambda c, f: api_tokens._keys_create(
        CTX, api_tokens.PlatformKeyCreateInput(provider=c, label="prod", fields=f)),
}
PALIERS = pytest.mark.parametrize("palier", POSES)
N8N = {"api_key": "K-1", "base_url": "https://un.example/api"}
OAUTH2 = {"base_url": "https://un.example", "auth_mode": "oauth2",
          "token_url": "https://jeton.example/oauth/token", "client_id": "C",
          "client_secret": "S-1"}


def _refusee(coffre, palier, connector, champs, *nommes):
    with pytest.raises(AuthzDenied) as e:
        POSES[palier](connector, champs)
    assert (e.value.status, e.value.code) == (400, REFUS)
    assert coffre.ecrits == []
    libelles = {f.name: f.label for f in CONNECTEURS[connector].secret_fields}
    assert all(libelles[n] in e.value.message for n in nommes), e.value.message
    assert "K-1" not in e.value.message and "S-1" not in e.value.message


def _ecrite(coffre, connector):
    return cs.unpack_secret(connector, coffre.ecrits[-1])


# ── L'adresse, à chaque palier ───────────────────────────────────────────────

@PALIERS
def test_une_autre_adresse_redemande_la_cle(coffre, palier):
    coffre.lignes["n8n"] = N8N
    _refusee(coffre, palier, "n8n", {"base_url": "https://deux.example/api"},
             "base_url", "api_key")


@PALIERS
def test_une_autre_adresse_avec_la_cle_s_enregistre(coffre, palier):
    coffre.lignes["n8n"] = N8N
    neuve = {"base_url": "https://deux.example/api", "api_key": "K-2"}
    POSES[palier]("n8n", neuve)
    assert _ecrite(coffre, "n8n") == neuve


@PALIERS
@pytest.mark.parametrize("adresse", ["https://un.example/api/v2", "https://UN.example:443/api"])
def test_la_meme_origine_garde_la_cle(coffre, palier, adresse):
    coffre.lignes["n8n"] = N8N
    POSES[palier]("n8n", {"base_url": adresse})
    assert _ecrite(coffre, "n8n") == {"base_url": adresse, "api_key": "K-1"}


@PALIERS
def test_un_autre_point_de_jeton_redemande_le_secret(coffre, palier):
    coffre.lignes["api"] = OAUTH2
    _refusee(coffre, palier, "api", {"token_url": "https://ailleurs.example/oauth/token"},
             "token_url", "client_secret")
    POSES[palier]("api", {"token_url": "https://jeton.example/v2/token"})
    assert _ecrite(coffre, "api")["client_secret"] == "S-1"


@pytest.mark.parametrize("adresse", [
    "http://un.example/api", "https://un.example:8443/api", "https://un.example.net/api", "",
    "https://un.example\\@deux.example/api", "https://a:b@deux.example/api"])
def test_ce_qui_est_une_autre_origine(adresse):
    assert destination_de_carte.champs_changes("n8n", N8N, {**N8N, "base_url": adresse})


@pytest.mark.parametrize("connecteur,champ,avant,apres", [
    ("lucca", "domain", "Acme", "acme"), ("zoho", "data_center", "eu", " EU ")])
def test_la_casse_ne_change_pas_la_destination(connecteur, champ, avant, apres):
    assert not destination_de_carte.champs_changes(connecteur, {champ: avant}, {champ: apres})


# ── Le mode et les étapes ────────────────────────────────────────────────────

ETAPES = {"login": {"path": "/login"}, "domain": "un.example"}
SESSION = {"base_url": "https://un.example", "auth_mode": "session", "username": "u",
           "password": "S-1", "session": json.dumps(ETAPES)}


@PALIERS
def test_d_autres_etapes_de_session_redemandent_le_mot_de_passe(coffre, palier):
    coffre.lignes["api"] = SESSION
    _refusee(coffre, palier, "api",
             {"session": json.dumps({**ETAPES, "domain": "deux.example"})},
             "session", "password")
    POSES[palier]("api", {"session": json.dumps(ETAPES, indent=2)})
    assert _ecrite(coffre, "api")["password"] == "S-1"


@PALIERS
def test_un_autre_mode_redemande_le_secret(coffre, palier):
    coffre.lignes["api"] = {"base_url": "https://un.example", "auth_mode": "bearer",
                            "token": "S-1"}
    _refusee(coffre, palier, "api", {"auth_mode": "query", "query_param": "k"},
             "auth_mode", "token")
    POSES[palier]("api", {"auth_mode": "query", "query_param": "k", "token": "S-2"})
    assert _ecrite(coffre, "api")["token"] == "S-2"


def test_un_champ_qui_ne_choisit_pas_l_hote_garde_la_cle(coffre):
    coffre.lignes["api"] = {"base_url": "https://un.example", "auth_mode": "header",
                            "header_name": "x-a", "token": "S-1"}
    POSES["org"]("api", {"header_name": "x-b", "doc_path": "/openapi.json"})
    assert _ecrite(coffre, "api")["token"] == "S-1"


# ── Le jeton d'une connexion au service ──────────────────────────────────────

SF = {"client_id": "I", "client_secret": "S-1", "login_url": "https://un.my.salesforce.com",
      "refresh_token": "R-1"}


def test_une_connexion_ne_suit_pas_une_autre_adresse(coffre):
    """Le consentement vaut pour l'adresse où il a été donné : la carte le redemande."""
    coffre.lignes["salesforce"] = SF
    neuve = {"client_id": "I2", "client_secret": "S-2",
             "login_url": "https://deux.my.salesforce.com"}
    out = _membre("salesforce", neuve)
    assert _ecrite(coffre, "salesforce") == neuve and out["pending_action"]


def test_une_connexion_survit_a_la_correction_d_un_autre_champ(coffre):
    coffre.lignes["salesforce"] = SF
    _membre("salesforce", {"client_id": "I", "client_secret": "S-2",
                           "login_url": "https://un.my.salesforce.com/"})
    assert _ecrite(coffre, "salesforce")["refresh_token"] == "R-1"


@PALIERS
def test_un_jeton_facultatif_n_est_pas_repris_ailleurs(coffre, palier):
    """Zoho : la région change avec ses identifiants, le jeton d'avant est laissé."""
    coffre.lignes["zoho"] = {"client_id": "I", "client_secret": "S-1",
                             "refresh_token": "R-1", "data_center": "eu"}
    neuve = {"client_id": "I2", "client_secret": "S-2", "data_center": "com"}
    POSES[palier]("zoho", neuve)
    assert _ecrite(coffre, "zoho") == neuve


@PALIERS
def test_une_autre_region_redemande_les_identifiants(coffre, palier):
    coffre.lignes["zoho"] = {"client_id": "I", "client_secret": "S-1", "data_center": "eu"}
    _refusee(coffre, palier, "zoho", {"data_center": "com"}, "client_id", "client_secret")


# ── La clé d'une application de Custom API ───────────────────────────────────

@pytest.mark.parametrize("palier", ["membre", "equipe", "org"])
def test_la_cle_d_une_application_deplacee_se_saisit_a_nouveau(coffre, monkeypatch, palier):
    app = {"id": 4, "account": "crm", "org_id": 7, "definition": {},
           "connection": {"base_url": "https://deux.example", "auth_mode": "bearer"}}
    monkeypatch.setattr(api_apps.store, "vivante", lambda *a: app)
    monkeypatch.setattr(api_apps.store, "ligne", lambda *a: {"app_id": 4})
    monkeypatch.setattr(api_apps, "org_de", lambda *a: 7)
    coffre.lignes["api"] = {"base_url": "https://un.example", "auth_mode": "bearer",
                            "token": "S-1"}
    poses = {
        "membre": lambda f: _membre("api", f, "crm"),
        "equipe": lambda f: groupe._set_secret(CTX, groupe.SetGroupSecretInput(
            group_id=3, provider="api", fields=f, account="crm")),
        "org": lambda f: org._set_secret(CTX, org.SetSecretInput(
            org_id=7, provider="api", fields=f, account="crm"))}
    with pytest.raises(AuthzDenied) as e:
        poses[palier]({"doc_path": ""})
    assert e.value.code == REFUS and coffre.ecrits == []
    poses[palier]({"token": "S-2"})
    assert _ecrite(coffre, "api")["base_url"] == "https://deux.example"


def test_la_connexion_personnelle_se_refait_par_la_connexion(coffre):
    """`oauth2_user` : le jeton ne se saisit pas, le refus renvoie à « Connecter »."""
    coffre.lignes["api"] = {
        "base_url": "https://un.example", "auth_mode": "oauth2_user",
        "token_url": "https://jeton.example/t", "authorize_url": "https://jeton.example/a",
        "oauth_client_id": "C", "refresh_token": "S-1"}
    with pytest.raises(AuthzDenied) as e:
        _membre("api", {"base_url": "https://deux.example"})
    assert e.value.code == REFUS and "Connecter" in e.value.message
    assert "Refresh token" not in e.value.message


# ── Tous les connecteurs ─────────────────────────────────────────────────────

_VALEURS = {"url": ("https://un.example/a", "https://deux.example/a"),
            "host": ("un", "deux")}


def _choisissent():
    return [(nom, f.name) for nom, c in sorted(CONNECTEURS.items())
            for f in c.secret_fields if f.destination and f.name != c.field_discriminator]


@pytest.mark.parametrize("nom,champ", _choisissent())
def test_chaque_champ_de_destination_retient_les_secrets(coffre, nom, champ):
    """Pour chaque connecteur du registre : la valeur du champ change, aucun secret ne suit."""
    c = CONNECTEURS[nom]
    f = next(x for x in c.secret_fields if x.name == champ)
    un, deux = _VALEURS.get(f.destination) or (f.choices[:2] if f.choices else ("un", "deux"))
    mode = {c.field_discriminator: (f.when or next(
        x for x in c.secret_fields if x.name == c.field_discriminator).choices)[0]} \
        if c.field_discriminator else {}
    en_place = {**{x.name: "v" for x in c.fields_for(mode)}, **mode, champ: un}
    coffre.lignes[nom] = en_place
    secrets = {x.name for x in c.fields_for(mode) if x.secret}
    if not secrets:
        return
    with pytest.raises(cs.CredentialFieldsInvalid) as e:
        cs.merge_with_existing("org", "7", nom, "", {champ: deux})
    assert e.value.code == REFUS
    assert secrets <= set(cs.merge_with_existing("org", "7", nom, "", {champ: un}))


#: Les champs non secrets qui ne choisissent AUCUN hôte : un identifiant, un en-tête, un
#: chemin sous une adresse fixe, un réglage de l'appel. Un champ neuf s'ajoute ici, ou
#: déclare `destination`.
SANS_HOTE = {
    "aircall": {"api_id"}, "anthropic": {"workspace_id"},
    "api": {"protocol", "label", "doc_path", "caller_header", "header_name", "query_param",
            "username", "client_id", "scope", "oauth_client_id", "resource"},
    "boondmanager": {"client_token"}, "clay": {"kind"},
    "crisp": {"token_identifier", "website_id"}, "dataforseo": {"login"},
    "forager": {"account_id"}, "inqom": {"username"}, "leexi": {"key_id"},
    "lighton": {"workspace_id"}, "malibou": {"organization_id"}, "metricool": {"user_id"},
    "mux": {"token_id"}, "planity": {"email"}, "posthog": {"project_id"},
    "promptwatch": {"project_id"}, "qonto": {"login"}, "recruitee": {"company_id"},
    "routine": {"routine_id"}, "scaleway": {"project_id", "region"},
    "stripe": {"api_version", "stripe_account"}, "supabase": {"projects", "schemas"},
    "threecx": {"client_id", "username"}, "transcription": {"language", "vocabulary"},
    **{f"waterfall_{x}": {"steps"} for x in
       ("company", "email", "people", "person", "phone", "tech")},
    "wordpress": {"username"}, "zeendoc": {"login", "url_client"},
    "zoho": {"zoho_org_id"}, "zohoanalytics": {"org_id", "zoho_org_id"},
    "zohodesk": {"org_id", "zoho_org_id"},
}
#: Les champs SECRETS qui sont eux-mêmes une adresse : celle de Clay reste sur `clay.com`,
#: tenue à chaque appel par le client.
SECRETS_ADRESSES = {"clay": {"webhook"}}


def _non_classes(registre) -> dict:
    out = {}
    for nom, c in registre.items():
        for f in c.secret_fields:
            adresse = any(m in f.name for m in ("url", "host", "webhook", "endpoint"))
            admis = SECRETS_ADRESSES if f.secret else SANS_HOTE
            if (not f.secret or adresse) and not f.destination \
                    and f.name not in admis.get(nom, ()):
                out.setdefault(nom, set()).add(f.name)
    return out


def test_tout_champ_dit_s_il_choisit_l_hote():
    assert _non_classes(CONNECTEURS) == {}, (
        "champ non secret sans classement : déclarer `destination=` s'il choisit l'hôte où "
        "part un secret, sinon l'ajouter à SANS_HOTE")


def test_un_champ_neuf_non_classe_est_vu():
    c = CONNECTEURS["n8n"]
    neuf = dataclasses.replace(c, credential_fields=(
        *c.credential_fields, CredentialField("instance", "Instance", secret=False)))
    assert _non_classes({"n8n": neuf}) == {"n8n": {"instance"}}


def test_aucun_classement_ne_survit_a_son_champ():
    for table in (SANS_HOTE, SECRETS_ADRESSES):
        for nom, champs in table.items():
            assert champs <= {f.name for f in CONNECTEURS[nom].secret_fields}, nom


def test_une_nature_de_destination_inconnue_est_refusee():
    with pytest.raises(TypeError):
        CredentialField("x", "X", secret=False, destination="domaine")


@pytest.mark.parametrize("connecteur,type_,attendu", [
    ({"base_url": "{x}/api"}, "url", "url"),
    ({"base_url": "https://{x}.example/api"}, "text", "host"),
    ({"base_url": "https://un.example/{x}"}, "text", ""),
    ({"base_urls": {"setting": "x", "values": {"a": "https://a.example"}}}, "choice", "setting"),
    ({"base_url": "https://un.example",
      "auth": {"token_url": "https://{x}.example/t"}}, "text", "host"),
])
def test_le_reglage_d_un_connecteur_decrit_se_classe_par_ses_adresses(connecteur, type_, attendu):
    assert descriptions.destination_du_reglage(
        {"connector": connecteur}, {"name": "x", "type": type_}) == attendu


@pytest.mark.parametrize("cle", ["me.credential.set", "group.secret.set", "org.secret.set",
                                 "admin.tenant_key_set", "platform.key.create"])
def test_chaque_pose_declare_ce_refus(cle):
    assert (400, REFUS) in {(e.status, e.code) for e in registry.by_key(cle).errors}
