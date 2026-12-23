"""Un mode de publication en pause ne se publie pas et n'est pas servi.

Sur une vraie base : chaque voie de publication, les deux faces, et le chemin HTTP réel
(`HostDispatch`, garde de certificat). Les autres modes gardent leur comportement.
"""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from oto_mcp import db, org_store, subdomain_project as sp
from oto_mcp.anon_visibility import face_anonyme
from oto_mcp.auth import annuaire
from oto_mcp.capabilities import projects as P
from oto_mcp.capabilities import resources as R
from oto_mcp.capabilities import resources_v2 as R2
from oto_mcp.capabilities._authz import RESOURCE_GOVERN
from oto_mcp.capabilities._types import AuthzDenied, RawCtx, ResolvedCtx
from oto_mcp.capabilities.registry import CAPABILITIES
from oto_mcp.db import projects as db_projects

from _mcp_app import static_mcp
from test_face_anonyme_un_registre import _ENTETES, _INIT, _Session

pytestmark = pytest.mark.usefixtures("cle_maitre", "session_de_personne")

CODE = "secret_link_paused"
PROPRIO = "u-pause-proprio"
OUTILS = ["fr_search"]
_D = "oto.test"


@pytest.fixture(scope="module")
def monde(live):
    db.upsert_user(PROPRIO, email=f"{PROPRIO}@exemple.test", name=PROPRIO)
    org = org_store.create_org("Org", created_by=PROPRIO)
    org_store.add_org_member(org, PROPRIO, "org_admin")
    pid = int(db.create_project("org", str(org), "Projet", created_by=PROPRIO))
    return {"org": org, "pid": pid}


@pytest.fixture
def projet(monde, monkeypatch):
    """`(ctx, id)` d'un projet d'org non publié, rendu tel."""
    monkeypatch.setenv("OTO_PROJECT_DOMAIN", _D)
    monkeypatch.setattr(annuaire, "ensure_api_resource", lambda *a, **k: None)
    db.set_project_mcp_publication(monde["pid"], slug=None, access="off", tools=[])
    yield monde["org"], monde["pid"]
    db.set_project_mcp_publication(monde["pid"], slug=None, access="off", tools=[])
    db.unarchive_project(monde["pid"])


def _par_projet(canal, org, pid, mode, **kw):
    return P._project(ResolvedCtx(sub=PROPRIO, org_id=org, channel=canal),
                      P.ProjectInput(op="publish_mcp", project_id=pid, mcp_access=mode,
                                     mcp_tools=OUTILS, **kw))


def _par_ressource(modele, canal, org, pid, audience, **kw):
    inp = modele(op="share", resource_type="project", resource_id=str(pid),
                 audience=audience, **kw)
    ctx = RESOURCE_GOVERN()(RawCtx(sub=PROPRIO), inp)
    return R._resources(ResolvedCtx(sub=ctx.sub, org_id=org, channel=canal), inp)


VOIES = {
    "oto_project": lambda c, o, p: _par_projet(c, o, p, "secret"),
    "oto_project_sans_tableaux": lambda c, o, p: _par_projet(
        c, o, p, "secret", mcp_expose_datastore=False),
    "oto_resource": lambda c, o, p: _par_ressource(
        R.ResourceInput, c, o, p, "secret", mcp_tools=OUTILS),
    "oto_resource_v2": lambda c, o, p: _par_ressource(
        R2.ResourceInputV2, c, o, p, "secret", mcp_tools=OUTILS),
}


def _publication(pid) -> tuple:
    p = db.get_project_by_id(pid)
    return p["mcp_access"], p["mcp_slug"], p["mcp_tools"]


# ── Publier ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("canal", ["mcp", "rest"])
@pytest.mark.parametrize("voie", VOIES)
def test_chaque_voie_refuse_et_n_ecrit_rien(projet, voie, canal):
    org, pid = projet
    with pytest.raises(AuthzDenied) as e:
        VOIES[voie](canal, org, pid)
    assert (e.value.status, e.value.code) == (403, CODE)
    assert "pour l'instant" in str(e.value)
    assert "personnes nommées" in str(e.value) and "`org`" in str(e.value)
    assert _publication(pid) == ("off", None, [])


@pytest.mark.parametrize("voie", VOIES)
def test_une_publication_en_place_ne_bouge_pas(projet, voie):
    org, pid = projet
    db.set_project_mcp_publication(pid, slug="en-place", access="anonymous", tools=OUTILS)
    with pytest.raises(AuthzDenied):
        VOIES[voie]("rest", org, pid)
    assert _publication(pid) == ("anonymous", "en-place", OUTILS)


def test_le_coeur_commun_refuse_sans_passer_par_une_capacite(projet):
    _, pid = projet
    with pytest.raises(AuthzDenied) as e:
        P.publish_project_mcp(ResolvedCtx(sub=PROPRIO, channel="rest"),
                              db.get_project_by_id(pid), access_mode="secret",
                              mcp_slug=None, mcp_tools=OUTILS)
    assert e.value.code == CODE


@pytest.mark.parametrize("mode", ["anonymous", "org"])
def test_les_autres_modes_se_publient(projet, mode):
    org, pid = projet
    out = _par_projet("rest", org, pid, mode, mcp_slug="demo-pause")
    assert out["mcp_access"] == mode
    assert out["mcp_url"] == f"https://demo-pause.mcp.{_D}/mcp" and out["share_url"] is None


@pytest.mark.parametrize("modele", [R.ResourceInput, R2.ResourceInputV2])
def test_l_audience_public_se_publie(projet, modele):
    org, pid = projet
    _par_ressource(modele, "rest", org, pid, "public", mcp_slug="demo-pause", mcp_tools=OUTILS)
    assert _publication(pid) == ("anonymous", "demo-pause", OUTILS)


# ── Servir ───────────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    mcp = static_mcp()
    app = sp.HostDispatch(mcp.http_app(), face_anonyme(mcp))
    with TestClient(app) as c:
        yield c


def _poser(pid, mode, slug):
    db.set_project_mcp_publication(pid, slug=slug, access=mode, tools=OUTILS,
                                   expose_datastore=True, expose_docs=True)


def _tls(hote) -> int:
    return TestClient(Starlette(routes=sp.make_routes())).get(
        "/api/mcp/tls-check", params={"domain": hote}).status_code


def _reponses(client, hote) -> list:
    """Ce que voient un client MCP et un navigateur à cette adresse."""
    mcp = client.post("/mcp", headers={**_ENTETES, "host": hote}, json=_INIT)
    pages = [client.get(chemin, headers={"host": hote, "accept": "text/html"})
             for chemin in ("/", "/docs/1", "/mcp")]
    return [mcp.status_code, *((r.status_code, r.text) for r in pages), _tls(hote)]


@pytest.mark.parametrize("domaine", ["share", "mcp"])
def test_un_projet_en_pause_repond_comme_un_nom_inconnu(projet, client, domaine):
    _, pid = projet
    _poser(pid, "secret", "encore-la")
    assert db.get_project_by_mcp_slug("encore-la") is None
    assert (_reponses(client, f"encore-la.{domaine}.{_D}")
            == _reponses(client, f"jamais-vu.{domaine}.{_D}"))
    assert _tls(f"encore-la.{domaine}.{_D}") == 404


def test_une_session_ouverte_avant_la_pause_n_est_plus_servie(projet, client, monkeypatch):
    _, pid = projet
    _poser(pid, "secret", "encore-la")
    with monkeypatch.context() as m:
        m.setattr(db_projects, "MCP_ACCESS_EN_PAUSE", ())
        s = _Session(client, f"encore-la.share.{_D}")
        assert "fr_search" in s.outils()
    r = s._post({"jsonrpc": "2.0", "id": 9, "method": "tools/list", "params": {}})
    assert (r.status_code, r.json()["error"]) == (404, "not_found")


@pytest.mark.parametrize("mode", ["anonymous", "org"])
def test_les_autres_modes_sont_servis(projet, client, mode):
    _, pid = projet
    _poser(pid, mode, "toujours-la")
    hote = f"toujours-la.mcp.{_D}"
    assert db.get_project_by_mcp_slug("toujours-la")["mcp_access"] == mode
    assert _tls(hote) == 200
    if mode == "anonymous":
        assert _Session(client, hote).outils() == OUTILS
    else:
        assert sp.valid_org_audience(f"https://{hote}/mcp")


# ── Refermer ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("voie", ["oto_project", "oto_resource"])
def test_un_projet_en_pause_se_depublie(projet, voie):
    org, pid = projet
    _poser(pid, "secret", "encore-la")
    if voie == "oto_project":
        P._project(ResolvedCtx(sub=PROPRIO, org_id=org),
                   P.ProjectInput(op="unpublish_mcp", project_id=pid))
    else:
        _par_ressource(R.ResourceInput, "rest", org, pid, "private")
    assert _publication(pid) == ("off", None, [])


def test_desarchiver_ne_ressert_pas_un_projet_en_pause(projet):
    org, pid = projet
    _poser(pid, "secret", "encore-la")
    ctx = ResolvedCtx(sub=PROPRIO, org_id=org)
    P._project(ctx, P.ProjectInput(op="archive", project_id=pid, confirm=True))
    P._project(ctx, P.ProjectInput(op="unarchive", project_id=pid))
    assert db.get_project_by_mcp_slug("encore-la") is None


# ── Ce qui est servi du contrat ──────────────────────────────────────────────

@pytest.mark.parametrize("outil", ["oto_project", "oto_resource", "oto_resource_v2"])
def test_la_description_annonce_la_pause_et_le_refus_est_declare(outil):
    cap = next(c for c in CAPABILITIES if c.mcp == outil)
    assert "paused for now" in cap.description and CODE in cap.description
    assert not any(t in cap.description for t in ("anonymous|secret", "`public`/`secret`",
                                                  "public/secret", "SECRET only"))
    assert (403, CODE) in {(e.status, e.code) for e in cap.errors}


# ── Le nom d'un mode en pause ────────────────────────────────────────────────

NOM = "acme-0123456789abcdef0123456789abcdef"


def test_la_vue_dit_la_pause_sans_nom_ni_adresse(projet):
    org, pid = projet
    _poser(pid, "secret", NOM)
    db.log_project_activity(pid, PROPRIO, "project.publish_mcp", f"secret:{NOM}")
    ctx = ResolvedCtx(sub=PROPRIO, org_id=org)
    vue = P._project(ctx, P.ProjectInput(op="get", project_id=pid))
    assert vue["mcp_access"] == "secret" and "en pause" in vue["visible_to"]
    assert "qui a l'URL" not in vue["visible_to"]
    assert (vue["mcp_slug"], vue["mcp_url"], vue["share_url"]) == (None, None, None)
    liste = P._project(ctx, P.ProjectInput(op="list"))
    histoire = P._project(ctx, P.ProjectInput(op="activity", project_id=pid))
    assert histoire["activity"][0]["detail"] == "secret"
    assert str(pid) in str(liste) and NOM not in f"{vue}{liste}{histoire}"


@pytest.mark.parametrize("mode", ["anonymous", "org"])
@pytest.mark.parametrize("porte,nom", [
    ("secret", "encore-la"), ("secret", NOM), ("off", NOM), ("off", "mcp-" + "0" * 32)])
def test_un_autre_mode_ne_reprend_pas_un_nom_du_lien_secret(projet, mode, porte, nom):
    org, pid = projet
    if porte == "secret":
        _poser(pid, "secret", nom)
    avant = _publication(pid)
    with pytest.raises(AuthzDenied) as e:
        _par_projet("rest", org, pid, mode, mcp_slug=f" {nom.upper()} ")
    assert (e.value.status, e.value.code) == (400, "bad_slug")
    assert _publication(pid) == avant
    assert _par_projet("rest", org, pid, mode, mcp_slug="nom-neuf")["mcp_slug"] == "nom-neuf"


@pytest.mark.parametrize("mode", ["anonymous", "org"])
@pytest.mark.parametrize("nom", [
    "rapport-202612280930", "acme-0123456789ab", "acme-facade", "acme-" + "a" * 31,
    "acme-" + "a" * 33])
def test_un_nom_ordinaire_se_publie(projet, mode, nom):
    org, pid = projet
    assert _par_projet("rest", org, pid, mode, mcp_slug=nom)["mcp_slug"] == nom


def test_un_nom_d_une_autre_forme_que_porte_la_ligne_ne_se_reprend_pas(projet):
    org, pid = projet
    _poser(pid, "secret", "acme-202612280930")
    with pytest.raises(AuthzDenied) as e:
        _par_projet("rest", org, pid, "org", mcp_slug="acme-202612280930")
    assert (e.value.status, e.value.code) == (400, "bad_slug")


def test_republier_en_secret_prend_un_nom_neuf(projet, sans_mode_en_pause):
    org, pid = projet
    noms = {_par_projet("rest", org, pid, "secret")["mcp_slug"] for _ in range(3)}
    assert len(noms) == 3 and all(db_projects._SLUG_SECRET_RE.search(n) for n in noms)
