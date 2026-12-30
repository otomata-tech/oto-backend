"""La lecture seule d'une consultation se juge sur la ROUTE servie.

Toute la table servie (`make_routes` : routes du registre et routes écrites à la main) est
parcourue à travers le vrai `ViewAsMiddleware`, dans son ordre réel, chaque point d'entrée
remplacé par un témoin. Les rôles sont doublés, sans base. Ce qui se vérifie : seules les
lectures d'une route qui déclare `op` passent sans accord, tout le reste est une écriture,
et une écriture acceptée est marquée comme telle.
"""
from __future__ import annotations

import dataclasses
import json
import re
import typing

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from oto_mcp import access, db, org_store
from oto_mcp.api import routes as api_routes, routes_a_op
from oto_mcp.capabilities import registry

ORG = 270
OPERATEUR, SUPER, ADMIN_ORG, CIBLE = "u-operateur", "u-super", "u-admin", "u-cible"
VUE = {"X-Oto-View-As": CIBLE}
VUE_BORNEE = {**VUE, "X-Oto-Org": str(ORG)}
INSPECTION = {"X-Oto-Org": "999"}
ACCORD = {"X-Oto-View-As-Write": "1"}

#: Les routes non-GET qui servent AUSSI des lectures. Une route neuve s'ajoute ici à la
#: main : on décide qu'elle se lit en consultation, on ne le découvre pas.
ROUTES_A_LECTURES = {
    "/api/admin/connectors/settings", "/api/admin/outreach", "/api/admin/runner/workers",
    "/api/admin/usage/notify-reporters", "/api/me/apps", "/api/me/docs",
    "/api/me/functions", "/api/me/kb", "/api/me/projects", "/api/me/recipes",
    "/api/me/runner/fleets", "/api/me/runner/jobs", "/api/me/runner/triggers",
    "/api/me/runs/thread", "/api/org-erasures/confirmation", "/api/orgs/{id}/erasure",
    "/api/resources", "/api/resources/v2",
}

#: Ce que le tableau de bord lit autrement qu'en GET (son client REST, `api/console.ts`).
LECTURES_DU_TABLEAU_DE_BORD = [
    ("/api/me/projects", ("list", "get", "list_templates", "activity", "runs", "handoff",
                          "inventory")),
    ("/api/me/docs", ("list", "get", "revisions", "backlinks", "shared_with_me")),
    ("/api/me/kb", ("get",)),
    ("/api/me/runs/thread", ("read",)),
    ("/api/me/runner/jobs", ("list", "get")),
    ("/api/me/runner/fleets", ("list", "get", "state")),
    ("/api/me/runner/triggers", ("list", "get", "deliveries")),
    ("/api/resources", ("list", "get")),
    ("/api/admin/outreach", ("audience", "preview", "journal", "optouts")),
]


def _table() -> list[Route]:
    return list(api_routes.make_routes(None))


def _concret(chemin: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", chemin)


def _non_get() -> list[tuple[str, str]]:
    return [(m, r.path) for r in _table() for m in sorted(r.methods - {"GET", "HEAD", "OPTIONS"})
            if r.path.startswith("/api/")]


@pytest.fixture
def servir(monkeypatch):
    """`appeler(qui, méthode, chemin, corps, en-têtes)` : `(code, refus, route atteinte)`."""
    atteint: dict = {}

    def temoin(gabarit):
        async def _t(request):
            atteint.update(route=gabarit, scope=dict(request.scope),
                           corps=await request.body())
            return JSONResponse({})
        return _t
    app = Starlette(routes=[Route(r.path, temoin(r.path), methods=sorted(r.methods))
                            for r in _table()])
    qui = {"sub": OPERATEUR}

    async def authentifie(request, verifier, **kw):
        return qui["sub"], None
    monkeypatch.setattr(api_routes, "_authenticate", authentifie)
    monkeypatch.setattr(access, "get_user_role", lambda sub: {
        OPERATEUR: "admin", SUPER: "super_admin"}.get(sub, "member"))
    monkeypatch.setattr(db, "get_user", lambda sub: {"sub": sub})
    monkeypatch.setattr(org_store, "get_org_role", lambda org, sub: {
        (ORG, ADMIN_ORG): "org_admin", (ORG, CIBLE): "org_member"}.get((int(org), sub)))
    monkeypatch.setattr(access, "current_org", lambda sub: ORG)
    client = TestClient(api_routes.ViewAsMiddleware(app, verifier=None))

    def appeler(sub, methode, chemin, corps=None, entetes=VUE):
        atteint.clear()
        qui["sub"] = sub
        contenu = corps if isinstance(corps, bytes) else json.dumps(corps or {}).encode()
        r = client.request(methode, chemin, content=contenu, follow_redirects=False,
                           headers={"Authorization": "Bearer x", **entetes})
        return r.status_code, r.json().get("error"), dict(atteint)
    return appeler


def _une_lecture(gabarit: str) -> str:
    """Une op de lecture que déclare cette route."""
    cap = next(c for c in registry.CAPABILITIES for b in c.rest_bindings()
               if (b.verb, b.path) == ("POST", gabarit))
    return sorted(_ops(cap) & api_routes._READ_OPS or {"list"})[0]


def _ops(cap) -> set[str]:
    def valeurs(a) -> set:
        if typing.get_origin(a) is typing.Literal:
            return set(typing.get_args(a))
        return set().union(*(valeurs(x) for x in typing.get_args(a)))
    champ = cap.Input.model_fields.get("op")
    return valeurs(champ.annotation) if champ else set()


# ── Toutes les routes ───────────────────────────────────────────────────────

@pytest.mark.parametrize("sub,entetes", [
    (OPERATEUR, VUE), (SUPER, VUE), (OPERATEUR, INSPECTION), (ADMIN_ORG, VUE_BORNEE),
], ids=["operateur", "super_admin", "inspection_d_org", "vue_bornee"])
def test_sans_accord_seules_les_routes_a_lectures_s_ouvrent(servir, sub, entetes):
    ouvertes = set()
    parcourues = _non_get()
    assert len(parcourues) > 280
    for methode, gabarit in parcourues:
        for op in ("list", "get", "read", "preview", "plan"):
            code, refus, atteint = servir(sub, methode, _concret(gabarit), {"op": op}, entetes)
            if atteint:
                ouvertes.add((methode, atteint["route"]))
            else:
                assert code == 403, (methode, gabarit, code)
    attendues = {("POST", c) for c in ROUTES_A_LECTURES}
    if sub == ADMIN_ORG:
        assert ouvertes and ouvertes <= attendues
    else:
        assert ouvertes == attendues


def test_chaque_op_d_ecriture_est_refusee_sans_accord(servir):
    from test_readonly_op_guard import ECRITURES
    vues = 0
    for cap in registry.CAPABILITIES:
        for b in cap.rest_bindings():
            if b.verb == "GET":
                continue
            for op in ECRITURES.get(cap.key, _ops(cap) - api_routes._READ_OPS):
                code, refus, atteint = servir(SUPER, b.verb, _concret(b.path), {"op": op})
                assert (code, refus, atteint) == (403, "view_as_read_only", {}), (b.path, op)
                vues += 1
    assert vues > 100


def test_une_ecriture_acceptee_est_marquee_sur_toute_route(servir):
    for methode, gabarit in _non_get():
        lecture = methode == "POST" and gabarit in ROUTES_A_LECTURES
        op = _une_lecture(gabarit) if lecture else "list"
        code, _, atteint = servir(SUPER, methode, _concret(gabarit), {"op": op},
                                  {**VUE, **ACCORD})
        assert (code, atteint["route"]) == (200, gabarit), methode
        marque = atteint["scope"].get(api_routes.CLE_VIEW_AS_ECRITURE, False)
        assert marque is not lecture, (methode, gabarit)


def test_un_accord_sans_le_role_ne_suffit_sur_aucune_route(servir):
    for methode, gabarit in _non_get():
        if gabarit in ROUTES_A_LECTURES:
            continue
        for sub, vue in ((OPERATEUR, VUE), (ADMIN_ORG, VUE_BORNEE)):
            assert servir(sub, methode, _concret(gabarit), {"op": "list"},
                          {**vue, **ACCORD}) == (403, "view_as_write_forbidden", {})


# ── Le registre et la table servie disent la même chose ─────────────────────

def test_la_route_servie_est_celle_que_le_registre_decrit():
    """Une route écrite à la main, montée avant, ne recouvre pas une route qui déclare `op`."""
    table = _table()
    for methode, gabarit in _non_get():
        chemin = _concret(gabarit)
        if routes_a_op.ops_de(methode, chemin) is None:
            continue
        servie = next(r for r in table
                      if methode in r.methods and r.path_regex.match(chemin))
        assert "capabilities._rest_adapter" in servie.endpoint.__module__, chemin
        assert servie.path == gabarit


@pytest.mark.parametrize("methode,chemin", [
    ("POST", "/api/route/inconnue"), ("POST", "/api/me/projects/"), ("PUT", "/api/me/projects"),
    ("DELETE", "/api/me/docs"), ("POST", "/api/me/projects/1/files")])
def test_hors_du_registre_aucune_op_ne_compte(servir, methode, chemin):
    assert routes_a_op.ops_de(methode, chemin) is None
    assert servir(OPERATEUR, methode, chemin, {"op": "list"})[:2] == (403, "view_as_read_only")


# ── La forme de l'op ────────────────────────────────────────────────────────

@pytest.mark.parametrize("corps,ouverte", [
    (b'{"op":"list"}', True),
    (b'{"op":"create","op":"list"}', True),      # la dernière vaut, comme pour la route
    (b'{"op":"list","op":"create"}', False),
    (b'{"op":["list"]}', False), (b'{"op":{"op":"list"}}', False), (b'{"op":null}', False),
    (b'[{"op":"list"}]', False), (b'{"arguments":{"op":"list"}}', False),
    (b'{"op":"LIST"}', False), (b'{"op":"list "}', False), (b'{"OP":"list"}', False),
    (b"op=list", False), (b"", False),
])
def test_la_garde_lit_l_op_comme_la_route(servir, corps, ouverte):
    code, refus, atteint = servir(OPERATEUR, "POST", "/api/me/projects", corps)
    if not ouverte:
        assert (code, refus, atteint) == (403, "view_as_read_only", {})
        return
    assert code == 200 and atteint["corps"] == corps
    assert json.loads(atteint["corps"])["op"] in api_routes._READ_OPS


def test_l_op_de_l_adresse_ne_compte_pas(servir):
    ici = "/api/me/projects"
    assert servir(OPERATEUR, "POST", f"{ici}?op=list")[:2] == (403, "view_as_read_only")
    assert servir(OPERATEUR, "POST", f"{ici}?op=list", {"op": "create"})[0] == 403


@pytest.mark.parametrize("op", ["list", "create"])
def test_le_corps_prime_sur_l_adresse_pour_la_route_aussi(op, monkeypatch):
    """L'op que juge la garde est celle que reçoit le handler."""
    import _datastore_rest as banc
    vus = []

    def handler(ctx, inp):
        vus.append(inp.op)
        return {}
    cap = dataclasses.replace(banc.cap("me.project"), handler=handler)
    monkeypatch.setattr(banc, "cap", lambda key: cap)
    banc.stub_authz(monkeypatch)
    corps = {"op": op, **({"name": "x"} if op == "create" else {})}
    code, rendu = banc.call("me.project", body=corps, query=b"op=archive")
    assert code == 200, rendu
    assert vus == [op]


# ── Ce que le tableau de bord lit ───────────────────────────────────────────

@pytest.mark.parametrize("chemin,ops", LECTURES_DU_TABLEAU_DE_BORD)
def test_le_tableau_de_bord_lit_en_consultation(servir, chemin, ops):
    for op in ops:
        for sub, entetes in ((OPERATEUR, VUE), (OPERATEUR, INSPECTION)):
            code, refus, atteint = servir(sub, "POST", chemin, {"op": op}, entetes)
            assert (code, atteint.get("route")) == (200, chemin), (op, refus)


def test_la_vue_bornee_garde_toutes_ses_lectures(servir):
    for (verbe, gabarit), ops in api_routes._LECTURES_VUE_BORNEE.items():
        for op in ops or ():
            code, refus, atteint = servir(ADMIN_ORG, verbe, gabarit, {"op": op}, VUE_BORNEE)
            assert (code, atteint.get("route")) == (200, gabarit), (op, refus)


# ── Le journal ──────────────────────────────────────────────────────────────

def test_un_geste_au_nom_d_un_autre_s_ecrit_toujours_au_journal():
    from oto_mcp.capabilities import _rest_adapter
    boucles = {**dict.fromkeys(api_routes.NON_JOURNALISES, {}),
               **dict.fromkeys(api_routes.NON_JOURNALISES_SI_VIDES,
                               {_rest_adapter.CLE_VIDE: True})}
    for (methode, route, op), etat in boucles.items():
        scope = {_rest_adapter.CLE_OP: op, **etat}
        assert not api_routes._a_journaliser(methode, route, 200, scope)
        assert api_routes._a_journaliser(methode, route, 200, {
            **scope, api_routes.CLE_VIEW_AS_ECRITURE: True})
