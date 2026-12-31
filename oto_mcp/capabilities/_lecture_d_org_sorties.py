"""Ce qu'une réponse TAIT à un jeton qui ne fait que lire une org (`auth/lecture_d_org`).

Une réponse admise ne porte :

- **aucune adresse qui ouvre un accès** : ni page ou projet publié par lien, ni fichier
  public, ni adresse d'agent. Le champ est nul, et `open_by_link` dit qu'une existe ;
- **ni adresse e-mail, ni secret, ni nom de secret** ;
- que des champs nommés ici : enveloppes et fiches se rendent par liste de champs GARDÉS,
  donc un champ neuf ne sort pas tant que personne ne l'a ajouté ;
- rien d'un objet qui n'appartient ni à l'org ni à ses équipes, même lié par un projet.

Une entrée par route admise (`SORTIES`), l'identité comprise : une route neuve sans entrée
lève. Le contenu lui-même (corps, lignes, schémas, emplacements d'une procédure, entrée
d'un agent) part tel quel, avec les métadonnées `_…` d'une ligne ; `transfer-scope`, écrite
pour ce jeton, aussi. Un essai fige les clés de ces deux-là.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable, Optional

from .. import db, org_store, ownership, verrou_org
from ..auth import token_scopes
from . import _publication
from ._types import ResolvedCtx

_PROPRIETAIRE = ("owner_type", "owner_id")
_DATES = ("created_at", "updated_at", "archived_at")

_PROJET = ("id", "name", "icon", "folder", "position", "url", "brief_md", *_PROPRIETAIRE,
           "context_org_id", "is_template", "mcp_access", "mcp_expose_datastore",
           "mcp_expose_datastore_write", "mcp_expose_docs", "excluded_url_prefixes",
           *_DATES, "entity_count")
_PAGE = ("id", "project_id", "parent_id", "title", "description", "position", "body_md",
         "kind", *_DATES, "updated_by", "verified_at", "verified_by", "owner_sub", "url",
         "rev", "public")
_FICHIER = ("id", "project_id", "filename", "mime", "size_bytes", "title", "description",
            "summary", "public", "created_by", "created_at", "expires_at", "download_url")
_AGENT = ("id", "sub", "label", "folder", "kind", "enabled", "cron", "tz", "procedure",
          "project_id", "recipe", "tools", "input", "model", "created_at", "updated_at")
_CAMPAGNE = ("id", "sub", "label", "procedure", "project_id", "status", "created_at")
_APP = ("id", "title", *_PROPRIETAIRE, "project_ids", "created_by",
        "updated_by", *_DATES)
_ENVOI = ("id", "status", "transport", "scheduled_at", "created_at", "created_by")
_PARTAGE = ("principal_type", "principal_id", "role", "permission", "pending", "expired",
            "expires_at")
_EQUIPE = ("id", "group_id", "org_id", "name", "description", "member_count", "my_role")
_TABLEAU = ("id", "ns_id", "datastore", "created_at", "url", "shared", *_PROPRIETAIRE,
            "permission", "can_write", "can_govern", "is_personal", "schema")
_SCHEMA = ("datastore", "ns_id", "schema", "enforced", "tel_que", "colonnes_masquees",
           "formules_a_recalculer", "warning")
_LIGNES = ("rows", "total", "offset", "limit", "ns_id", "versions_servies")
# Ni `other_scopes`, ni `shadow_warning` : ils disent la copie d'un autre palier.
_PROCEDURE = ("id", "guide_id", "org_id", "group_id", "scope", "slug", "title", "description",
              "version", "body_md", "slots", "set_by", "set_by_name", *_DATES)
_PROCEDURE_LISTEE = ("id", "slug", "title", "description", "version", "updated_at",
                     "archived_at")
_VERSION = ("version", "title", "set_by", "set_by_name", "created_at")
_GUIDE = ("scope", "slug", "delivery", "title", "description", "body_md", "updated_at", "rev")
_DROITS_PROCEDURES = ("can_edit", "can_write_instructions", "can_delete_instructions")
_OUTIL_APPELE = ("tool", "key_mode", "calls", "quantity", "provider_credits", "jobs")
_RECETTE = ("id", *_PROPRIETAIRE, "slug", "title", "description", "published_version",
            "latest_version", "created_by", "created_at", "updated_at")
_COMMENTAIRE = ("id", "reply_to", "quote", "quote_prefix", "version", "column", "author",
                "body", "at", "deleted", "suggestion", "resolution", "resolved_by",
                "resolved_at", "mine", "can_delete", "can_resolve")
_LIEN_AILLEURS = ("target_type", "target_ref", "role", "slot", "position")
_LIEN_MORT = ("target_type", "target_ref", "slot", "why")
# Ni `config`, ni `identity_ref`, ni `instance_ref` : ils nomment le compte d'une personne.
_LIEN = (*_LIEN_AILLEURS, "label", "title", "cross_project", "datastore", "datastore_id",
         "procedure_id", "created_at")

# Les liens d'un projet dont la cible a un propriétaire, et la famille qui le connaît.
_CIBLES = {"tableau": ownership.TYPE_RESSOURCE_DATASTORE,
           "procedure": ownership.TYPE_RESSOURCE_PROCEDURE}
# Les publications d'un projet qui s'ouvrent sans compte (`mcp_access`).
_SANS_COMPTE = ("secret", "anonymous")


def servir(cle: tuple[str, str], ctx: ResolvedCtx, resultat: Any) -> Any:
    """La réponse de la route `cle` telle que ce jeton la reçoit. Lit la base."""
    return SORTIES[cle](ctx, resultat)


def _garder(fiche: dict, champs: Iterable[str]) -> dict:
    return {c: fiche[c] for c in champs if c in fiche}


def _projection(r: dict) -> dict:
    """Ce que la liste dit avoir laissé de côté."""
    return ({"projection": _garder(r["projection"], ("omitted", "hint"))}
            if r.get("projection") else {})


def _chaque(cle: str, rendre: Callable[[dict], dict], *suite: str) -> Callable:
    """Une liste sous `cle`, chaque élément rendu ; `suite` : les champs de page gardés."""
    def sortie(ctx: ResolvedCtx, r: dict) -> dict:
        return {cle: [rendre(e) for e in r[cle]], **_garder(r, suite)}
    return sortie


# ── L'organisation ──────────────────────────────────────────────────────────

def _org(ctx: ResolvedCtx, r: dict) -> dict:
    return {"org": _garder(r["org"], ("id", "name")),
            "members": [_garder(m, ("sub", "name")) for m in r["members"]]}


# ── Projets, pages, fichiers ────────────────────────────────────────────────

def _ouvert_par_lien(publication: Optional[str]) -> bool:
    return publication in _SANS_COMPTE and not _publication.en_pause(publication)


def _projet(p: dict, a_nous: Callable[[dict], bool]) -> dict:
    out = {**_garder(p, _PROJET), "mcp_slug": None, "mcp_url": None, "share_url": None,
           "open_by_link": _ouvert_par_lien(p.get("mcp_access"))}
    if "links" in p:
        out["links"] = [_garder(lien, _LIEN) if a_nous(lien)
                        else {**_garder(lien, _LIEN_AILLEURS), "outside_org": True}
                        for lien in p["links"]]
    if "audit" in p:
        # Les liens morts seuls : le reste de l'audit nomme les cibles.
        out["audit"] = {**_garder(p["audit"], ("light", "checked")),
                        "dead_links": [_garder(m, _LIEN_MORT)
                                       for m in p["audit"].get("dead_links") or []]}
    return out


def _projets(ctx: ResolvedCtx, r: dict) -> dict:
    if "projects" not in r:
        return _projet(r, _juge_des_liens([r]))
    a_nous = _juge_des_liens(r["projects"])
    return {"projects": [_projet(p, a_nous) for p in r["projects"]],
            **_projection(r)}


def _juge_des_liens(projets: list[dict]) -> Callable[[dict], bool]:
    """La cible d'un lien appartient-elle à l'org ou à ses équipes ? Une lecture par cible
    distincte. Une cible sans propriétaire connu (connecteur, nom libre) n'est à personne :
    le lien reste entier, il ne décrit que lui-même."""
    vus: dict[tuple[str, str], bool] = {}

    def ref(lien: dict) -> Optional[tuple[str, str]]:
        famille = _CIBLES.get(lien.get("target_type") or "")
        ident = str(lien.get("datastore_id") or lien.get("procedure_id")
                    or lien.get("target_ref") or "")
        return (famille, ident) if famille and ident.isdigit() else None

    for projet in projets:
        for lien in projet.get("links") or []:
            if (cible := ref(lien)) and cible not in vus:
                proprietaire = ownership.owner_of(*cible)
                vus[cible] = proprietaire is None or ownership.a_l_org_lue(proprietaire)
    return lambda lien: vus.get(ref(lien), True)


def _page(p: dict) -> dict:
    return {**_garder(p, _PAGE), "public_url": None, "open_by_link": bool(p.get("public"))}


def _pages(ctx: ResolvedCtx, r: dict) -> dict:
    if "docs" not in r:
        return _page(r)
    # La liste ne lit pas le lien public et dirait toute page fermée : l'état se relit.
    ouvertes = db.pages_ouvertes_par_lien([d["id"] for d in r["docs"]])
    return {"docs": [_page({**d, "public": d["id"] in ouvertes}) for d in r["docs"]],
            **_garder(r, ("project_id", "kind", "total", "next_cursor")), **_projection(r)}


def _fichier(f: dict) -> dict:
    return {**_garder(f, _FICHIER), "public_url": None, "open_by_link": bool(f.get("public"))}


def _un_fichier(ctx: ResolvedCtx, r: dict) -> dict:
    return {"file": _fichier(r["file"])}


# ── Tableaux ────────────────────────────────────────────────────────────────

def _tableau(ctx: ResolvedCtx, r: dict) -> dict:
    """Les droits annoncés sont ceux du jeton, comme dans la liste
    (`token_scopes.filter_datastores`)."""
    return {**_garder(r, _TABLEAU), "permission": token_scopes.READ, "can_write": False,
            "can_govern": False}


def _schema(ctx: ResolvedCtx, r: dict) -> dict:
    return {**_garder(r, _SCHEMA), "reglages": _garder(r["reglages"], ("new_rows",))}


# ── Procédures ──────────────────────────────────────────────────────────────

def _signee(fiche: dict, champs: Iterable[str]) -> dict:
    """L'auteur est nommé par son nom, jamais par l'adresse qui en tient lieu à défaut."""
    out = _garder(fiche, champs)
    if "@" in str(out.get("set_by_name") or ""):
        out["set_by_name"] = None
    return out


def _procedure(ctx: ResolvedCtx, r: dict) -> dict:
    return _signee(r, _PROCEDURE)


def _procedures(ctx: ResolvedCtx, r: dict) -> dict:
    return {**_garder(r, ("org_id", "org_name", "scope", *_DROITS_PROCEDURES)),
            "guide": _garder(r["guide"], ("exists", "version", "updated_at")),
            **{cle: [_garder(p, _PROCEDURE_LISTEE) for p in r[cle]]
               for cle in ("instructions", "archived")}}


def _guides(ctx: ResolvedCtx, r: dict) -> dict:
    return {"guides": [_garder(g, _GUIDE) for g in r["guides"] if g["scope"] == "org"]}


def _guide(ctx: ResolvedCtx, r: dict) -> dict:
    return _garder(r, _GUIDE)


# ── Automatisations ─────────────────────────────────────────────────────────

def garde_pour_lui(agent: dict) -> bool:
    """Un agent que son auteur n'a partagé avec personne : il ne se lit pas, il se compte."""
    vu = agent["visibility"]
    return not vu["org"] and not vu["people"]


def _agents(ctx: ResolvedCtx, r: dict) -> dict:
    return {"triggers": [{**_garder(t, _AGENT), "hook_url": None,
                          "open_by_link": t.get("kind") == "webhook"}
                         for t in r["triggers"] if not garde_pour_lui(t)]}


def _app(a: dict) -> dict:
    return {**_garder(a, _APP), "visibility": _garder(a["visibility"], ("org", "people"))}


# ── Partages et commentaires ────────────────────────────────────────────────

def _partage(membres: set[str]) -> Callable[[dict], dict]:
    """Un bénéficiaire : son genre et son droit. Une personne n'est ni nommée ni
    identifiée : `member` dit si elle est de l'org."""
    def rendre(g: dict) -> dict:
        out = _garder(g, _PARTAGE)
        if g.get("principal_type") == "user":
            out.update(principal_id=None, member=str(g.get("principal_id")) in membres)
        return out
    return rendre


def _ressources(ctx: ResolvedCtx, r: dict) -> dict:
    if "resources" in r:
        return {"resource_type": r["resource_type"],
                "resources": [_garder(e, ("resource_type", "resource_id", "project_id",
                                          *_PROPRIETAIRE)) for e in r["resources"]]}
    membres = {str(m["sub"]) for m in org_store.list_org_members(verrou_org.org_lue())}
    return {**_garder(r, ("resource_type", "resource_id", *_PROPRIETAIRE)),
            "grants": [_partage(membres)(g) for g in r["grants"]]}


def _comptes_de_commentaires(ctx: ResolvedCtx, r: dict) -> dict:
    return _garder(r, ("datastore", "ns_id", "counts", "total"))


_VERSIONS = _chaque("versions", lambda v: _signee(v, _VERSION), "slug", "group_id")
_COMMENTAIRES = _chaque(
    "comments", lambda c: _garder(c, _COMMENTAIRE), "doc_id", "guide_id", "datastore", "ns_id",
    "row_id", "slug", "version", "total", "next_before_id", "suggestions", "can_edit")

SORTIES: dict[tuple[str, str], Callable[[ResolvedCtx, Any], Any]] = {
    ("GET", "/api/orgs/{id}"): _org,
    ("GET", "/api/orgs/{id}/groups"): _chaque(
        "groups", lambda g: _garder(g, _EQUIPE), "org_id"),
    ("GET", "/api/orgs/{id}/transfer-scope"): lambda ctx, r: r,
    ("POST", "/api/me/projects"): _projets,
    ("GET", "/api/me/projects/{project_id:int}/files"): _chaque(
        "files", lambda f: {**_fichier(f), "download_url": None}, "total", "next_offset"),
    ("GET", "/api/me/projects/{project_id:int}/files/{file_id:int}"): _un_fichier,
    ("POST", "/api/me/docs"): _pages,
    ("GET", "/api/datastores"): _chaque("datastores", lambda t: _garder(t, _TABLEAU)),
    ("GET", "/api/datastores/{datastore}"): _tableau,
    ("GET", "/api/datastores/{datastore}/schema"): _schema,
    ("GET", "/api/datastores/{datastore}/rows"): lambda ctx, r: _garder(r, _LIGNES),
    ("GET", "/api/me/instructions"): _procedures,
    ("GET", "/api/me/instructions/{slug}"): _procedure,
    ("GET", "/api/me/instructions/{slug}/versions"): _VERSIONS,
    ("GET", "/api/me/guides"): _guides,
    ("GET", "/api/me/guides/{scope}/{slug}"): _guide,
    ("GET", "/api/me/guides/{guide_id}"): _procedure,
    ("GET", "/api/orgs/{id}/guides/{scope}/{slug}"): _guide,
    ("GET", "/api/groups/{id}/instructions"): _chaque(
        "instructions", lambda p: _garder(p, _PROCEDURE_LISTEE),
        "group_id", "guide", "guide_version", *_DROITS_PROCEDURES),
    ("GET", "/api/groups/{id}/instructions/{slug}"): _procedure,
    ("GET", "/api/groups/{id}/instructions/{slug}/versions"): _VERSIONS,
    ("POST", "/api/me/runner/triggers"): _agents,
    ("POST", "/api/me/runner/fleets"): _chaque("fleets", lambda f: _garder(f, _CAMPAGNE)),
    ("GET", "/api/orgs/{id}/scheduled-emails"): _chaque(
        "scheduled_emails", lambda e: _garder(e, _ENVOI)),
    ("GET", "/api/orgs/{id}/usage/tools"): _chaque(
        "tools", lambda o: _garder(o, _OUTIL_APPELE), "since_effectif", "until_effectif"),
    ("POST", "/api/me/recipes"): _chaque("recipes", lambda e: _garder(e, _RECETTE)),
    ("POST", "/api/me/functions"): _chaque("functions", lambda e: _garder(e, _RECETTE)),
    ("POST", "/api/me/apps"): _chaque("apps", _app),
    ("POST", "/api/resources"): _ressources,
    ("GET", "/api/me/docs/{doc_id}/comments"): _COMMENTAIRES,
    ("GET", "/api/me/processes/{guide_id}/comments"): _COMMENTAIRES,
    ("GET", "/api/datastores/{datastore}/comments/counts"): _comptes_de_commentaires,
    ("GET", "/api/datastores/{datastore}/rows/{row_id}/comments"): _COMMENTAIRES,
}
