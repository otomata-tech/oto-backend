"""Les identifiants d'une adresse de carte : aucune lecture ne les rend, une repose les
garde, seule une personne en pose. Coffre en mémoire, aucun réseau."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from oto_mcp import credentials_store as cs, egress, garde_admin, geste, providers
from oto_mcp.capabilities import _session_exigee, me_credentials, tenant_keys
from oto_mcp.capabilities._types import AuthzDenied
from oto_mcp.capabilities.connectors import api_apps as apps_cap, api_operations
from oto_mcp.capabilities.groups import secrets as groupe
from oto_mcp.capabilities.orgs import secrets as org
from oto_mcp.connectors import adresse_de_carte as adresse, api_apps

MOT = "mot-de-test"
CARTE = f"https://compte:{MOT}@carte.example/v1"
LUE = "https://***@carte.example/v1"
CTX = SimpleNamespace(sub="u-1", org_id=7, group_id=3)


@pytest.fixture
def requete():
    """`requete(nature, source)` : qui présente la requête en cours."""
    jetons = []

    def poser(nature, source):
        jetons.append((garde_admin._PORTEUR_REST, garde_admin.poser(
            garde_admin.Porteur(nature, "u-1"))))
        jetons.append((geste._GESTE, geste.poser(source, "u-1")))
    yield poser
    for var, jeton in reversed(jetons):
        var.reset(jeton)


@pytest.fixture
def personne(requete):
    requete(garde_admin.SESSION, geste.CONSOLE)


@pytest.fixture
def coffre(monkeypatch):
    """La carte en place (`lignes`) et ce que chaque pose écrit (`ecrits`)."""
    etat = SimpleNamespace(lignes={}, ecrits=[])

    def lire(etype, eid, connector, account="", **k):
        champs = etat.lignes.get(connector)
        return champs and {"secret": cs.pack_secret(connector, champs), "meta": {},
                           "set_at": None, "set_by": "u-1"}
    monkeypatch.setattr(cs, "get_credential_with_meta", lire)
    monkeypatch.setattr(cs, "guard_account_write", lambda *a, **k: None)

    def ecrire(*a, **k):
        secret = next(v for v in a[2:] if isinstance(v, str) and v.startswith("{"))
        etat.ecrits.append(secret)
    for cible, nom in ((cs, "set_credential"), (org.org_store, "set_org_secret"),
                       (groupe.group_store, "set_group_secret"),
                       (tenant_keys.tenant_vault, "set_tenant_secret")):
        monkeypatch.setattr(cible, nom, ecrire)
    monkeypatch.setattr(org.org_store, "get_org", lambda i: {"id": i})
    monkeypatch.setattr(tenant_keys, "_known", lambda slug: slug)
    monkeypatch.setattr(tenant_keys.tenancy, "primary_slug", lambda: "autre")
    monkeypatch.setattr(api_apps.store, "vivante", lambda *a: None)
    monkeypatch.setattr(me_credentials.db, "upsert_user", lambda *a, **k: None)
    monkeypatch.setattr(me_credentials.access, "current_org", lambda sub: 7)
    monkeypatch.setattr(me_credentials.access, "current_group", lambda sub: 3)
    monkeypatch.setattr(me_credentials.roles, "is_org_admin", lambda *a: True)
    monkeypatch.setattr(me_credentials.roles, "can_admin_group", lambda *a: True)
    from oto_mcp.connectors import cle_perso
    monkeypatch.setattr(cle_perso, "interdite", lambda *a: False)
    return etat


def _poser_membre(connector, champs):
    inp = me_credentials.CredentialSetInput(provider=connector, fields=champs)
    return me_credentials._set_ecrire(CTX, inp, me_credentials._set_preparer(CTX, inp), False)


POSES = {
    "membre": _poser_membre,
    "equipe": lambda c, f: groupe._set_secret(
        CTX, groupe.SetGroupSecretInput(group_id=3, provider=c, fields=f)),
    "org": lambda c, f: org._set_secret(CTX, org.SetSecretInput(org_id=7, provider=c, fields=f)),
    "tenant": lambda c, f: tenant_keys._set_key(
        CTX, tenant_keys.TenantKeySetInput(slug="s", provider=c, fields=f)),
}
N8N = {"api_key": "K", "base_url": CARTE}


def _dit(e):
    return str(e.value) + str(vars(e.value))


def _ecrit(coffre, connector="n8n"):
    return cs.unpack_secret(connector, coffre.ecrits[-1])["base_url"]


# ── la lecture ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("scope", ["member", "group", "org"])
@pytest.mark.parametrize("connector,champs", [
    ("n8n", N8N), ("api", {"base_url": CARTE, "auth_mode": "none"}),
    ("make", {"api_key": "K", "base_url": CARTE})])
def test_la_lecture_d_une_carte_ne_les_rend_a_personne(coffre, scope, connector, champs):
    coffre.lignes[connector] = champs
    out = me_credentials._get(CTX, me_credentials.CredentialGetInput(
        provider=connector, scope=scope))
    assert out["base_url"] == LUE and MOT not in str(out) and "compte:" not in str(out)


def test_l_export_d_une_definition_ne_les_rend_pas(coffre):
    coffre.lignes["api"] = {"base_url": CARTE, "token_url": CARTE, "auth_mode": "oauth2"}
    carte = api_operations._card(("org", "7", ""))
    assert carte["base_url"] == carte["token_url"] == "https://carte.example/v1"
    assert "***" not in str(carte)


APP = {"id": 1, "connection": {"token_url": CARTE, "auth_mode": "oauth2"}}


def test_l_export_d_un_perimetre_ne_les_porte_pas(tmp_path):
    import io
    import json

    from oto_mcp.export_perimetre import extraction, purge_remise
    lignes = {"api_apps": APP, "connector_credentials": {"meta": {"base_url": CARTE}},
              "docs": {"body_md": CARTE}}
    lu = SimpleNamespace(
        schema=SimpleNamespace(sequences={}, colonnes={"api_apps": ("updated_at",)}),
        classement={t: SimpleNamespace(hors_base=(), classe="p", secrets=()) for t in lignes},
        pred=lambda t: "true", params={}, ordre=list(lignes), ecrites=["api_apps"],
        lignes=lambda conn, t: [json.dumps(lignes[t])])
    f = io.StringIO()
    extraction._ecrire(None, f, lu, None, "https://objets.example")
    ecrites = {x["t"]: x["l"] for x in map(json.loads, f.getvalue().splitlines())}
    nue = "https://carte.example/v1"
    assert ecrites["api_apps"] == {"id": 1, "connection": {"token_url": nue,
                                                           "auth_mode": "oauth2"}}
    assert ecrites["connector_credentials"] == {"meta": {"base_url": nue}}
    assert ecrites["docs"] == lignes["docs"]                     # un contenu ne change pas

    conn = SimpleNamespace(execute=lambda *a: [{"l": json.dumps(APP)}])
    assert purge_remise.tardives(conn, lu, "2026-01-01", str(tmp_path)) == {"api_apps": 1}
    remis = (tmp_path / "api_apps.jsonl").read_text()
    assert nue in remis and MOT not in remis and "***" not in remis


@pytest.mark.parametrize("avec_cles", [False, True])
def test_une_application_ne_les_rend_ni_au_membre_ni_a_l_admin(monkeypatch, avec_cles):
    monkeypatch.setattr(api_apps.store, "cles_liees", lambda i: [])
    monkeypatch.setattr(api_apps, "resume", lambda app, access: {})
    monkeypatch.setattr(api_apps, "definition", lambda app: {})
    app = {"id": 1, "account": "Paie", "connection": {"token_url": CARTE}}
    assert api_apps.apercu(app, avec_cles=avec_cles)["connection"] == {"token_url": LUE}
    assert app["connection"]["token_url"] == CARTE      # ce que l'appel lit ne change pas


def test_une_ligne_listee_ne_les_rend_pas():
    assert cs._meta_lue({"base_url": CARTE, "label": "a@b"}) == {"base_url": LUE,
                                                                  "label": "a@b"}
    assert cs._meta_lue({"scopes": ["x"]}) == {"scopes": ["x"]}
    assert providers.org_secret_meta("pont-inconnu", CARTE)[1] == "base_url_not_allowed"


@pytest.mark.parametrize("valeur,lue", [
    (CARTE, LUE), ("https://compte@h.example", "https://***@h.example"),
    ("https://a:b/c@h.example/x", "https://***@h.example/x"),
    ("a:b@h.example", "***@h.example"), ("HTTPS://a:b@c@h.example", "HTTPS://***@h.example"),
    ("https://h.example/@page", "https://h.example/@page"),
    ("https://h.example:8443/@page", "https://h.example:8443/@page"),
    ("https://[::1]/@page", "https://[::1]/@page"), ("", "")])
def test_masquer(valeur, lue):
    assert adresse.masquer(valeur) == lue


@pytest.mark.parametrize("url", [CARTE, CARTE.replace("https", "ftp"), CARTE + "\t",
                                 f"https://compte:{MOT}@", f"https://compte:{MOT}/x@carte.example",
                                 f"https://a@b:{MOT}@carte.example"])
@pytest.mark.parametrize("mode", ["none", "bearer", "session", "oauth2"])
def test_une_erreur_de_configuration_ne_les_cite_pas(url, mode, monkeypatch, caplog):
    from oto_mcp.tools import api
    monkeypatch.setattr(egress, "resolved_addresses", lambda h, p: {"10.0.0.8"})
    champs = {"base_url": url, "auth_mode": mode, "token_url": url, "api_key": "K",
              "username": "a", "password": "b"}
    with caplog.at_level("DEBUG"), pytest.raises(egress.EgressRefused) as e:
        api.client_for(champs, None)
    assert MOT not in str(e.value) and MOT not in caplog.text


def test_le_journal_ne_les_ecrit_pas():
    from oto_mcp import journal_secrets
    for texte in (f"echec sur {CARTE}", f"{{'url': '{CARTE}'}}"):
        assert MOT not in journal_secrets.masquer_urls(texte)
    assert MOT not in str(journal_secrets.masquer_urls_des_valeurs({"a": [{"b": CARTE}]}))


def test_un_champ_qui_n_est_pas_une_adresse_est_rendu_tel_quel():
    champs = {"username": "a:b@h.example", "base_url": CARTE, "label": "x@y"}
    assert adresse.masquer_champs("api", champs) == {**champs, "base_url": LUE}
    assert adresse.masquer_champs("api", {"label": CARTE}) == {"label": LUE}
    # Un champ secret n'est rendu par aucune lecture : il se pose tel quel, sans règle.
    assert not adresse.a_reprendre("api", {"token": CARTE})


# ── la repose ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("palier", POSES)
@pytest.mark.parametrize("envoi,ecrit", [
    ({"base_url": LUE}, CARTE),
    ({"base_url": LUE, "api_key": "K2"}, CARTE),
    ({"api_key": "K2"}, CARTE),
    ({"base_url": "https://***@carte.example/v2"}, CARTE.replace("v1", "v2")),
    ({"base_url": "https://carte.example/v1"}, "https://carte.example/v1"),
])
def test_une_repose_les_garde_a_moins_de_les_retirer(coffre, personne, palier, envoi, ecrit):
    coffre.lignes["n8n"] = N8N
    out = POSES[palier]("n8n", envoi)
    assert _ecrit(coffre) == ecrit
    assert MOT not in str(out)


@pytest.mark.parametrize("palier", POSES)
@pytest.mark.parametrize("url", [
    "https://***@autre.example/v1", "http://***@carte.example/v1",
    "https://***@carte.example:8443/v1", "https://compte:***@carte.example/v1",
    "https://***:x@carte.example/v1", "https://%2A%2A%2A@carte.example/v1",
    "https://***@***@carte.example/v1"])
def test_ils_ne_suivent_pas_l_adresse_vers_une_autre_origine(coffre, personne, palier, url):
    coffre.lignes["n8n"] = N8N
    with pytest.raises(AuthzDenied) as e:
        POSES[palier]("n8n", {"base_url": url})
    assert e.value.code == "invalid_field_value" and MOT not in _dit(e)
    assert coffre.ecrits == []


@pytest.mark.parametrize("palier", POSES)
def test_une_autre_origine_sans_masque_les_efface(coffre, personne, palier):
    coffre.lignes["n8n"] = N8N
    for url in ("http://carte.example/v1", "https://carte.example:8443/v1"):
        POSES[palier]("n8n", {"base_url": url, "api_key": "K2"})
        assert _ecrit(coffre) == url


def test_un_autre_schema_sur_le_meme_port_est_une_autre_origine(coffre, personne):
    coffre.lignes["n8n"] = {**N8N, "base_url": CARTE.replace("carte.example", "carte.example:8443")}
    with pytest.raises(AuthzDenied):
        POSES["org"]("n8n", {"base_url": "http://***@carte.example:8443/v1"})
    assert coffre.ecrits == []
    POSES["org"]("n8n", {"base_url": "http://carte.example:8443/v1", "api_key": "K2"})
    assert _ecrit(coffre) == "http://carte.example:8443/v1"


def test_token_url_ne_reprend_que_les_siens(coffre, personne):
    carte = {"auth_mode": "oauth2", "base_url": "https://carte.example/v1",
             "token_url": CARTE, "client_id": "i", "client_secret": "s"}
    coffre.lignes["api"] = carte
    POSES["org"]("api", {"token_url": LUE})
    assert cs.unpack_secret("api", coffre.ecrits.pop())["token_url"] == CARTE
    for avant, envoi in ((carte, {"base_url": LUE}),
                         ({**carte, "base_url": CARTE, "token_url": "https://carte.example/v1"},
                          {"token_url": LUE})):
        coffre.lignes["api"] = avant
        with pytest.raises(AuthzDenied):
            POSES["org"]("api", envoi)
    assert coffre.ecrits == []


@pytest.mark.parametrize("url", ["https://***@carte.example", "https://compte:***@carte.example",
                                 "https://%2A%2A%2A@carte.example"])
def test_le_masque_ne_part_jamais_vers_le_service(url, monkeypatch):
    from oto_mcp.tools import n8n
    monkeypatch.setattr(egress, "check_url", lambda *a, **k: pytest.fail("adresse lue"))
    with pytest.raises(egress.EgressRefused, match="saisir à nouveau"):
        n8n._guarded("K", url, egress.AUCUN)


def test_le_masque_ne_s_enregistre_jamais(coffre, personne):
    coffre.lignes["n8n"] = {"api_key": "K", "base_url": "https://carte.example/v1"}
    with pytest.raises(AuthzDenied):
        POSES["membre"]("n8n", {"base_url": LUE, "api_key": "K"})


def test_une_application_reposee_les_garde(personne):
    conn = {"base_url": "https://carte.example", "auth_mode": "oauth2",
            "token_url": f"https://compte:{MOT}@jetons.example/token"}
    monkey = pytest.MonkeyPatch()
    monkey.setattr(egress, "resolved_addresses", lambda h, p: {"93.184.216.34"})
    try:
        assert api_apps.valider_connexion(
            {**conn, "token_url": "https://***@jetons.example/token"}, base=conn,
            titulaire=egress.AUCUN) == conn
        with pytest.raises(api_apps.AppRefused) as e:
            api_apps.valider_connexion({"token_url": "https://***@autre.example/token"},
                                       base=conn, titulaire=egress.AUCUN)
        assert MOT not in str(e.value)
        with pytest.raises(api_apps.AppRefused) as e:       # jamais sur l'API elle-même
            api_apps.valider_connexion({"base_url": CARTE, "auth_mode": "none"},
                                       titulaire=egress.AUCUN)
        assert MOT not in str(e.value)
    finally:
        monkey.undo()


@pytest.mark.parametrize("envoi", ["https://***@jetons.example/token",
                                   f"https://compte:{MOT}@jetons.example/token"])
def test_la_cle_d_une_application_accepte_l_adresse_lue(monkeypatch, envoi):
    jetons = f"https://compte:{MOT}@jetons.example/token"
    monkeypatch.setattr(api_apps, "org_de", lambda *a: 7)
    monkeypatch.setattr(api_apps, "_label", lambda app: "Paie")
    monkeypatch.setattr(api_apps.store, "vivante", lambda *a: {
        "id": 1, "account": "Paie", "connection": {"token_url": jetons}})
    monkeypatch.setattr(api_apps.store, "ligne", lambda *a: None)
    _, champs, _ = api_apps.completer_la_pose("org", "7", "api", "Paie", None,
                                              {"token_url": envoi})
    assert champs["token_url"] == "https://jetons.example/token"
    # Ce qui part vient de l'application : ses identifiants y sont.
    monkeypatch.setattr(api_apps.store, "lien", lambda *a: 1)
    monkeypatch.setattr(api_apps.store, "get", lambda i: {
        "id": 1, "account": "Paie", "org_id": 7, "archived_at": None,
        "connection": {"token_url": jetons}})
    rc = SimpleNamespace(entity_type="org", entity_id="7", account="Paie", fields=champs)
    assert api_apps.servie(rc).fields["token_url"] == jetons
    with pytest.raises(api_apps.AppRefused) as e:
        api_apps.completer_la_pose("org", "7", "api", "Paie", None,
                                   {"token_url": "https://autre.example/token"})
    assert "https://***@jetons.example" in str(e.value) and MOT not in str(e.value)


# ── qui en pose ──────────────────────────────────────────────────────────────

PAS_UNE_PERSONNE = [
    (garde_admin.JETON, geste.API), (garde_admin.DELEGATION, geste.API),
    (garde_admin.MACHINE, geste.SYSTEM), (garde_admin.MACHINE, geste.CONSOLE),
    (garde_admin.SESSION, geste.AGENT)]          # l'agent sous la connexion de la personne


@pytest.mark.parametrize("palier", POSES)
def test_une_personne_en_session_en_pose(coffre, personne, palier):
    POSES[palier]("n8n", N8N)
    assert _ecrit(coffre) == CARTE


@pytest.mark.parametrize("palier", ["membre", "equipe", "org"])
@pytest.mark.parametrize("nature,source", PAS_UNE_PERSONNE)
def test_un_agent_n_en_pose_ni_n_en_change(coffre, requete, palier, nature, source):
    requete(nature, source)
    autres = CARTE.replace(MOT, "autre-mot")
    for en_place in (None, N8N):
        coffre.lignes["n8n"] = en_place
        with pytest.raises(AuthzDenied) as e:
            POSES[palier]("n8n", {"api_key": "K", "base_url": autres})
        assert "autre-mot" not in _dit(e)
    assert coffre.ecrits == []
    for envoi in ({"api_key": "K2"}, {"api_key": "K2", "base_url": CARTE},
                  {"api_key": "K2", "base_url": LUE}):       # rien de neuf dans l'adresse
        POSES[palier]("n8n", envoi)
        assert _ecrit(coffre) == CARTE


def test_hors_requete_rien_n_en_pose(coffre):
    with pytest.raises(cs.CredentialFieldsInvalid):
        cs.merge_with_existing("org", "7", "n8n", "", N8N)


def test_un_jeton_ne_les_change_pas_sur_une_application(requete):
    requete(garde_admin.JETON, geste.API)
    with pytest.raises(api_apps.AppRefused) as e:
        api_apps.valider_connexion(
            {"base_url": "https://carte.example", "auth_mode": "oauth2", "token_url": CARTE},
            titulaire=egress.AUCUN)
    assert MOT not in str(e.value)


def test_aucune_pose_de_carte_n_a_de_face_mcp():
    from oto_mcp.capabilities.registry import CAPABILITIES
    poses = {"me.credential.set", "org.secret.set", "group.secret.set",
             "custom_api.apps.create", "custom_api.apps.update"}
    vues = {c.key: c.mcp for c in CAPABILITIES if c.key in poses}
    assert set(vues) == poses and not any(vues.values())
    assert _session_exigee and apps_cap


# ── ce que la pose dit ───────────────────────────────────────────────────────

@pytest.mark.parametrize("palier", POSES)
def test_la_pose_dit_qu_ils_ne_servent_pas_en_mode_basic(coffre, personne, palier):
    basic = {"base_url": CARTE, "auth_mode": "basic", "username": "a", "password": "b"}
    assert "not used in `basic` mode" in POSES[palier]("api", basic)["notice"]
    assert _ecrit(coffre, "api") == CARTE
    assert "notice" not in POSES[palier]("api", {**basic, "base_url": "https://carte.example"})
    assert "notice" not in POSES[palier]("api", {"base_url": CARTE, "auth_mode": "none"})
