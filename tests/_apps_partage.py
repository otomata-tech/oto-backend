"""Le monde des bancs « partager une app prête ses données » (`test_apps_partage_*_db.py`) :
une org O qui permet le prêt, son admin `chef`, `julie` (membre simple) qui possède l'app
et ses deux tableaux, `marc` (membre) à qui l'on donne ce qu'il faut, `paul` d'une AUTRE
org P, qui n'a rien. L'app n'est partagée à personne."""
from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

from _apps_standard import conforme

HOTE = "https://manage.oto.cx"   # une origine que le banc déclare (`conftest.ORIGINES_CORS`)
SCHEMA = {"fields": [{"key": k, "type": "text"} for k in ("name", "status", "secret")]}


def creer_monde(monkeypatch) -> dict:
    from oto_mcp import db, org_store, session_org
    from oto_mcp.capabilities import resources as R
    from oto_mcp.datastore.core import make_store
    monkeypatch.setattr(R.email, "send_resource_shared_email", lambda to, **kw: True)
    monkeypatch.delenv("OTO_APPS_ACT_AS_DEFAULT", raising=False)
    u = uuid.uuid4().hex[:8]
    m = {q: f"{q}_{u}" for q in ("chef", "julie", "marc", "paul")}
    for s in list(m.values()):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"o_{u}", created_by=m["chef"])
    org_store.add_org_member(org, m["chef"], "org_admin")
    for q in ("julie", "marc"):
        org_store.add_org_member(org, m[q], "org_member")
    autre = org_store.create_org(f"p_{u}", created_by=m["paul"])
    org_store.add_org_member(autre, m["paul"], "org_admin")
    ns = {}
    jeton = session_org.set_call_org(org)
    try:
        for a in ("fiches", "factures"):
            ns[a] = db.create_datastore("user", m["julie"], f"{a}_{u}", context_org_id=org)
            st = make_store(m["julie"])
            st.set_schema(str(ns[a]), SCHEMA)
            ligne = st.append_row(str(ns[a]), {"name": a, "status": "open", "secret": "x"})
            m[f"ligne_{a}"], m[f"rev_{a}"] = ligne["_id"], ligne["_revision"]
    finally:
        session_org.reset_call_org(jeton)
    db.apps.poser_apps_act_as(org, True)
    m.update(org=org, autre=autre, ns=ns, u=u)
    m["app"] = creer_app(m, manifeste(m))
    return m


def manifeste(m, **tables) -> dict:
    """Les deux tableaux, `fiches` modifiable ; `tables` remplace ou retire (None)."""
    decl = {"fiches": {"table": str(m["ns"]["fiches"]), "fields": ["name", "status"],
                       "set": {"status": ["won"]}, "add": []},
            "factures": {"table": str(m["ns"]["factures"]), "fields": ["name"]}, **tables}
    return conforme({"tables": {a: t for a, t in decl.items() if t is not None}})


def creer_app(m, manifest, par=None) -> int:
    from oto_mcp import db
    par = par or m["julie"]
    return int(db.apps.create(("user", par), m["org"], title=f"Desk {m['u']}",
                              manifest=manifest, html="<p>v1</p>", thumbnail=None,
                              by=par)["id"])


def ctx(m, sub):
    from oto_mcp.capabilities._types import ResolvedCtx
    return ResolvedCtx(sub=sub, org_id=m["autre"] if sub == m["paul"] else m["org"],
                       channel="rest")


def ressource(m, sub, **kw):
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities.resources_v2 import ResourceInputV2
    return R._resources(ctx(m, sub), ResourceInputV2(
        resource_type="app", resource_id=str(m["app"]), **kw))


def partager(m, sub=None, role="viewer", a=None, **kw):
    """Par défaut à `paul`, d'une autre organisation : les données partent alors sur
    demande (`lend_data`), comme l'écran le propose."""
    if not {"org_id", "group_id"} & set(kw):
        kw.update(audience="person", email=a or f"{m['paul']}@example.test")
        kw.setdefault("lend_data", True)
    return ressource(m, sub or m["julie"], op="share", role=role, **kw)


def app_op(m, sub, **kw):
    from oto_mcp.capabilities import apps as A
    return A._app(ctx(m, sub), A.AppInput(**{"app_id": m["app"], **kw}))


def rev(m) -> str:
    from oto_mcp import db
    return db.apps.get(m["app"])["rev"]


def ligne(m) -> dict:
    from oto_mcp import db
    return db.apps.get(m["app"])


def preter(m, sub, enabled=True):
    return app_op(m, sub, op="act_as", enabled=enabled,
                  **({"expected_rev": rev(m)} if enabled else {}))


def gerant(m, sub, tableaux=()):
    """`sub` gère l'app, et peut partager `tableaux`."""
    from oto_mcp import db
    db.grant_resource("app", str(m["app"]), "user", sub, role="manager",
                      granted_by=m["julie"])
    for a in tableaux:
        db.grant_resource("datastore_namespace", str(m["ns"][a]), "user", sub,
                          role="manager", granted_by=m["julie"])


@contextmanager
def ecran(m, sub):
    """Ce que l'adaptateur REST pose pour l'écran hôte."""
    from oto_mcp import client_trace, geste, session_org
    trace = client_trace.set_current(ip=None, user_agent=None, origin=HOTE,
                                     fetch_dest="empty")
    vue = session_org.set_view_org(ctx(m, sub).org_id)
    try:
        with geste.portee(geste.CONSOLE, sub, f"g-{uuid.uuid4().hex[:6]}"):
            yield
    finally:
        session_org.reset_view_org(vue)
        client_trace.reset(trace)


def appeler(m, sub, **kw):
    """L'appel par le handler DÉCLARÉ de la route : le journal des lectures compris."""
    from oto_mcp.capabilities import apps_appel as C
    from oto_mcp.capabilities.registry import CAPABILITIES
    handler = next(c.handler for c in CAPABILITIES if c.key == "me.app.call")
    with ecran(m, sub):
        return handler(ctx(m, sub), C.AppCallInput(app_id=m["app"], **kw))


def lire(m, sub=None, table="fiches"):
    return [r["name"] for r in appeler(m, sub or m["paul"], action="read_rows",
                                       table=table)["rows"]]


def ecrire(m, sub=None):
    """Un geste complet : l'accord, puis l'écriture."""
    from oto_mcp.capabilities import apps_appel as C
    sub = sub or m["paul"]
    corps = dict(action="write_cell", table="fiches", row_id=m["ligne_fiches"],
                 field="status", value="won", expected_revision=m["rev_fiches"])
    with ecran(m, sub):
        accord = C._consent(ctx(m, sub), C.AppCallInput(app_id=m["app"], **corps))
        return C._call(ctx(m, sub), C.AppCallInput(app_id=m["app"],
                                                   consent=accord["consent"], **corps))


def refus(fn, *a, **kw) -> str:
    from oto_mcp.capabilities._types import AuthzDenied
    with pytest.raises(AuthzDenied) as e:
        fn(*a, **kw)
    return e.value.code


def caches(data) -> dict:
    return {t["table"]: t["reason"] for t in data["tables_hidden"]}
