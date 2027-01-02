"""Apps : écrans bâtis par les utilisateurs (`oto_apps`, `POST /api/me/apps`).

**Une app n'est pas une page de mémoire.** Jusqu'ici une app vivait dans une page
(un bloc de code dans un `oto_doc`) : elle polluait la mémoire du projet et la
recherche, la liste des apps devait les DEVINER par recherche plein texte, et le
serveur ne savait ni la valider ni dire qui l'avait écrite. Elle a désormais sa table
(`db/schema/apps.py`), ses révisions et cette capacité — `docs/apps.md`.

**Une app a son propriétaire et ses partages, comme un tableau** (kind `app`,
`ownership`) : une personne, une équipe ou une org la possède ; `oto_resource`
(`resource_type=app`) la partage en lecteur, éditeur ou gérant, la transfère, et
l'écran « Partager » est le même que celui d'un projet. Une app NEUVE appartient à qui
la crée, dans l'org active, privée — sauf si l'org a réglé un partage par défaut
(`partage_par_defaut`, type `app`). Lire = `can_access` lecture, la modifier =
écriture. Une app inconnue OU illisible rend le même 404 : rien ne dit qu'elle existe.

**Un projet RANGE une app, il ne l'ouvre pas** (`app_projects`, 0..n projets) :
`op=file` / `op=unfile` l'affichent sur la page d'un projet ; ranger ne donne accès ni
à l'app ni au projet. `op=list` sans projet rend les apps de l'org active — possédées
par elle, ses équipes, moi ici, ou partagées à l'un de ces principals.

**Le manifeste se juge à l'écriture** (`apps_manifeste.py`) — création, mise à jour
ET restauration d'une révision : sa forme, que chaque tableau, champ et agent déclarés
sont à la portée de l'AUTEUR, et qu'ils vivent dans l'org de l'app (`org_de_l_app`). Un
manifeste invalide est refusé en 400 `invalid_manifest` avec la liste de ce qui ne va
pas ; `op=validate` rend cette liste sans rien écrire. Le HTML, lui, se LIT à
l'écriture sans jamais refuser (`apps_html.py`) : ce qu'il demande hors du manifeste
revient en `warnings`.

**Écrire une app est ouvert à toute org** depuis le 2026-11-04 : la porte `beta` sur
les écritures (403 `apps_beta_only`) et `oto_apps` dans `BETA_TOOLS` sont tombées. Ce qui
borne une app n'a jamais été l'option : c'est le manifeste jugé contre la portée de
l'AUTEUR, et à l'appel l'intersection auteur ∩ lecteur.

**Un éditeur modifie l'app même sans ses tableaux** (`_auteur_garde`) : qui écrit et
atteint tout ce que l'app déclare en devient l'auteur ; qui n'atteint pas tout écrit
quand même — HTML, titre, vignette, hauteur, publication d'un brouillon — et l'auteur
RESTE celui d'avant, dont les droits bornent toujours l'app (`edited_by` dit qui a
écrit). Une seule borne : il ne change ni les tableaux (numéros, champs, `set`, `add`),
ni les agents, ni le dépôt de fichiers (`files`), ni les rôles que l'app déclare, et
l'auteur d'avant les atteint encore ; il ne publie ou ne restaure que ce que la version en
ligne déclare déjà. Changer ces déclarations sans les atteindre reste refusé. L'auteur en
est prévenu (`apps_auteur_prevenu`), et tant que la version servie est écrite par un
autre que son auteur, chaque geste demande l'accord du lecteur (`apps_appel.accord_exige`).

**Face REST : session interactive seule** (`allow_api_token=False`) — aucun jeton
`oto_`, délégation d'agent hébergé comprise : une app s'écrit par un humain ou par son
agent en MCP, pas par un script porteur de clé. Une exception, `op=list` : un jeton qui ne
fait que lire une organisation en obtient l'inventaire (`auth/lecture_d_org.LECTURES`).
"""
from __future__ import annotations

import copy
import logging
import os
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from .. import db, interrupteurs, org_suspension, ownership
from ._authz import SUB_ONLY
from ._session_exigee import exiger_session, porteur_de_jeton
from ._types import AuthzDenied, Capability, ResolvedCtx, RestBinding
from .apps_html import MAX_WARNINGS, avertissements
from . import apps_arbre
from . import apps_auteur_prevenu
from . import apps_marque
from . import apps_pret
from . import apps_recettes_ouvertes
from . import apps_source
from . import apps_versions as V
from .apps_manifeste import auteur, forme, org_de_l_app, recettes_a_signaler, recettes_du_role
from .apps_pret_contract import AppData
from .orgs import partage_par_defaut
from .remplacements import RemplacementRefuse, appliquer
from .registry import CAPABILITIES

logger = logging.getLogger(__name__)


PROJECT_RTYPE = "project"
APP_RTYPE = "app"
MAX_HTML = 5_000_000
MAX_TITLE = 200
MAX_PROJECTS = 200
_THUMB_KEYS = {"image", "color", "emoji", "design"}
# Les rôles de partage qui MODIFIENT l'app (plan contenu `write`, `db/datastore_ns.py`).
_ROLES_EDITEURS = frozenset({"editor", "manager"})
_ECRITURES = frozenset({"create", "update", "patch", "archive", "unarchive", "restore",
                        "file", "unfile", "publish", "delete_draft", "set_drafts",
                        "act_as", "set_role", "set_scope", "grant_through_app",
                        "revoke_through_app", "put_source", "delete_source",
                        "move_source", "split", "join"})
# Les gestes sur les FICHIERS d'une app en plusieurs fichiers (`apps_arbre.py`).
_GESTES_D_ARBRE = frozenset({"put_source", "delete_source", "move_source", "split", "join"})


class AppInput(BaseModel):
    op: Literal["list", "get", "create", "update", "patch", "archive", "unarchive",
                "revisions", "revision", "restore", "validate", "file", "unfile",
                "read_file", "put_file", "publish", "delete_draft", "set_drafts",
                "act_as", "roles", "set_role", "set_scope", "grant_through_app",
                "revoke_through_app", "reads", "source", "files", "put_source",
                "delete_source", "move_source", "split", "join"]
    project_id: Optional[int] = Field(
        default=None, description="create: also file the new app in this project. "
        "file / unfile: the project. list: only the apps filed in it.")
    project_ids: Optional[list[int]] = Field(
        default=None, description="list: only the apps filed in these projects (at most "
        "200). Without any project: the apps of your active organization.")
    app_id: Optional[int] = None
    title: Optional[str] = None
    manifest: Optional[dict] = None
    html: Optional[str] = None
    thumbnail: Optional[dict] = None
    clear_thumbnail: Optional[bool] = None
    expected_rev: Optional[str] = None
    edits: Optional[list[dict]] = Field(default=None, description=(
        "patch: exact replacements in the app's HTML, applied in order, all or nothing — "
        "`[{\"find\": \"…\", \"replace\": \"…\"}]`; `find` must appear exactly once "
        "(or pass `\"all\": true`)."))
    revision_id: Optional[int] = None
    archived: Optional[bool] = None
    draft: Optional[bool] = Field(
        default=None, description="get: read the app's DRAFT (its manifest, HTML and "
        "rev) instead of its published version — editors only. source: true = the "
        "draft, false = the live text (default: the text a patch writes to).")
    html_version: Optional[str] = Field(
        default=None, description="get: the `html_version` of the HTML you already hold — "
        "if it is still what you'd be served, the reply has `html_unchanged: true` and an "
        "empty `html` (never send that one back in an update).")
    lines: Optional[list[int]] = Field(
        default=None, description="source: [first, last] — those lines of the HTML, "
        "numbered (1-based).")
    search: Optional[str] = Field(
        default=None, description="source: plain text to find in the HTML, any case "
        "(2 to 300 characters) — the matching lines, numbered.")
    context: Optional[int] = Field(
        default=None, description="source with `search`: lines shown around each match "
        "(0 to 10, default 2).")
    note: Optional[str] = Field(
        default=None, description="publish / restore: what this version changes, shown "
        "in the app's history (500 characters).")
    to_draft: Optional[bool] = Field(
        default=None, description="restore, on an app with drafts on: put the version "
        "in the DRAFT, to preview it before publishing, instead of making it live.")
    enabled: Optional[bool] = Field(
        default=None, description="set_drafts: true = edits go to a draft that "
        "op=publish makes live; false = every edit is live at once. act_as: true = the "
        "app shows what it declares with YOUR access to anyone it is shared with; "
        "false = it lends nobody's access.")
    lend_to_all: Optional[bool] = Field(
        default=None, description="act_as with enabled=true: also show the lent data to the "
        "people outside the app's organization it was shared with WITHOUT its data "
        "(`data.people_outside_without` says how many). Omitted: they stay without.")
    file_id: Optional[int] = Field(
        default=None, description="read_file: a file a person dropped in the app (its id "
        "comes with the run's input).")
    name: Optional[str] = Field(
        default=None, description="put_file: the file's name, with its extension "
        "(`summary.csv`, `report.docx`).")
    content: Optional[str] = Field(
        default=None, description="put_file: the file's TEXT (CSV, Markdown, text, JSON). "
        "Exactly one of `content` or `content_base64`. put_source: the source file's "
        "whole new text.")
    content_base64: Optional[str] = Field(
        default=None, description="put_file: the file's bytes in base64 (PDF, Word, Excel).")
    media_type: Optional[str] = Field(
        default=None, description="put_file: its type (`text/csv`, `application/pdf`…); "
        "judged on the bytes anyway.")
    principal_type: Optional[Literal["user", "group", "org"]] = Field(
        default=None, description="set_role: who the app is shared with — a person "
        "(`user`), a team (`group`) or an organization (`org`), as op=roles lists them.")
    principal_id: Optional[str] = Field(
        default=None, description="set_role: their id, as op=roles lists it.")
    as_role: Optional[str] = Field(
        default=None, description="get: see the app AS one of the roles its manifest "
        "declares — that role's narrowed manifest, HTML without the sections it doesn't "
        "open, and its `access` (editors only, to preview a role). Rows scoped by `$share` "
        "come back empty in such a preview: it is no one's share.")
    tables: Optional[list[str]] = Field(
        default=None, description="grant_through_app: the app's table names to open "
        "(default: every table it declares). reads: only these tables — the app's table "
        "names, or table NUMBERS; without `app_id`, the numbers of tables you manage.")
    days: Optional[int] = Field(
        default=None, ge=1, le=180, description="reads: the last N days (UTC, today "
        "included), 30 by default, at most 180 (what the journal keeps).")
    role: Optional[str] = Field(
        default=None, description="set_role: one of the roles the app's manifest declares "
        "(`manifest.roles`); omit it to give them back the app's `default_role`.")
    scope: Optional[dict] = Field(
        default=None, description="set_scope: the rows they see in the app, per table — "
        "`{table: {field: value}}`; omit it to remove their scope.")
    path: Optional[str] = Field(
        default=None, description="An app in several files: the source file — source "
        "(outline / search / lines of that file), patch (edits within it), put_source, "
        "delete_source, move_source.")
    new_path: Optional[str] = Field(
        default=None, description="move_source: the file's new path.")
    after: Optional[str] = Field(
        default=None, description="put_source (a new file) / move_source: place the file "
        "right after this one.")
    before: Optional[str] = Field(
        default=None, description="put_source (a new file) / move_source: place the file "
        "right before this one.")
    parts: Optional[list[dict]] = Field(
        default=None, description="split: where to cut the HTML — `[{\"path\": \"…\", "
        "\"from_line\": n}]`, the first at line 1, lines in increasing order (as op=source "
        "numbers them); each file runs to the line before the next. Omitted: a cut before "
        "and after each <style> and <script>.")


class AppCard(BaseModel):
    id: int
    owner_type: Optional[str] = None
    owner_id: Optional[str] = None
    # Les projets où l'app est rangée — affichage seulement, aucun accès.
    project_ids: list[int] = Field(default_factory=list)
    # L'appelant peut-il la modifier (éditeur, gérant, propriétaire) ?
    can_edit: bool = False
    # Qui la voit au-delà de son propriétaire (`db.apps.visibilites`) : `{"org":
    # "editor"|"contributor"|"viewer"|None, "people": n}` — « Vous seul » quand personne.
    visibility: Optional[dict] = None
    # Peut-il en cliquer les boutons (Use, ou la modifier) ? Servi par `op=get` seul ;
    # absent d'une liste. Faux = View : le front désactive les gestes.
    can_use: Optional[bool] = None
    # À qui peut la modifier : la personne dont l'app PRÊTE l'accès (`op=act_as`) —
    # `{sub, email, current}`, `current` faux = prêt suspendu : quelqu'un d'autre a
    # modifié l'app depuis que cette personne l'a approuvée.
    # Absent = rien de prêté, ou un lecteur. Le détail par tableau : `op=get` (`acts_as`).
    lends: Optional[dict] = None
    title: str
    thumbnail: Optional[dict] = None
    created_by: Optional[str] = None
    created_at: Optional[Any] = None
    # L'AUTEUR : dont les droits bornent l'app (auteur ∩ lecteur).
    updated_by: Optional[str] = None
    # Qui a écrit l'état vivant — l'auteur, sauf un éditeur qui n'atteint pas tous ses
    # tableaux (il écrit sans en devenir l'auteur). NULL = l'auteur.
    edited_by: Optional[str] = None
    updated_at: Optional[Any] = None
    archived_at: Optional[Any] = None


class AppView(AppCard):
    manifest: dict
    # Toujours là ; vide quand `html_unchanged` est vrai.
    html: str
    rev: str
    # `op=get` : l'empreinte du HTML SERVI à cet appelant, et `true` quand c'est celle
    # qu'il a nommée — `html` est alors vide (`apps_versions.sans_html_deja_tenu`).
    html_version: Optional[str] = None
    html_unchanged: Optional[bool] = None
    # Brouillon et versions (`apps_versions.py`) : l'app passe-t-elle par un
    # brouillon, et l'état servi est-il une version publiée, avec sa note.
    drafts_enabled: bool = False
    published_at: Optional[Any] = None
    version_note: Optional[str] = None
    # Le rôle d'app qui borne l'appelant (`apps_roles.py`) : `role`, `role_label`,
    # `sections` (None = tout) — ce que l'app lit par `oto.access()`. Le manifeste
    # servi est déjà resserré à ce rôle.
    access: Optional[dict] = None
    # À ses éditeurs seuls : la personne dont l'app PRÊTE l'accès (`op=act_as`), et ce
    # que ce prêt sert vraiment, tableau par tableau (`_pret_vu`). Absent = rien de prêté.
    acts_as: Optional[dict] = None


class AppDraft(BaseModel):
    """Le brouillon d'une app, sans son contenu — servi à ses seuls éditeurs."""
    rev: str
    # L'auteur du brouillon (borne son aperçu), et qui l'a écrit.
    updated_by: Optional[str] = None
    edited_by: Optional[str] = None
    updated_at: Optional[Any] = None


class AppRevision(BaseModel):
    id: int
    title: str
    # Qui a écrit cet état, et son AUTEUR (dont les droits le bornaient) ; `author`
    # absent pour les révisions d'avant la colonne.
    edited_by: Optional[str] = None
    author: Optional[str] = None
    # `created_at` : quand cet état a été REMPLACÉ (la révision s'écrit alors).
    created_at: Optional[Any] = None
    # Quand cet état a été ÉCRIT ; absent pour les révisions d'avant la colonne.
    saved_at: Optional[Any] = None
    # Cet état était une version publiée (`op=publish`, `op=restore`), et sa note.
    published_at: Optional[Any] = None
    note: Optional[str] = None


class AppOut(BaseModel):
    app: Optional[AppView] = None
    apps: Optional[list[AppCard]] = None
    revisions: Optional[list[AppRevision]] = None
    # get (éditeurs) : le brouillon en cours, s'il y en a un ; jamais servi à un lecteur.
    draft: Optional[AppDraft] = None
    # revision : une version entière (manifeste, HTML), pour la lire avant de la restaurer.
    revision: Optional[dict] = None
    # update, patch, restore, publish : où l'écriture est allée — `draft` (les
    # lecteurs n'en voient rien) ou `live`.
    target: Optional[Literal["draft", "live"]] = None
    # validate : vide = le manifeste passe.
    problems: Optional[list[str]] = None
    ok: Optional[bool] = None
    # read_file : le fichier rendu pour un agent (`file_content.render_for_agent`).
    file: Optional[dict] = None
    # create, update, restore, validate, patch : ce que le HTML demande hors du
    # manifeste (`apps_html.py`) — un avertissement, l'app est écrite quand même.
    warnings: Optional[list[str]] = None
    # source : le HTML par morceaux (`apps_source.py`) — plan, recherche ou lignes ;
    # avec `rev` et `target`, le texte qu'un `patch` écrirait.
    source: Optional[dict] = None
    # files, et chaque geste sur les fichiers : l'arbre d'une app en plusieurs fichiers,
    # dans l'ordre d'assemblage (`apps_arbre.resume`) — `None` = un seul fichier.
    files: Optional[list[dict]] = None
    # patch : un reçu, jamais le HTML — l'op existe pour ne pas le faire transiter.
    rev: Optional[str] = None
    replaced: Optional[int] = None
    # roles / set_role : les rôles que l'app déclare (`[{key, label}]`, `default_role`)
    # et chacun de ses partages avec son rôle d'app (None = le rôle par défaut).
    roles: Optional[list[dict]] = None
    default_role: Optional[str] = None
    # roles : chaque nom de tableau du manifeste → son numéro.
    tables: Optional[dict] = None
    grants: Optional[list[dict]] = None
    # roles : les partages ÉCHUS, de même forme, hors de `grants` : ils ne donnent rien.
    expired_grants: Optional[list[dict]] = None
    # grant_through_app : les tableaux de l'app qu'on n'a pas pu ouvrir (pas gérant).
    skipped: Optional[list[dict]] = None
    # get, create et act_as, à ses éditeurs seuls : ce que l'app montre à qui n'a pas
    # d'accès propre à ses tableaux, et pourquoi pas le reste (`apps_pret.rapport`).
    data: Optional[AppData] = None
    # reads : le journal des lectures (`app_reads`), une ligne par app, tableau,
    # lecteur, accès et jour UTC — `_lectures`.
    reads: Optional[list[dict]] = None


def _require(cond, code: str, msg: str, status: int = 400) -> None:
    if not cond:
        raise AuthzDenied(status, code, msg)


def _can_project(sub: str, project_id: int, want: str) -> bool:
    return ownership.can_access(sub, PROJECT_RTYPE, str(project_id), want)


def _can(sub: str, app_id: int, want: str) -> bool:
    return ownership.can_access(sub, APP_RTYPE, str(app_id), want)


def _app_or_404(sub: str, app_id: Optional[int], want: str) -> dict:
    _require(app_id is not None, "missing_app_id", "`app_id` is required for this op.")
    row = db.apps.get(int(app_id))
    # Inconnue ou illisible : la même réponse, rien ne dit qu'elle existe.
    _require(row is not None and _can(sub, row["id"], "read"),
             "unknown_app", f"App {app_id} doesn't exist or isn't shared with you.", 404)
    if want == "write":
        _require(_can(sub, row["id"], "write"), "forbidden",
                 "You can read this app but not change it.", 403)
    return row


def _thumbnail(raw: Optional[dict]) -> Optional[dict]:
    if raw is None:
        return None
    _require(isinstance(raw, dict) and set(raw) <= _THUMB_KEYS, "invalid_thumbnail",
             f"A thumbnail takes only: {', '.join(sorted(_THUMB_KEYS))}.")
    image = raw.get("image")
    # La liste des apps affiche la vignette HORS du cadre isolé : une adresse libre
    # ferait appeler un hôte tiers par chaque lecteur. Seul le stockage média de
    # CETTE instance est permis ; base non déclarée = aucune image (fail-closed).
    _require(image is None or (isinstance(image, str) and len(image) <= 2000
                               and _media_base() is not None
                               and image.startswith(_media_base() + "/")),
             "invalid_thumbnail",
             "`thumbnail.image` must be a file published on this instance's media store.")
    for k, cap in (("color", 24), ("emoji", 16)):
        v = raw.get(k)
        _require(v is None or (isinstance(v, str) and len(v) <= cap), "invalid_thumbnail",
                 f"`thumbnail.{k}` is too long.")
    _require(raw.get("design") is None or isinstance(raw.get("design"), dict),
             "invalid_thumbnail", "`thumbnail.design` must be an object.")
    return {k: v for k, v in raw.items() if v is not None}


def _media_base() -> Optional[str]:
    from .. import media_store
    try:
        return media_store.public_base()
    except RuntimeError:  # noqa: SILENT — instance sans stockage média : aucune image permise
        return None


def _problemes(sub: str, org_id: Optional[int], raw: Optional[dict]) -> tuple[dict, list[str]]:
    clean, problems = forme(raw if raw is not None else {})
    if not problems:
        problems = auteur(sub, org_id, clean)
    return clean, problems


# Ce qui, dans un manifeste normalisé, OUVRE quelque chose à ses lecteurs : les tableaux
# (numéro, champs, `set`, `add`), les agents, les recettes, le dépôt de fichiers (`files`), l'identité
# du lecteur (`me`) — et, dès qu'une app déclare des rôles,
# leur définition, leur ordre et le rôle par défaut (`apps_roles.py`) : élargir un rôle
# ouvre à ceux qui le tiennent ce que l'auteur n'a pas choisi de leur montrer. Une clé
# que le manifeste ne porte pas se compare comme absente des deux côtés.
_CE_QUI_OUVRE = ("tables", "agents", "recipes", "files", "me", "roles", "role_order", "default_role")


def _ouvre(clean: dict) -> dict:
    return {k: clean.get(k) or None for k in _CE_QUI_OUVRE}


def _declarations(manifest: Optional[dict]) -> dict:
    """Ce qu'un manifeste ouvre (`_CE_QUI_OUVRE`), normalisé par `forme` — le reste
    (titre, hauteur) n'ouvre rien."""
    clean, _ = forme(manifest if manifest is not None else {})
    return _ouvre(clean)


def _auteur_garde(ctx: ResolvedCtx, org_id: Optional[int], base: dict,
                  raw: Optional[dict], en_ligne: Optional[dict] = None) -> Optional[dict]:
    """Un éditeur qui n'atteint pas tout ce que l'app déclare écrit-il SANS en devenir
    l'auteur ? Oui si l'auteur de `base` (`{"manifest", "updated_by"}` : l'état vivant
    ou le brouillon que l'écriture remplace) existe, atteint encore tout ce que `raw`
    déclare, et que `raw` déclare exactement les mêmes tableaux, agents, fichiers et rôles
    que `base` — et, pour une publication ou une restauration, que la version EN LIGNE
    (`en_ligne`, son manifeste) : un éditeur qui n'est pas l'auteur ne met en ligne que ce
    que la version servie déclare déjà, brouillon compris.
    Rend alors le manifeste résolu par cet auteur ; sinon `None` (le refus de l'appelant
    reste, nommé par SES problèmes : rien ne dit ce que l'auteur atteint)."""
    a = base.get("updated_by")
    if not a or a == ctx.sub:
        return None
    essai, problems = forme(copy.deepcopy(raw) if raw is not None else {})
    if problems or auteur(a, org_id, essai):
        return None
    if _ouvre(essai) != _declarations(base.get("manifest")):
        return None
    if en_ligne is not None and _ouvre(essai) != _declarations(en_ligne):
        return None
    return essai


def _checked_manifest(ctx: ResolvedCtx, org_id: Optional[int], raw: Optional[dict],
                      base: Optional[dict] = None,
                      en_ligne: Optional[dict] = None) -> tuple[dict, str]:
    """Le manifeste jugé, et l'AUTEUR de l'écriture : l'appelant s'il atteint tout ce
    qu'il déclare ; sinon, avec `base`, l'auteur d'avant quand l'écriture garde ses
    déclarations (`_auteur_garde`)."""
    clean, problems = _problemes(ctx.sub, org_id, raw)
    if not problems:
        return clean, ctx.sub
    if base is not None:
        garde = _auteur_garde(ctx, org_id, base, raw, en_ligne)
        if garde is not None:
            return garde, base["updated_by"]
    raise AuthzDenied(400, "invalid_manifest",
                      "The manifest isn't valid: " + " ".join(problems))


def _content(inp: AppInput, *, creating: bool) -> None:
    if creating or inp.title is not None:
        _require(isinstance(inp.title, str) and inp.title.strip() and len(inp.title) <= MAX_TITLE,
                 "invalid_title", f"A title is 1 to {MAX_TITLE} characters.")
    if inp.html is not None:
        _require(len(inp.html) <= MAX_HTML, "html_too_large",
                 f"An app's HTML is at most {MAX_HTML} characters.")


def _projets_lisibles(sub: str, filed: dict[int, list[int]]) -> set[int]:
    """Parmi les projets où ces apps sont rangées, ceux que `sub` LIT — en une passe
    (`can_access_many`). Ranger une app dans un projet ne le rend pas visible : une
    carte ne nomme que les projets que son lecteur voit déjà."""
    ids = {p for pids in filed.values() for p in pids}
    if not ids:
        return set()
    owners = db.apps.project_owners(ids)
    lus = ownership.can_access_many(sub, PROJECT_RTYPE, owners, "read") if owners else {}
    return {int(pid) for pid, ok in lus.items() if ok}


def _orgs_des_apps(rows: list[dict]) -> dict[int, Optional[int]]:
    """L'org où vit chaque app (`org_de_l_app`), lue une fois par propriétaire : une
    liste d'apps d'une même équipe ne relit pas l'équipe à chaque carte."""
    vues: dict[tuple, Optional[int]] = {}
    out: dict[int, Optional[int]] = {}
    for r in rows:
        cle = (r.get("owner_type"), r.get("owner_id"), r.get("context_org_id"))
        if cle not in vues:
            vues[cle] = org_de_l_app(r)
        out[int(r["id"])] = vues[cle]
    return out


def _cards(sub: str, rows: list[dict], writable: Optional[set[int]] = None) -> list[dict]:
    """Les cartes servies : de quoi dessiner la tuile, où l'app est rangée (parmi les
    projets que l'appelant lit), et s'il peut la modifier. `writable` : les apps que la
    liste SAIT modifiables (possédées, ou partagées en écriture) — sans lui, chaque
    carte se juge."""
    rangees = db.apps.projects_of(r["id"] for r in rows)
    lus = _projets_lisibles(sub, rangees)
    filed = {a: [p for p in pids if p in lus] for a, pids in rangees.items()}
    vis = db.apps.visibilites(_orgs_des_apps(rows))
    cartes = [{**r, "project_ids": filed.get(int(r["id"]), []),
               "visibility": vis[int(r["id"])],
               "can_edit": (int(r["id"]) in writable if writable is not None
                            else _can(sub, r["id"], "write"))} for r in rows]
    # Qui prête, aux éditeurs seuls — les adresses en UNE lecture pour la liste.
    preteurs = {c["acts_as"] for c in cartes if c.get("can_edit") and c.get("acts_as")}
    emails = db.emails_by_subs(list(preteurs)) if preteurs else {}
    for c in cartes:
        if c.get("can_edit") and c.get("acts_as"):
            c["lends"] = {"sub": c["acts_as"], "email": emails.get(c["acts_as"]),
                          "current": bool(c.get("acts_as_current"))}
    return cartes


def _view(sub: str, row: dict, as_role: Optional[str] = None) -> dict:
    from . import apps_appel, apps_roles, apps_sections
    row = _cards(sub, [row])[0]
    # Le prêt tableau par tableau ne se dit qu'aux éditeurs : un lecteur n'en paie
    # pas le jugement (deux lectures par tableau déclaré) à chaque ouverture.
    pret = _pret_vu(row) if row.get("can_edit") else None
    row["can_use"] = bool(row.get("can_edit")) or apps_appel.peut_cliquer(sub, int(row["id"]))
    if "manifest" in row:
        # Un lecteur reçoit le manifeste de SON rôle, sans la définition des rôles ;
        # qui peut modifier l'app le reçoit entier — sauf s'il l'ESSAIE sous un rôle
        # (`as_role`) : il reçoit alors exactement ce que ce rôle reçoit.
        entier = row["manifest"] or {}
        essai = bool(as_role) and bool(row.get("can_edit"))
        if as_role and not row.get("can_edit"):
            raise AuthzDenied(403, "as_role_editors_only",
                              "Only the app's editors can see it as another role.")
        if essai and as_role not in (entier.get("roles") or {}):
            raise AuthzDenied(400, "unknown_role", f"This app declares no role “{as_role}”.")
        role = as_role if essai else (None if row.get("can_edit")
                                      else apps_roles.role_du_lecteur(sub, row))
        row["access"] = apps_roles.acces(entier, role)
        if not row.get("can_edit") or essai:
            row["manifest"] = apps_roles.resserrer(entier, role)
            if (row["manifest"].get("recipes")
                    and not apps_recettes_ouvertes.ouvertes(org_de_l_app(row))):
                # Fermé sur cette instance : l'app cache son bouton en lisant `recipes`.
                # Un éditeur les garde (plus haut) : il renvoie ce manifeste en l'écrivant.
                row["manifest"] = {k: v for k, v in row["manifest"].items() if k != "recipes"}
            if role is not None and row["manifest"].get("recipes"):
                row["manifest"] = recettes_du_role(
                    org_de_l_app(row), row["manifest"],
                    apps_roles.recettes_nommees(entier, role))
            if "html" in row:
                # Les éléments des sections que ce rôle n'ouvre pas ne partent pas
                # (`apps_sections.py`) ; sans rôle ou sans `sections`, le HTML entier.
                # Dernier recours du mode strict : une app écrite avant lui, ou dont le
                # manifeste a changé sans le HTML, n'est pas servie à un lecteur borné
                # tant que tout n'est pas classé — refus neutre, sans nom de section.
                if apps_sections.strict(entier) and apps_sections.non_classes(row["html"]):
                    raise AuthzDenied(403, "app_unavailable",
                                      "This app can't be shown to you right now: ask its "
                                      "editors.")
                row["html"] = apps_sections.retirer(row["html"], row["access"]["sections"])
    view = {k: row[k] for k in AppView.model_fields if k in row and k != "acts_as"}
    if row.get("can_edit") and pret is not None:
        view["acts_as"] = pret
    return view


def _pret_vu(row: dict) -> Optional[dict]:
    """Ce que l'app prête, dit à ses éditeurs : qui, depuis quand, et pour CHAQUE tableau
    déclaré, `null` s'il se prête à qui n'a pas d'accès propre, sinon pourquoi pas
    (`apps_appel._preteur`, le jugement même de l'appel). `None` = rien de prêté."""
    from . import apps_appel
    qui = row.get("acts_as")
    if not qui:
        return None
    # Ce qui ne dépend pas du tableau (org, appartenance, gestion de l'app) : une fois ;
    # ce qui en dépend, d'un coup pour tous (`_preteurs`).
    de_l_app = apps_appel._pret_de_l_app(row)
    declares = {alias: t for alias, t in
                ((row.get("manifest") or {}).get("tables") or {}).items()
                if isinstance(t, dict) and str(t.get("table") or "").isdigit()}
    tables = {alias: raison or None for alias, (_, raison) in
              apps_appel._preteurs(row, declares, "read", de_l_app).items()}
    return {"sub": qui, "email": db.emails_by_subs([qui]).get(qui),
            "at": row.get("acts_as_at"),
            "current": bool(row.get("acts_as_current")),
            "tables": tables}


def _donnees(sub: str, row: dict, vue: dict) -> dict:
    """`{"data": …}` (`apps_pret.rapport`) aux éditeurs de l'app ; vide pour un lecteur."""
    if not vue.get("can_edit"):
        return {}
    return {"data": apps_pret.rapport(sub, row, pret=vue.get("acts_as"))}


def _avertir_pret(avant: dict, apres: Optional[dict]) -> list[str]:
    """Le prêt vaut pour le code que la personne nommée a approuvé : une écriture de l'app
    par quelqu'un d'autre le SUSPEND (`db.apps.ecrire_sous_verrou`), jusqu'à ce qu'elle
    prête à nouveau. La sienne aussi, sous un jeton d'API, quand elle ouvre davantage
    (`db/app_elargi.py`). Dit à qui écrit."""
    if not apres or not avant.get("acts_as"):
        return []
    if avant.get("acts_as_current") and not apres.get("acts_as_current"):
        qui = db.emails_by_subs([avant["acts_as"]]).get(avant["acts_as"]) or "its lender"
        if apres.get("edited_by") == avant["acts_as"]:
            return [f"This app no longer lends {qui}'s access: this version opens more than "
                    "the one approved, and an API token doesn't approve it. People without "
                    f"their own access to its tables can't read them until {qui} lends it "
                    "again from a signed-in session (oto_apps op=act_as enabled=true)."]
        return [f"This app no longer lends {qui}'s access: someone else changed it. People "
                "without their own access to its tables can't read them until "
                f"{qui} approves this version and lends it again (oto_apps op=act_as "
                "enabled=true)."]
    return []


def _avec(extra: dict, avertis: list[str]) -> dict:
    """`extra` (`_avertir`) avec des avertissements en plus."""
    if not avertis:
        return extra
    return {**extra, "warnings": [*extra.get("warnings", []), *avertis]}


def _preter(ctx: ResolvedCtx, row: dict, enabled: Optional[bool],
            expected_rev: Optional[str] = None, a_tous: Optional[bool] = None) -> dict:
    """`op=act_as` : l'app montre ce qu'elle déclare avec les droits de l'APPELANT, à qui
    elle est partagée (`enabled=true`), ou ne prête plus rien (`false`). On ne prête que
    ses propres droits : la personne nommée est toujours l'appelant. Prêter appartient à
    qui GOUVERNE l'app (propriétaire, gérant, admin) et à une org qui le permet, sur la
    version qu'il a lue (`expected_rev`) : elle approuve ce code-là, et une écriture par
    quelqu'un d'autre suspend le prêt jusqu'à un nouveau. Cesser de prêter, à qui la
    gouverne et à la personne nommée elle-même. Un agent hébergé agit comme son
    propriétaire : l'autorisation se juge sur l'identité, pas sur le canal."""
    from .. import roles
    from . import apps_appel
    _require(enabled is not None, "missing_enabled",
             "`enabled` is required: true lends your access, false stops lending.")
    _require(a_tous is None or enabled, "lend_to_all_needs_enabled",
             "`lend_to_all` only goes with enabled=true.")
    rid, sub = str(row["id"]), ctx.sub
    gouverne = ownership.can_govern(sub, APP_RTYPE, rid)
    if not enabled:
        _require(gouverne or row.get("acts_as") == sub, "forbidden",
                 "Only who manages this app, or the person it lends, stops the lending.", 403)
        out = db.apps.set_acts_as(int(row["id"]), None)
        return {"app": _view(sub, out)} if _can(sub, row["id"], "read") else {"ok": True}
    exiger_session("Prêter les données d'une app")
    org = org_de_l_app(row)
    _require(gouverne, "forbidden",
             "Only who manages this app (its owner, a manager) lends their access to it.", 403)
    _require(org is not None and roles.is_org_member(sub, int(org)), "forbidden",
             "You lend your access only to an app of an organization you belong to.", 403)
    _require(apps_appel.prets_permis(org), "act_as_off",
             "This app's organization doesn't let apps lend access: an org admin turns it "
             "on (oto_org_settings domain=apps_act_as).", 403)
    # Un prêt VIVANT ne se remplace pas sous les pieds de qui prête ; suspendu ou d'une
    # personne partie, si. Relu sous le verrou de la ligne par l'écriture (`juge`).
    _require(row.get("acts_as") == sub or not apps_pret.pret_vivant(row), "already_lent",
             "Someone else already lends their access to this app, on its live version: "
             "nothing to replace (op=get shows who, and each table).", 409)
    _require(expected_rev is not None, "missing_expected_rev",
             "`expected_rev` is required (from op=get): you lend your access to the "
             "version of the app you've read.")
    # Prêter EXPOSE l'app (chaque lecteur écrit avec mes droits) : au standard d'abord.
    exiger_le_standard_de_l_app(row, "op=act_as",
                                None if row.get("acts_as") else "would lend access (act_as)")
    try:
        prete = db.apps.set_acts_as(int(row["id"]), sub, expected_rev, juge=row,
                                    org_id=org, a_tous=bool(a_tous))
    except db.apps.AppConflict as e:
        raise AuthzDenied(409, "conflict",
                          f"This app changed since you read it (now at rev {e.current_rev}): "
                          "read it again before lending your access to it.") from None
    except db.apps.PretChange:
        raise AuthzDenied(409, "conflict",
                          "This app's lending or ownership changed meanwhile: read it again "
                          "before lending your access to it.") from None
    vue = _view(sub, prete)
    refuses = {a: r for a, r in ((vue.get("acts_as") or {}).get("tables") or {}).items() if r}
    out: dict = {"app": vue, **_donnees(sub, prete, vue)}
    if refuses:
        out["warnings"] = [f"Table “{a}” isn't lent: {r}." for a, r in sorted(refuses.items())]
    sans = (out.get("data") or {}).get("people_outside_without")
    if sans:
        out["warnings"] = [*out.get("warnings", []),
                           f"{sans} outside this app's organization still have the app without "
                           "its data. To show it to all of them: op=act_as enabled=true "
                           "lend_to_all=true."]
    return out


def _partagee_au_dela(row: dict) -> bool:
    """L'app a un partage Utiliser (`contributor`) VIVANT : quelqu'un ÉCRIT par elle
    sans pouvoir réécrire son manifeste, donc borné par lui seul. Voir (`viewer`) ne
    compte pas : il ne fait rien par l'app (403 `app_view_only`, `apps_appel`). Modifier
    / Gérer non plus : son titulaire réécrit le manifeste, aucun rôle ne le borne. Un
    partage à qui POSSÈDE l'app ne compte pas : l'org ou l'équipe propriétaire la modifie
    déjà (`ownership._owner_match_content` donne lecture ET écriture à ses membres)."""
    proprietaire = (row.get("owner_type"), str(row.get("owner_id")))
    for g in ownership.list_grants(APP_RTYPE, str(row["id"])):
        if g.get("expired"):
            continue
        role = g.get("role") or ("editor" if g.get("permission") == "write" else "viewer")
        if role not in ROLES_QUI_ECRIVENT_PAR_L_APP:
            continue
        if (g.get("principal_type"), str(g.get("principal_id"))) == proprietaire:
            continue
        return True
    return False


# Le partage qui ÉCRIT par l'app sans la modifier : Utiliser. Voir ne fait rien par l'app
# (`app_view_only`) ; Modifier / Gérer réécrit le manifeste.
ROLES_QUI_ECRIVENT_PAR_L_APP = frozenset({"contributor"})


def _en_attente_utiliser(row: dict) -> bool:
    """Un partage Utiliser EN ATTENTE (une adresse sans compte, `partage_en_attente`) :
    il deviendra vivant à l'inscription sans repasser par le standard, donc il expose
    l'app dès qu'il est posé."""
    from .. import partage_en_attente
    return any(p.get("resource_role") in ROLES_QUI_ECRIVENT_PAR_L_APP
               for p in partage_en_attente.lister(APP_RTYPE, str(row["id"])))


def exposition(row: Optional[dict]) -> list[str]:
    """Ce qui EXPOSE l'app à d'autres que ses éditeurs (`apps_garde_fous`) : un
    partage Utiliser vivant ou en attente, un prêt d'accès (Voir n'écrit rien par l'app).
    Vide = seuls ses éditeurs l'atteignent (un brouillon privé de son auteur) : rien n'y
    est bloqué."""
    if row is None:
        return []
    out = []
    if _partagee_au_dela(row):
        out.append("is shared as Use (contributor): people write through it without editing it")
    if _en_attente_utiliser(row):
        out.append("has a pending Use share (an invitation not accepted yet)")
    if row.get("acts_as"):
        out.append("lends access (act_as)")
    return out


def perimetre_servi(manifest: Optional[dict], scope: Optional[dict]) -> Optional[dict]:
    """Un périmètre de lignes (`app_scope`, rangé par NUMÉRO de tableau) tel qu'on le sert :
    par nom de tableau du manifeste, le numéro si le manifeste ne le déclare plus. None =
    aucun périmètre."""
    alias_de = {str(t.get("table")): a
                for a, t in ((manifest or {}).get("tables") or {}).items()}
    return {alias_de.get(ns, ns): v for ns, v in (scope or {}).items()} or None


def portees(row: Optional[dict], sauf: Optional[tuple] = None) -> list[dict]:
    """Les périmètres de lignes posés par `set_scope` sur les partages vivants de l'app
    (`{numéro: {champ: valeur}}` chacun) : leurs colonnes bornent des lignes, le standard
    les compte (`apps_garde_fous.violations`). `sauf` = le partage `(type, id)` dont le
    geste remplace le périmètre."""
    if row is None or row.get("id") is None:
        return []
    return [g["app_scope"] for g in db.apps.app_role_grants(str(row["id"]))
            if g.get("app_scope") and (g["principal_type"], str(g["principal_id"])) != sauf]


# ── Le standard de sécurité : un choix d'instance ────────────────────────────
#
# Allumé, une app exposée hors du standard est REFUSÉE (`exiger_le_standard`). Éteint
# (le défaut : absente, vide ou un non), les mêmes violations partent en tête des
# `warnings` et le geste passe, comme les garde-fous d'avant le standard. Lu à chaque
# geste ; la description d'`oto_apps` le lit à sa construction (figée au démarrage),
# donc une valeur illisible refuse le démarrage. Aucun réglage par org.
ENV_STANDARD_EXIGE = "OTO_APPS_STANDARD_SECURITE_EXIGE"


def standard_exige() -> bool:
    """Le standard de sécurité des apps REFUSE-t-il sur cette instance ?"""
    return interrupteurs.oui_non(ENV_STANDARD_EXIGE, os.environ.get(ENV_STANDARD_EXIGE))


def exiger_le_standard(manifest: Optional[dict], expose: list[str], geste: str,
                       scopes: Optional[list[dict]] = None,
                       avant: Optional[list[dict]] = None) -> list[dict]:
    """Le STANDARD DE SÉCURITÉ (`apps_garde_fous.violations`) sur le manifeste qu'un
    geste LAISSE : app exposée et hors standard = 400 `app_security_standard`, chaque
    violation et sa correction dans le message (seul texte qu'un agent lit en MCP) et
    dans `details` — si l'instance l'exige (`standard_exige`). Rend les violations (à
    avertir quand l'app n'est pas exposée, ou que l'instance n'exige pas le standard).
    `scopes` = les périmètres des partages (`portees`). `avant` = les violations de
    l'état que le geste quitte : seules celles qu'il AJOUTE refusent alors."""
    from . import apps_garde_fous as G
    from . import apps_verrou
    apps_verrou.confirmer()          # le verrou du geste tient toujours, avant d'écrire
    vs = G.violations(manifest or {}, scopes)
    refus = vs if avant is None else [v for v in vs if v not in avant]
    if refus and expose and standard_exige():
        roles = G.roles_a_declarer(manifest or {})
        raise AuthzDenied(400, G.CODE, G.message(refus, expose, geste, roles),
                          details={"code": G.CODE, "exposure": expose, "violations": refus,
                                   **({"roles_example": roles} if roles else {})})
    return vs


def exiger_le_standard_de_l_app(row: dict, geste: str, en_plus: Optional[str] = None,
                                scopes: Optional[list[dict]] = None,
                                avant: Optional[list[dict]] = None) -> None:
    """Le standard sur l'app EN LIGNE, avant un geste qui l'expose ou garde son
    exposition (partage Utiliser, prêt, rôle ou périmètre d'un partage) : `en_plus` =
    ce que le geste ajoute à l'exposition, `scopes` = les périmètres des partages que le
    geste laisse (par défaut ceux en place). `avant` : les violations tolérées, seules
    celles qui n'y sont pas refusent (`juger_un_perimetre`)."""
    expose = exposition(row) + ([en_plus] if en_plus else [])
    exiger_le_standard(row.get("manifest"), expose, geste,
                       portees(row) if scopes is None else scopes, avant)


def _restreint(ancien: dict, neuf: dict) -> bool:
    """Le périmètre `neuf` garde-t-il chaque contrainte de l'`ancien` (même tableau, même
    champ, même valeur, du même type : 1, 1.0 et true diffèrent en JSON) ? Alors il ne
    fait que RESTREINDRE ; le lever, changer une valeur ou retirer un champ élargit."""
    def garde(x, v) -> bool:
        return type(x) is type(v) and x == v
    return all(garde((neuf.get(ns) or {}).get(c, _ABSENT), v)
               for ns, champs in (ancien or {}).items() for c, v in (champs or {}).items())


def juger_un_perimetre(row: dict, geste: str, qui: tuple[str, str], ancien: dict,
                       neuf: dict) -> None:
    """Poser, changer ou lever le périmètre du partage `qui` change les colonnes qui
    bornent des lignes : le standard se juge sur les périmètres que le geste LAISSE
    (`op=set_scope`, et un partage échu repris avec le sien, `apps_reprise.juger`). Un
    geste qui élargit (lever, changer une valeur, retirer un champ) se juge entier. Un
    geste qui ne fait que RESTREINDRE ne refuse que ce qu'il ajoute : aux violations des
    périmètres en place, et à celles de l'app sans périmètre pour SON périmètre (une
    colonne déjà bornée par un autre partage ne l'excuse pas)."""
    from . import apps_garde_fous as G
    laisse = portees(row, sauf=qui) + ([neuf] if neuf else [])
    avant = None
    if _restreint(ancien, neuf):
        m = row.get("manifest") or {}
        nu = G.violations(m, [])
        propres = [v for v in G.violations(m, [neuf]) if v not in nu] if neuf else []
        avant = [v for v in G.violations(m, portees(row)) if v not in propres]
    exiger_le_standard_de_l_app(row, geste, scopes=laisse, avant=avant)


_ABSENT = object()


def _violations_servies(manifest: Optional[dict], scopes: Optional[list[dict]] = None) -> dict:
    """Ce que `validate` rend des violations du standard quand il ne refuse pas (app
    privée, ou instance qui n'exige pas le standard) : chacune et sa correction, que
    l'avertissement résume en une ligne."""
    from . import apps_garde_fous as G
    vs = G.violations(manifest or {}, scopes)
    if not vs:
        return {}
    roles = G.roles_a_declarer(manifest or {})
    return {"security_violations": vs, **({"roles_example": roles} if roles else {})}


def _ponts(org: Optional[int], html: Optional[str]) -> list[str]:
    """Le nom sous lequel le produit de l'org sert la plateforme, en plus d'`oto` : le
    préfixe d'outils que son tenant DÉCLARE (`tool_alias`), que son écran donne aussi au
    pont (`window.<nom>`). Aucun déclaré : `oto` seul. Illisible : de même, une lecture
    qui ne sert qu'à avertir n'empêche pas d'écrire."""
    if org is None or not html:
        return []
    from .. import tool_alias
    try:
        nom = tool_alias.declared_prefix_of_tenant(db.org_tenant_slug(int(org)))
    except Exception:
        logger.warning("nom du pont illisible : seul `oto` est lu dans le HTML",
                       exc_info=True)
        return []
    return [nom] if nom else []


def _avertir(manifest: Optional[dict], html: Optional[str],
             row: Optional[dict] = None, expose: Optional[list[str]] = None,
             geste: str = "this write", org: Optional[int] = None) -> dict:
    """`{"warnings": […]}` quand le HTML demande hors du manifeste ou sort de la marque
    de l'org de l'app (celle de `row`, ou `org` pour une app à naître), ou quand le
    manifeste ouvre l'identité ou les droits à qui ne modifie pas l'app, sinon `{}`.
    REFUSE (`exiger_le_standard`) l'écriture d'une app exposée (`row` = l'app écrite,
    pour ses partages et son prêt ; `expose`, `org` = l'exposition et l'org d'une app à
    naître) dont le
    manifeste laissé n'est pas au standard de sécurité.
    Appelé AVANT l'écriture : un défaut du lecteur de HTML refuse sans rien écrire,
    plutôt qu'un 500 après une création commitée qu'un agent rejouerait en doublon."""
    from . import apps_garde_fous, apps_js, apps_sections
    m = manifest or {}
    expose = expose if expose is not None else exposition(row)
    vs = exiger_le_standard(m, expose, geste, portees(row))
    # Le mode strict des sections REFUSE (la seule exception à « le HTML avertit, ne
    # refuse jamais ») : un script, une feuille ou un gestionnaire non classé partirait
    # chez chaque lecteur borné. Jugé ici, avant toute écriture, sur le manifeste et le
    # HTML qu'elle laissera — create, update, patch, restore, publish.
    if apps_sections.strict(m):
        nc = apps_sections.non_classes(html)
        if nc:
            raise AuthzDenied(400, "sections_not_classified",
                              "Roles declare `sections`, so every <script>, <style> and on… "
                              "handler must be marked with a section, or with "
                              "data-oto-section=\"*\" when every role may read it (or set "
                              "`strict_sections: false`). " + " ".join(nc))
    org = org_de_l_app(row) if row is not None else org
    # Le standard, la marque (une ligne), les scripts qui ne se compilent pas et les
    # garde-fous EN TÊTE : la borne ne coupe que ceux du HTML.
    recettes = recettes_a_signaler(org, m) if m.get("recipes") else []
    w = (apps_garde_fous.apercu(vs, expose, standard_exige())
         + apps_marque.avertissements(org, html)
         + apps_js.avertissements(html)
         + apps_garde_fous.a_surveiller(m)
         + recettes
         + avertissements(m, html, _ponts(org, html))
         + apps_sections.avertissements(m, html)
         + apps_sections.noms_dans_le_commun(m, html))[:MAX_WARNINGS]
    return {"warnings": w} if w else {}


def _devenir_auteur_ou_refus(ctx: ResolvedCtx, row: dict) -> str:
    """L'AUTEUR d'une écriture qui garde le manifeste de `row` (HTML, titre, vignette) :
    l'appelant s'il atteint tout ce que l'app déclare — il en devient l'auteur
    (`updated_by`), dont les droits bornent chaque lecteur ; sinon l'auteur d'avant,
    s'il l'atteint encore (`_auteur_garde`) : l'éditeur écrit sans en devenir
    l'auteur. Ni l'un ni l'autre : écrire casserait l'app pour tous, refusé nommé."""
    if row.get("updated_by") == ctx.sub:
        return ctx.sub
    org = org_de_l_app(row)
    _, problems = _problemes(ctx.sub, org, row["manifest"])
    if not problems:
        return ctx.sub
    if _auteur_garde(ctx, org, row, row["manifest"]) is not None:
        return row["updated_by"]
    raise AuthzDenied(
        403, "would_break_app",
        "This app's author can no longer reach everything it uses, and neither can "
        "you: " + " ".join(problems))


def _org_list(ctx: ResolvedCtx, archived: bool) -> tuple[list[dict], set[int]]:
    """Les apps de l'org active : possédées par l'org ou ses équipes, mes apps perso
    créées ici, et celles partagées à l'un des principals de la liste — les mêmes
    seams que la liste des projets (« listé ⇔ lisible »). Rend aussi celles que
    l'appelant peut modifier, SANS une lecture par carte : une app possédée par ma
    portée l'est (comme un tableau de l'org pour ses membres), une partagée l'est si
    le meilleur partage est en écriture."""
    sub, org = ctx.sub, ctx.org_id
    if org is None:
        return [], set()
    owned = db.apps.list_for_owners(ownership.project_list_owners(sub, org), archived=archived,
                                    createur=ownership.mes_objets_ici(sub, org))
    writable = {int(r["id"]) for r in owned}
    granted, vus = [], {int(o["id"]) for o in owned}
    # Partagées à l'org ou à mes équipes, puis à moi en personne — rangées dans l'org de
    # l'app si j'en suis membre, sinon dans ma maison (06/11/2026).
    recues = (db.apps.list_granted_to(ownership.proprietaires_collectifs_de_liste(sub, org),
                                      archived=archived)
              + ownership.partages_a_moi_ici(
                  sub, org, db.apps.list_granted_to([("user", sub)], archived=archived)))
    for r in recues:
        if r.get("permission") == "write":
            writable.add(int(r["id"]))
        if int(r["id"]) not in vus:
            vus.add(int(r["id"]))
            granted.append({k: v for k, v in r.items() if k != "permission"})
    rows = sorted(owned + granted, key=lambda r: (r["updated_at"], r["id"]), reverse=True)
    return ownership.borner_a_la_vue(sub, APP_RTYPE, rows, lambda r: r["id"]), writable


# Les gestes qui jugent le standard de sécurité puis écrivent sur une app existante :
# sérialisés par app (`apps_verrou`), pour qu'un partage et une écriture simultanés ne se
# jugent pas chacun sur l'état d'avant l'autre. Pas les retraits (archive, act_as
# enabled=false, revoke_through_app), ni ranger (file, unfile), ni les brouillons
# (set_drafts, delete_draft) : jamais refusés, ils n'ont rien à sérialiser.
_SOUS_VERROU = frozenset({"update", "patch", "restore", "publish", "unarchive", "set_role",
                          "set_scope", "grant_through_app"}) | _GESTES_D_ARBRE


# Les gestes réservés à qui GOUVERNE l'app, et leur refus (les mêmes que leurs gardes).
_GOUVERNER = {
    **{op: "Only who manages this app chooses its people's roles."
       for op in ("set_role", "set_scope", "grant_through_app")},
    "act_as": "Only who manages this app (its owner, a manager) lends their access to it.",
}


def _partage_par_defaut_a_la_naissance(sub: str, row: dict, org_id: int, role: str,
                                       extra: dict) -> dict:
    """Le partage par défaut de l'org sur une app qui vient de naître, posé sous le
    verrou de l'app et REJUGÉ sur l'app relue (`apps_verrou`) s'il l'expose. Refusé, il
    n'est pas posé : l'app reste privée, et l'avertissement le dit — jamais un refus
    après une création déjà écrite, qu'un agent rejouerait en doublon. L'app occupée
    (`conflict` du verrou) : même issue."""
    try:
        return _poser_le_partage_par_defaut(sub, row, org_id, role, extra)
    except AuthzDenied as e:
        if e.code != "conflict":
            raise
        avis = ("The organization's default sharing was NOT applied: another change to "
                "this app was in progress. The app was created and stays private; share "
                "it again if needed.")
        return {**extra, "warnings": [avis, *(extra.get("warnings") or [])]}


def _poser_le_partage_par_defaut(sub: str, row: dict, org_id: int, role: str,
                                 extra: dict) -> dict:
    from . import apps_verrou
    with apps_verrou.tenir(row["id"]):
        if role in ROLES_QUI_ECRIVENT_PAR_L_APP:
            try:
                exiger_le_standard_de_l_app(
                    db.apps.get(int(row["id"])) or row, "op=create",
                    "will be shared as Use with its organization at creation (default "
                    "sharing)")
            except AuthzDenied as e:
                if e.code != "app_security_standard":
                    raise
                avis = ("The organization's default sharing was NOT applied: this app "
                        "stays private until it meets the app security standard. "
                        + e.message)
                return {**extra, "warnings": [avis, *(extra.get("warnings") or [])]}
        retenu = apps_pret.retenue(sub, row["id"], None, ("org", str(org_id)))
        ownership.grant(APP_RTYPE, str(row["id"]), "org", str(org_id), role=role,
                        granted_by=db.MARQUE_PARTAGE_PAR_DEFAUT,
                        app_sans_pret=retenu is not None)
        # Partager prête : au nom de qui crée l'app, qui en a écrit la version.
        pourquoi = retenu or apps_pret.au_partage(sub, row["id"], ("org", str(org_id)))
    return {**extra, **apps_pret.apres(sub, row["id"], pourquoi, sert=retenu is None,
                                       retenu=retenu)}


def _sous_verrou(inp: AppInput) -> bool:
    return inp.op in _SOUS_VERROU or (inp.op == "act_as" and inp.enabled is True)


def _app(ctx: ResolvedCtx, inp: AppInput) -> dict:
    sub = ctx.sub

    if inp.op == "list":
        ids = list(inp.project_ids or ([] if inp.project_id is None else [inp.project_id]))
        if not ids:
            rows, writable = _org_list(ctx, inp.archived is True)
            return {"apps": _cards(sub, rows, writable)}
        _require(len(ids) <= MAX_PROJECTS, "too_many_projects",
                 f"At most {MAX_PROJECTS} projects per list.")
        owners = db.apps.project_owners(ids)
        readable = ownership.can_access_many(sub, PROJECT_RTYPE, owners, "read") if owners else {}
        allowed = [int(pid) for pid, ok in readable.items() if ok]
        # Ranger n'ouvre rien : une app rangée dans un projet que je lis reste
        # invisible si elle ne m'est pas partagée.
        rows = [r for r in db.apps.list_for_projects(allowed, archived=inp.archived is True)
                if _can(sub, r["id"], "read")]
        return {"apps": _cards(sub, rows)}

    if inp.op == "validate":
        # Jugé contre l'org où l'app vit : la sienne, ou l'org active pour une app à
        # créer. Le HTML : celui passé, sinon celui de l'app ; jamais contre un
        # manifeste à corriger (chaque appel y paraîtrait hors manifeste).
        app = _app_or_404(sub, inp.app_id, "read") if inp.app_id is not None else None
        org = org_de_l_app(app) if app is not None else ctx.org_id
        if app is not None:
            org_suspension.exiger(org)
        clean, problems = _problemes(sub, org, inp.manifest)
        if problems and app is not None and _can(sub, app["id"], "write"):
            # Un éditeur sans les tableaux de l'app : ce manifeste s'écrirait-il en
            # gardant l'auteur (`_auteur_garde`) ? Alors il est bon, et on le dit.
            base = _base_brouillon(app) if app.get("drafts_enabled") else app
            garde = _auteur_garde(ctx, org, base, inp.manifest if inp.manifest is not None
                                  else base.get("manifest"))
            if garde is not None:
                clean, problems = garde, []
        out: dict = {"ok": not problems, "problems": problems}
        # Les avertissements lisent le manifeste ENTIER (rôles, sections) et le HTML
        # entier : à qui peut modifier l'app seulement, jamais à un lecteur.
        if not problems and (app is None or _can(sub, app["id"], "write")):
            manifeste = app["manifest"] if inp.manifest is None and app is not None else clean
            html = inp.html if inp.html is not None else (app or {}).get("html")
            # Une app à créer est exposée si l'org la partage en Utiliser à sa
            # naissance : la même question que `create` se poserait.
            expose = None
            if app is None and org is not None:
                role = partage_par_defaut.role_a_la_naissance(int(org), "app")
                expose = (["will be shared as Use with its organization at creation "
                           "(default sharing)"]
                          if role in ROLES_QUI_ECRIVENT_PAR_L_APP else [])
            try:
                out.update(_avertir(manifeste, html, row=app, expose=expose,
                                    geste="this manifest", org=org))
                out.update(_violations_servies(manifeste, portees(app)))
            except AuthzDenied as e:
                if e.code not in ("sections_not_classified", "app_security_standard"):
                    raise
                out = {"ok": False, "problems": [e.message]}
                if e.details:
                    out["security_violations"] = e.details["violations"]
                    if e.details.get("roles_example"):
                        out["roles_example"] = e.details["roles_example"]
        return out

    if inp.op == "create":
        _require(ctx.org_id is not None, "no_active_org",
                 "An app is created in your active organization: pick one first.")
        if inp.project_id is not None:
            _require(_can_project(sub, int(inp.project_id), "write"), "forbidden",
                     "You can't file an app in this project.", 403)
        _content(inp, creating=True)
        manifest, _ = _checked_manifest(ctx, int(ctx.org_id), inp.manifest)
        # À qui la crée, dans l'org active : privée, comme un agent — l'org l'ouvre
        # seulement si un admin l'a réglé (`partage_par_defaut`, type `app`). Un partage
        # Utiliser à la naissance l'EXPOSE : le standard se juge avant de créer.
        role = partage_par_defaut.role_a_la_naissance(int(ctx.org_id), "app")
        expose = (["will be shared as Use with its organization at creation (default "
                   "sharing)"] if role in ROLES_QUI_ECRIVENT_PAR_L_APP else [])
        extra = _avertir(manifest, inp.html, expose=expose, geste="op=create",
                         org=int(ctx.org_id))
        row = db.apps.create(("user", sub), int(ctx.org_id), title=inp.title.strip(),
                             manifest=manifest, html=inp.html or "",
                             thumbnail=_thumbnail(inp.thumbnail), by=sub,
                             project_id=inp.project_id)
        if role:
            extra = _partage_par_defaut_a_la_naissance(sub, row, int(ctx.org_id), role,
                                                       extra)
            row = db.apps.get(int(row["id"])) or row      # le prêt que ce partage a posé
        return {"app": _view(sub, row), **extra}

    if inp.op == "act_as" and inp.enabled is False and inp.app_id is not None:
        # La personne nommée retire son prêt même si elle ne lit plus l'app : ses droits
        # ne restent jamais ouverts faute d'y avoir accès.
        prete = db.apps.get(int(inp.app_id))
        if prete is not None and prete.get("acts_as") == sub:
            return _preter(ctx, prete, False)

    if inp.op == "reads":
        return _lectures(sub, inp)

    if inp.op == "revoke_through_app" and inp.app_id is not None and not _can(
            sub, inp.app_id, "read"):
        # Le GÉRANT d'un tableau retire ce qu'une app en ouvre, sans lire l'app.
        return _retirer_par_le_tableau(sub, inp)

    row = _app_or_404(sub, inp.app_id,
                      "read" if inp.op in ("get", "revisions", "read_file", "put_file",
                                           "roles", "set_role", "set_scope",
                                           "grant_through_app", "revoke_through_app",
                                           "act_as", "source")
                      else "write")
    # L'org de l'APP, en plus de celle de l'appel (gardée par l'adaptateur) : l'app d'une
    # org suspendue se ferme à tous, invités d'une autre org compris — gestes sur ses
    # fichiers compris.
    org_suspension.exiger(org_de_l_app(row))
    if not _sous_verrou(inp):
        return _app_sur_la_ligne(ctx, inp, row)
    # Gouverner l'app se juge AVANT le verrou : qui ne la gouverne pas ne la tient pas.
    if inp.op in _GOUVERNER:
        _require(ownership.can_govern(sub, APP_RTYPE, str(row["id"])), "forbidden",
                 _GOUVERNER[inp.op], 403)
    # Le verrou se prend APRÈS le contrôle d'accès (`_app_or_404`), et l'app se RELIT
    # sous lui : le jugement porte sur un état qu'aucun geste concurrent ne change plus.
    from . import apps_verrou
    with apps_verrou.tenir(row["id"]):
        relue = db.apps.get(int(row["id"]))
        _require(relue is not None, "unknown_app",
                 f"App {inp.app_id} doesn't exist or isn't shared with you.", 404)
        return _app_sur_la_ligne(ctx, inp, relue)


def _app_sur_la_ligne(ctx: ResolvedCtx, inp: AppInput, row: dict) -> dict:
    """Les gestes sur une app LUE et dont l'accès est jugé (`_app`)."""
    sub = ctx.sub
    if inp.op in _GESTES_D_ARBRE or inp.op == "files":
        return _arbre(ctx, row, inp)

    if inp.op in ("roles", "set_role", "set_scope", "grant_through_app", "revoke_through_app"):
        return _roles(sub, row, inp)

    if inp.op == "get":
        # L'aperçu d'un rôle se fait sur l'app publiée : le brouillon remplacerait après
        # coup le manifeste et le HTML resserrés par les siens, entiers.
        _require(not (inp.draft and inp.as_role), "as_role_live_only",
                 "A role preview opens the published app: publish the draft first.")
        view = _view(sub, row, inp.as_role)
        if inp.draft:
            lu, courant = V.lire(row, view["can_edit"])
            vue = {**view, **{k: lu[k] for k in ("manifest", "html", "rev")}}
            return {"app": V.sans_html_deja_tenu(vue, inp.html_version),
                    "draft": V.resume(courant), "target": "draft",
                    **_donnees(sub, row, view)}
        # Le brouillon n'est NOMMÉ qu'à qui peut modifier l'app : un lecteur n'en sait rien.
        draft = V.resume(db.app_versions.draft(row["id"])) if view["can_edit"] else None
        return {"app": V.sans_html_deja_tenu(view, inp.html_version),
                **({"draft": draft} if draft else {}), **_donnees(sub, row, view)}

    if inp.op == "source":
        # Le texte qu'un `patch` écrirait, par défaut : pour un éditeur d'une app à
        # brouillon, le brouillon s'il y en a un (`V.base_du_patch`), sinon l'état vivant
        # dont il naîtra — et le `rev` à passer au patch. `draft: true` exige le brouillon
        # (éditeurs, `V.lire`), `draft: false` lit le vivant. Un lecteur ne lit que le vivant,
        # et seulement le HTML que `get` lui sert : réduit aux sections de son rôle, avec
        # les mêmes refus (`_view`, mode strict compris) — sinon `source` rendrait ce que
        # `get` lui retire.
        editeur = _can(sub, row["id"], "write")
        arbre = None
        if inp.draft:
            lu, courant = V.lire(row, editeur)
            html, rev, cible, arbre = lu["html"], lu["rev"], "draft", courant.get("tree_id")
        else:
            courant = (db.app_versions.draft(row["id"])
                       if inp.draft is None and row.get("drafts_enabled") and editeur
                       else None)
            if courant is not None:
                html, rev, cible = courant["html"], courant["rev"], "draft"
                arbre = courant.get("tree_id")
            elif editeur:
                html, rev, cible = row.get("html") or "", row["rev"], "live"
                arbre = row.get("tree_id")
            else:
                # Un lecteur ne lit que le HTML que `get` lui sert : jamais un fichier
                # (`path`), qui porterait ce que ses sections lui retirent.
                _require(inp.path is None, "files_editors_only",
                         "Only the app's editors read it file by file.", 403)
                html, rev, cible = _view(sub, row).get("html") or "", row["rev"], "live"
        fichiers = db.app_arbres.fichiers(arbre) if arbre else None
        if inp.path is not None:
            _require(fichiers is not None, "single_file_app",
                     "This app is a single file: leave `path` out (or cut it into files "
                     "with op=split).")
            texte = next((c for p, c in fichiers if p == inp.path), None)
            _require(texte is not None, "unknown_file",
                     f"This app has no file `{inp.path}` (op=files lists them).", 404)
            html = texte
        try:
            morceau = apps_source.lire(html, lines=inp.lines, search=inp.search,
                                       context=inp.context)
        except apps_source.SourceRefusee as e:
            raise AuthzDenied(400, "invalid_source", str(e)) from None
        if inp.path is not None:
            morceau = {"path": inp.path, **morceau}
        out: dict = {"source": morceau, "rev": rev, "target": cible}
        if fichiers is not None and inp.path is None and inp.lines is None \
                and inp.search is None:
            out["files"] = apps_arbre.resume(fichiers)
        return out

    if inp.op == "revision":
        return {"revision": V.version(row, inp.revision_id)}

    if inp.op == "publish":
        out, extra = V.publier(ctx, row, inp.expected_rev, inp.note, _checked_manifest,
                               lambda m, h: _avertir(m, h, row=row, geste="op=publish"))
        _prevenir_l_auteur(row, out)
        return {"app": _view(sub, out), "target": "live",
                **_avec(extra, _avertir_pret(row, out))}

    if inp.op == "delete_draft":
        return {"ok": V.supprimer(row, inp.expected_rev)}

    if inp.op == "set_drafts":
        return {"app": _view(sub, V.regler(row, inp.enabled))}

    if inp.op == "act_as":
        return _preter(ctx, row, inp.enabled, inp.expected_rev, inp.lend_to_all)

    if inp.op == "revisions":
        return {"revisions": db.apps.revisions(row["id"])}

    if inp.op == "read_file":
        # Le lecteur qui l'a déposé, ou un run qu'il a lancé (qui tourne en son nom).
        _require(inp.file_id is not None, "missing_file_id", "`file_id` is required.")
        f = db.apps.file_of(int(row["id"]), sub, int(inp.file_id))
        _require(f is not None, "unknown_file",
                 f"No file {inp.file_id} of yours in app {row['id']}.", 404)
        from .. import file_content, media_store
        from ..lecture_fichiers import memoire
        try:
            with memoire.fichier(sub, int(f["size"])):
                data = media_store.fetch_object(f["s3_key"])
                rendu = file_content.render_for_agent(data, f["name"], f["media_type"],
                                                      sub=sub, prefix="app-files")
        except (media_store.MediaError, file_content.MediaUnavailable,
                memoire.LectureOccupee) as e:
            raise AuthzDenied(503, "file_unavailable",
                              f"The file can't be read right now: {e}") from None
        return {"file": {"id": int(f["id"]), **rendu}}

    if inp.op == "put_file":
        # Un AGENT rend un fichier à l'app, pour le lecteur au nom duquel il tourne (un
        # run hébergé tourne au nom de qui l'a lancé) : le lecteur le retrouve dans
        # l'app (`oto.files()`, `oto.download`). Pas une écriture de l'app
        # (`_ECRITURES`) : c'est le geste d'un lecteur, borné par sa lecture,
        # `files: true` et son plafond.
        _require((inp.content is None) != (inp.content_base64 is None), "invalid_file",
                 "Give exactly one of `content` (text) or `content_base64` (bytes).")
        _require(row.get("archived_at") is None, "unknown_app",
                 f"App {row['id']} doesn't exist or isn't shared with you.", 404)
        if inp.content is not None:
            data = inp.content.encode("utf-8")
        else:
            import base64
            import binascii
            try:
                data = base64.b64decode(inp.content_base64 or "", validate=True)
            except (binascii.Error, ValueError):
                raise AuthzDenied(400, "invalid_file", "`content_base64` isn't valid base64.") from None
        from . import apps_appel
        return {"file": apps_appel.rendre(sub, row, inp.name or "", inp.media_type, data)}

    if inp.op in ("file", "unfile"):
        _require(inp.project_id is not None, "missing_project", "`project_id` is required.")
        _require(_can_project(sub, int(inp.project_id), "write"), "forbidden",
                 "You can't file apps in this project.", 403)
        if inp.op == "file":
            db.apps.file(row["id"], int(inp.project_id), sub)
        else:
            db.apps.unfile(row["id"], int(inp.project_id))
        return {"app": _view(sub, row)}

    if inp.op in ("archive", "unarchive"):
        if inp.op == "unarchive":
            # Désarchiver rend l'app à ses partages et à son prêt : jugée comme l'app
            # EN LIGNE qu'elle redevient. Archiver ne se bloque jamais.
            exiger_le_standard_de_l_app(row, "op=unarchive")
        out = db.apps.set_archived(row["id"], inp.op == "archive")
        return {"app": _view(sub, out)}

    if inp.op == "restore":
        _require(inp.revision_id is not None, "missing_revision", "`revision_id` is required.")
        old = db.apps.revision(row["id"], int(inp.revision_id))
        _require(old is not None, "unknown_revision", "No such revision of this app.", 404)
        # Restaurer, c'est RÉÉCRIRE l'app sous son nom : le manifeste d'hier est rejugé
        # contre celui qui restaure (il devient l'auteur) et l'org de l'app d'aujourd'hui.
        # Un éditeur sans les tableaux restaure une version qui déclare les mêmes
        # tableaux, agents et fichiers que la version en ligne, brouillon compris
        # (`_auteur_garde`).
        manifest, a = _checked_manifest(ctx, org_de_l_app(row), old["manifest"],
                                        base=_base_brouillon(row) if inp.to_draft else row,
                                        en_ligne=row["manifest"])
        extra = _avertir(manifest, old["html"], row=row, geste="op=restore")
        if inp.to_draft:
            # Vers le brouillon : l'essayer avant de la rendre vivante. Le titre et la
            # vignette, la carte, n'en font pas partie.
            V.ecrire(ctx, row, expected_rev=inp.expected_rev, manifest=manifest,
                     html=old["html"], auteur_ou_refus=_devenir_auteur_ou_refus, auteur=a,
                     noms=db.app_ecrivains.d_une_revision(row, old),
                     **({"fichiers": old["files"]} if old.get("files") else {}))
            return {"app": _view(sub, row), "target": "draft",
                    "draft": V.resume(db.app_versions.draft(row["id"])), **extra}
        # Une restauration est une version PUBLIÉE : un retour en arrière délibéré, gardé
        # dans l'historique hors de la purge des révisions ordinaires.
        changed = _update(sub, row, inp.expected_rev, auteur=a, title=old["title"],
                          manifest=manifest, html=old["html"], thumbnail=old["thumbnail"],
                          published=True, note=V._note(inp.note),
                          noms=db.app_ecrivains.d_une_revision(row, old),
                          **({"fichiers": old["files"]} if old.get("files") else {}))
        return {"app": _view(sub, changed), "target": "live",
                **_avec(extra, _avertir_pret(row, changed))}

    if inp.op == "patch" and (inp.path is not None or _base(row)["tree_id"]):
        return _patcher_l_arbre(ctx, row, inp)

    if inp.op == "patch" and row.get("drafts_enabled"):
        # Une app à brouillon : le patch s'applique au BROUILLON (ou, sans lui, à l'état
        # vivant dont il naît), contre SON rev — jamais un `find` lu dans une version
        # et appliqué à une autre.
        base_html, base_manifest, base_rev = V.base_du_patch(row)
        try:
            html, n = appliquer(base_html, inp.edits, max_len=MAX_HTML)
        except RemplacementRefuse as e:
            raise AuthzDenied(400, "invalid_edits", str(e)) from None
        extra = _avertir(base_manifest, html, row=row, geste="op=patch")
        out = V.ecrire(ctx, row, expected_rev=inp.expected_rev or base_rev, html=html,
                       auteur_ou_refus=_devenir_auteur_ou_refus)
        return {"rev": out["rev"], "replaced": n, "target": "draft", **extra}

    if inp.op == "patch":
        # Changer une ligne sans renvoyer 40 000 caractères : un agent qui réécrit tout
        # le HTML pour un tri y laisse un tour de modèle entier, ou s'y fait couper.
        # Les gardes d'update : écriture sur l'app, auteur qui lit
        # ce que l'app déclare, taille (bornée AVANT de remplacer), révision.
        try:
            html, n = appliquer(row.get("html") or "", inp.edits, max_len=MAX_HTML)
        except RemplacementRefuse as e:
            raise AuthzDenied(400, "invalid_edits", str(e)) from None
        a = _devenir_auteur_ou_refus(ctx, row)
        # Le manifeste, un patch n'y touche pas : celui de l'app lue.
        extra = _avertir(row.get("manifest"), html, row=row, geste="op=patch")
        # Le HTML est calculé sur la révision LUE : sans `expected_rev`, on écrit contre
        # elle, sinon une écriture concurrente serait écrasée sans un mot.
        changed = _update(sub, row, inp.expected_rev or row["rev"], auteur=a, html=html)
        return {"rev": changed["rev"], "replaced": n, "target": "live",
                **_avec(extra, _avertir_pret(row, changed))}

    # update
    _content(inp, creating=False)
    _require(inp.html is None or not _base(row)["tree_id"], "multifile_app",
             "This app is in several files: change it with op=patch (with or without "
             "`path`) or op=put_source, or make it one file again with op=join.")
    au_brouillon = bool(row.get("drafts_enabled")) and (inp.manifest is not None
                                                         or inp.html is not None)
    a: Optional[str] = None
    if inp.manifest is not None:
        # Jugé contre ce que l'écriture remplace : le brouillon, ou l'état vivant.
        manifest, a = _checked_manifest(ctx, org_de_l_app(row), inp.manifest,
                                        base=_base_brouillon(row) if au_brouillon else row)
    else:
        manifest = None
    if au_brouillon:
        return _update_brouillon(ctx, row, inp, manifest, a)
    if manifest is None:
        # Changer le titre ou la vignette fait aussi de moi l'auteur — si j'atteins
        # tout ce que l'app déclare ; sinon l'auteur reste.
        a = _devenir_auteur_ou_refus(ctx, row)
    thumb: Any = ...
    if inp.clear_thumbnail:
        thumb = None
    elif inp.thumbnail is not None:
        thumb = _thumbnail(inp.thumbnail)
    extra = _avertir(manifest if manifest is not None else row["manifest"],
                     inp.html if inp.html is not None else row["html"], row=row,
                     geste="op=update")
    changed = _update(sub, row, inp.expected_rev, auteur=a,
                      title=inp.title.strip() if inp.title else None,
                      manifest=manifest, html=inp.html, thumbnail=thumb,
                      html_entier=inp.html is not None)
    return {"app": _view(sub, changed), "target": "live",
            **_avec(extra, _avertir_pret(row, changed))}


class _gouverne_les_tableaux:
    """`ownership.can_govern(sub, tableau, ns)`, jugé d'un coup pour une liste
    (`juger` : propriétaires en une requête, puis `can_govern_many`) et retenu le temps
    de CE geste — un numéro jugé ne se relit pas. Un numéro non jugé d'avance l'est seul,
    par `can_govern` même."""

    def __init__(self, sub: str):
        self.sub, self.vus = sub, {}

    def juger(self, ns_ids) -> None:
        neufs = sorted({int(n) for n in ns_ids} - set(self.vus))
        if not neufs:
            return
        lus = db.datastore_owners(neufs)
        owners = {str(n): ownership.proprietaire_de_ligne(lus[n]) if n in lus else None
                  for n in neufs}
        verdicts = ownership.can_govern_many(self.sub, ownership.TYPE_RESSOURCE_DATASTORE,
                                             owners)
        self.vus.update({n: verdicts[str(n)] for n in neufs})

    def __call__(self, ns) -> bool:
        n = int(ns)
        if n not in self.vus:
            self.vus[n] = ownership.can_govern(self.sub, ownership.TYPE_RESSOURCE_DATASTORE,
                                               str(n))
        return self.vus[n]


def _lectures(sub: str, inp: AppInput) -> dict:
    """Le journal des lectures d'app (`app_reads`, `docs/apps.md` § Journal des
    lectures), à qui gouverne ce qu'il concerne — et rien d'autre :
    - avec `app_id`, à qui GOUVERNE l'app (propriétaire, admin, Manage) : toutes ses
      lectures (`tables` : celles-là) ; à qui ne la gouverne pas, les seules lectures
      des tableaux qu'il gouverne — sans même lire l'app, comme `revoke_through_app` ;
    - sans `app_id`, `tables` = des NUMÉROS de tableaux qu'on gouverne : leurs lectures,
      par toutes les apps."""
    jours = int(inp.days or 30)
    gere = _gouverne_les_tableaux(sub)
    if inp.app_id is None:
        _require(bool(inp.tables) and all(str(t).isdigit() for t in inp.tables),
                 "missing_tables", "Name an app (`app_id`), or tables by number in `tables`.")
        ns_ids = sorted({int(t) for t in inp.tables})
        gere.juger(ns_ids)
        _require(all(gere(n) for n in ns_ids), "forbidden",
                 "Only who can share these tables reads who read them.", 403)
        lignes = db.apps.reads_of_tables(ns_ids, jours)
        titres = _apps_lisibles(sub, lignes)
        return {"reads": [_ligne_lue(r, titres=titres) for r in lignes]}
    app = db.apps.get(int(inp.app_id))
    if app is not None and ownership.can_govern(sub, APP_RTYPE, str(app["id"])):
        org_suspension.exiger(org_de_l_app(app))
        decl = app.get("manifest", {}).get("tables") or {}
        ns_ids = sorted(set(_numeros_de_tableaux(decl, inp.tables))) if inp.tables else None
        alias = {str(t.get("table")): a for a, t in decl.items() if isinstance(t, dict)}
        return {"reads": [_ligne_lue(r, alias) for r in
                          db.apps.reads_of_app(int(app["id"]), jours, ns_ids)]}
    # Pas gérant de l'app : les lectures des tableaux qu'on gouverne, seules — ceux que
    # l'app déclare, ou qu'elle a lus. N'en gouverner aucun : le refus d'une app
    # illisible (rien ne dit qu'elle existe), ou 403 à qui la lit sans la gérer.
    _require(app is not None, "unknown_app",
             f"App {inp.app_id} doesn't exist or isn't shared with you.", 404)
    lignes = db.apps.reads_of_app(int(app["id"]), jours)
    candidats = {int(r["ns_id"]) for r in lignes} | {
        int(t["table"]) for t in ((app.get("manifest") or {}).get("tables") or {}).values()
        if isinstance(t, dict) and str(t.get("table") or "").isdigit()}
    if inp.tables:
        candidats &= {int(t) for t in inp.tables if str(t).isdigit()}
    gere.juger(candidats)
    gouvernes = {n for n in candidats if gere(n)}
    if not gouvernes:
        _require(_can(sub, int(app["id"]), "read"), "unknown_app",
                 f"App {inp.app_id} doesn't exist or isn't shared with you.", 404)
        raise AuthzDenied(403, "forbidden", "Only who manages this app, or the tables it "
                          "reads, reads its journal.")
    # Jugé APRÈS les refus ci-dessus : à qui ne gouverne rien, le même refus qu'avant.
    _require(all(str(t).isdigit() for t in inp.tables or ()), "undeclared_table",
             "Without managing the app, name its tables by number in `tables`.")
    lues = [r for r in lignes if int(r["ns_id"]) in gouvernes]
    titres = _apps_lisibles(sub, lues)
    return {"reads": [_ligne_lue(r, titres=titres) for r in lues]}


def _apps_lisibles(sub: str, lignes: list[dict]) -> set[int]:
    """Les apps de ces lignes du journal que `sub` lit : leur titre se dit à lui seul —
    le gérant d'un tableau qui ne lit pas une app voit qu'elle l'a lu, pas son nom."""
    return {a for a in {int(r["app_id"]) for r in lignes} if _can(sub, a, "read")}


def _numeros_de_tableaux(decl: dict, noms: list) -> list[int]:
    """Des tableaux nommés par l'app (`decl`, son manifeste) ou par numéro ; un nom que
    l'app ne déclare pas est refusé, jamais ignoré."""
    inconnus = [str(t) for t in noms if t not in decl and not str(t).isdigit()]
    _require(not inconnus, "undeclared_table",
             f"This app declares no table named {', '.join(inconnus)}.")
    return [int(decl[t]["table"]) if t in decl else int(t) for t in noms]


def _ligne_lue(r: dict, alias: Optional[dict] = None,
               titres: Optional[set[int]] = None) -> dict:
    return {"app_id": r["app_id"],
            "app_title": (r["app_title"] if titres is None or int(r["app_id"]) in titres
                          else None),
            "table_id": str(r["ns_id"]), "table_name": r["table_name"],
            **({"table": alias.get(str(r["ns_id"]))} if alias is not None else {}),
            "sub": r["sub"], "email": r["email"], "access": r["access"],
            "day": str(r["day"]), "row_reads": r["row_reads"],
            "aggregate_reads": r["aggregate_reads"], "rows_served": r["rows_served"],
            "first_at": r["first_at"], "last_at": r["last_at"]}


def _retirer_par_le_tableau(sub: str, inp: AppInput) -> dict:
    """`revoke_through_app` par qui GOUVERNE les tableaux (`tables` : leurs NUMÉROS, tels
    que `oto_resource op=get` les liste sous `through_app`), sans droit sur l'app."""
    _require(inp.principal_type is not None and bool(inp.principal_id), "missing_principal",
             "`principal_type` and `principal_id` name whose access to remove.")
    _require(bool(inp.tables) and all(str(t).isdigit() for t in inp.tables), "missing_tables",
             "Without access to the app, name the tables by number in `tables`.")
    _require(all(ownership.can_govern(sub, ownership.TYPE_RESSOURCE_DATASTORE, str(t))
                 for t in inp.tables), "forbidden",
             "Only who can share these tables removes access to them.", 403)
    n = db.apps.revoke_through_app_tables(int(inp.app_id), inp.principal_type,
                                          str(inp.principal_id), [int(t) for t in inp.tables])
    return {"ok": n > 0}


def _roles(sub: str, row: dict, inp: AppInput) -> dict:
    """Les rôles d'app de ses partages (`apps_roles.py`) : les lire, en poser un. Le
    plan GOUVERNANCE, comme repartager (propriétaire, admin, Manage) : choisir ce qu'un
    lecteur voit, c'est choisir à qui l'app s'ouvre. Un rôle se pose sur un partage
    EXISTANT, et doit être déclaré par l'app (publiée, ou son brouillon : on prépare
    les rôles avant de publier)."""
    if inp.op == "revoke_through_app" and not ownership.can_govern(sub, APP_RTYPE,
                                                                   str(row["id"])):
        return _retirer_par_le_tableau(sub, inp)
    _require(ownership.can_govern(sub, APP_RTYPE, str(row["id"])), "forbidden",
             "Only who manages this app chooses its people's roles.", 403)
    manifest = row.get("manifest") or {}
    skipped = None
    if inp.op in ("set_role", "set_scope", "grant_through_app", "revoke_through_app"):
        _require(inp.principal_type is not None and bool(inp.principal_id), "missing_principal",
                 "`principal_type` and `principal_id` name who the app is shared with.")
    # Choisir le rôle d'un partage ou ouvrir des tableaux par l'app, c'est régler ce
    # qu'un lecteur de l'app EXPOSÉE fait : au standard d'abord. Seul retirer (revoke)
    # ne se bloque jamais. `set_role` sans rôle rend le partage au rôle par défaut :
    # jugé comme `set_role role=<default_role>` (le rôle par défaut peut écrire plus que
    # le rôle quitté). `set_scope` se juge dans `_poser_perimetre`, sur les violations
    # qu'il ajoute.
    if inp.op in ("grant_through_app", "set_role"):
        # `set_role` se juge sur la version EN LIGNE quand elle déclare le rôle ; sur le
        # brouillon seulement quand lui seul le déclare (on prépare les rôles avant de
        # publier la version qui corrige l'app).
        cible = row
        if inp.op == "set_role" and inp.role is not None and inp.role not in (
                (row.get("manifest") or {}).get("roles") or {}):
            brouillon = db.app_versions.draft(int(row["id"]))
            if brouillon:
                cible = {**row, "manifest": brouillon["manifest"]}
        exiger_le_standard_de_l_app(cible, f"op={inp.op}")
    if inp.op == "grant_through_app" or (inp.op == "set_scope" and inp.scope):
        # Qui MODIFIE l'app (Edit, Manage) n'est borné ni par un rôle ni par un
        # périmètre, et l'app ne lui ouvre aucun tableau (`apps_appel._ouvre_par_l_app`) :
        # le poser sur son partage ne vaudrait rien — refusé plutôt qu'ignoré.
        partage = next((g for g in db.apps.app_role_grants(str(row["id"]))
                        if (g["principal_type"], g["principal_id"])
                        == (inp.principal_type, str(inp.principal_id))), None)
        _require(partage is None or partage["role"] not in _ROLES_EDITEURS, "editor_share",
                 "They can change this app (Edit or Manage): a scope or access through "
                 "the app wouldn't bound them. Share the tables with them, or share the "
                 "app with them as View or Use.")
    if inp.op in ("grant_through_app", "revoke_through_app"):
        vivants = {(g["principal_type"], g["principal_id"])
                   for g in db.apps.app_role_grants(str(row["id"]))}
        if inp.op == "revoke_through_app" and inp.tables:
            # Des tableaux nommés (noms de l'app, ou numéros) : ceux-là seulement.
            ns = _numeros_de_tableaux(manifest.get("tables") or {}, inp.tables)
            db.apps.revoke_through_app_tables(int(row["id"]), inp.principal_type,
                                              str(inp.principal_id), ns)
        elif inp.op == "revoke_through_app":
            db.apps.revoke_through_app(int(row["id"]), inp.principal_type, str(inp.principal_id))
        else:
            _require((inp.principal_type, str(inp.principal_id)) in vivants, "not_shared",
                     "This app isn't shared with them: share it first.", 404)
            declares = manifest.get("tables") or {}
            noms = inp.tables if inp.tables is not None else list(declares)
            inconnus = [n for n in noms if n not in declares]
            _require(not inconnus, "undeclared_table",
                     f"This app declares no table named {', '.join(inconnus)}.")
            skipped = []
            for alias in noms:
                t = declares[alias]
                ns = str(t.get("table"))
                # Ouvrir un tableau, même par l'app seule, c'est le PARTAGER : il faut
                # pouvoir le partager (gérant, propriétaire, admin).
                if not ownership.can_govern(sub, ownership.TYPE_RESSOURCE_DATASTORE, ns):
                    skipped.append({"table": alias, "reason": "you can't share this table"})
                    continue
                # Sous le partage vivant de l'app (son identité) : il a pu partir depuis
                # la lecture de `vivants`, et rien ne s'écrit alors.
                _require(db.apps.grant_through_app(
                    int(row["id"]), int(ns), inp.principal_type, str(inp.principal_id),
                    "write" if (t.get("set") or t.get("add") or t.get("files")) else "read", sub),
                    "not_shared", "This app isn't shared with them: share it first.", 404)
    if inp.op == "set_role":
        # Changer le rôle de qui tient des tableaux PAR L'APP, c'est changer ce qu'il en
        # voit : il faut pouvoir partager chacun de ces tableaux.
        ouverts = [a for a in db.apps.through_app_of(int(row["id"]))
                   if (a["principal_type"], a["principal_id"])
                   == (inp.principal_type, str(inp.principal_id))]
        _require(all(ownership.can_govern(sub, ownership.TYPE_RESSOURCE_DATASTORE,
                                          str(a["ns_id"])) for a in ouverts),
                 "forbidden", "They see tables through this app that you can't share: "
                 "only who can share them changes their role.", 403)
        if inp.role is not None:
            brouillon = db.app_versions.draft(int(row["id"]))
            declares = set(manifest.get("roles") or {}) | set(
                ((brouillon or {}).get("manifest") or {}).get("roles") or {})
            _require(inp.role in declares, "unknown_role",
                     f"This app declares no role “{inp.role}”: add it to `manifest.roles`.")
        _require(db.apps.set_app_role(str(row["id"]), inp.principal_type,
                                      str(inp.principal_id), inp.role),
                 "not_shared", "This app isn't shared with them: share it first, then set "
                 "their role.", 404)
    if inp.op == "set_scope":
        _poser_perimetre(sub, row, inp)
    from .apps_roles import ordre
    roles = manifest.get("roles") or {}
    alias_de = {str(t.get("table")): a for a, t in (manifest.get("tables") or {}).items()}
    par_l_app: dict[tuple, list] = {}
    for a in db.apps.through_app_of(int(row["id"])):
        par_l_app.setdefault((a["principal_type"], a["principal_id"]), []).append(
            {"table": alias_de.get(str(a["ns_id"]), str(a["ns_id"])),
             "permission": a["permission"]})

    def _partage(g: dict) -> dict:
        qui = (g["principal_type"], g["principal_id"])
        return {"principal_type": qui[0], "principal_id": qui[1],
                "share_role": g["role"], "app_role": g["app_role"],
                "scope": perimetre_servi(manifest, g.get("app_scope")),
                "expires_at": g["expires_at"], "through_app": par_l_app.get(qui, [])}
    return {**({"skipped": skipped} if skipped is not None else {}),
            # Pour l'écran de partage : ce que chaque rôle borne par lignes (`rows`, par
            # nom de tableau : `$share` = la valeur à poser sur le partage, `$email` =
            # l'adresse vérifiée) et ses sections ; les numéros des tableaux nommés.
            "roles": [{"key": k, "label": roles[k].get("label") or k,
                       "rows": roles[k].get("rows") or None,
                       "sections": roles[k].get("sections")} for k in ordre(manifest)],
            "tables": {a: str(t.get("table")) for a, t in (manifest.get("tables") or {}).items()},
            "default_role": manifest.get("default_role"),
            "grants": [_partage(g) for g in db.apps.app_role_grants(str(row["id"]))],
            "expired_grants": [_partage(g)
                               for g in db.apps.expired_app_grants(str(row["id"]))]}


def _poser_perimetre(sub: str, row: dict, inp: AppInput) -> None:
    """`op=set_scope` : le PÉRIMÈTRE DE LIGNES d'un partage (`resource_grants.app_scope`,
    `docs/apps.md` § Périmètre de lignes) — `{tableau: {champ: valeur}}`, rangé par
    NUMÉRO de tableau. Le poser, c'est choisir quelles lignes d'un tableau ce lecteur
    voit ; le retirer ou le changer, c'est lui en ouvrir d'autres : il faut pouvoir
    PARTAGER chaque tableau du périmètre posé ET de celui qu'il remplace. Chaque champ
    est une colonne déclarée d'un type qu'une égalité compare ; chaque valeur un
    scalaire non vide (une égalité sur le vide verrait les lignes de personne)."""
    from ..datastore.core import make_store
    from .apps_roles import TYPES_DE_PERIMETRE, _valeur_de_perimetre

    brouillon = db.app_versions.draft(int(row["id"]))
    declares = {**(((brouillon or {}).get("manifest") or {}).get("tables") or {}),
                **((row.get("manifest") or {}).get("tables") or {})}
    numeros = {str(t.get("table")) for t in declares.values() if isinstance(t, dict)}
    raw = inp.scope or {}
    _require(isinstance(raw, dict), "invalid_scope", "`scope` maps a table to {field: value}.")
    neuf: dict[str, dict] = {}
    problemes: list[str] = []
    for nom, champs in raw.items():
        t = declares.get(nom)
        ns = str(t.get("table")) if isinstance(t, dict) else (nom if nom in numeros else None)
        if ns is None or not ns.isdigit():
            problemes.append(f"{nom}: this app declares no such table.")
            continue
        if not isinstance(champs, dict) or not champs:
            problemes.append(f"{nom}: a scope maps a field to a value.")
            continue
        _require(ownership.can_govern(sub, ownership.TYPE_RESSOURCE_DATASTORE, ns), "forbidden",
                 "Only who can share these tables chooses which of their rows someone "
                 "sees.", 403)
        schema = make_store(sub).get_schema(ns) or {}
        types = {f.get("key"): f.get("type") for f in schema.get("fields") or []
                 if isinstance(f, dict)}
        for champ, v in champs.items():
            if champ not in types:
                problemes.append(f"{nom}.{champ}: the table declares no such field.")
            elif types[champ] not in TYPES_DE_PERIMETRE:
                problemes.append(f"{nom}.{champ}: a scope can't use a {types[champ]} column.")
            elif not _valeur_de_perimetre(v):
                problemes.append(f"{nom}.{champ}: the value must be a non-empty text, "
                                 "number or boolean.")
        neuf.setdefault(ns, {}).update(champs)
    _require(not problemes, "invalid_scope", "; ".join(problemes))
    ancien = next((g.get("app_scope") or {} for g in db.apps.app_role_grants(str(row["id"]))
                   if (g["principal_type"], g["principal_id"])
                   == (inp.principal_type, str(inp.principal_id))), None)
    _require(ancien is not None, "not_shared",
             "This app isn't shared with them: share it first, then set their scope.", 404)
    touches = set(neuf) | set(ancien)
    _require(all(ownership.can_govern(sub, ownership.TYPE_RESSOURCE_DATASTORE, ns)
                 for ns in touches), "forbidden",
             "Only who can share these tables chooses which of their rows someone sees.", 403)
    juger_un_perimetre(row, "op=set_scope", (inp.principal_type, str(inp.principal_id)),
                       ancien, neuf)
    _require(db.apps.set_app_scope(str(row["id"]), inp.principal_type, str(inp.principal_id),
                                   neuf or None),
             "not_shared", "This app isn't shared with them: share it first.", 404)


# ── Une app en plusieurs fichiers (`apps_arbre.py`, `docs/apps.md`) ─────────────────

def _base(row: dict, draft: Optional[bool] = None) -> dict:
    """Ce qu'une écriture remplace — le brouillon d'une app à brouillon s'il y en a un,
    sinon l'état vivant dont il naîtra (`V.base_du_patch`) — avec son arbre :
    `{html, manifest, rev, tree_id, draft}`. `draft=False` : l'état vivant."""
    if row.get("drafts_enabled") and draft is not False:
        courant = db.app_versions.draft(row["id"])
        if courant is not None:
            return {"html": courant["html"], "manifest": courant["manifest"],
                    "rev": courant["rev"], "tree_id": courant.get("tree_id"), "draft": True}
        return {"html": row.get("html") or "", "manifest": row.get("manifest") or {},
                "rev": row["rev"], "tree_id": row.get("tree_id"), "draft": True}
    return {"html": row.get("html") or "", "manifest": row.get("manifest") or {},
            "rev": row["rev"], "tree_id": row.get("tree_id"), "draft": False}


def _fichiers(base: dict) -> Optional[list[tuple[str, str]]]:
    return db.app_arbres.fichiers(base["tree_id"]) if base["tree_id"] else None


def _refus_d_arbre(e: apps_arbre.ArbreRefuse) -> AuthzDenied:
    return AuthzDenied(404 if e.code == "unknown_file" else 400, e.code, str(e))


def _ecrire_l_arbre(ctx: ResolvedCtx, row: dict, base: dict, expected_rev: Optional[str],
                    html: str, fichiers: Optional[list[tuple[str, str]]]) -> dict:
    """L'écriture de tout geste sur les fichiers : le chemin d'un `patch`, à l'identique
    (lecture du HTML et du manifeste, auteur, brouillon, `expected_rev` du texte LU,
    suspension du prêt, auteur prévenu) — avec l'arbre dont `html` est l'assemblage
    (`None` = un seul fichier)."""
    if base["draft"]:
        extra = _avertir(base["manifest"], html, row=row, geste="this file write")
        out = V.ecrire(ctx, row, expected_rev=expected_rev or base["rev"], html=html,
                       fichiers=fichiers, auteur_ou_refus=_devenir_auteur_ou_refus)
        return {"rev": out["rev"], "target": "draft", **extra}
    a = _devenir_auteur_ou_refus(ctx, row)
    extra = _avertir(row.get("manifest"), html, row=row, geste="this file write")
    changed = _update(ctx.sub, row, expected_rev or row["rev"], auteur=a, html=html,
                      fichiers=fichiers)
    return {"rev": changed["rev"], "target": "live", **_avec(extra, _avertir_pret(row, changed))}


def _patcher_l_arbre(ctx: ResolvedCtx, row: dict, inp: AppInput) -> dict:
    """`op=patch` sur une app en plusieurs fichiers, ou avec `path` : dans CE fichier,
    ou sans `path` sur le HTML assemblé, chaque occurrence rendue à son fichier."""
    base = _base(row)
    fichiers = _fichiers(base)
    _require(fichiers is not None, "single_file_app",
             "This app is a single file: leave `path` out (or cut it into files with "
             "op=split).")
    try:
        if inp.path is not None:
            fichiers, n = apps_arbre.patcher_fichier(fichiers, inp.path, inp.edits,
                                                     max_html=MAX_HTML)
        else:
            fichiers, n = apps_arbre.patcher_assemble(fichiers, inp.edits, max_html=MAX_HTML)
    except RemplacementRefuse as e:
        raise AuthzDenied(400, "invalid_edits", str(e)) from None
    except apps_arbre.ArbreRefuse as e:
        raise _refus_d_arbre(e) from None
    out = _ecrire_l_arbre(ctx, row, base, inp.expected_rev, apps_arbre.assembler(fichiers),
                          fichiers)
    return {**out, "replaced": n}


def _arbre(ctx: ResolvedCtx, row: dict, inp: AppInput) -> dict:
    """`op=files` et les gestes sur les fichiers d'une app : `split` (un seul fichier →
    plusieurs, à l'octet près), `join` (l'inverse), `put_source`, `delete_source`,
    `move_source`. Éditeurs seuls (`_app_or_404` en écriture) : un fichier porte ce que
    les sections retirent à un lecteur. Chaque geste écrit le texte qu'un `patch`
    écrirait (le brouillon s'il y en a un), contre son `rev`."""
    base = _base(row, inp.draft if inp.op == "files" else None)
    fichiers = _fichiers(base)
    if inp.op == "files":
        out: dict = {"files": apps_arbre.resume(fichiers) if fichiers else None,
                     "rev": base["rev"], "target": "draft" if base["draft"] else "live"}
        if fichiers is None:
            out["warnings"] = ["This app is a single file. op=split cuts it into files."]
        return out
    try:
        if inp.op == "split":
            _require(fichiers is None, "already_multifile",
                     "This app is already in several files (op=files lists them).", 409)
            parts = inp.parts if inp.parts is not None else apps_arbre.decoupe_auto(base["html"])
            neufs: Optional[list] = apps_arbre.decouper(base["html"], parts, max_html=MAX_HTML)
        else:
            _require(fichiers is not None, "single_file_app",
                     "This app is a single file: cut it into files first (op=split).")
            if inp.op == "join":
                neufs = None
            elif inp.op == "put_source":
                neufs, _ = apps_arbre.poser(fichiers, inp.path, inp.content, after=inp.after,
                                            before=inp.before, max_html=MAX_HTML)
            elif inp.op == "delete_source":
                neufs = apps_arbre.retirer(fichiers, apps_arbre.valider_chemin(inp.path),
                                           max_html=MAX_HTML)
            else:
                neufs = apps_arbre.deplacer(fichiers, apps_arbre.valider_chemin(inp.path),
                                            new_path=inp.new_path, after=inp.after,
                                            before=inp.before, max_html=MAX_HTML)
    except apps_arbre.ArbreRefuse as e:
        if inp.op == "split" and inp.parts is None and e.code == "file_too_large":
            raise AuthzDenied(400, e.code, str(e) + " Give `parts` to cut that block where "
                              "you choose (op=source shows its lines).") from None
        raise _refus_d_arbre(e) from None
    html = apps_arbre.assembler(neufs) if neufs is not None else base["html"]
    out = _ecrire_l_arbre(ctx, row, base, inp.expected_rev, html, neufs)
    return {**out, "files": apps_arbre.resume(neufs) if neufs is not None else None}


def _thumb_of(inp: AppInput) -> Any:
    if inp.clear_thumbnail:
        return None
    return _thumbnail(inp.thumbnail) if inp.thumbnail is not None else ...


def _base_brouillon(row: dict) -> dict:
    """Ce qu'une écriture au brouillon remplace : le brouillon en cours (son manifeste,
    son auteur), sinon l'état vivant dont il naîtra."""
    courant = db.app_versions.draft(row["id"])
    if courant is None:
        return row
    return {**row, "manifest": courant["manifest"], "updated_by": courant["by"]}


def _update_brouillon(ctx: ResolvedCtx, row: dict, inp: AppInput,
                      manifest: Optional[dict], auteur_du_manifeste: Optional[str]) -> dict:
    """`update` d'une app à brouillon : le manifeste et le HTML vont au brouillon ; le
    titre et la vignette — la carte, que les lecteurs voient dans la liste — en direct,
    s'ils sont donnés aussi. `expected_rev` nomme le brouillon (ou, sans lui, l'état
    vivant dont il naît)."""
    courant = db.app_versions.draft(row["id"])
    base_manifest = courant["manifest"] if courant else row["manifest"]
    base_html = courant["html"] if courant else row["html"]
    extra = _avertir(manifest if manifest is not None else base_manifest,
                     inp.html if inp.html is not None else base_html, row=row,
                     geste="op=update (draft)")
    # La carte se juge AVANT d'écrire quoi que ce soit : une vignette refusée ou un
    # auteur qui casserait l'app publiée ne laisse pas un brouillon écrit à moitié.
    thumb = _thumb_of(inp)
    carte = inp.title is not None or thumb is not ...
    a_carte = _devenir_auteur_ou_refus(ctx, row) if carte else None
    V.ecrire(ctx, row, expected_rev=inp.expected_rev, manifest=manifest, html=inp.html,
             auteur_ou_refus=_devenir_auteur_ou_refus, auteur=auteur_du_manifeste,
             html_entier=inp.html is not None)
    if carte:
        avant = row
        row = _update(ctx.sub, row, None, auteur=a_carte,
                      title=inp.title.strip() if inp.title else None, thumbnail=thumb)
        extra = _avec(extra, _avertir_pret(avant, row))
    return {"app": _view(ctx.sub, row), "target": "draft",
            "draft": V.resume(db.app_versions.draft(row["id"])), **extra}


def _update(sub: str, row: dict, expected_rev: Optional[str], *,
            auteur: Optional[str] = None, **fields) -> dict:
    """Écrit l'état vivant : `auteur` (défaut : `sub`) en devient l'auteur, `sub` l'a écrit.
    L'auteur est prévenu quand une autre personne écrit (`apps_auteur_prevenu`)."""
    try:
        out = db.apps.update(row["id"], by=auteur or sub, edited_by=sub,
                             expected_rev=expected_rev,
                             **({"approuve": False} if porteur_de_jeton() else {}),
                             **fields)
    except db.apps.AppConflict as e:
        raise AuthzDenied(409, "conflict",
                          f"This app changed since you read it (now at rev {e.current_rev}): "
                          "read it again before writing.") from None
    _require(out is not None, "unknown_app", f"App {row['id']} doesn't exist.", 404)
    _prevenir_l_auteur(row, out)
    return out


def _prevenir_l_auteur(avant: dict, apres: dict) -> None:
    """Le courriel à l'auteur (`apps_auteur_prevenu`) part une fois le verrou de l'app
    rendu (`apps_verrou.apres`) : il n'a pas à faire attendre les autres gestes."""
    from . import apps_verrou
    apps_verrou.apres(lambda: apps_auteur_prevenu.prevenir(avant, apres))


# ── Liens vers l'extérieur : un choix d'instance ──────────────────────────────
#
# L'hôte qui affiche une app peut ouvrir, après l'accord du lecteur, un site hors de
# l'app (`oto.open(url)`, ou un `<a href="https://…">` que le pont lui remet : message
# `open-link`, `docs/apps.md` §Liens vers l'extérieur). Tous les hôtes ne le font pas :
# sur un hôte qui ne gère pas `open-link`, `oto.open` n'existe pas, et un agent qui
# suivrait la description écrirait un appel qui lève. L'instance le DÉCLARE donc,
# explicitement, et la description d'`oto_apps` ne nomme `open(url)` que dans ce cas.
# Ce n'est pas un repli : c'est ce que sait faire l'hôte de CETTE instance. Lu au
# chargement du module (la description d'un outil est figée au démarrage) ; une valeur
# illisible lève, l'instance refuse de démarrer.
ENV_LIENS_EXTERIEURS = "OTO_APPS_LIENS_EXTERIEURS"


def liens_exterieurs() -> bool:
    """L'hôte des apps de cette instance ouvre-t-il un lien vers l'extérieur ?"""
    return interrupteurs.oui_non(ENV_LIENS_EXTERIEURS,
                                 os.environ.get(ENV_LIENS_EXTERIEURS))


# `runRecipe` : décrit seulement sur une instance qui ouvre les recettes à au moins une
# organisation (`apps_recettes_ouvertes`).
_PONT_RECETTES = (
    "runRecipe(recipe, params) → "
    "{jobId} (manifest `recipes: {name: {slug, version?, params: [names], "
    "table?}}`: a published org recipe, version pinned when the app is saved, which "
    "an org admin published — a member's version runs for that member only — "
    "run as the viewer with no model; an instance setting: op=validate warns where it is "
    "closed) / job(jobId) → for a recipe, `result` "
    "{outcome, ok, result, error, counts} once done / runs(agent) / "
)
_PONT_SANS_RECETTES = "job(jobId) / runs(agent) / "

_PONT_LIENS_EXTERIEURS = (
    " (or a link <a href=\"#/route\">) / open(url): a site outside the app, from a "
    "click handler — or just a plain <a href=\"https://…\">, preferred. The viewer is shown the whole address and it "
    "opens in a new tab once they confirm (a target on the link is ignored); http(s) "
    "only — a mailto: or other non-http(s), non-# link closes the app; no user part "
    "(https://a@b/); only right after a viewer's click or key, never on load or a "
    "timer. Never window.open or location.href (they do nothing in the sandbox); keep "
    "addresses readable, no data packed in the query.")


_REGLES_DU_STANDARD = (
    "once an app is reachable by people who write through it without editing it (a Use "
    "share, live or pending, act_as lending, the org's default Use sharing at creation; "
    "View shares can't write), its manifest must have (1) `roles` for any write (set / "
    "add / remove / files); (2) a read-only `default_role`, or one that writes only rows "
    "scoped to the viewer (`rows` {field: \"$email\" | \"$share\"}); (3) tables that "
    "grant access (roles, user_roles, permissions…, or roles / access / admins / grants / "
    "capabilities, alone or prefixed, whose columns name a person: email, user_id, "
    "owner…) and fields that do (is_admin, "
    "permissions…; role only on an account / profile / member table) written only by an "
    "admin role (named admin / owner, not the default role), and a column that scopes "
    "rows of a table (a role's `rows` under any alias of that table, or a share's "
    "op=set_scope) never written by a non-admin role it doesn't scope.")


def _standard_decrit(exige: bool) -> str:
    """Le paragraphe du standard de sécurité dans la description d'`oto_apps`, selon
    que l'instance l'exige (`standard_exige`)."""
    if exige:
        return ("SECURITY STANDARD (a prerequisite, refused otherwise): " + _REGLES_DU_STANDARD
                + " Every write, publish, share, act_as or role change of such an app needs "
                "it: otherwise 400 app_security_standard listing each violation (rule, "
                "table, op, role) and its exact fix; validate returns them "
                "(`security_violations`). Write roles from the start: a private app's "
                "violations come first in `warnings`. Existing apps keep serving, but any "
                "write that leaves them outside the standard is refused, and one that fixes "
                "them is accepted.")
    return ("SECURITY STANDARD (warned, not refused, on this instance): " + _REGLES_DU_STANDARD
            + " Its violations come first in `warnings` of every write; validate returns "
            "each one and its exact fix (`security_violations`). Write roles from the "
            "start: an instance that enforces the standard refuses writes, shares, act_as "
            "and role changes of an exposed app outside it (400 app_security_standard).")


def description_app(liens: bool, standard: bool, recettes: bool) -> str:
    """La description servie d'`oto_apps` ; `liens` = l'instance déclare que son hôte
    ouvre un lien vers l'extérieur (`liens_exterieurs`), `standard` = elle exige le
    standard de sécurité des apps (`standard_exige`), `recettes` = elle ouvre
    `runRecipe` à au moins une organisation (`apps_recettes_ouvertes.quelque_part`)."""
    lances = "upload, runAgent and runRecipe" if recettes else "upload and runAgent"
    return (
            "Apps: screens people build on the platform — dashboards, review queues. "
            "Before building or changing one, read the guide: oto_guide op=read "
            "slug=build-apps. "
            "An app is a manifest (the tables, fields and agents it touches) plus HTML "
            "that runs sandboxed and talks to the platform through its `window` "
            "bridge. Not a memory page. An app has its OWN owner and shares, like a "
            "table: a new one belongs to you, in your active organization, private "
            "unless the org shares new apps by default; share or transfer it with "
            "oto_resource (resource_type=app). Projects only FILE apps (shown on the "
            "project page), they give no access.\n"
            "op=list (no project: your active org's apps; `project_ids`: those filed "
            "there; cards, no HTML) / get (`app_id`; with manifest, HTML and `rev`) / "
            "create (`title`, `manifest`, `html`, optional `thumbnail`, optional "
            "`project_id` to file it) / read_file (`app_id`, `file_id`: a file a person "
            "dropped in the app, for the run they started — PDF text, a sheet as CSV, "
            "text inline, plus a signed link to the original) / put_file (`app_id`, `name`, "
            "`content` or `content_base64`, `media_type`: hand a RESULT file back to the "
            "app, for the person whose run this is — they get it with oto.files() / "
            "oto.download; PDF, Word, Excel, text, CSV, JSON, 20 MB) / update (`app_id`, any of those; pass "
            "`expected_rev` from get → 409 if it changed) / patch (`app_id`, `edits`: "
            "exact find → replace in the HTML, each `find` unique, all or nothing; "
            "returns `rev`, `replaced` and `warnings`, never the HTML — prefer it to "
            "update for any change smaller than the whole page) / source (`app_id`: the "
            "HTML in pieces, to change a large app WITHOUT op=get — alone: its outline, "
            "each style, script, function, section and id with its line range and size; "
            "`search` (plain text, any case) → the matching lines, numbered, `context` "
            "lines around, and `exact` = how often that text matches as a `find`; `lines` "
            "[first, last] → those lines, numbered like cat -n (leave the number and tab "
            "out of a `find`); 40,000 characters a reply; with the `rev` and `target` a "
            "patch writes to — on an app with drafts, its draft, or the live text a draft "
            "starts from) / archive / unarchive / "
            "revisions (each with `published_at` and `note` when it was a published "
            "version) / revision (`revision_id`: one version in full, to read or compare "
            "before restoring; editors) / restore (`revision_id`, optional `note`; "
            "`to_draft: true` puts it in the draft instead of making it live) / file / "
            "unfile (`app_id`, `project_id`) / validate (`manifest`, and `app_id` for an "
            "existing app, optional `html`: the problems a create would refuse, nothing "
            "written).\n"
            "Roles: the manifest may declare `roles` {name: {label, tables?: {table: true | "
            "{fields?, set?, add?}}, rows?: {table: {field: \"$email\" | \"$share\"}}, "
            "agents?: [names], recipes?: [names], files?, sections?: [names]}} and a "
            "required `default_role`; each role only NARROWS the manifest (a key it omits "
            "keeps the manifest's; a recipe that writes outside the app, or whose table the "
            "role doesn't write, or writes only in its `rows`, must be named in its `recipes`). A viewer who can't edit the app gets the role set on "
            "their share (op=set_role `app_id`, `principal_type`, `principal_id`, `role`; "
            "op=roles lists roles and active shares (`grants`), and apart, in `expired_grants`, "
            "the expired ones, which give nothing; managers only), else `default_role` — enforced "
            "on every app call; op=get returns the role's narrowed manifest and `access` {role, "
            "sections}. Sections: mark markup with `data-oto-section=\"name\"` (several "
            "names, space-separated: shown if the role opens any); op=get REMOVES every "
            "marked element (with its content and inner scripts) whose sections the viewer's "
            "role doesn't open — it never reaches them. Only marked markup is protected: data "
            "in an unmarked <script> or built by JS still ships to everyone, so keep "
            "section-only content inside marked elements. While a role declares `sections` (unless "
            "`strict_sections: false`), every <script>, <style> and on… handler MUST be marked "
            "— with a section, or `data-oto-section=\"*\"` for code every role gets — or the "
            "write is refused (sections_not_classified). A role with `rows` can't add or set "
            "its table's unique key. To let someone use the app WITHOUT any "
            "access to its tables elsewhere: op=grant_through_app (`app_id`, "
            "`principal_type`, `principal_id`, optional `tables`; you must be able to share "
            "each table) — they then read and write those tables only inside this app, as "
            "their role allows; op=revoke_through_app removes it. `rows` keeps a viewer to "
            "rows matching their verified email or their share's value (op=set_scope, "
            "same principal, `scope` {table: {field: value}}, which also limits alone; "
            "share each table); unresolved = no rows. "
            "op=reads (`app_id`, "
            "optional `tables`, `days` ≤ 180, default 30): who read what through the app, "
            "per day — counts of row reads, aggregates and rows served, and whether "
            "through their own access, the app's, the lent one, or an agent run "
            "(managers; a table's "
            "manager sees that table only, also without `app_id` given `tables` by "
            "number).\n"
            "Drafts: an app with `drafts_enabled` (op=set_drafts `enabled`) keeps its "
            "viewers on the PUBLISHED version — update and patch write its manifest and "
            "HTML to a DRAFT (`target: \"draft\"` in the reply; title and thumbnail stay "
            "live). op=get answers the published app, plus `draft` {rev} for editors; "
            "read the draft with op=get `draft: true` and write against ITS rev "
            "(409 draft_exists if you pass the published rev while a draft exists). "
            "op=publish (`expected_rev` = the draft's rev, optional `note`) makes the draft "
            "live for everyone and you its author (unless you can't reach its tables: "
            "then its author stays); op=delete_draft drops it.\n"
            "Several files: a large app can be an ORDERED list of text files that the "
            "server joins end to end, byte for byte, into the HTML it serves — no template, "
            "no include tag: each file is a slice of that HTML (a .js file may hold the "
            "middle of a <script> the file before it opens; the extension is a hint). "
            "op=split (`app_id`, optional `parts` [{path, from_line}]) cuts a single-file "
            "app without changing a byte; op=join makes it one file again; op=files lists "
            "them in order, each with the line of the assembled HTML where it starts. "
            "source and patch take `path` to work in one file; without `path` they work on "
            "the assembled HTML as before (a patch `find` running across two files is "
            "refused). op=put_source (`path`, `content`; a new file goes `after` / "
            "`before` another, else last) / delete_source (`path`) / move_source (`path`, "
            "`new_path` and/or `after` / `before`). All take `expected_rev` and write to "
            "the draft when drafts are on; editors only. At most "
            f"{apps_arbre.MAX_FICHIER:,} characters a file, {apps_arbre.MAX_FICHIERS} "
            "files, and the assembled HTML stays under the app's limit. op=update `html` "
            "is refused on such an app.\n"
            "Lending: an open app reads with its viewer's OWN access — someone it's shared "
            "with who can't read its tables gets an error. Sharing it (oto_resource) lends "
            "yours, unless someone already does or it was turned off. "
            "op=act_as (`app_id`, `enabled`, "
            "and `expected_rev` from get to lend) "
            "makes it show what it declares with YOUR access to anyone it's shared with: "
            "tables declared with a `fields` list that you could share yourself, writes "
            "bounded by the manifest, never agents (a run stays the viewer's). It lends for "
            "the version you approved — anyone else changing the app suspends it until you "
            "lend again (so does your own write under an API token when it opens more) — and "
            "only where the org allows it (oto_org_settings domain=apps_act_as). People "
            "outside the org who got the app without its data stay without, unless "
            "`lend_to_all`; 409 already_lent while someone else's lending stands; "
            "enabled=false also stops later shares from lending. op=get shows editors "
            "`acts_as` and `data`: tables lent, hidden and why, `can_fix`.\n"
            "create, update, patch, restore, publish and validate also return `warnings`: "
            "oto.rows / oto.aggregate calls that sort, filter, group or measure on a "
            "field the manifest doesn't declare (`_created_at` / `_updated_at` are "
            "always sortable and filterable), oto.set / update / add / upsert calls that "
            "write a field its `set` / `add` doesn't declare or a value `set` doesn't "
            "allow — the open app would refuse them, so fix them first — and a page off "
            "its organization's brand (org guide `brand`). They also name each inline "
            "<script> with a JavaScript syntax error, by line: the browser would run none "
            "of it.\n"
            + _standard_decrit(standard) + " Every declared "
            "table and agent must be within YOUR reach and in the app's organization: "
            "otherwise 400 invalid_manifest, each problem listed. An editor who can't "
            "reach an existing app's tables can still change its HTML, title, thumbnail "
            "and layout (and publish or restore) as long as the declared tables and "
            "agents stay exactly the same: its author, whose rights bound every viewer, "
            "stays who it was.\n"
            "In the HTML, `window.oto`: rows(table, {filter, orderBy, limit}) — filter "
            "{field: value | {op: value, op2: value}} or a list of them with "
            "{any: [filter, …]} OR groups; orderBy a field or a list of keys "
            "(\"field\", \"-field\") — / "
            "aggregate(table, {groupBy, metrics, filter}) / set(table, rowId, field, value) / "
            "update(table, rowId, {field: value}) (each field in `set`; `set` may declare "
            "\"number\", \"boolean\", \"date\" for typed values) / "
            "add(table, values) / upsert(table, values) (add or update the row of the "
            "table's unique key; key in `add`, other fields in `add` and `set`) / "
            "remove(table, rowId) (table declared `remove: true`) / "
            "upload(file) → {id, name, mediaType, size} (manifest "
            "`files: true`; PDF, Word, Excel, text, CSV, JSON; 20 MB a file, 1 GB per "
            "viewer per app, kept 30 days) / files() → each with origin upload or agent / "
            "download(fileId) (opens the viewer's own file) / "
            "files ON A ROW (a table declared `files: true`, kept as long as the row, "
            "seen by whoever sees the row): upload(file, {table, rowId}) / "
            "files({table, rowId}) → each with mine / download(fileId, {table, rowId}) / "
            "deleteFile(fileId, {table, rowId}) (a role that changes nothing in the table reads "
            "them only, unless it says `files: true`; `files: false` hides them) / "
            "runAgent(agent, {input, files: [ids]}) → {jobId} — the run gets each file's "
            "text and reads it in full with op=read_file / "
            + (_PONT_RECETTES if recettes else _PONT_SANS_RECETTES) +
            "me() → {id, email, name, role} of the viewer only (manifest `me: true`) / "
            "go(route)"
            + (_PONT_LIENS_EXTERIEURS if liens else ".") + " "
            "A click in the app is the viewer's approval: set, update, add, upsert, "
            f"remove, deleteFile, {lances} must come from a click, key or file drop in the "
            "app (on load or on a timer they are refused) — the server still judges each "
            "one and refuses what the viewer can't do. set, update, add and upsert then go "
            "ahead at once, without a host dialog unless the server asks for one; remove "
            "and deleteFile always show the HOST screen's dialog (outside the app, with what it does: a "
            "removal is final), even after a click; " + lances + " show it when the "
            "host can't count the click as the viewer's; and the host asks for any gesture "
            "when the app's live version was written by someone other than its author"
            + (", or for a recipe that uses more than the app's table. " if recettes else ". ") +
            "Cancelled there, the gesture rejects. Ask for one gesture at a time, from a click. One run of "
            "an agent waits at a time (`run_already_queued`): collect files, then one "
            "runAgent with files: [...]."
    )


CAPABILITIES += [
    Capability(
        key="me.app", handler=_app, Input=AppInput, Output=AppOut, authz=SUB_ONLY,
        description=description_app(liens_exterieurs(), standard_exige(),
                                    apps_recettes_ouvertes.quelque_part()),
        mcp="oto_apps",
        rest=RestBinding("POST", "/api/me/apps", allow_api_token=False),
    ),
]


# ── Le kind `app` d'`ownership` : propriétaire, partages, org de rangement ──────

def _proprietaire(rid: str) -> Optional[tuple[str, str]]:
    row = db.apps.owner(int(rid))
    if row is None or not row.get("owner_type") or row.get("owner_id") is None:
        return None
    return (row["owner_type"], str(row["owner_id"]))


def _org_de_rangement(rid: str) -> Optional[int]:
    row = db.apps.owner(int(rid))
    return org_de_l_app(row) if row else None


def _reparenter(rid: str, new_type: str, new_id: str) -> None:
    """Donner l'app à une PERSONNE la range dans une org où elle est : celle où l'app
    vivait si elle en est membre (ses tableaux et ses agents y restent lisibles), sinon
    sa maison (son org active) — la règle des projets (`ownership._project_context_org`). Sans elle,
    l'app resterait dans une org que son nouveau propriétaire ne voit pas."""
    from .. import org_store, roles

    ctx = None
    if new_type == "user":
        avant = org_de_l_app(db.apps.owner(int(rid)) or {})
        ctx = (avant if avant is not None and roles.is_org_member(new_id, int(avant))
               else org_store.ensure_home_org(new_id))
    db.apps.reparent(int(rid), new_type, new_id, context_org_id=ctx)


ownership.register_kind(APP_RTYPE, ownership.ResourceKind(
    owner_getter=_proprietaire,
    reparent=_reparenter,
    context_org=_org_de_rangement,
))
