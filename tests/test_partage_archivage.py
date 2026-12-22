"""Archiver un projet publié retire sa publication ; le désarchiver ne la rouvre pas.

Sur une vraie base, par le chemin servi d'`oto_project` (autz déclarée puis handler).
"""
from __future__ import annotations

import pytest

from oto_mcp import db, org_store
from oto_mcp.capabilities import projects as P, resources
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.capabilities.registry import CAPABILITIES

# La mécanique vaut pour les trois modes, y compris celui qui est en pause.
pytestmark = pytest.mark.usefixtures("sans_mode_en_pause", "session_de_personne")

SUB = "u-arch-p"
SLUG = "banc-archive-en-place"
DEPUBLIE = {"mcp_slug": SLUG, "mcp_access": "off", "mcp_tools": [],
            "mcp_expose_datastore": False, "mcp_expose_datastore_write": False,
            "mcp_expose_docs": False}

SANS_NOM = {**DEPUBLIE, "mcp_slug": None}


@pytest.fixture(scope="module")
def monde(live):
    db.upsert_user(SUB, email=f"{SUB}@exemple.test", name=SUB)
    org = org_store.create_org("Org des archives", created_by=SUB)
    org_store.add_org_member(org, SUB, "org_admin")
    return org, int(db.create_project("org", str(org), "Projet", created_by=SUB))


@pytest.fixture
def pid(monde):
    db.unarchive_project(monde[1])
    db.set_project_mcp_publication(monde[1], slug=SLUG, access="secret", tools=[])
    db.set_project_mcp_publication(monde[1], slug=None, access="off", tools=[])
    assert _publication(monde[1]) == SANS_NOM
    return monde[1]


def _publier(pid, mode="secret"):
    secret = mode == "secret"
    db.set_project_mcp_publication(pid, slug=SLUG, access=mode, tools=["fr_search"],
                                   expose_datastore=secret, expose_datastore_write=secret,
                                   expose_docs=secret)


def _appel(monde, op, **args):
    return P._project(ResolvedCtx(sub=SUB, org_id=monde[0], channel="rest"),
                      P.ProjectInput(op=op, project_id=monde[1], **args))


def _publication(pid):
    row = db.get_project_by_id(pid)
    return {k: row[k] for k in DEPUBLIE}


@pytest.mark.parametrize("mode", ["secret", "anonymous", "org"])
def test_archiver_depublie_et_desarchiver_ne_rouvre_pas(monde, pid, mode):
    _publier(pid, mode)
    assert db.get_project_by_mcp_slug(SLUG)["id"] == pid
    coupe = SANS_NOM if mode == "secret" else DEPUBLIE
    assert _appel(monde, "archive")["unpublished"] is True
    assert _publication(pid) == coupe
    assert db.get_project_by_mcp_slug(SLUG) is None
    assert _appel(monde, "unarchive")["unarchived"] is True
    assert _publication(pid) == coupe
    assert db.get_project_by_mcp_slug(SLUG) is None
    actions = [a["action"] for a in db.list_project_activity(pid)][:3]
    assert actions == ["project.unarchive", "project.unpublish_mcp", "project.archive"]


@pytest.mark.parametrize("mode", ["secret", "anonymous", "org"])
def test_meme_etat_que_la_depublication(monde, pid, mode):
    _publier(pid, mode)
    _appel(monde, "unpublish_mcp")
    assert _publication(pid) == (SANS_NOM if mode == "secret" else DEPUBLIE)


@pytest.mark.parametrize("mode", ["secret", "anonymous", "org"])
def test_desarchiver_rend_toujours_un_projet_non_publie(monde, pid, mode):
    db.archive_project(pid)
    _publier(pid, mode)
    assert _appel(monde, "unarchive")["unarchived"] is True
    assert _publication(pid) == (SANS_NOM if mode == "secret" else DEPUBLIE)


# ── Le nom d'un projet non publié ────────────────────────────────────────────

GESTES = pytest.mark.parametrize("gestes", [
    ["archive"], ["archive", "unarchive"], ["unpublish_mcp"]], ids="-".join)


@pytest.fixture(scope="module")
def ailleurs(live):
    db.upsert_user("u-arch-q", email="u-arch-q@exemple.test", name="u-arch-q")
    org = org_store.create_org("Une autre org", created_by="u-arch-q")
    org_store.add_org_member(org, "u-arch-q", "org_admin")
    return org, int(db.create_project("org", str(org), "Ailleurs", created_by="u-arch-q"))


@GESTES
@pytest.mark.parametrize("mode", ["anonymous", "org"])
def test_le_nom_reste_refuse_aux_autres_projets(monde, pid, ailleurs, mode, gestes):
    _publier(pid, mode)
    for geste in gestes:
        _appel(monde, geste)
    voisin = int(db.create_project("org", str(monde[0]), "Voisin", created_by=SUB))
    for sub, org, autre in (("u-arch-q", *ailleurs), (SUB, monde[0], voisin)):
        for acces in ("anonymous", "org"):
            with pytest.raises(AuthzDenied) as e:
                P._project(ResolvedCtx(sub=sub, org_id=org, channel="rest"), P.ProjectInput(
                    op="publish_mcp", project_id=autre, mcp_access=acces, mcp_slug=SLUG,
                    mcp_tools=["fr_search"]))
            assert (e.value.status, e.value.code) == (409, "slug_taken")
        assert _publication(autre) == SANS_NOM
    db.archive_project(voisin)


@pytest.mark.parametrize("gestes", [["archive", "unarchive"], ["unpublish_mcp"]], ids="-".join)
@pytest.mark.parametrize("mode", ["anonymous", "org"])
def test_le_projet_reprend_son_nom(monde, pid, mode, gestes):
    _publier(pid, mode)
    for geste in gestes:
        _appel(monde, geste)
    vue = _appel(monde, "publish_mcp", mcp_access=mode, mcp_slug=SLUG, mcp_tools=["fr_search"])
    assert (vue["mcp_slug"], vue["mcp_access"]) == (SLUG, mode)
    assert db.get_project_by_mcp_slug(SLUG)["id"] == pid


@GESTES
@pytest.mark.parametrize("mode", ["anonymous", "org"])
def test_un_nom_reserve_ne_s_annonce_pas(monde, pid, mode, gestes):
    jamais = _appel(monde, "get")["visible_to"]
    _publier(pid, mode)
    assert _appel(monde, "get")["mcp_slug"] == SLUG
    for geste in gestes:
        rendu = _appel(monde, geste)
        assert SLUG not in str(rendu)
    vue = _appel(monde, "get")
    assert (vue["mcp_slug"], vue["mcp_url"], vue["share_url"]) == (None, None, None)
    assert (vue["mcp_access"], vue["visible_to"]) == ("off", jamais)
    ctx = ResolvedCtx(sub=SUB, org_id=monde[0], channel="rest")
    listes = [P._project(ctx, P.ProjectInput(op="list", fields=["*"], archived=archives))
              for archives in (None, True)]
    listes += [resources._resources(ctx, resources.ResourceInput(
        resource_type="project", **args)) for args in (
            {"op": "list"}, {"op": "get", "resource_id": str(pid)})]
    assert f"'id': {pid}," in str(listes[:2]) and SLUG not in str(listes)
    assert SLUG not in str(db.list_published_mcp_projects())
    assert db.get_project_by_mcp_slug(SLUG) is None


def test_desarchiver_un_projet_vivant_ne_touche_pas_sa_publication(monde, pid):
    _publier(pid)
    assert _appel(monde, "unarchive")["unarchived"] is False
    assert _publication(pid)["mcp_slug"] == SLUG


def test_archiver_un_projet_non_publie_le_dit(monde, pid):
    db.set_project_mcp_publication(pid, slug=None, access="off", tools=[])
    assert _appel(monde, "archive")["unpublished"] is False


# ── Un projet archivé ne se publie pas ───────────────────────────────────────

def _par_projet(monde, mode):
    return _appel(monde, "publish_mcp", mcp_access=mode, mcp_tools=["fr_search"],
                  mcp_slug="banc-archive")


def _par_ressource(monde, mode):
    return resources._resources(
        ResolvedCtx(sub=SUB, org_id=monde[0], channel="rest"),
        resources.ResourceInput(op="share", resource_type="project",
                                resource_id=str(monde[1]),
                                audience="public" if mode == "anonymous" else mode,
                                mcp_tools=["fr_search"], mcp_slug="banc-archive"))


@pytest.mark.parametrize("porte,mode", [
    (_par_projet, "secret"), (_par_projet, "anonymous"), (_par_projet, "org"),
    (_par_ressource, "secret"), (_par_ressource, "anonymous")])
def test_un_projet_archive_ne_se_publie_pas(monde, pid, porte, mode):
    db.archive_project(pid)
    with pytest.raises(AuthzDenied) as e:
        porte(monde, mode)
    assert (e.value.status, e.value.code) == (409, "project_archived")
    assert _publication(pid) == SANS_NOM
    db.unarchive_project(pid)
    porte(monde, mode)
    assert _publication(pid)["mcp_access"] == mode
    db.set_project_mcp_publication(pid, slug=None, access="off", tools=[])


@pytest.mark.parametrize("cle", ["me.project", "resources.govern", "resources.govern.v2"])
def test_le_refus_est_declare_par_chaque_porte(cle):
    porte = next(c for c in CAPABILITIES if c.key == cle)
    assert "project_archived" in {e.code for e in porte.errors}
