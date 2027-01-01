"""Rouvrir une app sans reprendre son HTML (`docs/apps.md` § Rouvrir une app sans
reprendre son HTML), contre un PostgreSQL réel : `op=get` omet un HTML que l'appelant dit
tenir, après avoir jugé l'accès comme à toute ouverture ; l'empreinte suit le HTML SERVI
(rôle, brouillon, restauration), et ne dit rien d'une section qu'on ne voit pas."""
from __future__ import annotations

import hashlib
import uuid

import pytest

from oto_mcp.capabilities._types import AuthzDenied

HTML = ('<main><h1>Desk</h1><section data-oto-section="admin">ADMIN-1</section>'
        '<script data-oto-section="*">start();</script></main>')
SANS_ADMIN = HTML.replace('<section data-oto-section="admin">ADMIN-1</section>', "")
ROLES = {"roles": {"admin": {"label": "Admin", "sections": ["admin"]},
                   "user": {"label": "User", "sections": []}},
         "default_role": "user"}


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


@pytest.fixture
def monde(live, monkeypatch):
    from oto_mcp import db, org_store
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities.apps_manifeste import forme
    monkeypatch.setattr(R.email, "send_resource_shared_email", lambda to, **kw: True)
    u = uuid.uuid4().hex[:8]
    m = {"auteur": f"auteur_{u}", "membre": f"membre_{u}"}
    for s in m.values():
        db.upsert_user(s, email=f"{s}@example.test")
    m["org"] = org_store.create_org(f"o_{u}", created_by=m["auteur"])
    org_store.add_org_member(m["org"], m["auteur"], "org_admin")
    clean, problems = forme({"tables": {}, **ROLES})
    assert problems == []
    app = db.apps.create(("user", m["auteur"]), m["org"], title=f"Desk {u}", manifest=clean,
                         html=HTML, thumbnail=None, by=m["auteur"])
    m["app"] = int(app["id"])
    _ressource(m, op="share", audience="person", email=f"{m['membre']}@example.test",
               role="contributor")
    return m


def _ctx(m, sub):
    from oto_mcp.capabilities._types import ResolvedCtx
    return ResolvedCtx(sub=sub, org_id=m["org"], channel="rest")


def _ressource(m, **kw):
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities.resources_v2 import ResourceInputV2
    return R._resources(_ctx(m, m["auteur"]), ResourceInputV2(
        resource_type="app", resource_id=str(m["app"]), **kw))


def _apps(m, qui, **kw):
    from oto_mcp.capabilities import apps as A
    return A._app(_ctx(m, m[qui]), A.AppInput(app_id=m["app"], **kw))


def _ouvrir(m, qui, tenu=None, **kw):
    return _apps(m, qui, op="get", html_version=tenu, **kw)["app"]


def _role(m, role):
    _apps(m, "auteur", op="set_role", principal_type="user", principal_id=m["membre"],
          role=role)


def _refus(m, qui, tenu, **kw):
    with pytest.raises(AuthzDenied) as e:
        _ouvrir(m, qui, tenu, **kw)
    return e.value.status, e.value.code


@pytest.mark.parametrize("qui", ["auteur", "membre"])
def test_tenu_le_html_est_omis_et_le_reste_est_servi_a_l_identique(monde, qui):
    entier = _ouvrir(monde, qui)
    assert entier["html_version"] == _sha(entier["html"]) and "html_unchanged" not in entier
    tenu = _ouvrir(monde, qui, entier["html_version"])
    assert tenu["html_unchanged"] is True and "html" not in tenu
    assert ({k: v for k, v in tenu.items() if k != "html_unchanged"}
            == {k: v for k, v in entier.items() if k != "html"})


@pytest.mark.parametrize("tenu", ["", "inconnue", _sha("autre")])
def test_une_empreinte_qui_n_est_pas_la_bonne_rend_le_html(monde, tenu):
    vue = _ouvrir(monde, "auteur", tenu)
    assert vue["html"] == HTML and "html_unchanged" not in vue


def test_le_reste_est_frais_quand_le_html_est_inchange(monde):
    v = _ouvrir(monde, "membre")["html_version"]
    _apps(monde, "auteur", op="update", title="Nouveau titre")
    vue = _ouvrir(monde, "membre", v)
    assert vue["html_unchanged"] is True and vue["title"] == "Nouveau titre"


def test_acces_retire_entre_deux_ouvertures(monde):
    v = _ouvrir(monde, "membre")["html_version"]
    _ressource(monde, op="unshare", audience="person",
               email=f"{monde['membre']}@example.test")
    # Le même refus, qu'on nomme ou non ce qu'on tient.
    assert _refus(monde, "membre", v) == _refus(monde, "membre", None) == (404, "unknown_app")


def test_org_suspendue_refuse_aussi_avec_l_empreinte(monde, monkeypatch):
    from oto_mcp import org_suspension
    v = _ouvrir(monde, "membre")["html_version"]

    def suspendue(org):
        raise AuthzDenied(403, "org_suspended", "suspended")
    monkeypatch.setattr(org_suspension, "exiger", suspendue)
    assert _refus(monde, "membre", v) == (403, "org_suspended")


def test_changer_de_role_rend_un_autre_html(monde):
    v = _ouvrir(monde, "membre")["html_version"]
    assert v == _sha(SANS_ADMIN)
    _role(monde, "admin")
    vue = _ouvrir(monde, "membre", v)
    assert vue["html"] == HTML and vue["html_version"] == _sha(HTML)
    # Et retour : ce qu'il tient du rôle large ne vaut plus.
    _role(monde, "user")
    vue = _ouvrir(monde, "membre", vue["html_version"])
    assert vue["html"] == SANS_ADMIN


def test_l_empreinte_ne_dit_rien_d_une_section_cachee(monde):
    v = _ouvrir(monde, "membre")["html_version"]
    vu_par_l_auteur = _ouvrir(monde, "auteur")["html_version"]
    _apps(monde, "auteur", op="patch", edits=[{"find": "ADMIN-1", "replace": "ADMIN-2"}])
    assert _ouvrir(monde, "auteur", vu_par_l_auteur)["html"].count("ADMIN-2") == 1
    assert _ouvrir(monde, "membre", v)["html_unchanged"] is True
    # Nommer l'empreinte du HTML ENTIER n'apprend rien : elle n'est pas la sienne.
    entier = _ouvrir(monde, "auteur")["html_version"]
    assert _ouvrir(monde, "membre", entier)["html"] == SANS_ADMIN


def test_le_refus_du_mode_strict_passe_avant_inchange(monde):
    from oto_mcp.db._conn import _connect
    v = _ouvrir(monde, "membre")["html_version"]
    # Une app écrite avant le mode strict : un script que rien ne classe.
    with _connect() as c:
        c.execute("UPDATE apps SET html = html || '<script>x()</script>' WHERE id = %s",
                  (monde["app"],))
    servi = _sha(SANS_ADMIN + "<script>x()</script>")
    for tenu in (v, servi):
        assert _refus(monde, "membre", tenu) == (403, "app_unavailable")


def test_l_apercu_d_un_role_a_l_empreinte_de_ce_role(monde):
    v = _ouvrir(monde, "auteur", as_role="user")["html_version"]
    assert v == _ouvrir(monde, "membre")["html_version"]
    assert _ouvrir(monde, "auteur", v)["html"] == HTML
    assert _refus(monde, "membre", v, as_role="admin") == (403, "as_role_editors_only")


def test_brouillon_et_vivant(monde):
    _apps(monde, "auteur", op="set_drafts", enabled=True)
    vivant = _ouvrir(monde, "auteur")["html_version"]
    _apps(monde, "auteur", op="patch", edits=[{"find": "Desk", "replace": "Bureau"}])
    # Tenir le vivant ne vaut pas pour le brouillon, ni l'inverse.
    d = _apps(monde, "auteur", op="get", draft=True, html_version=vivant)
    assert "Bureau" in d["app"]["html"] and d["target"] == "draft"
    brouillon = d["app"]["html_version"]
    d2 = _apps(monde, "auteur", op="get", draft=True, html_version=brouillon)
    assert d2["app"]["html_unchanged"] is True and "html" not in d2["app"]
    assert d2["draft"] == d["draft"] and d2["app"]["rev"] == d["app"]["rev"]
    assert _ouvrir(monde, "auteur", brouillon)["html"] == HTML
    # Le brouillon reste fermé à qui ne modifie pas l'app, empreinte juste comprise.
    assert _refus(monde, "membre", brouillon, draft=True) == (403, "draft_editors_only")
    # Publié, le brouillon EST le vivant : le HTML tenu vaut encore.
    _apps(monde, "auteur", op="publish", expected_rev=d["app"]["rev"])
    assert _ouvrir(monde, "auteur", brouillon)["html_unchanged"] is True
    assert "Bureau" in _ouvrir(monde, "membre", _sha(SANS_ADMIN))["html"]


def test_une_version_restauree_reprend_son_empreinte(monde):
    v1 = _ouvrir(monde, "auteur")["html_version"]
    _apps(monde, "auteur", op="patch", edits=[{"find": "Desk", "replace": "Bureau"}])
    v2 = _ouvrir(monde, "auteur", v1)["html_version"]
    assert v2 != v1
    (rev,) = _apps(monde, "auteur", op="revisions")["revisions"]
    _apps(monde, "auteur", op="restore", revision_id=rev["id"])
    assert _ouvrir(monde, "auteur", v2)["html"] == HTML
    assert _ouvrir(monde, "auteur", v1)["html_unchanged"] is True


@pytest.mark.parametrize("qui", ["auteur", "membre"])
def test_app_en_plusieurs_fichiers(monde, qui):
    avant = _ouvrir(monde, qui)
    _apps(monde, "auteur", op="split")
    # Découpée : un autre `rev`, les mêmes octets servis.
    vue = _ouvrir(monde, qui, avant["html_version"])
    assert vue["html_unchanged"] is True and vue["rev"] != avant["rev"]
    fichiers = _apps(monde, "auteur", op="files")["files"]
    _apps(monde, "auteur", op="put_source", path="fin.html", content="<p>fin</p>",
          after=fichiers[-1]["path"])
    vue = _ouvrir(monde, qui, avant["html_version"])
    assert vue["html"] == avant["html"] + "<p>fin</p>"
    assert vue["html_version"] == _sha(vue["html"])


def test_par_la_route_rest_la_cle_html_est_absente(monde):
    """Sur le fil, un HTML déjà tenu n'est pas `null` : la clé `html` n'y est pas."""
    import types

    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from oto_mcp import org_store
    from oto_mcp.api import routes as api_routes

    class Verificateur:
        async def verify_token(self, token):
            return types.SimpleNamespace(claims={"sub": monde["auteur"]})

    org_store.set_active_org(monde["auteur"], monde["org"])
    c = TestClient(Starlette(routes=list(api_routes.make_routes(Verificateur()))))
    # L'écran hôte : son origine est déclarée par l'instance (`conftest.ORIGINES_CORS`).
    c.headers.update({"Authorization": "Bearer jwt-de-test", "Origin": "https://manage.oto.cx"})

    def get(**kw):
        r = c.post("/api/me/apps", json={"op": "get", "app_id": monde["app"], **kw})
        assert r.status_code == 200, r.text
        return r.json()["app"]

    entier = get()
    tenu = get(html_version=entier["html_version"])
    assert tenu["html_unchanged"] is True and "html" not in tenu
