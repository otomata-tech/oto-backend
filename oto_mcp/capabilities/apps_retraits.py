"""La trace des fichiers retirés des lignes d'un tableau, lue par les administrateurs de l'org
(`docs/apps.md`, « Des fichiers sur une ligne »).

`GET /api/orgs/{id}/file-deletions` : une page, la plus récente d'abord. Ni nom de fichier, ni
compteur, ni filtre par personne : elle sert à comprendre la disparition d'un fichier, pas à
suivre quelqu'un.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from .. import db
from ._authz import ORG_ADMIN_OF
from ._types import Capability, ResolvedCtx, RestBinding, cap_limit
from .registry import CAPABILITIES

LIMITE = 100
LIMITE_MAX = 500


class FileDeletionsInput(BaseModel):
    org_id: int
    before: Optional[int] = Field(default=None, description=(
        "`next_before` of the previous page. Omit it to start from the latest."))
    limit: int = Field(default=LIMITE, description=(
        f"Rows per page: {LIMITE} by default, at most {LIMITE_MAX} (capped)."))

    @field_validator("limit")
    @classmethod
    def _cap(cls, v):
        return cap_limit(v, LIMITE_MAX, default=LIMITE)


class FileDeletionPerson(BaseModel):
    """Someone in the log. Their account deleted: `deleted_account` is true and nothing
    identifies them."""
    name: Optional[str] = None
    email: Optional[str] = None
    deleted_account: bool = False


class FileDeletion(BaseModel):
    id: int
    file_id: int
    table_id: str
    row_id: str
    uploaded_by: FileDeletionPerson
    deleted_by: FileDeletionPerson
    deleted_at: datetime


class FileDeletions(BaseModel):
    deletions: list[FileDeletion]
    next_before: Optional[int] = None
    kept_months: int


def _personne(r: dict, qui: str) -> dict:
    if not r[f"{qui}_connu"]:
        return {"deleted_account": True}
    return {"name": r[f"{qui}_name"], "email": r[f"{qui}_email"]}


def _file_deletions(ctx: ResolvedCtx, inp: FileDeletionsInput) -> dict:
    rows = db.apps.row_file_deletions(inp.org_id, inp.before, inp.limit)
    return {"deletions": [{"id": r["id"], "file_id": r["file_id"], "table_id": str(r["ns_id"]),
                           "row_id": r["row_id"], "uploaded_by": _personne(r, "up"),
                           "deleted_by": _personne(r, "by"), "deleted_at": r["deleted_at"]}
                          for r in rows],
            "next_before": rows[-1]["id"] if len(rows) == inp.limit else None,
            "kept_months": db.apps.SUPPRESSIONS_MOIS}


CAPABILITIES += [
    Capability(
        key="org.file_deletions", handler=_file_deletions, Input=FileDeletionsInput,
        Output=FileDeletions, authz=ORG_ADMIN_OF("org_id"), mcp=None,
        description="Files deleted from the rows of this org's tables, latest first (org admin): "
                    "which file, table and row, who had attached it, who deleted it and when. "
                    "Never the file's name or content. "
                    f"Kept {db.apps.SUPPRESSIONS_MOIS} months, then purged.",
        rest=RestBinding("GET", "/api/orgs/{id}/file-deletions", {"id": "org_id"})),
]
