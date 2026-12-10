"""Documents bruts d'un projet exposés à l'AGENT (carte « Autre document », ADR 0032 §3).

MCP-only : la face REST (upload multipart + list + get + delete) vit dans
`capabilities/media_and_files.py` et `api/projects.py`. Ici on donne à Claude la
LECTURE de ce qui est attaché au projet — un fichier par son id (`op=get`), ou une
page filtrée par nom (`op=list`), chacun avec titre/description/résumé et une URL de
téléchargement signée — et la SUPPRESSION (purger un doc périmé sans surface humaine ;
miroir du DELETE REST). L'ajout n'est pas ici : `oto_import target=project_file` (un
fichier que le serveur atteint) et `oto_upload_url target=project_file` (un fichier
poussé par PUT signé), plus l'upload multipart du tableau de bord.

⚠️ **`op=list` est PAGINÉE** (défaut 50, plafond 200), filtre et page en base : sur un
projet d'un millier de fichiers, la liste entière dépassait le million de caractères et
le client la coupait — l'agent ne retrouvait jamais l'URL du fichier cherché. Seules
les URL de la page servie sont signées. `total` et `next_offset` disent qu'il en reste.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from .. import db, large_uploads, media_store, ownership  # noqa: F401 — media_store : seam des tests
from . import projects as _projects
from ._fichiers_projet import LIMITE_DEFAUT, LIMITE_MAX, fichier_signe, page_signee
from ._authz import SUB_ONLY
from ._types import AuthzDenied, Capability, DeclaredError, ResolvedCtx
from .registry import CAPABILITIES


class ProjectFilesInput(BaseModel):
    op: Literal["list", "get", "delete"]
    project_id: int
    file_id: Optional[int] = Field(None, description=(
        "Required for op=get and op=delete. The `ref` of a `fichier` hit of `oto_search` "
        "is this id."))
    name_contains: Optional[str] = Field(None, description=(
        "op=list: only files whose filename or title contains this text "
        "(case- and accent-insensitive)."))
    limit: int = Field(LIMITE_DEFAUT, ge=1, le=LIMITE_MAX, description=(
        f"op=list: page size (default {LIMITE_DEFAUT}, max {LIMITE_MAX})."))
    offset: int = Field(0, ge=0, description=(
        "op=list: where the page starts; pass the previous `next_offset`."))


def _fichier_du_projet(inp: ProjectFilesInput) -> dict:
    """Le fichier désigné, s'il appartient bien au projet de l'appel — sinon 404, que
    l'id soit inconnu ou celui d'un fichier d'un AUTRE projet (non-disclosant)."""
    existing = db.get_project_file(inp.file_id)
    if not existing or existing["project_id"] != inp.project_id:
        raise AuthzDenied(404, "unknown_file", f"Fichier #{inp.file_id} inconnu sur ce projet.")
    return existing


def _project_files(ctx: ResolvedCtx, inp: ProjectFilesInput) -> dict:
    row = db.get_project_by_id(inp.project_id)
    if row is None:
        raise AuthzDenied(404, "unknown_project", f"Projet #{inp.project_id} inconnu.")
    # Même gate de contexte d'org que `oto_project op=get` (ADR 0023) : les docs d'un
    # projet ne sont lisibles que DANS l'org du projet, pas depuis une autre de mes orgs.
    _projects._require_active_org_visible(ctx, row)

    if inp.op in ("get", "delete") and inp.file_id is None:
        raise AuthzDenied(400, "missing_file_id", f"op={inp.op} requiert file_id.")

    if inp.op == "get":
        return {"file": fichier_signe(_fichier_du_projet(inp))}

    if inp.op == "delete":
        existing = _fichier_du_projet(inp)
        if not ownership.can_access(ctx.sub, _projects.RTYPE, str(inp.project_id), "write"):
            raise AuthzDenied(403, "forbidden", "Écriture refusée sur ce projet.")
        # Un gros fichier : l'objet (toutes versions) d'abord, puis la ligne.
        if not large_uploads.supprimer_fichier_projet(existing):
            raise AuthzDenied(500, "delete_failed",
                              "The stored file could not be removed: it is kept, try again "
                              "later.")
        db.log_project_activity(inp.project_id, ctx.sub, "project.file_delete",
                                existing.get("title") or existing.get("filename"))
        return {"ok": True}

    return page_signee(inp.project_id, name_contains=inp.name_contains,
                       limit=inp.limit, offset=inp.offset)


CAPABILITIES += [
    Capability(
        key="me.project_files", handler=_project_files, Input=ProjectFilesInput,
        authz=SUB_ONLY,
        description=(
            "A project's raw documents (« Autre document » — PDF/HTML/etc. attached to "
            "the project). A KNOWN file (e.g. a `fichier` hit of `oto_search`: its `ref` "
            "is the file id) → op=get + project_id + file_id: that one file, with its "
            "metadata and a signed download_url. To FIND a file by name → op=list + "
            "name_contains (case-insensitive, on filename and title). op=list is "
            f"PAGINATED, newest first: at most `limit` files per call (default "
            f"{LIMITE_DEFAUT}, max {LIMITE_MAX}) from `offset`; `total` counts the "
            "matching files and `next_offset` is the offset of the next page (null when "
            "there is none) — without a filter, a project of more than "
            f"{LIMITE_DEFAUT} files does NOT come back whole in one call. Each file: "
            "filename + title/description/summary + a signed, temporary download_url "
            "(read access; it expires — ask again rather than caching it); `expires_at` "
            "set = a temporary large file, deleted automatically on that date — say so "
            "to the user. op=delete + "
            "file_id → remove an outdated document (write access; deletes the stored "
            "object too). To add one: `oto_import target=project_file` (a file the "
            "server can reach) or `oto_upload_url target=project_file` (a file you push)."
        ),
        mcp="oto_project_files",
        errors=(
            DeclaredError(500, "delete_failed",
                          "`op=delete` : le stockage a refusé de retirer un gros fichier "
                          "(toutes ses versions) : le fichier est gardé, réessayer plus tard"),
        ),
    ),
]
