"""Le jeton qui ne fait que lire une org reste dans cette org : ni une autre org de son
porteur, ni l'objet d'une personne, quels que soient les réglages des verrous et le rôle
de plateforme du porteur."""
from __future__ import annotations

import pytest

import _banc_lecture_d_org as banc
from _banc_lecture_d_org import http, monde  # noqa: F401
from oto_mcp import db, org_store, ownership, roles, verrou_org


@pytest.fixture(params=[("enforce", "member"), ("report", "super_admin"),
                        ("off", "super_admin"), ("off", "member")],
                ids=lambda p: "-".join(p), autouse=True)
def reglage(request, monde, monkeypatch):  # noqa: F811
    mode, role = request.param
    monkeypatch.setenv("OTO_VERROU_ORG_DELEGATION", mode)
    monkeypatch.setenv("OTO_VERROU_ROLES_PLATEFORME", mode)
    db.set_user_role(banc.ADMIN, role)
    yield request.param
    db.set_user_role(banc.ADMIN, "member")


def _objets(lot, procedure) -> list[tuple]:
    """Chaque façon de désigner par son identifiant un objet que l'org ne possède pas."""
    p, d, t, r = "/api/me/projects", "/api/me/docs", "/api/datastores", "/api/resources"
    return [
        ("POST", p, {"op": "get", "project_id": lot.projet}),
        ("GET", f"{p}/{lot.projet}/files", None),
        ("GET", f"{p}/{lot.projet}/files/{lot.fichier}", None),
        ("POST", d, {"op": "list", "project_id": lot.projet}),
        ("POST", d, {"op": "get", "doc_id": lot.page}),
        ("GET", f"{d}/{lot.page}/comments", None),
        ("GET", f"{t}/{lot.tableau}", None),
        ("GET", f"{t}/{lot.tableau}/schema", None),
        ("GET", f"{t}/{lot.tableau}/rows", None),
        ("GET", f"{t}/{lot.tableau}/comments/counts?row_ids={lot.ligne}", None),
        ("GET", f"{t}/{lot.tableau}/rows/{lot.ligne}/comments", None),
        ("GET", f"/api/me/guides/{procedure}", None),
        ("GET", f"/api/me/processes/{procedure}/comments", None),
        *[("POST", r, {"op": "get", "resource_type": g, "resource_id": str(i)})
          for g, i in (("project", lot.projet), ("doc", lot.page), ("app", lot.app),
                       ("datastore_namespace", lot.tableau), ("procedure", procedure))],
    ]


@pytest.mark.parametrize("a_qui", ["ailleurs", "ailleurs_equipe", "perso", "perso_membre"])
def test_un_objet_hors_de_l_org_est_introuvable(monde, http, a_qui):  # noqa: F811
    """Une autre org du porteur (dont un projet et un tableau PARTAGÉS à l'org lue), l'une de
    ses équipes, un objet personnel du porteur, celui d'un membre partagé au porteur."""
    procedure = (monde.procedure_ailleurs if a_qui.startswith("ailleurs")
                 else monde.procedure_perso)
    jeton = banc.jeton(monde)
    for verbe, chemin, corps in _objets(getattr(monde, a_qui), procedure):
        r = banc.appeler(http, jeton, verbe, chemin, org=monde.a, corps=corps)
        assert r.status_code in (403, 404), (chemin, corps, r.text)
        for temoin in (banc.PERSO, banc.AILLEURS):
            assert temoin not in r.text, (chemin, corps, r.text)


def test_les_listes_ne_rendent_que_l_org(monde, http):  # noqa: F811
    jeton = banc.jeton(monde)
    for (verbe, _), chemin, corps in banc.requetes(monde):
        r = banc.appeler(http, jeton, verbe, chemin, org=monde.a, corps=corps)
        assert r.status_code == 200, (chemin, corps, r.text)
        for temoin in (banc.PERSO, banc.AILLEURS):
            assert temoin not in r.text, (chemin, corps, r.text)
    tableaux = banc.appeler(http, jeton, "GET", "/api/datastores", org=monde.a).json()
    assert len(tableaux["datastores"]) == 2


@pytest.mark.parametrize("chemin", ["/api/orgs/{b}", "/api/orgs/{b}/groups",
                                    "/api/orgs/{b}/transfer-scope",
                                    "/api/orgs/{b}/scheduled-emails",
                                    "/api/orgs/{b}/usage/tools",
                                    "/api/orgs/{b}/guides/org/readme",
                                    "/api/groups/{equipe_b}/instructions"])
def test_une_autre_org_dans_le_chemin_est_refusee(monde, http, chemin):  # noqa: F811
    r = banc.appeler(http, banc.jeton(monde), "GET", chemin.format(**vars(monde)), org=monde.a)
    assert (r.status_code, r.json()["details"]["reason"]) == (403, "org_scope_other_org")


@pytest.mark.parametrize("entetes,raison", [
    ({}, "org_scope_header"), ({"x-oto-org": "{b}"}, "org_scope_other_org"),
    ({"x-oto-org": "{a}, {b}"}, "org_scope_other_org"),
    *(({"x-oto-org": "{a}", h: v}, "org_scope_header") for h, v in (
        ("x-oto-view-as", banc.MEMBRE), ("x-oto-view-as-write", "1"),
        ("x-oto-run", "r"), ("x-oto-group", "1")))])
def test_les_en_tetes_de_contexte(monde, http, entetes, raison):  # noqa: F811
    poses = {k: v.format(**vars(monde)) for k, v in entetes.items()}
    r = banc.appeler(http, banc.jeton(monde), "GET", "/api/datastores", **poses)
    assert (r.status_code, r.json()["error"]) == (403, "token_scope_forbidden"), r.text
    assert r.json()["details"]["reason"] == raison


def test_le_jeton_ne_se_presente_que_dans_l_en_tete(monde, http):  # noqa: F811
    """Même sur la route qui lit un jeton dans son adresse."""
    from oto_mcp.api import base
    from starlette.requests import Request
    import asyncio
    jeton = banc.jeton(monde)
    req = Request({"type": "http", "method": "GET", "path": "/api/datastores", "scheme": "http",
                   "server": ("t", 80), "http_version": "1.1", "root_path": "",
                   "query_string": f"token={jeton}".encode(), "path_params": {},
                   "headers": [(b"x-oto-org", str(monde.a).encode())]})
    sub, err = asyncio.run(base._authenticate(req, banc.Session(), allow_query_token=True))
    assert sub is None and b"org_scope_header" in err.body
    r = http.get(f"/api/datastores?token={jeton}", headers={"x-oto-org": str(monde.a)})
    assert r.status_code == 401


def test_le_verrou_de_lecture_ne_fait_pas_un_travail_heberge(monde):  # noqa: F811
    verrou = verrou_org.depuis_ligne(db.verify_api_token(banc.jeton(monde)))
    verrou_org.poser(verrou)
    try:
        assert verrou_org.travail_de_la_requete() is None
        assert verrou_org.org_lue() == monde.a
        assert set(ownership.active_org_principals(banc.ADMIN, monde.a)) == {
            ("org", str(monde.a)), ("group", str(monde.equipe))}
    finally:
        verrou_org.poser(None)


def test_aucun_reglage_ne_desserre_le_verrou_de_lecture(monde):  # noqa: F811
    """Les gardes qui lisent le verrou elles-mêmes, sans passer par `ownership` : l'org d'un
    côté, les rôles de plateforme de l'autre. Le réglage, lui, vaut toujours pour un travail."""
    ligne = db.verify_api_token(banc.jeton(monde))
    lecture = verrou_org.depuis_ligne(ligne)
    verrou_org.poser(lecture)
    try:
        assert verrou_org.courant() is lecture
        assert roles.effective_org_role(banc.ADMIN, monde.b) is None
        assert verrou_org.borne(banc.ADMIN, route="essai", ecart=True) is lecture
        assert verrou_org.interdit(banc.ADMIN, route="essai")
        with pytest.raises(verrou_org.HorsVerrou):
            verrou_org.exiger(banc.ADMIN, monde.b, route="essai")
        assert verrou_org.role_plateforme(banc.ADMIN, "super_admin") == "member"
        verrou_org.poser(verrou_org.Verrou(sub=banc.ADMIN, org_id=monde.a, job_id=1))
        assert (verrou_org.courant() is None) == (verrou_org.mode() == "off")
        assert verrou_org.interdit(banc.ADMIN, route="essai") == (
            verrou_org.mode() == "enforce")
    finally:
        verrou_org.poser(None)


def test_le_role_se_lit_en_base_a_chaque_requete(monde, http, reglage):  # noqa: F811
    """Rôle retiré : refus dès la requête suivante, super administrateur compris."""
    jeton = banc.jeton(monde)

    def lire():
        return banc.appeler(http, jeton, "GET", "/api/datastores", org=monde.a)
    assert lire().status_code == 200
    org_store.add_org_member(monde.a, banc.COLLEGUE, "org_admin")
    org_store.add_org_member(monde.a, banc.ADMIN, "org_member")
    try:
        r = lire()
        assert (r.status_code, r.json()["details"]["reason"]) == (403, "org_scope_role_lost")
    finally:
        org_store.add_org_member(monde.a, banc.ADMIN, "org_admin")
        org_store.add_org_member(monde.a, banc.COLLEGUE, "org_member")
    assert lire().status_code == 200
