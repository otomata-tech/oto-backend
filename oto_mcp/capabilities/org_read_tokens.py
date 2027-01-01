"""Les jetons qui ne font que LIRE une org : les créer, les voir, les couper
(`auth/lecture_d_org`, `docs/jeton-lecture-organisation.md`).

- la création passe par `POST /api/me/tokens` (`api_tokens._my_create`), qui délègue ici ;
- `GET|DELETE /api/orgs/{id}/read-tokens[/{token_id}]` : tout admin de l'org voit et coupe
  ceux de SON org — ce genre de jeton seulement, aucun autre jeton d'un membre.

Le jeton est celui de la personne (`kind='user'`), enfermé dans l'org par le verrou. Sa
création et sa révocation laissent chacune une ligne au journal de l'org : qui, quelle
échéance, jamais le secret.
"""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel

from .. import calllog, config, db, session_tableau_de_bord
from ..auth import lecture_d_org, token_scopes
from ..db import shell as db_shell
from ._authz import ORG_ADMIN_OF
from ._types import AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding
from .registry import CAPABILITIES
from .transfer_scope import exiger_admin_reel

_CHEMIN = "/api/orgs/{id}/read-tokens"
_ID = {"id": "org_id"}

FAIT_CREATION, FAIT_REVOCATION = "org.read_token.created", "org.read_token.revoked"

REFUS_DE_CREATION = (
    DeclaredError(403, "org_read_token_session_required",
                  "une portée `orgs` se demande depuis le tableau de bord, par la personne "
                  "elle-même : ni un jeton, ni une autre application, ni « en tant que »"),
    DeclaredError(400, "org_read_token_ttl",
                  "une portée `orgs` exige `ttl_days` = 1, jamais plus"),
    DeclaredError(403, "org_admin_required",
                  "une portée `orgs` se demande par un administrateur de l'org, qui n'est "
                  "pas archivée"),
)


# --- Création ---------------------------------------------------------------

def creer(ctx: ResolvedCtx, scopes: dict, *, label: str, ttl_days: Optional[int]) -> dict:
    """Émet le jeton d'une portée `orgs` déjà validée (`token_scopes.parse`)."""
    if session_tableau_de_bord.ecart() is not None:
        raise AuthzDenied(
            403, "org_read_token_session_required",
            "Un jeton de lecture d'organisation se crée depuis le tableau de bord, par la "
            f"personne elle-même : ouvrez {config.dashboard_url_for(ctx.sub)}.")
    org = token_scopes.org_lue(scopes)
    assert org is not None and ctx.sub is not None
    exiger_admin_reel(org, ctx.sub)
    if not ttl_days or ttl_days > lecture_d_org.TTL_MAX_JOURS:
        raise AuthzDenied(400, "org_read_token_ttl",
                          "Un jeton de lecture d'organisation exige `ttl_days` = "
                          f"{lecture_d_org.TTL_MAX_JOURS}, jamais plus.")
    with db.transaction_d_ecriture():
        token = db.create_api_token(ctx.sub, label=label, ttl_days=ttl_days, scopes=scopes,
                                    verrou_org=True, verrou_org_id=org)
        _tracer(FAIT_CREATION, ctx.sub, db.jeton_de_lecture_d_org(token=token))
    return {"token": token, "label": label, "scopes": scopes, "ttl_days": ttl_days}


def refuser(scopes: Optional[dict], quoi: str) -> None:
    """La portée `orgs` n'existe que sur le jeton qu'un admin se crée à lui-même."""
    if token_scopes.org_lue(scopes) is not None:
        raise AuthzDenied(400, "invalid_scopes",
                          f"{quoi} ne porte pas la portée `orgs` : un administrateur de "
                          "l'org crée ce jeton lui-même, depuis le tableau de bord.")


def tracer_revocation(token_id: int, par: str) -> None:
    """La ligne d'une révocation réussie, si ce jeton en est un de lecture d'org."""
    jeton = db.jeton_de_lecture_d_org(token_id=token_id)
    if jeton is not None:
        _tracer(FAIT_REVOCATION, par, jeton)


def _tracer(fait: str, par: str, jeton: dict) -> None:
    db.insert_tool_call({
        "kind": "rest", "tool": fait, "sub": par, "org_id": jeton["org_id"], "ok": True,
        "args": calllog.truncated_args(
            {"token_id": jeton["id"], "bearer": jeton["sub"],
             "expires_at": str(jeton["expires_at"])}, tool=fait)})


# --- Liste et révocation par les admins de l'org ------------------------------

class OrgReadTokenListInput(BaseModel):
    org_id: int
    include_revoked: bool = False


class OrgReadTokenDeleteInput(BaseModel):
    org_id: int
    token_id: int


class OrgReadToken(BaseModel):
    """Un jeton de lecture de l'org, SANS son secret. `created_by` = son porteur."""
    id: int
    label: Optional[str] = None
    created_by: str
    created_by_name: Optional[str] = None
    created_at: Optional[Any] = None
    last_used_at: Optional[Any] = None
    expires_at: Optional[Any] = None
    revoked_at: Optional[Any] = None
    revoked_by: Optional[str] = None


class OrgReadTokenList(BaseModel):
    tokens: list[OrgReadToken]


class OrgReadTokenDeleted(BaseModel):
    ok: bool


def _list(ctx: ResolvedCtx, inp: OrgReadTokenListInput) -> dict:
    exiger_admin_reel(inp.org_id, ctx.sub)
    lus = db.jetons_de_lecture_de_l_org(inp.org_id, include_revoked=inp.include_revoked)
    noms = db_shell.names_of(j["sub"] for j in lus)
    return {"tokens": [{"created_by": j["sub"], "created_by_name": noms.get(j["sub"]),
                        **{k: j[k] for k in ("id", "label", "created_at", "last_used_at",
                                             "expires_at", "revoked_at", "revoked_by")}}
                       for j in lus]}


def _delete(ctx: ResolvedCtx, inp: OrgReadTokenDeleteInput) -> dict:
    exiger_admin_reel(inp.org_id, ctx.sub)
    jeton = db.jeton_de_lecture_d_org(token_id=inp.token_id)
    if (jeton is None or jeton["org_id"] != inp.org_id
            or not db.revoke_api_token(jeton["sub"], inp.token_id, revoked_by=ctx.sub,
                                       reason=None)):
        raise AuthzDenied(404, "unknown_token",
                          "Aucun jeton de lecture actif de ce numéro dans cette org.")
    tracer_revocation(inp.token_id, ctx.sub)
    return {"ok": True}


CAPABILITIES += [
    Capability(
        key="org.read_token.list", handler=_list, Input=OrgReadTokenListInput,
        authz=ORG_ADMIN_OF("org_id"), Output=OrgReadTokenList, mcp=None,
        description=("[admin d'org] Les jetons qui lisent cette organisation entière "
                     "(portée `orgs`) : qui les a créés, quand, leur échéance. Jamais le "
                     "secret, ni aucun autre jeton d'un membre. Réservé à une session "
                     "interactive."),
        rest=RestBinding("GET", _CHEMIN, _ID, allow_api_token=False),
    ),
    Capability(
        key="org.read_token.delete", handler=_delete, Input=OrgReadTokenDeleteInput,
        authz=ORG_ADMIN_OF("org_id"), Output=OrgReadTokenDeleted, mcp=None,
        description=("[admin d'org] Révoque un jeton de lecture de cette organisation, "
                     "quel qu'en soit le créateur : refusé dès la requête suivante. Un lien "
                     "de téléchargement déjà obtenu reste valable jusqu'à une heure. "
                     "Réservé à une session interactive."),
        rest=RestBinding("DELETE", _CHEMIN + "/{token_id}", _ID, allow_api_token=False),
    ),
]
