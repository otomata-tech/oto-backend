"""Le geste « connecter » est DÉCLARÉ par le connecteur, dérivé partout ailleurs.

Ce que ces tests empêchent de revenir : le dashboard montait le widget de consentement
derrière `['zoho','zohodesk','zohoanalytics'].includes(name)`. Salesforce, qui a pourtant
la même forme côté backend, n'y était pas — donc aucun bouton, et un client ne pouvait
pas terminer sa connexion. La correction n'est pas « ajouter un nom » : c'est que plus
personne n'ait à en connaître.
"""
from __future__ import annotations

import asyncio

import pytest
from fastmcp import FastMCP

from oto_mcp import providers, status_hints
from oto_mcp.connectors import flow as connector_flow
from oto_mcp.tools import register_all

pytestmark = pytest.mark.usefixtures("connecteurs_tous_disponibles")


@pytest.fixture(scope="module", autouse=True)
def _declarations():
    register_all(FastMCP("connector-flow-probe"))
    # ⚠️ Un flux se déclare à l'IMPORT de son module — donc ce banc doit charger
    # EXACTEMENT ce que charge le boot, ni plus ni moins.
    #
    # `register_all` couvre les connecteurs à outils. Les fédérations OAuth, elles,
    # sont importées au boot par `api.routes` en montant leurs routes : on importe
    # donc CE module, pas les leurs. La nuance n'est pas cosmétique — importer un
    # module de complaisance a masqué un vrai défaut le 12/08 : le flux hébergé était
    # déclaré dans un module que RIEN n'importe au boot (import paresseux dans les
    # handlers). Le test le voyait, la production non, et le catalogue de prod ne
    # l'a jamais servi. Un banc qui charge plus que le boot ne garde rien : il
    # certifie une couverture qui n'existe pas.
    from oto_mcp.api import routes as api_routes  # noqa: F401


# --- le contrat du descripteur -------------------------------------------------

def test_les_connecteurs_a_flux_sont_ceux_quon_attend():
    """⚠️ Cette liste est un INVENTAIRE, pas une préférence : elle doit grossir dès
    qu'un geste « connecter » existe quelque part. Trois flux vivaient hors du point
    de passage — des routes REST écrites à la main qui rendaient la bonne forme par
    coïncidence, sans que rien ne l'impose et sans que ce garde-fou les voie (#300).
    """
    assert set(connector_flow.entries()) == {
        "zoho", "zohodesk", "zohoanalytics", "salesforce", "google",
        # zohosign (2026-10-28) : quatrième connecteur Zoho, même flux.
        "zohosign",
        # Split google (2026-09-26) : un flux par service, ses scopes seulement.
        "gmail", "drive", "sheets", "calendar", "tasks", "chat",
        # bigquery (2026-10-02) : septième service, même flux.
        "bigquery",
        # google_ads (2026-10-08) : huitième service, même flux.
        "google_ads",
        # search_console (2026-11-15) : neuvième service, même flux.
        "search_console",
        # google_docs, google_drive (2026-12-05) : connecteurs décrits qui empruntent la
        # carte `drive` — leur geste est le flux de la carte.
        "google_docs", "google_drive",
        # google_slides (2026-12-06) : même emprunt de la carte `drive`.
        "google_slides",
        # `instagram_meta` (2026-09-09) : flux Instagram Login hébergé par oto,
        # déclaré dans `auth/instagram_meta.py` — importé au boot par `api.routes`,
        # qui monte sa route de retour. C'est bien le chemin du boot, pas un import
        # de complaisance (cf. la fixture ci-dessus).
        "instagram_meta",
        # `meta_ads` (2026-10-02) : Facebook Login for Business, même patron.
        "meta_ads",
        # `hubspot` (2026-10-22) : « Connect HubSpot », l'app de l'instance, à côté de la
        # clé collée (`auth/hubspot.py`).
        "hubspot",
        # `stripe` (2026-12-14) : « Connect with Stripe », la Stripe App de l'instance
        # (`auth/stripe.py`), à côté de la clé restreinte collée.
        "stripe",
        # `sellsy` (2026-12-10) : « Connect Sellsy », l'app publique de l'instance
        # (code + PKCE, `auth/sellsy.py`), à côté de l'accès personnel collé.
        "sellsy",
        # `posthog` (2026-12-14) : « Connect with PostHog » (CIMD, client public, PKCE,
        # US/EU — `auth/posthog.py`), alternative à la clé personnelle collée.
        "posthog",
        # `sharepoint` (2026-10-05) : connexion Microsoft de la personne, même patron.
        # Le porteur `microsoft` (2026-10-08) : le compte Microsoft 365 garde le flux
        # du compte, `sharepoint` devient son premier service — un flux par carte,
        # même retour, comme google et ses services. Outlook, Outlook Calendar et Teams
        # (2026-10-08) : les services suivants, même flux ; OneNote (2026-10-21) aussi, et l'annuaire `entra`.
        "microsoft", "sharepoint", "outlook", "outlook_calendar", "teams", "onenote", "entra", "powerbi",
        # `ubersuggest` (2026-10-08) : connexion Ubersuggest de la personne (client
        # OAuth public enregistré dynamiquement), même patron.
        "ubersuggest",
        # `jefacture` (2026-10-22) : connexion jefacture.com de la personne (code
        # d'autorisation, application plateforme), même patron.
        "jefacture",
        # `linkedin_ads` (2026-11-17) : connexion LinkedIn de la personne (code
        # d'autorisation, application plateforme), même patron.
        "linkedin_ads",
        # `mento` (2026-12-21) : connexion mento.cc de la personne (code d'autorisation
        # avec PKCE, application plateforme), même patron.
        "mento",
        # `slack` (2026-10-22) : l'app Slack publiée par l'instance, en un clic (OAuth v2),
        # déclarée dans `auth/slack.py` — à côté du formulaire, pas à sa place.
        "slack",
        # Le compte `unipile` GARDE son flux multi-canal (code de production) ; le
        # split du 2026-08-28 ajoute un flux par canal, sans paramètre — le canal
        # est dérivé du connecteur au lieu d'être choisi dans une liste.
        "unipile", "linkedin_unipile", "whatsapp", "telegram", "instagram",
        # `wordpress` (2026-09-29) : écran d'autorisation NATIF du site
        # (`authorize-application.php`), déclaré dans `tools/wordpress.py`.
        "wordpress"}


def test_le_descripteur_ne_porte_ni_url_ni_nom_de_capacite():
    """Le catalogue `/api/connectors` est servi SANS authentification : y publier des
    chemins internes ferait de la surface d'attaque un effet de bord de la doc. Le
    chemin est fixe et connu du client, il n'a pas à voyager."""
    for name in connector_flow.entries():
        blob = repr(connector_flow.describe(name))
        for interdit in ("http", "/api/", "me.", "oto_"):
            assert interdit not in blob, f"{name} : « {interdit} » dans le descripteur"


def test_un_choix_ferme_a_toujours_des_options(monkeypatch):
    """Un select vide est indémarrable. La déclaration le refuse déjà ; ce test fige
    la garantie pour les descripteurs réellement servis."""
    monkeypatch.setenv("OTO_POSTHOG_OAUTH_ENABLED", "1")
    for name in connector_flow.entries():
        for p in connector_flow.describe(name)["params"]:
            if p["required"]:
                assert p["options"] or p["default"], f"{name}.{p['name']}"


def test_les_regions_zoho_ne_vivent_quici():
    """Les 6 data centers étaient recopiés à plusieurs endroits, dont un libellé de
    registre qui en annonçait un que le code REJETTE. Le descripteur est désormais leur
    domicile, et il est dérivé de la table de résolution elle-même."""
    from oto_mcp.tools.zoho import _DC_DOMAINS
    options = {o["value"] for o in connector_flow.describe("zoho")["params"][0]["options"]}
    assert options == set(_DC_DOMAINS), "le descripteur a divergé de la table de domaines"


def test_le_catalogue_expose_la_forme_et_rien_pour_les_autres():
    cat = {c["name"]: c for c in providers.public_catalog()}
    assert cat["salesforce"]["connect"]["label"]
    assert cat["serper"]["connect"] is None       # 56 connecteurs sur 70
    # Le flux hébergé était l'exception (« pas encore déclaré ici ») : il ne l'est
    # plus — son geste est déclaré comme les autres. Et depuis le split du
    # 2026-08-28 il n'a même plus de paramètre : le canal est DÉRIVÉ du connecteur
    # (une carte = un canal), au lieu d'être choisi dans une liste sur une carte
    # qui en représentait six.
    assert cat["whatsapp"]["connect"]["label"]
    assert cat["whatsapp"]["connect"]["params"] == []
    # Le compte garde son flux de production, avec son choix de canal.
    assert cat["unipile"]["connect"]["params"][0]["name"] == "channel"


# --- ce que le front n'a plus le droit de faire --------------------------------

def test_tout_connecteur_a_deux_temps_declare_son_flux():
    """TOTALITÉ, côté flux. Un connecteur qui annonce « mon credential se complète
    ailleurs » (`status_hints.register_state`) DOIT dire où — sinon la fiche affiche
    « il reste une étape » sans le moyen de la faire. C'est exactement l'état dans
    lequel Salesforce a passé la semaine."""
    manquants = sorted(
        n for n in providers.REGISTRY
        if status_hints.has_state(n) and not connector_flow.supports(n))
    assert not manquants, (
        f"{manquants} déclarent un credential qui se complète hors formulaire mais "
        "aucun flux : le front ne pourra pas proposer le geste.")


# Verbes qui composent un FLUX de connexion. Le filtre d'origine cherchait « connect »
# dans la clé — il ne voyait donc ni `…start`, ni `…status`, ni `…revoke`, alors que ce
# sont les autres moitiés du même geste. Élargi le 2026-08-27 en migrant les verbes OAuth
# fédérés : sans ça, la moitié de la famille passait sous le radar.
_VERBES_DE_FLUX = ("connect", ".start", ".status", ".disconnect", ".revoke")

# Chemins de connexion NOMMÉS d'après un connecteur, tolérés parce qu'ils sont ANTÉRIEURS
# à la règle et qu'ils portent un contrat de FRONT. Cette liste ne doit que se vider.
_NOMMES_TOLERES = {
    # ⚠️ Découvert par CE garde-fou le 2026-08-27, en migrant la messagerie hébergée en
    # capacité : le chemin existait depuis toujours, mais il était écrit à la main — or ce
    # test ne parcourt QUE le registre de capacités. Même angle mort que le glob de
    # `test_rest_modules_are_capabilities` avant #286 : un garde-fou ne voit que là où il
    # regarde, et rendre un objet visible est ce qui fait apparaître sa dette.
    #
    # Déjà SUPERSÉDÉ par `me.connector_connect` (`POST /api/me/connectors/{name}/connect`,
    # le chemin fixe qui ne nomme personne) — les deux appellent le MÊME
    # `unipile_connect.hosted_auth_url`, donc ils ne peuvent pas diverger. Ce qui manque
    # est la bascule du FRONT ; le jour où elle a lieu, on retire la capacité et la ligne.
    "me.unipile.connect",

    # --- La FÉDÉRATION MCP per-user, découverte le même jour, pour la même raison.
    #
    # `/api/<nom>/oauth/{status}` + `DELETE /api/<nom>/oauth` sont le **contrat du
    # widget de fédération du dashboard** : celui-ci est GÉNÉRIQUE et construit son URL à
    # partir du nom du connecteur (`/api/${name}/oauth/…`, oto-dashboard
    # `src/api/console.ts`). Les vider n'est donc PAS un travail de backend — il faut
    # d'abord que le widget passe à un chemin fixe qui ne nomme personne, comme l'ont fait
    # zoho et salesforce en v1.19.0. C'est une DETTE DE FRONT, nommée ici pour qu'elle
    # cesse d'être invisible.
    #
    # ⚠️ `.start` d'atlassian/folkmcp est SORTI d'ici le 2026-09-04 (oto-dashboard#125,
    # capacités retirées) : mesuré à 0 appel/30j, toutes origines — le widget les avait
    # quittés dès le 01/09. `me.federation.google.start` RESTE : mesuré à 2 appels/30j
    # dans la même fenêtre, donc pas mort — la mesure tranche route par route, jamais
    # par famille de connecteur.
    #
    # ⚠️ `.status` d'atlassian/folkmcp est sorti à son tour le 2026-09-09, avec le
    # MÉCANISME : la fédération MCP est retirée (ADR 0069). La dette de front ne
    # porte donc plus que sur google.
    #
    # ⚠️ `.disconnect` d'atlassian/folkmcp SORTI le même jour, même mesure : 0 appel/30j
    # AVANT et APRÈS le bascule dashboard vers `me.connector_disconnect` — zéro
    # indépendant du timing. `.status` des deux RESTE : trafic réel mesuré 3 jours avant
    # le bascule (folkmcp, 01/09) — remesure prévue après le 04/10/2026.
    "me.federation.google.start",
    "me.federation.google.status",
    "me.federation.google.revoke",
}


# Les sous-actions d'une APPLICATION de Custom API (`capabilities/connectors/api_apps.py`) :
# `api` y nomme la ressource « application de Custom API » d'une org — un objet que l'org
# crée, comme ses projets —, pas le flux d'un connecteur du catalogue. « Connecter » y est
# une action sur CETTE application (son serveur, son client), à côté de `/import`. La
# tolérance est bornée à ce préfixe ET aux capacités `custom_api.apps.*` : un autre chemin
# nommé, ou une autre famille sous ce préfixe, reste refusé.
_RESSOURCE_APP_CUSTOM_API = "/api/orgs/{id}/connectors/api/apps/{account}/"
_FAMILLE_APP_CUSTOM_API = "custom_api.apps."


def _sous_action_d_app_custom_api(cle: str, chemin: str) -> bool:
    return cle.startswith(_FAMILLE_APP_CUSTOM_API) and \
        chemin.startswith(_RESSOURCE_APP_CUSTOM_API)


def _sous_le_prefixe(chemin: str) -> str:
    """Le chemin REST APRÈS le préfixe `/api` — que le connecteur `api` porte le même
    nom que le préfixe ne doit pas compter pour un chemin nommé."""
    assert chemin.startswith("/api/"), chemin
    return chemin[len("/api"):]


def test_aucune_face_rest_de_connexion_nommee_dapres_un_connecteur():
    """Les chemins `/api/<nom>/oauth/start` ont été RETIRÉS pour zoho et salesforce une
    fois le dashboard de prod passé au chemin fixe (v1.19.0). Aucune face REST de flux ne
    doit nommer un connecteur — hors `_NOMMES_TOLERES`, qui est daté et se vide."""
    from oto_mcp.capabilities import registry
    for cap in registry.CAPABILITIES:
        if cap.key in _NOMMES_TOLERES:
            continue
        if not any(v in cap.key for v in _VERBES_DE_FLUX):
            continue
        for binding in cap.rest_bindings():
            if _sous_action_d_app_custom_api(cap.key, binding.path):
                continue
            for n in providers.REGISTRY:
                assert f"/{n}/" not in _sous_le_prefixe(binding.path), (
                    f"{cap.key} expose une face REST nommée : {binding.path}")


def test_la_tolerance_des_apps_custom_api_reste_etroite():
    """La tolérance ne couvre que les capacités `custom_api.apps.*` sous la ressource
    application ; elle sert (sinon elle est à retirer), et rien d'autre n'en profite."""
    from oto_mcp.capabilities import registry
    couverts = sorted(
        (c.key, b.path) for c in registry.CAPABILITIES for b in c.rest_bindings()
        if any(v in c.key for v in _VERBES_DE_FLUX)
        and _sous_action_d_app_custom_api(c.key, b.path))
    assert couverts == [("custom_api.apps.connect",
                         "/api/orgs/{id}/connectors/api/apps/{account}/connect")], couverts
    assert not _sous_action_d_app_custom_api(
        "me.connector_connect", "/api/orgs/{id}/connectors/api/apps/{account}/connect")
    assert not _sous_action_d_app_custom_api(
        "custom_api.apps.connect", "/api/me/connectors/api/connect")


def test_la_tolerance_de_chemin_nomme_ne_ment_pas():
    """Une clé disparue doit quitter la liste : une tolérance qui ne correspond plus au
    réel masque la prochaine vraie."""
    from oto_mcp.capabilities import registry
    connues = {c.key for c in registry.CAPABILITIES}
    fantomes = sorted(_NOMMES_TOLERES - connues)
    assert not fantomes, (
        f"Ces capacités n'existent plus : {fantomes}. Retire-les de `_NOMMES_TOLERES` — "
        "leur disparition signifie que le front a basculé sur un chemin fixe, et la "
        "tolérance n'a plus lieu d'être.")


def test_la_tolerance_ne_couvre_que_des_chemins_reellement_nommes():
    """Une tolérance pour un chemin qui ne nomme AUCUN connecteur serait une exemption
    gratuite : elle blanchirait la clé sans que rien ne l'exige."""
    from oto_mcp.capabilities import registry
    par_cle = {c.key: c for c in registry.CAPABILITIES}
    inutiles = sorted(
        k for k in _NOMMES_TOLERES
        if k in par_cle and not any(f"/{n}/" in b.path
                                    for b in par_cle[k].rest_bindings()
                                    for n in providers.REGISTRY))
    assert not inutiles, (
        f"Ces tolérances ne servent à rien : {inutiles}. Leur chemin ne nomme aucun "
        "connecteur — retire-les.")


def test_le_demarrage_generique_passe_par_le_seul_start_for():
    """Il n'existe qu'UNE façon de démarrer un consentement Zoho ou Salesforce : le flux
    générique (`me.connector_connect`, le bouton de la fiche) appelle leur `start_for`. Les
    verbes MCP par connecteur sont retirés (24/11/2026) : un agent reçoit la page de la
    fiche (`oto_connector_connect`), jamais une URL de consentement."""
    import inspect
    from oto_mcp.tools import salesforce as sf_tools, zoho as zoho_tools
    assert "start_for" in inspect.getsource(sf_tools._start_flow)
    assert "start_for" in inspect.getsource(zoho_tools._start_flow)


def test_la_capacite_generique_est_montee_sur_un_chemin_fixe():
    from oto_mcp.capabilities import registry
    cap = next(c for c in registry.CAPABILITIES if c.key == "me.connector_connect")
    assert cap.rest is not None and cap.rest.path == "/api/me/connectors/{name}/connect"
    # le nom du connecteur voyage en PARAMÈTRE, il n'est pas dans le chemin
    for n in providers.REGISTRY:
        assert n not in _sous_le_prefixe(cap.rest.path)


# --- la SORTIE du seam est commune, comme son entrée ---------------------------

async def _both_flows(monkeypatch) -> dict[str, dict]:
    """Démarre RÉELLEMENT les deux flux déclarés (seuls les appels sortants sont
    neutralisés) et rend ce que chacun sert à l'appelant."""
    from types import SimpleNamespace

    from oto_mcp import access
    from oto_mcp.auth import salesforce as salesforce_oauth
    from oto_mcp.auth import zoho as zoho_oauth
    monkeypatch.setattr(zoho_oauth, "app_fields", lambda *a, **k: {})
    # L'équipe active et le niveau d'accès du départ se lisent en base : hors sujet ici.
    monkeypatch.setattr(access, "current_group", lambda sub: None)
    monkeypatch.setattr(zoho_oauth, "consent_level", lambda *a: "full")
    monkeypatch.setattr(zoho_oauth, "build_auth_url",
                        lambda *a, **k: "https://accounts.zoho.eu/oauth/v2/auth?x=1")
    monkeypatch.setattr(salesforce_oauth, "build_auth_url",
                        lambda *a, **k: "https://login.salesforce.com/services/oauth2/authorize?x=1")
    ctx = SimpleNamespace(sub="u-1", org_id=1)
    return {n: (await connector_flow.start(n, ctx, {"data_center": "eu"})).as_dict()
            for n in ("zoho", "salesforce")}


@pytest.mark.asyncio
async def test_les_deux_flux_rendent_la_meme_forme(monkeypatch):
    """L'écart que ce contrat ferme : `me.connector_connect` existe pour qu'un front
    branche un connecteur SANS savoir lequel, et sa sortie ne le permettait pas —
    Zoho échotait `{auth_url, connector}`, Salesforce `{auth_url, scope}`. Le
    premier niveau est désormais commun ; le propre du connecteur est sous `details`."""
    shapes = await _both_flows(monkeypatch)
    assert set(shapes["zoho"]) == set(shapes["salesforce"]) == {"auth_url", "details"}
    assert shapes["zoho"]["details"] == {"connector": "zoho"}
    assert shapes["salesforce"]["details"] == {"scope": "member"}


@pytest.mark.asyncio
async def test_le_contrat_publie_decrit_les_deux_flux_sans_champ_libre(monkeypatch):
    """Le modèle de réponse était ouvert (`extra="allow"`) avec deux champs
    optionnels : il DOCUMENTAIT l'incohérence au lieu de la fermer. Il doit
    maintenant décrire exactement ce que les deux flux servent."""
    from oto_mcp.capabilities.connectors.connect import ConnectorConnectStarted

    assert ConnectorConnectStarted.model_config.get("extra") != "allow"
    attendus = set(ConnectorConnectStarted.model_fields)
    for name, payload in (await _both_flows(monkeypatch)).items():
        assert set(payload) == attendus, f"{name} sert autre chose que le contrat publié"
        ConnectorConnectStarted.model_validate(payload)


def test_un_flux_qui_invente_sa_forme_est_refuse():
    """La garantie n'était qu'un commentaire de type — un troisième flux aurait donc
    inventé sa clé sans que rien ne proteste. Elle est vérifiée au point de passage."""
    connector_flow.declare("_probe_forme", start=lambda ctx, values: {"auth_url": "https://x"})
    try:
        with pytest.raises(TypeError, match="details"):
            asyncio.run(connector_flow.start("_probe_forme", None, {}))
    finally:
        connector_flow._FLOWS.pop("_probe_forme", None)


# --- l'URL de retour : dérivée, et du bon côté ---------------------------------

def test_lurl_de_retour_est_derivee_de_lenvironnement(monkeypatch):
    """Elle vivait en PROSE dans la doc du connecteur, domaine de prod écrit à la main.
    Un utilisateur de preprod y lisait donc une URL que SON backend n'utilise pas, et le
    consentement échouait sur un `redirect_uri_mismatch` dont le message accusait sa
    Connected App. Désormais elle suit `OTO_MCP_PUBLIC_URL`."""
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.example.test")
    assert connector_flow.callback_url("salesforce") == (
        "https://mcp.example.test/api/salesforce/oauth/callback")


def test_lurl_de_retour_nest_PAS_dans_le_catalogue_anonyme():
    """`/api/connectors` est servie sans authentification. Le descripteur public porte
    la FORME du geste, pas les adresses — c'est la projection authentifiée qui ajoute
    l'URL, parce que c'est là qu'elle sert à quelqu'un."""
    for name in connector_flow.entries():
        assert "callback_url" not in (connector_flow.describe(name) or {})
    cat = {c["name"]: c for c in providers.public_catalog()}
    assert "callback_url" not in (cat["salesforce"]["connect"] or {})


def test_aucune_url_de_retour_ecrite_en_dur_dans_la_prose_client():
    """TRIPWIRE — la doc et les messages d'erreur lus par un CLIENT ne doivent plus
    contenir de domaine en dur : ils sont servis aux deux environnements."""
    import pathlib as _p
    for f in (_p.Path("oto_mcp/connectors/docs_reader.py"),
              _p.Path("oto_mcp/tools/salesforce.py"),
              _p.Path("oto_mcp/tools/zoho.py")):
        src = f.read_text(encoding="utf-8")
        for ligne in src.splitlines():
            if "oauth/callback" in ligne and "mcp.oto." in ligne and not ligne.lstrip().startswith("#"):
                raise AssertionError(f"{f} code une URL de retour en dur : {ligne.strip()[:110]}")


def test_le_proprietaire_et_les_valeurs_pretes_ne_sont_servis_que_declares(monkeypatch):
    """`app_owner` et `ready_options` : déclarés, ils répondent ; non déclarés ou en panne,
    la carte reste neutre et l'écran de connexion ne tombe pas."""
    def _panne(sub):
        raise RuntimeError("coffre indisponible")

    monkeypatch.setitem(connector_flow._FLOWS, "avec", connector_flow.Flow(
        "avec", start=lambda c, v: None,
        app_owner=lambda sub: "member", ready_options=lambda sub: {"region": ("eu",)}))
    monkeypatch.setitem(connector_flow._FLOWS, "sans", connector_flow.Flow("sans", start=lambda c, v: None))
    monkeypatch.setitem(connector_flow._FLOWS, "panne", connector_flow.Flow(
        "panne", start=lambda c, v: None, app_owner=_panne, ready_options=_panne))
    assert connector_flow.app_owner("avec", "u") == "member"
    assert connector_flow.ready_options("avec", "u") == {"region": ["eu"]}
    for nom in ("sans", "panne"):
        assert connector_flow.app_owner(nom, "u") is None
        assert connector_flow.ready_options(nom, "u") == {}


def test_le_flux_zoho_declare_ses_cles_de_textes_sur_sa_source_anglaise():
    from oto_mcp.connectors import flow as connector_flow
    import oto_mcp.tools.zoho  # noqa: F401 — la déclaration vit au module
    decrit = connector_flow.describe("zoho")
    assert decrit["label"] == "Authorize oto with Zoho"
    assert decrit["text_key"] == "zoho.consent"
    p = decrit["params"][0]
    assert (p["label"], p["text_key"]) == ("Region of your Zoho account", "zoho.data_center")
