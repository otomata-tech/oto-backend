"""Le journal des lectures sensibles d'une org, LU par l'outil de cette org — et la durée
de sa conservation, posée par la plateforme (oto-backend#2029, `docs/lectures-sensibles.md`).

- `GET /api/service/orgs/{id}/connector-reads` : REST seule, identité de SERVICE portant
  le rôle `read_audit` (`auth/service_identity.py`), et l'org dans la liste FERMÉE que
  l'instance lie à ce client (`service_org_not_allowed` sinon). Une page de lignes
  (500 par défaut, 1000 au plus, filtre `connector`), et `curseur_suivant`, OPAQUE, à
  repasser tel quel en `after`. Sans perte : une ligne validée en retard n'est jamais
  sautée (`db/lectures_sensibles.page`).
- `GET /api/orgs/{id}/connector-reads/retention` : la durée de conservation, LUE par un
  administrateur de l'org ;
- `PUT /api/admin/orgs/{id}/connector-reads/retention` : la durée POSÉE par la plateforme
  (super admin : une écriture sur une org tierce), 180 jours au moins
  (`retention_below_minimum`). L'org ne règle pas seule la durée de sa propre trace.
  Chaque changement est un fait du journal d'audit (`tool_calls`, lu par
  `org.audit_log.export`) : qui, avant, après. Sans durée posée, la purge garde un an
  (`JOURS_DEFAUT`).
"""
from __future__ import annotations

import base64
import binascii
import json
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from .. import calllog, db
from ..auth import service_identity
from ..db import lectures_sensibles as journal
from ._authz import ORG_ADMIN_OF, SERVICE_ROLE, SUPER_ADMIN
from ._org_du_service import ORG_INCONNUE, org_ou_404
from ._types import (AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding,
                     cap_limit)
from .registry import CAPABILITIES

_ID = {"id": "org_id"}
LIMITE_DEFAUT = 500
LIMITE_MAX = 1000
JOURS_MIN, JOURS_MAX = journal.JOURS_MIN, journal.JOURS_MAX
#: Le nom du fait d'audit d'un changement de durée, dans `tool_calls`.
FAIT_RETENTION = "org.connector_reads.retention.set"

_CURSEUR_ILLISIBLE = DeclaredError(
    400, "invalid_cursor", "`after` illisible, tronqué, pris du journal d'une autre org, "
                           "d'une lecture sous un autre filtre `connector`, ou d'une autre "
                           "base que celle qui sert aujourd'hui le journal")
_TROP_COURT = DeclaredError(
    400, "retention_below_minimum", f"durée inférieure à {journal.JOURS_MIN} jours")
_HORS_LISTE = DeclaredError(
    403, "service_org_not_allowed", "le client de service n'est pas lié à cette org")

#: Le rôle seul : l'org se juge ensuite, dans le handler, contre la liste que l'instance lie
#: au client (`exiger_org_liee`).
READ_AUDIT_SERVICE = SERVICE_ROLE(service_identity.READ_AUDIT)


def exiger_org_liee(org_id: int) -> None:
    """403 `service_org_not_allowed` si l'instance ne lie pas `org_id` au client de service
    courant — jugé AVANT d'examiner l'org (aucun oracle d'existence hors liste)."""
    client = (service_identity.current() or {}).get("client_id")
    if not client or int(org_id) not in service_identity.orgs_liees(client):
        raise AuthzDenied(403, "service_org_not_allowed",
                          f"Ce client de service n'est pas lié à l'org #{org_id}.")


# ── le curseur : opaque, il nomme son org, son filtre et sa base ─────────────
#
# La position `(xact_id, id)` n'a de sens que dans le cluster PostgreSQL qui a émis le
# `xact_id` (`db/lectures_sensibles.identite_du_cluster`) : après un déménagement de
# base, un curseur ancien est refusé, jamais relu — relu, il sauterait les lignes de la
# nouvelle base dont la transaction est en deçà de sa position.

def encoder_curseur(org_id: int, xact_id: str, ligne_id: int,
                    connecteur: Optional[str] = None) -> str:
    brut = json.dumps({"o": int(org_id), "x": str(xact_id), "i": int(ligne_id),
                       "c": connecteur or None, "k": journal.identite_du_cluster()},
                      separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(brut).decode().rstrip("=")


def decoder_curseur(curseur: str, org_id: int,
                    connecteur: Optional[str] = None) -> tuple[str, int]:
    """→ `(xact_id, id)`, ou 400 `invalid_cursor` — jamais une panne ni un repli.

    Le curseur nomme son org ET son filtre `connector` : sous un filtre, la position
    `(xact_id, id)` est celle de la dernière ligne DU FILTRE, et la reprendre sous un
    autre filtre (ou sans) sauterait les lignes que le premier écartait. Refusé : un
    changement de filtre repart du début."""
    try:
        brut = base64.urlsafe_b64decode(curseur + "=" * (-len(curseur) % 4))
        d = json.loads(brut)
        o, x, i, c, k = int(d["o"]), str(d["x"]), int(d["i"]), d.get("c"), str(d["k"])
        if not x.isdigit():
            raise ValueError("xact_id")
    except (binascii.Error, ValueError, TypeError, KeyError, UnicodeDecodeError,
            AttributeError) as e:
        raise AuthzDenied(400, "invalid_cursor",
                          "`after` est illisible : repasse `curseur_suivant` tel quel.") from e
    if o != int(org_id):
        raise AuthzDenied(400, "invalid_cursor",
                          f"`after` vient du journal d'une autre org que #{org_id}.")
    if (c or None) != (connecteur or None):
        raise AuthzDenied(400, "invalid_cursor",
                          "`after` vient d'une lecture sous un autre filtre `connector` : "
                          "un changement de filtre repart du début (sans `after`).")
    if k != journal.identite_du_cluster():
        raise AuthzDenied(400, "invalid_cursor",
                          "`after` vient d'une autre base que celle qui sert aujourd'hui le "
                          "journal : repartir du début (sans `after`), en écartant les "
                          "lignes déjà reçues par leur `id`.")
    return x, i


# ── la route de service ──────────────────────────────────────────────────────

class ConnectorReadsInput(BaseModel):
    org_id: int
    after: Optional[str] = Field(default=None, description=(
        "Opaque cursor: `curseur_suivant` from the previous page, sent back verbatim. "
        "Omit it to read from the beginning."))
    limit: int = Field(default=LIMITE_DEFAUT, description=(
        f"Rows per page: {LIMITE_DEFAUT} by default, at most {LIMITE_MAX} (capped)."))
    connector: Optional[str] = Field(default=None, description=(
        "Only the reads of this connector. A cursor is bound to its filter: changing "
        "the filter restarts from the beginning (no `after`)."))

    @field_validator("limit")
    @classmethod
    def _cap(cls, v):
        return cap_limit(v, LIMITE_MAX, default=LIMITE_DEFAUT)


class ConnectorRead(BaseModel):
    """Une lecture sensible : UNE ligne par patient servi. Aucun contenu."""
    id: int = Field(description="Insertion sequence of the row.")
    lu_le: str = Field(description="When the read was logged (UTC, ISO 8601).")
    utilisateur_id: str = Field(description="The person's canonical account id.")
    courriel: Optional[str] = Field(default=None,
                                    description="The person's email at the time of the read.")
    token_kind: str = Field(description="`oauth` (interactive session), `user` (named "
                                        "token), or `rest` (the application's REST face).")
    voie: Optional[str] = Field(default=None, description=(
        "How the person called the tool: `mcp` (a direct MCP call), `oto_call`, or `rest` "
        "(the application's REST face). Null on a row written before this field."))
    compte: Optional[str] = Field(default=None, description=(
        "The connector account that served the read: the reference of the key used "
        "(several, comma-separated, if the call used several). Null on a row written "
        "before this field, or when no stored key served the call."))
    outil: str = Field(description="The tool called.")
    connecteur: str = Field(description="Its connector.")
    nature: str = Field(description="What was read (declared by the tool).")
    dossier: Optional[str] = Field(default=None,
                                   description="Opaque reference of the record read.")
    patient: str = Field(description="Opaque reference of the patient served.")
    call_uid: str = Field(description="The call: every row of one call shares it.")


class ConnectorReads(BaseModel):
    """Une page du journal des lectures sensibles de l'org, dans l'ordre où les lignes
    deviennent définitives. `curseur_suivant` est à repasser tel quel en `after`, même
    sur une page vide (il reste alors celui reçu) : une page vide dit « rien de neuf pour
    l'instant », jamais « fin du journal »."""
    lignes: list[ConnectorRead]
    curseur_suivant: Optional[str] = Field(default=None, description=(
        "Cursor to send back as `after`; null only while nothing has been served yet."))


def _connector_reads(ctx: ResolvedCtx, inp: ConnectorReadsInput) -> dict:
    exiger_org_liee(inp.org_id)
    org_ou_404(inp.org_id)
    connecteur = inp.connector or None
    apres = decoder_curseur(inp.after, inp.org_id, connecteur) if inp.after else None
    rows = journal.page(inp.org_id, apres=apres, limite=inp.limit, connecteur=connecteur)
    suivant = inp.after
    if rows:
        dernier = rows[-1]
        suivant = encoder_curseur(inp.org_id, dernier["xact_id"], dernier["id"], connecteur)
    return {"lignes": [{k: r[k] for k in journal.COLONNES_SERVIES} for r in rows],
            "curseur_suivant": suivant}


# ── la conservation, posée par la plateforme ──────────────────────────────────

class RetentionGetInput(BaseModel):
    org_id: int


class RetentionSetInput(BaseModel):
    org_id: int
    days: int = Field(le=JOURS_MAX, description=(
        f"How long a sensitive-read row is kept, in days ({JOURS_MIN} to {JOURS_MAX}); "
        "older rows are purged daily."))


class ConnectorReadsRetention(BaseModel):
    """La durée de conservation du journal des lectures sensibles de l'org, posée par la
    plateforme. `days` nul : aucune durée posée ; `effective_days` : celle que la purge
    applique, la durée posée ou un an par défaut, ou la durée d'avant pendant le délai
    d'une baisse ; `lowering_effective_at` : la fin de ce délai, sinon nul."""
    org_id: int
    days: Optional[int] = None
    effective_days: int
    lowering_effective_at: Optional[str] = None
    set_at: Optional[str] = None
    set_by: Optional[str] = None


def _retention(org_id: int, r: Optional[dict]) -> dict:
    """`days` : la durée posée (None sans durée posée) ; `effective_days` : celle que la
    purge applique (`en_vigueur`, ou `journal.JOURS_DEFAUT` sans durée posée) ;
    `lowering_effective_at` : la date d'effet d'une baisse en attente."""
    r = r or {}
    baisse = r.get("baisse_effective_le")
    return {"org_id": org_id, "days": r.get("jours"),
            "effective_days": r.get("en_vigueur") or journal.JOURS_DEFAUT,
            "lowering_effective_at": str(baisse) if baisse is not None else None,
            "set_at": str(r["pose_le"]) if r.get("pose_le") is not None else None,
            "set_by": r.get("pose_par")}


def _retention_get(ctx: ResolvedCtx, inp: RetentionGetInput) -> dict:
    return _retention(inp.org_id, journal.conservation(inp.org_id))


def _retention_set(ctx: ResolvedCtx, inp: RetentionSetInput) -> dict:
    """Pose la durée ET son fait d'audit, dans UNE transaction : pas de changement sans
    trace, pas de trace d'un changement qui n'a pas eu lieu."""
    if inp.days < JOURS_MIN:
        raise AuthzDenied(400, "retention_below_minimum",
                          f"La durée de conservation est de {JOURS_MIN} jours au moins.")
    org_ou_404(inp.org_id)
    with db.transaction_d_ecriture():
        r = journal.poser_conservation(inp.org_id, inp.days, ctx.sub)
        args = {"org_id": inp.org_id, "avant": r["avant"], "apres": r["jours"]}
        db.insert_tool_call({"kind": "rest", "sub": ctx.sub, "tool": FAIT_RETENTION,
                             "org_id": inp.org_id, "ok": True,
                             "args": calllog.truncated_args(args, tool=FAIT_RETENTION)})
    return _retention(inp.org_id, r)


_RETENTION = "/api/orgs/{id}/connector-reads/retention"
_RETENTION_ADMIN = "/api/admin/orgs/{id}/connector-reads/retention"

CAPABILITIES += [
    Capability(
        key="service.org.connector_reads", handler=_connector_reads,
        Input=ConnectorReadsInput, authz=READ_AUDIT_SERVICE, mcp=None,
        Output=ConnectorReads, errors=(ORG_INCONNUE, _CURSEUR_ILLISIBLE, _HORS_LISTE),
        description="[service read_audit] The org's log of SENSITIVE READS: one row per "
                    "patient served by a marked connector tool — who, when, which tool, "
                    "opaque references, never content. Page by `after` (opaque cursor, "
                    "sent back verbatim): a row committed late is never skipped.",
        rest=RestBinding("GET", "/api/service/orgs/{id}/connector-reads", _ID)),
    Capability(
        key="org.connector_reads.retention.get", handler=_retention_get,
        Input=RetentionGetInput, authz=ORG_ADMIN_OF("org_id"), mcp=None,
        Output=ConnectorReadsRetention,
        description="How long the org keeps its log of sensitive reads (org admin, read "
                    "only: the platform sets it).",
        rest=RestBinding("GET", _RETENTION, _ID)),
    Capability(
        key="platform.org.connector_reads.retention.set", handler=_retention_set,
        Input=RetentionSetInput, authz=SUPER_ADMIN, mcp=None,
        Output=ConnectorReadsRetention, errors=(ORG_INCONNUE, _TROP_COURT),
        description="[super admin] Set how long an org keeps its log of sensitive reads, "
                    f"in days ({JOURS_MIN} to {JOURS_MAX}). The org itself cannot: it "
                    "does not set the retention of its own trail. A shorter retention "
                    f"takes effect after {journal.JOURS_DELAI_BAISSE} days "
                    "(`lowering_effective_at`); a longer one at once. Each change is an "
                    "audit fact (who, before, after). Older rows are purged daily.",
        rest=RestBinding("PUT", _RETENTION_ADMIN, _ID)),
]
