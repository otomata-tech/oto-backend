"""Capacité `oto_project_files` (MCP-only) — lecture des « Autre document » d'un projet.

Handler sync ; on monkeypatche les seams (db/media_store) + le gate de contexte d'org
partagé avec `projects` (ADR 0023), pas de DB ni S3.
"""
import pytest

from oto_mcp.capabilities import project_files as P
from oto_mcp.capabilities import projects as PJ
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

# Org active = propriétaire du projet (un projet n'est lisible que dans son org, ADR 0023).
CTX = ResolvedCtx(sub="u1", org_id=99)
ROW = {"id": 7, "owner_type": "org", "owner_id": "99"}


@pytest.fixture
def seams(monkeypatch):
    monkeypatch.setattr(P.db, "get_project_by_id", lambda pid: dict(ROW, id=pid) if pid == 7 else None)
    monkeypatch.setattr(P.db, "page_project_files",
                        lambda pid, **kw: ([{"id": 1, "s3_key": "k/abc/file.pdf", "filename": "file.pdf",
                                             "mime": "application/pdf", "size_bytes": 10, "title": "Brief",
                                             "description": None, "summary": None,
                                             "created_at": "2026-06-30"}], 1))
    monkeypatch.setattr(P.media_store, "presign_get", lambda key, **k: f"https://signed/{key}")
    # Gate de contexte d'org (partagé avec `projects`) : pas de grant par défaut →
    # visibilité par owner-match seul ; pas de groupe.
    monkeypatch.setattr(PJ.db, "get_resource_grant", lambda *a, **k: None)
    monkeypatch.setattr(PJ.ownership.group_store, "list_groups_for_user", lambda sub, org_id=None: [])
    return monkeypatch


def test_list_signs_and_hides_key(seams):
    out = P._project_files(CTX, P.ProjectFilesInput(op="list", project_id=7))
    f = out["files"][0]
    assert "s3_key" not in f                                   # la clé S3 ne fuite jamais
    assert f["download_url"] == "https://signed/k/abc/file.pdf"
    assert f["title"] == "Brief"


def _projet_de(n: int):
    """Un faux `page_project_files` sur `n` fichiers (le plus récent d'abord), qui filtre et
    découpe comme la base : il rend la page ET le total du jeu filtré."""
    tous = [{"id": n - i, "project_id": 7, "s3_key": f"k/{n - i}", "filename": f"doc-{n - i}.pdf",
             "mime": "application/pdf", "title": ("Rapport annuel" if (n - i) % 10 == 0 else None)}
            for i in range(n)]
    vus = []

    def page(pid, *, name_contains=None, limit=None, offset=0):
        vus.append({"name_contains": name_contains, "limit": limit, "offset": offset})
        jeu = [dict(f) for f in tous if pid == 7 and (
            not name_contains or name_contains.lower() in
            f"{f['filename']} {f['title'] or ''}".lower())]
        fin = None if limit is None else offset + limit
        return jeu[offset:fin], len(jeu)
    return page, vus


@pytest.fixture
def signes(seams, monkeypatch):
    signees = []
    monkeypatch.setattr(P.media_store, "presign_get",
                        lambda key, **k: signees.append(key) or f"https://signed/{key}")
    return signees


def test_list_pagine_par_defaut_et_dit_ou_reprendre(seams, signes):
    """Mille fichiers : la page par défaut en rend 50, `total` dit combien il y en a, et
    seules les 50 URL servies sont signées — pas les mille."""
    page, vus = _projet_de(1000)
    seams.setattr(P.db, "page_project_files", page)
    out = P._project_files(CTX, P.ProjectFilesInput(op="list", project_id=7))
    assert len(out["files"]) == 50 and out["total"] == 1000 and out["next_offset"] == 50
    assert vus == [{"name_contains": None, "limit": 50, "offset": 0}]
    assert signes == [f["download_url"].removeprefix("https://signed/") for f in out["files"]]
    assert [f["id"] for f in out["files"]][:2] == [1000, 999]       # le plus récent d'abord


def test_list_derniere_page_rend_next_offset_null(seams, signes):
    page, _ = _projet_de(120)
    seams.setattr(P.db, "page_project_files", page)
    out = P._project_files(CTX, P.ProjectFilesInput(op="list", project_id=7, limit=50, offset=100))
    assert len(out["files"]) == 20 and out["total"] == 120 and out["next_offset"] is None
    assert len(signes) == 20


def test_list_filtre_par_nom(seams, signes):
    page, vus = _projet_de(1000)
    seams.setattr(P.db, "page_project_files", page)
    out = P._project_files(CTX, P.ProjectFilesInput(op="list", project_id=7,
                                                    name_contains="RAPPORT", limit=200))
    assert out["total"] == 100 and len(out["files"]) == 100 and out["next_offset"] is None
    assert all(f["title"] == "Rapport annuel" for f in out["files"])
    assert vus[-1]["name_contains"] == "RAPPORT"


def test_list_bornes_de_page():
    """Plafond 200, au moins 1, pas d'offset négatif : refusés à la validation."""
    import pydantic
    for kw in ({"limit": 201}, {"limit": 0}, {"offset": -1}):
        with pytest.raises(pydantic.ValidationError):
            P.ProjectFilesInput(op="list", project_id=7, **kw)


def test_get_rend_un_fichier_du_projet_signe(seams, signes):
    seams.setattr(P.db, "get_project_file",
                  lambda fid: {"id": fid, "project_id": 7, "s3_key": "k/42", "filename": "cr.pdf",
                               "mime": "application/pdf", "title": "CR"} if fid == 42 else None)
    out = P._project_files(CTX, P.ProjectFilesInput(op="get", project_id=7, file_id=42))
    assert out["file"]["id"] == 42 and "s3_key" not in out["file"]
    assert out["file"]["download_url"] == "https://signed/k/42"
    assert signes == ["k/42"]


def test_get_d_un_fichier_d_un_autre_projet_ou_inconnu_est_un_404(seams, signes):
    seams.setattr(P.db, "get_project_file",
                  lambda fid: {"id": fid, "project_id": 8, "s3_key": "k/42"} if fid == 42 else None)
    for fid in (42, 999):
        with pytest.raises(AuthzDenied) as e:
            P._project_files(CTX, P.ProjectFilesInput(op="get", project_id=7, file_id=fid))
        assert e.value.code == "unknown_file" and e.value.status == 404
    assert signes == []


def test_get_requiert_file_id(seams):
    with pytest.raises(AuthzDenied) as e:
        P._project_files(CTX, P.ProjectFilesInput(op="get", project_id=7))
    assert e.value.code == "missing_file_id" and e.value.status == 400


def test_get_hors_org_est_bloque_comme_list(seams, monkeypatch):
    monkeypatch.setattr(P.db, "get_project_by_id",
                        lambda pid: dict(ROW, id=pid, owner_id="83") if pid == 7 else None)
    monkeypatch.setattr(PJ.ownership, "can_access", lambda sub, t, rid, want="read": False)
    monkeypatch.setattr(P.db, "get_project_file", lambda fid: {"id": fid, "project_id": 7,
                                                               "s3_key": "k"})
    with pytest.raises(AuthzDenied) as e:
        P._project_files(CTX, P.ProjectFilesInput(op="get", project_id=7, file_id=1))
    assert e.value.code == "unknown_project" and e.value.status == 404


def test_la_description_dit_get_pour_un_fichier_connu_et_list_pour_chercher():
    from oto_mcp.capabilities.registry import caps_with_mcp
    texte = {c.mcp: c for c in caps_with_mcp()}["oto_project_files"].description
    for attendu in ("op=get + project_id + file_id", "op=list + name_contains", "PAGINATED",
                    "next_offset", "default 50", "`oto_search`"):
        assert attendu in texte, attendu


def test_unknown_project(seams):
    with pytest.raises(AuthzDenied) as e:
        P._project_files(CTX, P.ProjectFilesInput(op="list", project_id=999))
    assert e.value.code == "unknown_project" and e.value.status == 404


def test_other_org_hidden(seams, monkeypatch):
    # Docs d'un projet d'une AUTRE org sans accès : invisibles en contexte, 404 non-disclosant
    # (même gate que `oto_project op=get`).
    monkeypatch.setattr(P.db, "get_project_by_id",
                        lambda pid: dict(ROW, id=pid, owner_id="83") if pid == 7 else None)
    monkeypatch.setattr(PJ.ownership, "can_access", lambda sub, t, rid, want="read": False)
    with pytest.raises(AuthzDenied) as e:
        P._project_files(CTX, P.ProjectFilesInput(op="list", project_id=7))
    assert e.value.code == "unknown_project" and e.value.status == 404


def test_cross_org_member_blocked(seams, monkeypatch):
    # Membre de l'org propriétaire mais org active ≠ → bloqué en contexte (bascule d'org).
    monkeypatch.setattr(P.db, "get_project_by_id",
                        lambda pid: dict(ROW, id=pid, owner_id="83") if pid == 7 else None)
    monkeypatch.setattr(PJ.ownership, "can_access", lambda sub, t, rid, want="read": True)
    monkeypatch.setattr(PJ.org_store, "get_org", lambda oid: {"id": oid, "name": "Org Exemple"})
    ctx = ResolvedCtx(sub="u1", org_id=44)
    with pytest.raises(AuthzDenied) as e:
        P._project_files(ctx, P.ProjectFilesInput(op="list", project_id=7))
    assert e.value.code == "wrong_org_context" and e.value.status == 403


@pytest.fixture
def delete_seams(seams, monkeypatch):
    calls = {"deleted": [], "s3": [], "activity": []}
    monkeypatch.setattr(P.db, "get_project_file",
                        lambda fid: {"id": fid, "project_id": 7, "s3_key": "k/abc/file.pdf",
                                     "filename": "file.pdf", "title": "Brief"} if fid == 1 else None)
    monkeypatch.setattr(P.db, "delete_project_file", lambda fid: calls["deleted"].append(fid))
    monkeypatch.setattr(P.media_store, "delete_by_key", lambda key: calls["s3"].append(key))
    monkeypatch.setattr(P.db, "log_project_activity",
                        lambda pid, sub, action, detail: calls["activity"].append((pid, sub, action, detail)))
    monkeypatch.setattr(P.ownership, "can_access", lambda sub, t, rid, want="read": True)
    return calls


def test_delete_removes_row_and_object(delete_seams):
    out = P._project_files(CTX, P.ProjectFilesInput(op="delete", project_id=7, file_id=1))
    assert out == {"ok": True}
    assert delete_seams["deleted"] == [1]
    assert delete_seams["s3"] == ["k/abc/file.pdf"]              # l'objet stocké part aussi
    assert delete_seams["activity"] == [(7, "u1", "project.file_delete", "Brief")]


def test_delete_d_un_gros_fichier_retire_toutes_ses_versions(delete_seams, monkeypatch):
    """Un gros fichier (`expires_at` renseigné) part avec TOUTES ses versions, par la voie
    commune `media_store.retirer_fichier_projet` — jamais par `delete_by_key`, qui ne
    poserait qu'un marqueur dans un seau versionné."""
    from datetime import datetime, timezone
    monkeypatch.setattr(P.db, "get_project_file", lambda fid: {
        "id": fid, "project_id": 7, "s3_key": "project-files/7/a/film.mp4",
        "filename": "film.mp4", "title": None, "expires_at": datetime.now(timezone.utc)})
    versions = []
    monkeypatch.setattr(P.media_store, "supprimer_toutes_versions",
                        lambda key: versions.append(key) or 2)
    assert P._project_files(CTX, P.ProjectFilesInput(op="delete", project_id=7,
                                                     file_id=1)) == {"ok": True}
    assert delete_seams["deleted"] == [1]
    assert versions == ["project-files/7/a/film.mp4"] and delete_seams["s3"] == []


def test_delete_d_un_gros_fichier_que_le_stockage_refuse_garde_la_ligne(delete_seams,
                                                                        monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setattr(P.db, "get_project_file", lambda fid: {
        "id": fid, "project_id": 7, "s3_key": "project-files/7/a/film.mp4",
        "filename": "film.mp4", "title": None, "expires_at": datetime.now(timezone.utc)})

    def refuse(key):
        raise P.media_store.MediaError(500, "delete_failed", "refusé")

    monkeypatch.setattr(P.media_store, "supprimer_toutes_versions", refuse)
    with pytest.raises(AuthzDenied) as e:
        P._project_files(CTX, P.ProjectFilesInput(op="delete", project_id=7, file_id=1))
    assert (e.value.status, e.value.code) == (500, "delete_failed")
    assert delete_seams["deleted"] == [] and delete_seams["activity"] == []


def test_delete_requires_file_id(delete_seams):
    with pytest.raises(AuthzDenied) as e:
        P._project_files(CTX, P.ProjectFilesInput(op="delete", project_id=7))
    assert e.value.code == "missing_file_id" and e.value.status == 400


def test_delete_unknown_or_foreign_file(delete_seams, monkeypatch):
    # Fichier inexistant, ou rattaché à un AUTRE projet que celui de l'appel : 404.
    monkeypatch.setattr(P.db, "get_project_file",
                        lambda fid: {"id": fid, "project_id": 8, "s3_key": "k"} if fid == 1 else None)
    for fid in (1, 999):
        with pytest.raises(AuthzDenied) as e:
            P._project_files(CTX, P.ProjectFilesInput(op="delete", project_id=7, file_id=fid))
        assert e.value.code == "unknown_file" and e.value.status == 404
    assert delete_seams["deleted"] == []


def test_delete_needs_write_access(delete_seams, monkeypatch):
    # Lecture OK (le gate de contexte passe) mais pas d'accès write → 403, rien détruit.
    monkeypatch.setattr(P.ownership, "can_access",
                        lambda sub, t, rid, want="read": want == "read")
    with pytest.raises(AuthzDenied) as e:
        P._project_files(CTX, P.ProjectFilesInput(op="delete", project_id=7, file_id=1))
    assert e.value.code == "forbidden" and e.value.status == 403
    assert delete_seams["deleted"] == [] and delete_seams["s3"] == []


def test_capability_registered():
    from oto_mcp.capabilities.registry import CAPABILITIES
    cap = next((c for c in CAPABILITIES if c.key == "me.project_files"), None)
    assert cap is not None and cap.mcp == "oto_project_files" and cap.rest is None


def test_la_description_nomme_les_vrais_chemins_d_ajout():
    """oto-backend#1301 : le texte servi disait l'ajout réservé au tableau de bord, alors
    que deux outils déposent un fichier de projet. Il nomme ces outils, et chacun accepte
    bien `target=project_file` — le texte ne promet que ce qui est servi."""
    from typing import get_args

    from oto_mcp.capabilities import uploads as U
    from oto_mcp.capabilities.registry import caps_with_mcp
    caps = {c.mcp: c for c in caps_with_mcp()}
    texte = caps["oto_project_files"].description
    assert "dashboard-only" not in texte
    for outil in ("oto_import", "oto_upload_url"):
        assert f"`{outil} target=project_file`" in texte
        assert "project_file" in get_args(caps[outil].Input.model_fields["target"].annotation)
