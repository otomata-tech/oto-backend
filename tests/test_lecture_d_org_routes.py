"""Le jeton qui ne fait que lire une org, contre TOUTES les routes que le processus sert :
ce qui s'ouvre, ce qui reste fermé, et ce qu'aucune réponse ne contient."""
from __future__ import annotations

import re
import typing

import pytest
from pydantic import BaseModel

import _banc_lecture_d_org as banc
from _banc_lecture_d_org import http, monde  # noqa: F401
from oto_mcp import db, server
from oto_mcp.auth import lecture_d_org, token_scopes
from oto_mcp.capabilities import _lecture_d_org_sorties as sorties
from oto_mcp.capabilities.registry import CAPABILITIES

LECTURES = lecture_d_org.LECTURES
CORPS = {"POST", "PUT", "PATCH", "DELETE"}


def _bindings() -> dict:
    return {(b.verb, b.path): cap for cap in CAPABILITIES for b in cap.rest_bindings()}


def test_la_table_ne_nomme_que_des_routes_servies_et_chacune_a_sa_sortie():
    assert set(LECTURES) <= set(_bindings())
    assert set(LECTURES) == set(sorties.SORTIES)
    # Une route à `op` n'ouvre que lister et lire ; les autres sont des GET.
    for (verbe, _), lecture in LECTURES.items():
        assert set(lecture.acces) <= ({None} if verbe == "GET" else {"list", "get"})


def test_chaque_lecture_admise_repond_sans_rien_taire_de_travers(monde, http):  # noqa: F811
    """200 partout, et aucun mot témoin : ni l'objet d'une personne ou d'une autre org, ni
    ce qui ouvre un accès, ni une adresse e-mail, ni un secret."""
    jeton = banc.jeton(monde)
    for (verbe, _), chemin, corps in banc.requetes(monde):
        r = banc.appeler(http, jeton, verbe, chemin, org=monde.a, corps=corps)
        assert r.status_code == 200, (chemin, corps, r.text)
        for temoin in (banc.PERSO, banc.AILLEURS, banc.OUVRE, banc.DOMAINE, "chiffré"):
            assert temoin not in r.text, (temoin, chemin, corps, r.text)


# Le contenu, rendu tel quel : des clés que l'org choisit. `counts` va par ligne.
CONTENU = {"schema", "slots", "input", "counts"}
INATTENDU = "champ_inattendu"
PORTEE = ("GET", "/api/orgs/{id}/transfer-scope")
LIGNES = ("GET", "/api/datastores/{datastore}/rows")


def _avec_un_champ_de_plus(v):
    """La réponse d'un handler, un champ inconnu ajouté à chaque objet, contenu excepté."""
    if isinstance(v, dict):
        return {INATTENDU: INATTENDU, **{k: e if k in CONTENU else _avec_un_champ_de_plus(e)
                                         for k, e in v.items()}}
    return [_avec_un_champ_de_plus(e) for e in v] if isinstance(v, list) else v


def test_un_champ_neuf_ne_sort_pas_de_lui_meme(monde, http, monkeypatch):  # noqa: F811
    """Chaque réponse admise reste la même quand son handler rend un champ de plus, à
    n'importe quel niveau. Les métadonnées d'une ligne et `transfer-scope` ont leur essai."""
    jeton, servir = banc.jeton(monde), sorties.servir
    ajoutes, sortis = [], []

    def plus(cle, ctx, r):
        plein = _avec_un_champ_de_plus(r)
        if cle == LIGNES:
            plein["rows"] = r["rows"]
        ajoutes.append(cle)
        return servir(cle, ctx, plein)

    monkeypatch.setattr(sorties, "servir", plus)
    for cle, chemin, corps in banc.requetes(monde):
        if cle != PORTEE:
            r = banc.appeler(http, jeton, cle[0], chemin, org=monde.a, corps=corps)
            assert r.status_code == 200, (chemin, corps, r.text)
            if INATTENDU in r.text:
                sortis.append((chemin, corps, r.text))
    assert not sortis, sortis
    assert set(ajoutes) == set(LECTURES) - {PORTEE}


def test_les_cles_de_ce_qui_part_tel_quel(monde, http):  # noqa: F811
    """Une clé de plus ici est une décision : elle sort vers le transfert."""
    jeton = banc.jeton(monde)

    def lire(chemin):
        return banc.appeler(http, jeton, "GET", chemin, org=monde.a).json()
    ligne, = lire(f"/api/datastores/{monde.tableau}/rows")["rows"]
    assert set(ligne) == {"_id", "_created_at", "_updated_at", "_revision", "nom"}
    portee = lire(f"/api/orgs/{monde.a}/transfer-scope")
    assert set(portee) == {"org_id", "sub", "scopes", "expires_at", "personal", "received",
                           "native_nodes", "connections"}
    assert set(portee["personal"]) == {"projects", "datastores", "procedures", "apps",
                                       "agents", "connections"}
    assert {c for p in portee["personal"].values() for c in p} == {"any", "count"}
    assert set(portee["received"]) == {"projects", "datastores", "procedures", "apps", "pages"}
    assert {c for x in portee["connections"] for c in x} == {"connector", "level", "count"}


def test_l_etat_remplace_l_adresse(monde, http):  # noqa: F811
    jeton = banc.jeton(monde)

    def lire(verbe, chemin, corps=None):
        return banc.appeler(http, jeton, verbe, chemin, org=monde.a, corps=corps).json()
    projet = lire("POST", "/api/me/projects", {"op": "get", "project_id": monde.projet})
    page = lire("POST", "/api/me/docs", {"op": "get", "doc_id": monde.page})
    listee = lire("POST", "/api/me/docs", {"op": "list", "project_id": monde.projet,
                                           "fields": ["*"]})["docs"][0]
    fichier = lire("GET", f"/api/me/projects/{monde.projet}/files/{monde.fichier}")["file"]
    agent, = lire("POST", "/api/me/runner/triggers", {"op": "list"})["triggers"]
    equipe = lire("POST", "/api/me/projects", {"op": "get", "project_id": monde.projet_equipe})
    # Les liens secrets ne sont plus servis : le genre reste dit, rien n'est ouvert.
    assert (projet["mcp_access"], equipe["mcp_access"], equipe["open_by_link"]) == (
        "anonymous", "secret", False)
    for objet, champs in ((projet, ("mcp_slug", "mcp_url", "share_url")),
                          (page, ("public_url",)), (listee, ("public_url",)),
                          (fichier, ("public_url",)), (agent, ("hook_url",))):
        assert objet["open_by_link"] is True and not any(objet[c] for c in champs), objet


def test_ce_que_l_org_possede_est_lu_equipes_comprises(monde, http):  # noqa: F811
    jeton = banc.jeton(monde)

    def lire(verbe, chemin, corps=None):
        return banc.appeler(http, jeton, verbe, chemin, org=monde.a, corps=corps).json()
    assert {p["id"] for p in lire("POST", "/api/me/projects", {"op": "list"})["projects"]} \
        == {monde.projet, monde.projet_equipe}
    assert {t["id"] for t in lire("GET", "/api/datastores")["datastores"]} \
        == {monde.tableau, monde.tableau_equipe}
    assert len(lire("POST", "/api/me/apps", {"op": "list"})["apps"]) == 2
    lien, = [i for i in lire("POST", "/api/me/projects", {
        "op": "get", "project_id": monde.projet})["links"] if i.get("outside_org")]
    assert set(lien) == {"target_type", "target_ref", "role", "slot", "position",
                         "outside_org"}
    partages = lire("POST", "/api/resources", {
        "op": "get", "resource_type": "project", "resource_id": str(monde.projet)})["grants"]
    assert [(g["principal_id"], g["member"]) for g in partages] == [(None, True), (None, False)]


# ── Tout le reste est fermé ─────────────────────────────────────────────────

def test_toutes_les_autres_routes_refusent_ou_ignorent_le_jeton(monde, http):  # noqa: F811
    """Chaque route servie, hors table : un refus du jeton, ou exactement la réponse que
    la route donne sans jeton (elle ne le lit pas). Une route neuve y passe d'elle-même."""
    jeton, vues = banc.jeton(monde), 0
    for route in server.routes_rest(banc.Session()):
        chemin = re.sub(r"\{[^}]+\}", "1", route.path)
        for verbe in sorted(route.methods - {"HEAD", "OPTIONS"}):
            if (verbe, route.path) in LECTURES:
                continue
            vues += 1
            args = {"headers": {"x-oto-org": str(monde.a)}, "follow_redirects": False,
                    **({"json": {}} if verbe in CORPS else {})}
            avec = http.request(verbe, chemin, **{**args, "headers": {
                **args["headers"], "authorization": f"Bearer {jeton}"}})
            if avec.status_code == 403 and avec.json()["error"] in (
                    lecture_d_org.CODE, "api_token_forbidden"):
                if avec.json()["error"] == lecture_d_org.CODE:
                    assert avec.json()["details"]["reason"] == lecture_d_org.ROUTE, chemin
                continue
            sans = http.request(verbe, chemin, **args)
            assert sans.status_code != 401 or "token" in route.path, (verbe, route.path)
            assert (avec.status_code, avec.content[:40]) == (
                sans.status_code, sans.content[:40]), (verbe, route.path, avec.text[:200])
    assert vues > 400


def _ops(cap) -> set:
    champ = cap.Input.model_fields.get("op")
    return set(typing.get_args(champ.annotation)) if champ else set()


def test_seuls_les_op_de_la_table_passent(monde, http):  # noqa: F811
    jeton, bindings, vus = banc.jeton(monde), _bindings(), 0
    for (verbe, gabarit), lecture in LECTURES.items():
        if None in lecture.acces:
            continue
        servis = _ops(bindings[verbe, gabarit])
        assert servis >= set(lecture.acces), gabarit
        for op in [*sorted(servis - set(lecture.acces)), "inconnue", None]:
            vus += 1
            r = banc.appeler(http, jeton, verbe, gabarit, org=monde.a,
                             corps={} if op is None else {"op": op})
            assert r.status_code in (400, 403), (gabarit, op, r.text)
            if op in servis and r.status_code == 403:
                assert r.json()["error"] == lecture_d_org.CODE, (gabarit, op, r.text)
        repete = http.request(verbe, gabarit, content='{"op":"list","op":"delete"}', headers={
            "authorization": f"Bearer {jeton}", "x-oto-org": str(monde.a),
            "content-type": "application/json"})
        assert repete.status_code in (400, 403), (gabarit, repete.text)
    assert vus > 30


def test_une_valeur_exigee_se_demande_meme_quand_le_defaut_convient():
    """Un champ omis est refusé, quel que soit le défaut que la capacité lui donne."""
    class Entree(BaseModel):
        scope: str = "org"
    lecture = lecture_d_org.Lecture({None: lecture_d_org.Acces(
        frozenset({"scope"}), {"scope": frozenset({"org"})})})
    ecart = lecture_d_org.ecart_des_champs(lecture, set(), Entree())
    assert ecart is not None and ecart.raison == lecture_d_org.ROUTE
    assert lecture_d_org.ecart_des_champs(lecture, {"scope"}, Entree(scope="org")) is None


def test_la_table_se_lit_a_l_entree_puis_dans_la_route(monde):  # noqa: F811
    """Deux contrôles du même refus : sur l'adresse seule, puis sur la route servie."""
    portee = {"orgs": {str(monde.a): "read"}}
    assert token_scopes.authorize(portee, "GET", "/api/datastores")
    for verbe, chemin in (("GET", "/api/me"), ("POST", "/api/datastores"),
                          ("DELETE", f"/api/orgs/{monde.a}"), ("GET", "/api/datastores/1/x")):
        assert not token_scopes.authorize(portee, verbe, chemin), chemin
    ligne = db.verify_api_token(banc.jeton(monde))
    ecart = lecture_d_org.ecart_a_l_entree(ligne, {"x-oto-org": str(monde.a)}, {}, None,
                                           dans_la_route=True)
    assert ecart is not None and ecart.raison == lecture_d_org.ROUTE


@pytest.mark.parametrize("chemin", [
    "/api/me/instructions", "/api/me/instructions/relance",
    *(f"{base}scope={s}" for s in ("user", "group", "all", "ORG", "org&scope=user")
      for base in ("/api/me/instructions?", "/api/me/instructions/relance?"))])
def test_les_procedures_exigent_le_palier_de_l_org(monde, http, chemin):  # noqa: F811
    r = banc.appeler(http, banc.jeton(monde), "GET", chemin, org=monde.a)
    assert r.status_code in (400, 403), r.text


@pytest.mark.parametrize("portee", ["user", "group", "tenant", "platform"])
@pytest.mark.parametrize("gabarit", ["/api/me/guides/{}/readme", "/api/orgs/{o}/guides/{}/readme"])
def test_les_guides_exigent_le_palier_de_l_org(monde, http, gabarit, portee):  # noqa: F811
    r = banc.appeler(http, banc.jeton(monde), "GET",
                     gabarit.replace("{o}", str(monde.a)).format(portee), org=monde.a)
    assert (r.status_code, r.json()["details"]["reason"]) == (403, "org_scope_route")


def test_un_champ_hors_de_la_table_est_refuse(monde, http):  # noqa: F811
    r = banc.appeler(http, banc.jeton(monde), "POST", "/api/me/projects", org=monde.a, corps={
        "op": "get", "project_id": monde.projet, "include": ["spine"]})
    assert (r.status_code, r.json()["details"]["reason"]) == (403, "org_scope_route")


# ── L'autre face, et les autres jetons ──────────────────────────────────────

def test_la_face_mcp_refuse_le_jeton(monde, monkeypatch):  # noqa: F811
    """Aucun jeton à portée n'entre par MCP : ni liste d'outils, ni appel."""
    import asyncio
    monkeypatch.setenv("MCP_AUDIENCE", "banc")
    verifier = server._build_verifier()
    assert asyncio.run(verifier.verify_token(banc.jeton(monde))) is None


def test_une_portee_que_le_code_ne_connait_pas_n_ouvre_rien():
    """Un serveur d'une version antérieure lit une famille inconnue : tout est refusé, et la
    seule route filtrée rend une liste vide."""
    inconnue = {"famille_future": {"1": "read"}}
    for route in server.routes_rest(banc.Session()):
        for verbe in route.methods:
            if (verbe, route.path) != token_scopes._FILTERED:
                assert not token_scopes.authorize(
                    inconnue, verbe, re.sub(r"\{[^}]+\}", "1", route.path))
    token_scopes.set_current(inconnue)
    try:
        assert token_scopes.filter_datastores([{"id": 1}]) == []
    finally:
        token_scopes.set_current(None)


def test_une_route_de_session_ne_cherche_que_ce_jeton(monde, http, monkeypatch):  # noqa: F811
    """`/api/me/apps` refuse les jetons `oto_`. Elle s'ouvre à la lecture d'org sans se mettre
    à chercher les autres en base ; et le début du jeton ne l'ouvre pas, sa portée si."""
    from oto_mcp.api import base
    cherches, chercher = [], db.verify_api_token
    monkeypatch.setattr(base.db, "verify_api_token",
                        lambda t: cherches.append(t) or chercher(t))
    ordinaire = db.create_api_token(banc.ADMIN)
    assert not ordinaire.startswith(db.PREFIXE_LECTURE_D_ORG)
    for bearer in (ordinaire, "oto_deadbeef"):
        r = banc.appeler(http, bearer, "POST", "/api/me/apps", org=monde.a, corps={"op": "list"})
        assert (r.status_code, r.json()["error"]) == (403, "api_token_forbidden")
    assert cherches.count("oto_deadbeef") == 1   # par le middleware, jamais par la route

    monkeypatch.setattr(base.db, "verify_api_token", lambda t: {
        "sub": banc.ADMIN, "scopes": None, "token_kind": "user", "token_id": 0})
    r = banc.appeler(http, db.PREFIXE_LECTURE_D_ORG + "x", "POST", "/api/me/apps", org=monde.a,
                     corps={"op": "list"})
    assert (r.status_code, r.json()["error"]) == (403, "api_token_forbidden")
