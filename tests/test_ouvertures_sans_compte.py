"""Publier un projet lisible sans compte : qui le peut, par chaque voie.

Sur une vraie base et par les deux adaptateurs réels, l'authentification REST comprise
(`api.base._authenticate`). Deux contrôles de couverture tiennent la liste des voies :
le source (toute fonction qui écrit une ouverture porte la garde, avant l'écriture) et
le graphe d'appel (toute capacité qui atteint la garde est jouée ici).
"""
from __future__ import annotations

import ast
import asyncio
import pathlib
import re
import types

import pytest
from fastmcp import Client, FastMCP
from starlette.applications import Starlette
from starlette.testclient import TestClient

import oto_mcp
from oto_mcp import db, garde_admin, org_store, session_tableau_de_bord
from oto_mcp.api import base as api_base
from oto_mcp.api.routes import ViewAsMiddleware
from oto_mcp.capabilities import _mcp_adapter, _publication, _rest_adapter
from oto_mcp.capabilities import projects as P
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.capabilities.registry import CAPABILITIES
from oto_mcp.tools import meta

from _refus_atteignables import atteignables

pytestmark = pytest.mark.usefixtures("cle_maitre")

CODE = "publication_reservee_a_l_humain"
SUB = "u-ouvertures"
OUTILS = ["fr_search"]


# ── Le banc ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def monde(live):
    db.upsert_user(SUB, email=f"{SUB}@exemple.test", name=SUB)
    org = org_store.create_org("Org des ouvertures", created_by=SUB)
    org_store.add_org_member(org, SUB, "org_admin")
    org_store.set_active_org(SUB, org)
    return types.SimpleNamespace(
        org=org, pid=int(db.create_project("org", str(org), "Projet", created_by=SUB)))


@pytest.fixture
def m(monde):
    _refermer(monde)
    yield monde
    _refermer(monde)


def _refermer(m) -> None:
    db.set_project_mcp_publication(m.pid, slug=None, access="off", tools=[])


def _ouverts(m) -> dict:
    """Ce qui est ouvert sans compte, par objet du banc."""
    p = db.get_project_by_id(m.pid)
    return {"projet": (p["mcp_access"], p["mcp_tools"]) if p["mcp_access"] != "off" else None}


#: Par capacité, les gestes qui ouvrent sans compte : `(objet ouvert, arguments)`.
VOIES = {
    "me.project": [("projet", lambda m: {
        "op": "publish_mcp", "project_id": m.pid, "mcp_access": "anonymous",
        "mcp_slug": "banc-ouvertures", "mcp_tools": OUTILS})],
    "resources.govern": [("projet", lambda m: _partage(m))],
    "resources.govern.v2": [("projet", lambda m: _partage(m))],
}
#: Atteignent la garde par une fonction partagée, sans jamais ouvrir.
LECTURES = {"me.project_read"}
#: D'autres objets qu'un projet : même code de refus, leur propre règle.
CAPACITES_HORS_PROJET = {"me.doc", "org.instruction.share.write", "org.procedure.console"}

CAS = [pytest.param(cle, i, id=f"{cle}-{objet}")
       for cle, gestes in VOIES.items() for i, (objet, _) in enumerate(gestes)]


def _partage(m) -> dict:
    return {"op": "share", "resource_type": "project", "resource_id": str(m.pid),
            "audience": "public", "mcp_slug": "banc-ouvertures", "mcp_tools": OUTILS}


def _cap(cle):
    return next(c for c in CAPABILITIES if c.key == cle)


class _Session:
    """Un JWT vérifié, porté par l'application que nomme le jeton du banc."""
    async def verify_token(self, token):
        cle, client, sub, iss = [*token.split("~"), "", "", ""][:4]
        if cle not in ("azp", "client_id"):
            return None
        return types.SimpleNamespace(claims={
            "sub": sub or SUB, "iss": iss or f"{ANNUAIRE}/oidc"}
            | ({cle: client} if client else {}))


ANNUAIRE = "https://auth.exemple.test"
TENANT = "https://auth.tenant.test/oidc"
TABLEAU = "spa-tableau-de-bord"
PERSONNE = f"client_id~{TABLEAU}"
OPERATEUR = "u-operateur"


@pytest.fixture(autouse=True)
def _tableau_de_bord(monkeypatch):
    monkeypatch.setenv("LOGTO_ENDPOINT", ANNUAIRE)
    monkeypatch.setenv("OTO_APP_URL", "https://tableau.exemple.test")
    monkeypatch.setenv("OTO_DASHBOARD_CLIENT_IDS", f"{TENANT}#spa-tenant, {TABLEAU}")


def _rest(cle: str, args: dict, bearer: str, **entetes: str):
    """La route de la capacité, authentification réelle comprise."""
    b = _cap(cle).rest_bindings()[0]
    noms = [n.split(":")[0] for n in re.findall(r"{([^}]+)}", b.path)]
    chemin = re.sub(r"{([^}:]+)[^}]*}", lambda t: str(args[t[1]]), b.path)
    app = Starlette(routes=_rest_adapter.make_routes(
        _Session(), api_base._authenticate, api_base._json, api_base._json_error,
        api_base.options_handler, [_cap(cle)]))
    with TestClient(ViewAsMiddleware(app, _Session())) as client:
        return client.request(b.verb, chemin,
                              json={k: v for k, v in args.items() if k not in noms},
                              headers={"authorization": f"Bearer {bearer}"} | entetes)


def _mcp(cle: str, args: dict, monkeypatch) -> tuple[bool, str]:
    """L'outil de la capacité, par l'adaptateur MCP. Rend `(refusé, texte)`."""
    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: SUB)
    serveur = FastMCP("banc")
    _mcp_adapter.register(serveur, [_cap(cle)])

    async def _appeler():
        async with Client(serveur) as c:
            r = await c.call_tool(_cap(cle).mcp, args, raise_on_error=False)
            return r.is_error, " ".join(b.text for b in r.content)
    return asyncio.run(_appeler())


# ── Chaque voie ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("cle,i", CAS)
def test_la_session_d_une_personne_ouvre(m, cle, i):
    objet, args = VOIES[cle][i]
    if not _cap(cle).rest_bindings():
        pytest.skip("outil MCP seul : la même ouverture passe par une autre route")
    r = _rest(cle, args(m), PERSONNE)
    assert r.status_code == 200, r.text
    assert [o for o, v in _ouverts(m).items() if v] == [objet]


@pytest.mark.parametrize("cle,i", CAS)
def test_un_jeton_d_api_n_ouvre_pas(m, cle, i):
    if not _cap(cle).rest_bindings():
        pytest.skip("aucune route")
    jeton = db.create_api_token(SUB, label="banc")
    r = _rest(cle, VOIES[cle][i][1](m), jeton)
    assert (r.status_code, r.json()["error"]) == (403, CODE), r.text
    assert "Ouvrez https://tableau.exemple.test." in r.json()["detail"]
    assert not any(_ouverts(m).values())


@pytest.mark.parametrize("cle,i", CAS)
def test_un_outil_mcp_n_ouvre_pas(m, cle, i, monkeypatch, session_de_personne):
    """La session d'une personne posée autour n'y change rien : le canal décide aussi."""
    if not _cap(cle).mcp:
        pytest.skip("aucun outil")
    refuse, texte = _mcp(cle, VOIES[cle][i][1](m), monkeypatch)
    assert refuse and "needs a person" in texte and "dashboard" in texte, texte
    assert not any(_ouverts(m).values())


def _refusee(m, cle, i, bearer, attendu, **entetes):
    r = _rest(cle, VOIES[cle][i][1](m), bearer, **entetes)
    assert (r.status_code, r.json()["error"]) == (403, CODE), r.text
    assert attendu in r.json()["detail"]
    assert not any(_ouverts(m).values())


@pytest.mark.parametrize("bearer", [
    "azp~autre-app", "client_id~autre-app", "azp", f"azp~{TABLEAU}x", f"azp~{TABLEAU.upper()}",
    # Le bon identifiant chez un autre émetteur, dans les deux sens.
    f"client_id~{TABLEAU}~~{TENANT}", "client_id~spa-tenant"])
@pytest.mark.parametrize("cle,i", CAS)
def test_la_session_d_une_autre_application_n_ouvre_pas(m, cle, i, bearer):
    _refusee(m, cle, i, bearer, "pas depuis une autre application : connectez-vous à "
                                "https://tableau.exemple.test pour le faire")


@pytest.mark.parametrize("cle,i", CAS)
def test_une_consultation_en_tant_que_n_ouvre_pas(m, cle, i):
    """Lecture ou écriture, le compte consulté n'est pas celui de la personne."""
    db.upsert_user(OPERATEUR, email=f"{OPERATEUR}@exemple.test", name=OPERATEUR)
    db.set_user_role(OPERATEUR, "super_admin")
    _refusee(m, cle, i, f"{PERSONNE}~{OPERATEUR}", "sous son propre compte",
             **{"x-oto-view-as": SUB, "x-oto-view-as-write": "1"})


@pytest.mark.parametrize("pose", [None, "", " , "])
@pytest.mark.parametrize("cle,i", CAS)
def test_sans_tableau_de_bord_declare_rien_n_ouvre(m, cle, i, pose, monkeypatch):
    if pose is None:
        monkeypatch.delenv("OTO_DASHBOARD_CLIENT_IDS")
    else:
        monkeypatch.setenv("OTO_DASHBOARD_CLIENT_IDS", pose)
    _refusee(m, cle, i, PERSONNE, "réglage du serveur (OTO_DASHBOARD_CLIENT_IDS)")


def test_l_application_ne_se_lit_ni_dans_un_en_tete_ni_dans_le_corps(m):
    faux = {"client_id": TABLEAU, "azp": TABLEAU, "iss": f"{ANNUAIRE}/oidc"}
    entetes = faux | {"x-oto-client-id": TABLEAU, "origin": "https://tableau.exemple.test"}
    r = _rest("me.project", VOIES["me.project"][0][1](m) | faux, "azp", **entetes)
    # Une clé inconnue du corps se refuse d'elle-même ; sans elle, reste la garde.
    assert r.status_code == 400, r.text
    _refusee(m, "me.project", 0, "azp", "pas depuis une autre application", **entetes)


@pytest.mark.parametrize("bearer", [
    PERSONNE, f"azp~{TABLEAU}", f"client_id~spa-tenant~~{TENANT}"])
def test_l_application_se_lit_dans_les_claims_avec_son_emetteur(m, bearer):
    r = _rest("me.project", VOIES["me.project"][0][1](m), bearer)
    assert r.status_code == 200, r.text


def test_le_demarrage_dit_un_reglage_absent(monkeypatch, caplog):
    session_tableau_de_bord.avertir()
    assert caplog.records == []
    monkeypatch.delenv("OTO_DASHBOARD_CLIENT_IDS")
    session_tableau_de_bord.avertir()
    assert "OTO_DASHBOARD_CLIENT_IDS" in caplog.text
    assert "session_tableau_de_bord.avertir()" in SOURCES["server.py"]


@pytest.mark.parametrize("direct", [True, False], ids=["oto_call", "relais"])
@pytest.mark.parametrize("cle,i", CAS)
def test_un_appel_relaye_n_ouvre_pas(m, cle, i, direct, monkeypatch, session_de_personne):
    """`executer_cible`, le chemin commun de `oto_call` et des appels du serveur."""
    if not _cap(cle).mcp:
        pytest.skip("aucun outil")
    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: SUB)
    serveur = FastMCP("banc")
    _mcp_adapter.register(serveur, [_cap(cle)])

    async def _appeler():
        outil = await serveur.get_tool(_cap(cle).mcp)
        return await meta.executer_cible(outil, SUB, outil.name, outil.name,
                                         VOIES[cle][i][1](m), direct=direct)
    issue = asyncio.run(_appeler())
    assert not issue.ok and "needs a person" in str(issue), issue
    assert not any(_ouverts(m).values())


@pytest.mark.parametrize("cle,i", CAS)
def test_le_jeton_d_un_travail_programme_n_ouvre_pas(m, cle, i):
    """Tâche planifiée ou webhook : le travail tourne sous un jeton de délégation."""
    if not _cap(cle).rest_bindings():
        pytest.skip("aucune route")
    jeton = db.create_api_token(SUB, label="banc", kind="delegation", ttl_days=1)
    r = _rest(cle, VOIES[cle][i][1](m), jeton)
    assert r.status_code == 403, r.text
    assert not any(_ouverts(m).values())


@pytest.mark.parametrize("canal,nature", [
    (None, garde_admin.SESSION), ("autre", garde_admin.SESSION), ("rest", None),
    ("rest", garde_admin.JETON), ("rest", garde_admin.DELEGATION),
    ("rest", garde_admin.MACHINE), ("mcp", garde_admin.SESSION), (None, None)])
def test_une_origine_qui_n_est_pas_une_personne_est_refusee(canal, nature):
    # L'application du tableau de bord, posée partout : elle ne suffit jamais seule.
    pose = garde_admin.poser(garde_admin.Porteur(
        nature, SUB, client_id=TABLEAU, emetteur=f"{ANNUAIRE}/oidc") if nature else None)
    try:
        with pytest.raises(AuthzDenied) as e:
            _publication.reserver_a_une_personne(
                ResolvedCtx(sub=SUB, channel=canal), "this project", "Use the dashboard.")
    finally:
        garde_admin._PORTEUR_REST.reset(pose)
    assert (e.value.status, e.value.code) == (403, CODE)


# ── Les projets publiés ──────────────────────────────────────────────────────

def _publier(m, canal, mode="anonymous", outils=OUTILS):
    return P._project(ResolvedCtx(sub=SUB, org_id=m.org, channel=canal), P.ProjectInput(
        op="publish_mcp", project_id=m.pid, mcp_access=mode, mcp_slug="banc-ouvertures",
        mcp_tools=outils))


def test_changer_les_outils_d_un_projet_publie_suit_la_meme_regle(m, session_de_personne):
    _publier(m, "rest")
    with pytest.raises(AuthzDenied) as e:
        _publier(m, "mcp", outils=[*OUTILS, "fr_get"])
    assert e.value.code == CODE
    assert _ouverts(m)["projet"] == ("anonymous", OUTILS)
    _publier(m, "rest", outils=[*OUTILS, "fr_get"])
    assert _ouverts(m)["projet"] == ("anonymous", [*OUTILS, "fr_get"])


@pytest.mark.parametrize("canal", ["mcp", "rest", None])
def test_le_mode_org_ne_change_pas(m, canal, monkeypatch):
    from oto_mcp.auth import annuaire
    monkeypatch.setattr(annuaire, "ensure_api_resource", lambda *a, **k: None)
    assert _publier(m, canal, mode="org")["mcp_access"] == "org"


@pytest.mark.parametrize("canal", ["mcp", "rest", None])
def test_depublier_reste_ouvert(m, canal, session_de_personne):
    _publier(m, "rest")
    P._project(ResolvedCtx(sub=SUB, org_id=m.org, channel=canal),
               P.ProjectInput(op="unpublish_mcp", project_id=m.pid))
    assert _ouverts(m)["projet"] is None


# ── La couverture ────────────────────────────────────────────────────────────

GARDE = "reserver_a_une_personne"
#: Les fonctions de stockage qui ouvrent un contenu au-delà de l'org.
ECRITURES = {"set_project_mcp_publication", "set_doc_public", "make_public",
             "set_project_file_public", "publier", "publish_guide"}
#: D'autres objets qu'un projet, chacun sa propre règle. Liste fermée.
HORS_PROJET = {
    ("capabilities/docs/writes.py", "set_public"): "une page",
    ("capabilities/media_and_files.py", "_file_public"): "un fichier de projet",
    ("capabilities/partages_procedure.py", "_share_write"): "le lien d'une procédure",
    ("capabilities/guide_library.py", "_publish"): "la bibliothèque, lue avec un compte",
}
#: Ce qui referme.
REFERME = {("capabilities/projects.py", "unpublish_project_mcp")}
#: Où s'écrit, en base, ce qui ouvre : `(fichier, motif SQL)`.
SQL = [("db/projects.py", r"UPDATE projects SET[^;]*mcp_access\s*="),
       ("db/projects.py", r"SET public_token_enc = %s"),
       ("db/projects.py", r"UPDATE project_files SET public"),
       ("db/partages_procedure.py", r"INSERT INTO process_shares"),
       ("org_store/library.py", r"INSERT INTO guide_library")]

RACINE = pathlib.Path(oto_mcp.__file__).parent
SOURCES = {str(f.relative_to(RACINE)): f.read_text(encoding="utf-8")
           for f in RACINE.rglob("*.py") if "migrations" not in f.parts}


def _appels(fichier: str, noms: set) -> list:
    """`(fonction, ligne, nom)` des appels et des références à ces noms."""
    out = []
    for f in ast.walk(ast.parse(SOURCES[fichier])):
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out += [(f.name, n.lineno, getattr(n, "attr", None) or n.id)
                    for n in ast.walk(f) if isinstance(n, (ast.Attribute, ast.Name))
                    and (getattr(n, "attr", None) or getattr(n, "id", "")) in noms]
    return out


def test_toute_fonction_qui_ouvre_porte_la_garde_ou_est_connue():
    trouves, sans = set(), set()
    for fichier in SOURCES:
        if not any(e in SOURCES[fichier] for e in ECRITURES):
            continue
        gardes = {}
        for fonction, ligne, _ in _appels(fichier, {GARDE}):
            gardes[fonction] = min(ligne, gardes.get(fonction, ligne))
        if fichier.startswith(("db/", "org_store/")):
            continue        # le stockage lui-même : tenu par le test suivant
        # `publier` est un nom courant : seul celui des liens de procédure ouvre.
        ouvreurs = (ECRITURES if "partages_procedure" in SOURCES[fichier]
                    else ECRITURES - {"publier"})
        for fonction, ligne, nom in _appels(fichier, ouvreurs):
            trouves.add(nom)
            if not gardes.get(fonction, ligne) < ligne:
                sans.add((fichier, fonction))
    assert sans == set(HORS_PROJET) | REFERME
    assert trouves == ECRITURES


def test_ce_qui_ouvre_ne_s_ecrit_qu_a_un_endroit():
    for attendu, motif in SQL:
        assert [f for f, s in SOURCES.items() if re.search(motif, s)] == [attendu], motif


def test_toute_capacite_qui_peut_ouvrir_est_jouee_ici_et_declare_le_refus():
    peuvent = {c.key for c in CAPABILITIES
               if (403, CODE) in atteignables(c.handler).codes}
    assert CAPACITES_HORS_PROJET | LECTURES <= peuvent
    peuvent -= CAPACITES_HORS_PROJET | LECTURES
    assert peuvent == set(VOIES)
    for cap in map(_cap, peuvent):
        assert not cap.rest_bindings() or (403, CODE) in {
            (e.status, e.code) for e in cap.errors}, cap.key
