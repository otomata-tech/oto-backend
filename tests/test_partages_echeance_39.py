"""L'échéance d'un partage de ressource (otomata-tech/oto#39, décision du 24/09/2026).

Un partage (audience × rôle, ADR 0048) peut porter `expires_at` ; passée, il ne donne
plus RIEN — ni le contenu d'un projet, d'un tableau ou d'une page, ni les listes « reçu »,
ni le prêt des clés d'un projet. Sans rappel au propriétaire (il attend oto#272).

Deux parties :

1. **la garde** — le refus vit dans CHAQUE lecture de `resource_grants`, donc une
   lecture ajoutée demain qui oublie le prédicat rouvrirait la ressource. Le balayage
   ci-dessous lit tout le SQL de `oto_mcp/` et refuse une fonction qui lit la table sans
   `PARTAGE_VIVANT`, sauf exemption motivée ;
2. **le comportement**, contre un PostgreSQL réel : un partage échu ne donne plus
   accès (projet, tableau, page, héritage des clés), un partage non échu et un partage
   sans échéance fonctionnent comme avant.
"""
from __future__ import annotations

import ast
import re
import uuid
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
PAQUET = RACINE / "oto_mcp"

# ── 1. La garde ───────────────────────────────────────────────────────────────

#: Une LECTURE de la table : `FROM` ou `JOIN` (un `DELETE FROM` est une écriture).
_LECTURE = re.compile(r"(?<!DELETE )\bFROM\s+resource_grants\b|\bJOIN\s+resource_grants\b")

#: Les fonctions qui lisent `resource_grants` SANS le prédicat, et pourquoi. Une entrée
#: ici est une décision : elle se relit en revue, elle ne se pose pas pour faire passer.
EXEMPTIONS = {
    ("oto_mcp/db/datastore_ns.py", "list_resource_grants"):
        "la liste de gouvernance d'`op=get` : rend les partages ÉCHUS, marqués "
        "`expired`, pour que le propriétaire les constate (comme un jeton expiré). "
        "Elle n'ouvre aucun accès.",
    ("oto_mcp/db/apps.py", "expired_app_grants"):
        "la liste d'administration `expired_grants` d'`oto_apps op=roles` : les seuls "
        "partages ÉCHUS (la négation du prédicat), avec leur rôle d'app et leur périmètre. "
        "Elle ne juge aucun droit (`app_role_grants`, les vivants, le fait).",
}


def _lectures_sans_predicat() -> tuple[set, set]:
    fautives, vues = set(), set()
    for chemin in sorted(PAQUET.rglob("*.py")):
        rel = chemin.relative_to(RACINE).as_posix()
        if "/migrations/" in rel:
            continue
        source = chemin.read_text(encoding="utf-8")
        if not _LECTURE.search(source):
            continue
        arbre = ast.parse(source)
        couvert = [0] * (source.count("\n") + 2)
        for noeud in ast.walk(arbre):
            if isinstance(noeud, (ast.FunctionDef, ast.AsyncFunctionDef)):
                segment = ast.get_source_segment(source, noeud) or ""
                for i in range(noeud.lineno, (noeud.end_lineno or noeud.lineno) + 1):
                    couvert[i] = 1
                if not _LECTURE.search(segment):
                    continue
                # La plus petite fonction qui porte la lecture répond d'elle.
                if any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and n is not noeud and _LECTURE.search(
                           ast.get_source_segment(source, n) or "")
                       for n in ast.walk(noeud)):
                    continue
                vues.add((rel, noeud.name))
                if "PARTAGE_VIVANT" not in segment and (rel, noeud.name) not in EXEMPTIONS:
                    fautives.add((rel, noeud.name))
        hors_fonction = "\n".join(l for i, l in enumerate(source.splitlines(), 1)
                                  if not couvert[i])
        if _LECTURE.search(hors_fonction):
            fautives.add((rel, "<module>"))
    return fautives, vues


def test_chaque_lecture_de_resource_grants_filtre_les_partages_echus():
    fautives, _ = _lectures_sans_predicat()
    assert not fautives, (
        f"lecture(s) de `resource_grants` sans le prédicat du partage vivant : "
        f"{sorted(fautives)}. Un partage échu y donnerait encore quelque chose. Ajoute "
        f"`PARTAGE_VIVANT` / `PARTAGE_VIVANT_G` (`oto_mcp/db/_partage_vivant.py`) à la "
        f"requête, ou une exemption MOTIVÉE dans `EXEMPTIONS`.")


def test_la_garde_voit_les_lectures_connues_et_aucune_exemption_morte():
    """Un balayage qui ne verrait rien serait vert pour rien : il doit trouver les
    lectures relevées le 24/09, et chaque exemption doit encore désigner une lecture."""
    _, vues = _lectures_sans_predicat()
    attendues = {
        ("oto_mcp/db/datastore_ns.py", "resolve_datastore_ns"),
        ("oto_mcp/db/datastore_ns.py", "get_resource_grant"),
        ("oto_mcp/db/projects.py", "list_projects_granted_to"),
        ("oto_mcp/db/doc_grants.py", "list_docs_granted_to"),
        ("oto_mcp/db/shell.py", "direct_grants"),
    }
    assert attendues <= vues, f"le balayage ne voit plus : {sorted(attendues - vues)}"
    assert set(EXEMPTIONS) <= vues, f"exemption morte : {sorted(set(EXEMPTIONS) - vues)}"


def test_la_garde_refuse_une_lecture_sans_predicat(tmp_path, monkeypatch):
    """Vue refuser au moins une fois : un faux module qui lit la table nu."""
    import sys
    faux = tmp_path / "oto_mcp" / "db"
    faux.mkdir(parents=True)
    (faux / "x.py").write_text(
        'def f(c):\n    return c.execute("SELECT 1 FROM resource_grants g '
        'WHERE g.resource_id = %s")\n', encoding="utf-8")
    ce_module = sys.modules[__name__]
    monkeypatch.setattr(ce_module, "PAQUET", tmp_path / "oto_mcp")
    monkeypatch.setattr(ce_module, "RACINE", tmp_path)
    fautives, _ = _lectures_sans_predicat()
    assert fautives == {("oto_mcp/db/x.py", "f")}


# ── 2. L'entrée : stricte, et réservée au partage à un principal ──────────────

@pytest.mark.parametrize("brut", [0, -3, "30", True, 1.5])
def test_ttl_days_illisible_est_refuse_pas_lu_comme_sans_echeance(brut):
    """Contrairement aux jetons : une échéance mal écrite serait un partage éternel que
    son auteur croit borné."""
    from pydantic import ValidationError

    from oto_mcp.capabilities import resources as R
    with pytest.raises(ValidationError):
        R.ResourceInput(op="share", resource_type="project", resource_id="7",
                        email="a@x.co", ttl_days=brut)


def test_ttl_days_est_servi_sur_les_deux_surfaces():
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities import resources_v2 as V
    for modele in (R.ResourceInput, V.ResourceInputV2):
        champ = modele.model_json_schema()["properties"]["ttl_days"]
        assert "expire" in champ["description"].lower()
    for cle in ("resources.govern", "resources.govern.v2"):
        cap = next(c for c in R.CAPABILITIES if c.key == cle)
        assert "ttl_days" in cap.description and "NO reminder" in cap.description
        assert "pass `role` to change it" in cap.description


# ── 3. Le comportement, contre un PostgreSQL réel ─────────────────────────────

@pytest.fixture
def monde(live):
    """Org A propriétaire (projet, tableau, page) ; P, hors de l'org A, membre de
    l'org B et de son équipe G — les trois types de bénéficiaire."""
    from oto_mcp import db, group_store, org_store
    u = uuid.uuid4().hex[:8]
    owner, benef = f"owner_{u}", f"benef_{u}"
    for s in (owner, benef):
        db.upsert_user(s, email=f"{s}@example.test")
    org_a = org_store.create_org(f"a_{u}", created_by=owner)
    org_b = org_store.create_org(f"b_{u}", created_by=benef)
    org_store.add_org_member(org_a, owner, "org_admin")
    org_store.add_org_member(org_b, owner)
    org_store.add_org_member(org_b, benef)
    team = group_store.create_group(org_b, f"g_{u}")
    group_store.add_group_member(team, benef)
    pid = db.create_project("org", str(org_a), f"p_{u}", created_by=owner)
    ns = db.create_datastore("org", str(org_a), f"t_{u}")
    doc = db.create_doc(pid, f"page_{u}", body_md="x", created_by=owner)
    return {"owner": owner, "benef": benef, "org_a": org_a, "org_b": org_b,
            "team": team, "pid": pid, "ns": ns, "doc": doc}


def _dest(m: dict, type_: str) -> dict:
    return {"person": {"email": f"{m['benef']}@example.test"},
            "team": {"group_id": m["team"]},
            "org": {"org_id": m["org_b"]}}[type_]


def _principal(m: dict, type_: str) -> tuple[str, str]:
    return {"person": ("user", m["benef"]), "team": ("group", str(m["team"])),
            "org": ("org", str(m["org_b"]))}[type_]


def _partager(m: dict, rtype: str, rid, type_: str = "person", **kw):
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities._types import ResolvedCtx
    return R._resources(ResolvedCtx(sub=m["owner"], org_id=m["org_a"]),
                        R.ResourceInput(op="share", resource_type=rtype,
                                        resource_id=str(rid), role="viewer",
                                        **_dest(m, type_), **kw))


def _lire(m: dict, rtype: str, rid) -> dict:
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities._types import ResolvedCtx
    return R._resources(ResolvedCtx(sub=m["owner"], org_id=m["org_a"]),
                        R.ResourceInput(op="get", resource_type=rtype,
                                        resource_id=str(rid)))


def _echoir(kind: str, rid, principal: tuple[str, str]) -> None:
    """L'échéance passée, posée en base : `ttl_days` n'admet pas le passé."""
    from oto_mcp.db._conn import _connect
    with _connect() as c:
        n = c.execute("UPDATE resource_grants SET expires_at = NOW() - INTERVAL '1 hour' "
                      "WHERE resource_type = %s AND resource_id = %s "
                      "AND principal_type = %s AND principal_id = %s",
                      (kind, str(rid), *principal)).rowcount
    assert n == 1


@pytest.mark.parametrize("type_", ("person", "team", "org"))
def test_projet_echu_ne_donne_plus_acces(monde, type_):
    from oto_mcp import db, ownership
    m, benef = monde, monde["benef"]
    _partager(m, "project", m["pid"], type_)
    assert ownership.can_access(benef, "project", str(m["pid"]))
    _echoir("project", m["pid"], _principal(m, type_))
    assert not ownership.can_access(benef, "project", str(m["pid"]))
    assert m["pid"] not in [r["id"] for r in db.list_projects_granted_to([_principal(m, type_)])]
    assert db.project_grant_counts([m["pid"]]).get(m["pid"], 0) == 0


def test_tableau_echu_ne_donne_plus_acces(monde):
    from oto_mcp import db, ownership
    m, benef = monde, monde["benef"]
    _partager(m, "datastore_namespace", m["ns"])
    assert ownership.can_access(benef, "datastore_namespace", str(m["ns"]))
    ns_nom = db.get_datastore_by_id(m["ns"])["datastore"]
    assert db.resolve_datastore_ns(ns_nom, sub=benef, org_ids=[], group_ids=[])
    _echoir("datastore_namespace", m["ns"], ("user", benef))
    assert not ownership.can_access(benef, "datastore_namespace", str(m["ns"]))
    assert db.resolve_datastore_ns(ns_nom, sub=benef, org_ids=[], group_ids=[]) is None
    assert db.resolve_datastore_ids_by_name(
        [ns_nom], sub=benef, org_ids=[], group_ids=[]) == ({}, set())
    assert db.list_datastores_shared_to_user(benef) == []


def test_tableau_echu_a_une_org_sort_de_sa_liste(monde):
    from oto_mcp import db
    m = monde
    _partager(m, "datastore_namespace", m["ns"], "org")
    assert [r["id"] for r in db.list_datastores_granted_to(m["benef"], [m["org_b"]], [])] == [m["ns"]]
    _echoir("datastore_namespace", m["ns"], ("org", str(m["org_b"])))
    assert db.list_datastores_granted_to(m["benef"], [m["org_b"]], []) == []


def test_page_echue_ne_donne_plus_acces(monde):
    from oto_mcp import db, ownership
    from oto_mcp.db import shell as db_shell
    m, benef = monde, monde["benef"]
    _partager(m, "doc", m["doc"])
    assert ownership.can_access(benef, "doc", str(m["doc"]))
    assert [r["id"] for r in db.list_docs_granted_to([("user", benef)])] == [m["doc"]]
    assert [r["id"] for r in db.list_shared_docs(None) if r["id"] == m["doc"]] == [m["doc"]]
    assert [g["resource_id"] for g in db_shell.direct_grants(benef)] == [str(m["doc"])]
    _echoir("doc", m["doc"], ("user", benef))
    assert not ownership.can_access(benef, "doc", str(m["doc"]))
    assert db.list_docs_granted_to([("user", benef)]) == []
    assert [r for r in db.list_shared_docs(None) if r["id"] == m["doc"]] == []
    assert db_shell.direct_grants(benef) == []


def test_l_heritage_des_cles_s_eteint_avec_le_partage_qui_le_porte(monde):
    """P garde l'accès au projet par un partage à sa personne (`own`), mais le prêt
    des clés venait du partage à son ÉQUIPE, échu : il ne vaut plus."""
    from oto_mcp.access import heritage
    m = monde
    _partager(m, "project", m["pid"], "team", credentials="inherit")
    _partager(m, "project", m["pid"], "person")

    def verdict():
        return heritage.evaluer(m["benef"], m["pid"], m["org_a"], None, None)
    assert verdict().org_heritee
    _echoir("project", m["pid"], ("group", str(m["team"])))
    assert not verdict().org_heritee


def test_partage_non_echu_et_sans_echeance_fonctionnent_comme_avant(monde):
    from oto_mcp import ownership
    from oto_mcp.access import heritage
    m, benef = monde, monde["benef"]
    borne = _partager(m, "project", m["pid"], "team", ttl_days=30, credentials="inherit")
    assert borne["expires_at"] is not None
    libre = _partager(m, "project", m["pid"], "person")
    assert libre["expires_at"] is None
    assert ownership.can_access(benef, "project", str(m["pid"]))
    assert heritage.evaluer(benef, m["pid"], m["org_a"], None, None).org_heritee
    grants = {g["principal_type"]: g for g in _lire(m, "project", m["pid"])["grants"]}
    assert grants["group"]["expires_at"] is not None and grants["group"]["expired"] is False
    assert grants["user"]["expires_at"] is None and grants["user"]["expired"] is False


def test_le_partage_echu_reste_liste_marque(monde):
    """Comme un jeton expiré : le propriétaire le constate au lieu de le perdre."""
    m = monde
    _partager(m, "project", m["pid"], ttl_days=1)
    _echoir("project", m["pid"], ("user", m["benef"]))
    [g] = _lire(m, "project", m["pid"])["grants"]
    assert g["expired"] is True and g["expires_at"] is not None


def test_re_partager(monde):
    """Omis, `ttl_days` laisse à un partage VIVANT son échéance ; un partage ÉCHU
    re-partagé est rouvert sans échéance."""
    from oto_mcp import ownership
    m = monde
    pose = _partager(m, "project", m["pid"], ttl_days=5)["expires_at"]
    assert pose is not None
    assert _partager(m, "project", m["pid"])["expires_at"] == pose
    _echoir("project", m["pid"], ("user", m["benef"]))
    assert _partager(m, "project", m["pid"])["expires_at"] is None
    assert ownership.can_access(m["benef"], "project", str(m["pid"]))


def test_la_cascade_porte_l_echeance(monde):
    from oto_mcp import db
    m = monde
    db.add_project_link(m["pid"], "tableau", str(m["ns"]), label="t")
    _partager(m, "project", m["pid"], ttl_days=3, cascade=True)
    [g] = db.list_resource_grants("datastore_namespace", str(m["ns"]))
    assert g["expires_at"] is not None


@pytest.mark.parametrize("kw", [
    {"op": "share", "audience": "public"},
    {"op": "unshare"},
])
def test_ttl_days_hors_d_un_partage_a_un_principal_est_refuse(monde, kw):
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
    m = monde
    with pytest.raises(AuthzDenied) as e:
        R._resources(ResolvedCtx(sub=m["owner"], org_id=m["org_a"]),
                     R.ResourceInput(resource_type="project", resource_id=str(m["pid"]),
                                     email=f"{m['benef']}@example.test", ttl_days=3, **kw))
    assert (e.value.status, e.value.code) == (400, "ttl_days_grant_only")


# ── 4. Retirer l'échéance d'un partage en place (`clear_expiry`) ──────────────

def _grants(kind: str, rid) -> dict:
    from oto_mcp.db._conn import _connect
    with _connect() as c:
        return {(r["principal_type"], r["principal_id"]): dict(r) for r in c.execute(
            "SELECT principal_type, principal_id, role, expires_at, share_id, granted_at "
            "FROM resource_grants WHERE resource_type = %s AND resource_id = %s",
            (kind, str(rid))).fetchall()}


@pytest.mark.parametrize("type_", ("person", "team", "org"))
@pytest.mark.parametrize("rtype, cle", [("project", "pid"), ("datastore_namespace", "ns"),
                                        ("doc", "doc")])
def test_clear_expiry_retire_l_echeance_de_la_meme_ligne(monde, rtype, cle, type_):
    from oto_mcp import ownership
    m = monde
    assert _partager(m, rtype, m[cle], type_, ttl_days=5)["expires_at"] is not None
    avant = _grants(rtype, m[cle])
    assert _partager(m, rtype, m[cle], type_, clear_expiry=True)["expires_at"] is None
    principal = _principal(m, type_)
    assert _grants(rtype, m[cle]) == {
        principal: {**avant[principal], "expires_at": None}}
    assert ownership.can_access(m["benef"], rtype, str(m[cle]))


def test_clear_expiry_ne_touche_que_le_partage_nomme(monde):
    m = monde
    for type_ in ("person", "team"):
        _partager(m, "project", m["pid"], type_, ttl_days=5)
    _partager(m, "project", m["pid"], "team", clear_expiry=True)
    grants = _grants("project", m["pid"])
    assert grants[_principal(m, "team")]["expires_at"] is None
    assert grants[_principal(m, "person")]["expires_at"] is not None


@pytest.mark.parametrize("kw, attendu", [({}, "manager"), ({"role": "viewer"}, "viewer"),
                                         ({"permission": "write"}, "editor")])
def test_clear_expiry_sans_role_garde_celui_du_partage(monde, kw, attendu):
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities._types import ResolvedCtx
    m = monde

    def partager(**k):
        return R._resources(ResolvedCtx(sub=m["owner"], org_id=m["org_a"]), R.ResourceInput(
            op="share", resource_type="project", resource_id=str(m["pid"]),
            **_dest(m, "person"), **k))
    partager(role="manager", ttl_days=5)
    out = partager(clear_expiry=True, **kw)
    assert (out["role"], out["expires_at"]) == (attendu, None)
    assert _grants("project", m["pid"])[_principal(m, "person")]["role"] == attendu


def test_clear_expiry_sans_partage_en_place_en_pose_un_sans_echeance(monde):
    from oto_mcp import ownership
    m = monde
    assert _partager(m, "project", m["pid"], clear_expiry=True)["expires_at"] is None
    assert ownership.can_access(m["benef"], "project", str(m["pid"]))


def test_clear_expiry_suit_la_cascade_et_son_omission_ne_change_rien(monde):
    from oto_mcp import db
    m = monde
    db.add_project_link(m["pid"], "tableau", str(m["ns"]), label="t")
    _partager(m, "project", m["pid"], ttl_days=3, cascade=True)
    [pose] = _grants("datastore_namespace", m["ns"]).values()
    _partager(m, "project", m["pid"], cascade=True)
    assert list(_grants("datastore_namespace", m["ns"]).values()) == [pose]
    # Sans `cascade`, seul le projet perd son échéance.
    _partager(m, "project", m["pid"], clear_expiry=True)
    assert list(_grants("datastore_namespace", m["ns"]).values()) == [pose]
    _partager(m, "project", m["pid"], clear_expiry=True, cascade=True)
    [apres] = _grants("datastore_namespace", m["ns"]).values()
    assert apres == {**pose, "expires_at": None}


def _projet_et_ses_lies(m):
    """Le projet, avec un tableau et une procédure liés ; rend `{type: (kind, id)}`."""
    from oto_mcp import db, org_store
    org_store.set_instruction("org", m["org_a"], "cloture", "corps", title="Clôture",
                              set_by=m["owner"])
    proc = org_store.get_instruction("org", m["org_a"], "cloture")["id"]
    db.add_project_link(m["pid"], "tableau", str(m["ns"]), label="t")
    db.add_project_link(m["pid"], "procedure", str(proc), label="p")
    return {"tableau": ("datastore_namespace", str(m["ns"])),
            "procedure": ("doctrine", str(proc))}


def _retirer_l_echeance_du_projet(m, type_, **kw):
    """`clear_expiry` avec `cascade` ; rend `(réponse, {type lié: entrée du rapport})`."""
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities._types import ResolvedCtx
    out = R._resources(ResolvedCtx(sub=m["owner"], org_id=m["org_a"]), R.ResourceInput(
        op="share", resource_type="project", resource_id=str(m["pid"]), clear_expiry=True,
        cascade=True, **_dest(m, type_), **kw))
    return out, {e["target_type"]: e for e in out["cascade"]}


@pytest.mark.parametrize("type_", ("person", "team", "org"))
@pytest.mark.parametrize("principal, lie", [("manager", "viewer"), ("viewer", "editor"),
                                            ("editor", "manager")])
def test_clear_expiry_en_cascade_garde_le_role_de_chaque_partage(monde, principal, lie,
                                                                 type_):
    from oto_mcp import db
    m, qui = monde, _principal(monde, type_)
    lies = _projet_et_ses_lies(m)
    db.grant_resource("project", str(m["pid"]), *qui, role=principal, ttl_days=5)
    for kind, rid in lies.values():
        db.grant_resource(kind, rid, *qui, role=lie, ttl_days=5)
    avant = {t: _grants(*x)[qui] for t, x in lies.items()}
    out, rapport = _retirer_l_echeance_du_projet(m, type_)
    assert (out["role"], out["expires_at"]) == (principal, None)
    assert _grants("project", m["pid"])[qui]["role"] == principal
    for t, x in lies.items():
        assert _grants(*x)[qui] == {**avant[t], "expires_at": None}
        assert (rapport[t]["status"], rapport[t]["role"], rapport[t]["permission"]) == (
            "shared", lie, "read" if lie == "viewer" else "write")


@pytest.mark.parametrize("etat", ("absent", "echu"))
def test_clear_expiry_en_cascade_pose_en_lecteur_un_partage_lie_absent_ou_echu(monde, etat):
    """Pas de partage lié vivant : posé (ou repris) en lecteur, sans échéance."""
    from oto_mcp import db
    m, qui = monde, _principal(monde, "person")
    lies = _projet_et_ses_lies(m)
    db.grant_resource("project", str(m["pid"]), *qui, role="editor", ttl_days=5)
    if etat == "echu":
        for kind, rid in lies.values():
            db.grant_resource(kind, rid, *qui, role="editor", ttl_days=5)
            _echoir(kind, rid, qui)
    out, rapport = _retirer_l_echeance_du_projet(m, "person")
    assert out["role"] == "editor"
    for t, x in lies.items():
        g = _grants(*x)[qui]
        assert (g["role"], g["expires_at"], rapport[t]["role"]) == ("viewer", None, "viewer")


def test_clear_expiry_en_cascade_avec_un_role_l_ecrit_comme_un_partage(monde):
    from oto_mcp import db
    m, qui = monde, _principal(monde, "person")
    lies = _projet_et_ses_lies(m)
    db.grant_resource("project", str(m["pid"]), *qui, role="viewer", ttl_days=5)
    for kind, rid in lies.values():
        db.grant_resource(kind, rid, *qui, role="manager", ttl_days=5)
    _, rapport = _retirer_l_echeance_du_projet(m, "person", role="editor")
    assert {t: _grants(*x)[qui]["role"] for t, x in lies.items()} == {
        "tableau": "editor", "procedure": "viewer"}
    assert {t: e["role"] for t, e in rapport.items()} == {
        "tableau": "editor", "procedure": "viewer"}


def test_clear_expiry_avec_ttl_days_est_refuse_et_n_ecrit_rien(monde):
    from oto_mcp import db
    from oto_mcp.capabilities._types import AuthzDenied
    m = monde
    _partager(m, "project", m["pid"], ttl_days=5)
    avant = _grants("project", m["pid"])
    with pytest.raises(AuthzDenied) as e:
        _partager(m, "project", m["pid"], ttl_days=3, clear_expiry=True)
    assert (e.value.status, e.value.code) == (400, "ttl_days_and_clear_expiry")
    with pytest.raises(ValueError):
        db.grant_resource("project", str(m["pid"]), "user", m["benef"], role="viewer",
                          ttl_days=3, clear_expiry=True)
    assert _grants("project", m["pid"]) == avant


@pytest.mark.parametrize("kw", [
    {"op": "share", "audience": "public"},
    {"op": "share", "audience": "private"},
    {"op": "unshare"},
])
def test_clear_expiry_hors_d_un_partage_a_un_principal_est_refuse(monde, kw):
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
    m = monde
    with pytest.raises(AuthzDenied) as e:
        R._resources(ResolvedCtx(sub=m["owner"], org_id=m["org_a"]),
                     R.ResourceInput(resource_type="project", resource_id=str(m["pid"]),
                                     email=f"{m['benef']}@example.test", clear_expiry=True,
                                     **kw))
    assert (e.value.status, e.value.code) == (400, "clear_expiry_grant_only")


def test_qui_ne_gouverne_pas_la_ressource_ne_retire_pas_l_echeance(monde):
    """Le bénéficiaire du partage (lecteur) : refusé par la règle d'accès, avant le
    handler, sur les deux surfaces."""
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities import resources_v2 as V
    from oto_mcp.capabilities._types import AuthzDenied, RawCtx
    m = monde
    _partager(m, "project", m["pid"], ttl_days=5)
    for cle, modele in (("resources.govern", R.ResourceInput),
                        ("resources.govern.v2", V.ResourceInputV2)):
        cap = next(c for c in R.CAPABILITIES if c.key == cle)
        inp = modele(op="share", resource_type="project", resource_id=str(m["pid"]),
                     role="viewer", clear_expiry=True, **_dest(m, "person"))
        with pytest.raises(AuthzDenied) as e:
            cap.authz(RawCtx(sub=m["benef"]), inp)
        assert e.value.status == 403
