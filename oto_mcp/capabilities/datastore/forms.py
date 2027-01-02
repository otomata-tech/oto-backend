"""Capacité « formulaires publics d'un tableau » : `data_form` (MCP) et
`POST /api/me/forms` (REST) — `docs/datastore.md` §Formulaires publics.

Un formulaire ouvre UN tableau de l'org aux réponses de personnes SANS compte, par un
lien. La réception (`api/formulaires.py` → `datastore/reception_formulaire.py`) n'écrit
que les colonnes que le formulaire nomme ; ici se décide QUI peut ouvrir cette porte, et
sur quoi.

**Instance.** Rien de ceci n'est monté sans `OTO_PUBLIC_FORMS`
(`datastore/formulaires_ouverts.py`) : ni l'outil, ni la route ; `/f/{token}` répond 404.

**Qui.** Ouvrir un tableau à des écritures anonymes est un geste de GOUVERNANCE, pas
d'écriture : `ownership.can_govern` sur le tableau (propriétaire, gérant, escalade).
Et OUVRIR ou élargir la porte (`create`, `update`, `publish`, `reopen`, `link`) demande en
plus d'être ADMIN de l'org : des inconnus écrivent sous son nom. Lire, lister, fermer,
jeter un brouillon et révoquer un lien restent à qui gouverne le tableau.
Chaque op sur un formulaire existant le rejuge — pas de formulaire « à soi » qui
survivrait à un retrait de droit. **Sur quoi.** Un tableau de l'ORG de l'appel
seulement (pas un tableau personnel ni d'équipe) : la réception écrit sous l'autorité de
l'org (`make_org_store`), sans personne derrière.

**La page.** Aucun gabarit : `page` est le HTML LIBRE de l'auteur (mise en page,
étapes, conditions, validation, CSS/JS), servi dans un cadre isolé avec un seul pont,
`oto.submit(values)` / `oto.load()`. `fields` est la LISTE BLANCHE de la réception —
ce que la page peut envoyer — et le serveur rejuge tout ce qu'elle envoie. Un formulaire
sans page n'existe pas.

**Brouillon → publication** (comme une app, `docs/apps.md` §Brouillon et publication) :
`create` et `update page=` écrivent le BROUILLON (`draft_rev`, qui ne recule jamais) ;
`op=publish expected_rev=<draft_rev>` le promeut en page EN LIGNE (`page_rev`,
`published_at`, `note`) ; `op=delete_draft` le jette. `/f/{jeton}` ne sert que la page
publiée : un formulaire jamais publié n'est pas en ligne (ni page, ni réception). Le
brouillon ne porte que la page : `fields`, `hidden`, `prefill`, titre et plafond
valent dès leur écriture. Toujours actif (pas d'interrupteur), pas d'historique des
versions.

**Les liens.** Le lien PUBLIC (`row_id` absent) crée une ligne par réponse ; il naît avec
le formulaire et se relit (`op=get`), 30 jours par défaut, sauf sur un tableau fermé aux
lignes neuves (`new_rows: "reject"`). Le lien d'UNE LIGNE (`op=link row_id=…`) ne remplit qu'elle —
un questionnaire par dossier — à usage unique par défaut, 30 jours ; il n'est montré
qu'UNE fois (rangé par empreinte seule).
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from ... import config, db, ownership, roles
from ...datastore import declaration as decl
from ...datastore import formulaires as fm
from ...datastore import formulaires_ouverts
from ...datastore.core import DatastoreNotFound, make_store
from ...db import formulaires as dbf
from ...db import jetons_de_lien
from .._authz import ORG_MEMBER_OPT
from .._types import AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding
from ..registry import CAPABILITIES
from .rows import _adresse

CHEMIN_PUBLIC = "/f/"
JOURS_LIEN_DEFAUT = 30
JOURS_LIEN_MAX = 365


class FormInput(BaseModel):
    op: Literal["create", "list", "get", "update", "publish", "delete_draft", "close",
                "reopen", "link", "revoke_link"]
    org: Optional[int] = None
    datastore: Optional[str] = Field(default=None, description=(
        "create: the table NUMBER the form fills (an org table you govern). list: "
        "optional filter."))
    form: Optional[int] = Field(default=None, description="The form id (all ops but "
                                "create/list).")
    title: Optional[str] = Field(default=None, description=(
        "The browser tab title and the name in lists."))
    page: Optional[str] = Field(default=None, description=(
        "create (required) / update: the FULL HTML of the form page, written by you, saved "
        "as the DRAFT (op=publish puts it online) — any "
        "layout, steps, conditional logic, validation, CSS/JS, public CDNs (cdnjs, "
        "jsdelivr, unpkg, Google Fonts). No template is added. Its only bridge: "
        "`await oto.submit(values)` → `{ok: true}` or throws an Error with `code` and "
        "`fields` {key: reason}; `await oto.load()` → `{title, fields, values}` (`values` "
        "= this row's allowed fields, on a per-row link with `prefill`). No network, no "
        f"other call. At most {fm.MAX_PAGE} characters."))
    fields: Optional[list[Any]] = Field(default=None, description=(
        "The ALLOWLIST of columns the page may send: `[\"key\", …]` or `[{key, "
        "required, min, max, max_length}]`. Declared top-level columns of type text, "
        "number, date, datetime, bool, url, email, phone or enum only (choices = the "
        "column's `options`). Anything else the page sends is refused."))
    hidden: Optional[dict[str, Any]] = Field(default=None, description=(
        "{column: value} written on every answer, never sent to the page (e.g. a source)."))
    prefill: Optional[bool] = Field(default=None, description=(
        "Per-row links: `oto.load()` returns the row's current values of `fields` (never "
        "hidden or other columns). Default false."))
    trigger_id: Optional[int] = Field(default=None, description=(
        "Optional: a webhook agent of the org started on each answer, with {form_id, "
        "datastore, row_id} — never the answers themselves. 0 removes it."))
    daily_cap: Optional[int] = Field(default=None, description=(
        f"Answers accepted per day (default {fm.PLAFOND_DEFAUT}, max {fm.PLAFOND_MAX})."))
    expires_at: Optional[str] = Field(default=None, description=(
        "ISO date-time after which the form closes. Empty string removes it."))
    row_id: Optional[str] = Field(default=None, description=(
        "op=link: the row this link fills (one questionnaire per record). Omitted: the "
        "public link."))
    single_use: Optional[bool] = Field(default=None, description=(
        "op=link: the link works once (default true)."))
    expires_in_days: Optional[int] = Field(default=None, description=(
        f"create / op=link: how long the link works, counted from now (default "
        f"{JOURS_LIEN_DEFAUT}, max {JOURS_LIEN_MAX}). op=link without row_id changes the "
        "public link's, same URL."))
    link_id: Optional[int] = None
    expected_rev: Optional[int] = Field(default=None, description=(
        "op=publish (required): the `draft_rev` you reviewed — refused (409 "
        "draft_conflict) if the draft changed since."))
    note: Optional[str] = Field(default=None, description=(
        "op=publish: optional version note (500 characters)."))


class FormOut(BaseModel):
    form: Optional[dict] = None
    forms: Optional[list[dict]] = None
    link: Optional[dict] = None
    links: Optional[list[dict]] = None
    note: Optional[str] = None


def _iso(v) -> Optional[str]:
    return v.isoformat() if hasattr(v, "isoformat") else v


def _url(jeton: str) -> str:
    return config.public_base_url() + CHEMIN_PUBLIC + jeton


def _date(v: Optional[str]) -> Optional[datetime]:
    if v is None or not str(v).strip():
        return None
    try:
        d = datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
    except ValueError:
        raise AuthzDenied(400, "invalid_date", f"`expires_at` is not an ISO date: {v!r}.")
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _exiger_org(ctx: ResolvedCtx) -> int:
    if ctx.org_id is None:
        raise AuthzDenied(400, "no_active_org", "Forms belong to an org: pick one first.")
    return int(ctx.org_id)


def _gouverner(ctx: ResolvedCtx, ns_id: int) -> None:
    if not ownership.can_govern(ctx.sub, "datastore_namespace", str(ns_id)):
        raise AuthzDenied(403, "forbidden", "Opening a table to public answers is a "
                          "governance act: only who governs this table can do it.")


def _exiger_admin(ctx: ResolvedCtx) -> None:
    """Ouvrir la porte au public : un admin de l'org seulement (le tableau est à elle)."""
    if not roles.is_org_admin(ctx.sub, _exiger_org(ctx)):
        raise AuthzDenied(403, "org_admin_required", "Opening a table to people without an "
                          "account is for an org admin: ask one to do it. Whoever governs "
                          "the table can still read, close the form and revoke its links.")


def _echeance_de_lien(jours: Optional[int]) -> datetime:
    jours = JOURS_LIEN_DEFAUT if jours is None else jours
    if jours < 1 or jours > JOURS_LIEN_MAX:
        raise AuthzDenied(400, "invalid_form", f"`expires_in_days` is 1 to {JOURS_LIEN_MAX}.")
    return datetime.now(timezone.utc) + timedelta(days=jours)


def _tableau_de_l_org(ctx: ResolvedCtx, datastore: Optional[str]) -> dict:
    org_id = _exiger_org(ctx)
    if not datastore:
        raise AuthzDenied(400, "missing_datastore", "`datastore` (the table number) is "
                          "required.")
    adresse, _ = _adresse(datastore)
    try:
        ns_id = make_store(ctx.sub)._resolve(adresse)
    except DatastoreNotFound:
        raise AuthzDenied(404, "datastore_not_found", f"Table {datastore} not found here.")
    ns = db.get_datastore_by_id(ns_id) or {}
    if ns.get("owner_type") != "org" or str(ns.get("owner_id")) != str(org_id):
        raise AuthzDenied(400, "not_an_org_table", "A public form fills a table owned by "
                          "the org itself (not a personal or team table): answers are "
                          "written under the org's authority, with no person behind.")
    _gouverner(ctx, ns_id)
    return ns


def _form(ctx: ResolvedCtx, form_id: Optional[int], *, avec_page: bool = False) -> dict:
    org_id = _exiger_org(ctx)
    f = dbf.lire(int(form_id), avec_page=avec_page) if form_id else None
    if f is None or int(f["org_id"]) != org_id:
        raise AuthzDenied(404, "form_not_found", f"Form {form_id} not found in this org.")
    _gouverner(ctx, int(f["ns_id"]))
    return f


def _verifier_agent(ctx: ResolvedCtx, trigger_id: Optional[int]) -> Optional[int]:
    if not trigger_id:
        return None
    t = db.get_trigger(int(trigger_id), int(ctx.org_id))
    if t is None or t.get("kind") != "webhook":
        raise AuthzDenied(400, "invalid_trigger", f"Agent {trigger_id} is not a webhook "
                          "agent of this org.")
    if t.get("sub") != ctx.sub and not roles.is_org_admin(ctx.sub, int(ctx.org_id)):
        raise AuthzDenied(403, "forbidden", "Only the agent's owner or an org admin can "
                          "wire it to a form.")
    return int(trigger_id)


def _lien_vue(l: dict, jeton: Optional[str] = None) -> dict:
    v = {"id": l["id"], "row_id": l.get("row_id"), "single_use": l.get("single_use"),
         "expires_at": _iso(l.get("expires_at")), "used_at": _iso(l.get("used_at")),
         "submissions": l.get("submissions"), "revoked_at": _iso(l.get("revoked_at"))}
    if jeton is None and l.get("token_enc"):
        jeton = jetons_de_lien.ouvrir(l["token_enc"], jetons_de_lien.aad_formulaire(l["id"]))
    if jeton:
        v["url"] = _url(jeton)
    return v


def _vue(f: dict, *, avec_lien: bool = True) -> dict:
    publie = bool(f.get("published_at"))
    v = {"id": f["id"], "datastore": f["ns_id"], "title": f["title"],
         "published": publie, "live": publie and f.get("closed_at") is None,
         "page_rev": f.get("page_rev") or None, "published_at": _iso(f.get("published_at")),
         "version_note": f.get("version_note"),
         "draft_rev": f.get("draft_rev") if f.get("has_draft") else None,
         "fields": f.get("fields"), "hidden": f.get("hidden"),
         "prefill": bool(f.get("prefill")), "trigger_id": f.get("trigger_id"),
         "daily_cap": f.get("daily_cap"), "expires_at": _iso(f.get("expires_at")),
         "closed": f.get("closed_at") is not None, "created_by": f.get("created_by"),
         "created_at": _iso(f.get("created_at"))}
    if "page" in f:
        v["page"] = f["page"]
        v["draft_page"] = f.get("draft_page")
    if avec_lien:
        pub = dbf.lien_public(int(f["id"]))
        v["public_url"] = _lien_vue(pub).get("url") if pub else None
        v["public_url_expires_at"] = _iso(pub.get("expires_at")) if pub else None
    return v


def _nouveau_lien(form_id: int, sub: str, *, row_id: Optional[str], single_use: bool,
                  expires_at) -> tuple[dict, str]:
    jeton = secrets.token_urlsafe(24)
    l = dbf.creer_lien(form_id=form_id, row_id=row_id,
                       token_hash=jetons_de_lien.empreinte(jeton), single_use=single_use,
                       expires_at=expires_at, created_by=sub)
    if row_id is None:
        dbf.sceller_lien(int(l["id"]), jetons_de_lien.sceller(
            jeton, jetons_de_lien.aad_formulaire(int(l["id"]))))
    return l, jeton


def _definir(ns: dict, inp: FormInput, base: Optional[dict] = None) -> tuple[list, dict]:
    fields = inp.fields if inp.fields is not None else (base or {}).get("fields")
    hidden = inp.hidden if inp.hidden is not None else (base or {}).get("hidden")
    try:
        return fm.definir(ns.get("schema"), fields, hidden)
    except ValueError as e:
        raise AuthzDenied(400, "invalid_form", str(e))


def _texte(v: Optional[str], borne: int, quoi: str) -> Optional[str]:
    try:
        return fm._texte(v, borne, quoi)
    except ValueError as e:
        raise AuthzDenied(400, "invalid_form", str(e))


def _page(v) -> str:
    try:
        return fm.page(v)
    except ValueError as e:
        raise AuthzDenied(400, "invalid_form", str(e))


def _create(ctx: ResolvedCtx, inp: FormInput) -> dict:
    ns = _tableau_de_l_org(ctx, inp.datastore)
    champs, caches = _definir(ns, inp)
    echeance = _echeance_de_lien(inp.expires_in_days)
    page = _page(inp.page)
    title = _texte(inp.title, fm.MAX_LIBELLE, "title")
    if not title:
        raise AuthzDenied(400, "invalid_form", "`title` is required.")
    try:
        cap = fm.borne_du_plafond(inp.daily_cap)
    except ValueError as e:
        raise AuthzDenied(400, "invalid_form", str(e))
    f = dbf.creer(org_id=int(ctx.org_id), ns_id=int(ns["id"]), title=title, page=page,
                  fields=champs, hidden=caches, prefill=bool(inp.prefill),
                  trigger_id=_verifier_agent(ctx, inp.trigger_id), daily_cap=cap,
                  expires_at=_date(inp.expires_at), created_by=ctx.sub)
    note = None
    if decl.creation_refusee(ns.get("schema")):
        note = ("This table refuses new rows (`new_rows: \"reject\"`): no public link. "
                "Send per-row links instead (op=link row_id=…).")
    else:
        _nouveau_lien(int(f["id"]), ctx.sub, row_id=None, single_use=False,
                      expires_at=echeance)
    a_publier = (f"Saved as a draft (draft_rev {f['draft_rev']}): the form is NOT online "
                 f"until op=publish expected_rev={f['draft_rev']}.")
    return {"form": _vue(f), "note": f"{a_publier} {note}" if note else a_publier}


def _update(ctx: ResolvedCtx, inp: FormInput) -> dict:
    f = _form(ctx, inp.form)
    changes: dict = {}
    if inp.fields is not None or inp.hidden is not None:
        ns = db.get_datastore_by_id(int(f["ns_id"])) or {}
        changes["fields"], changes["hidden"] = _definir(ns, inp, f)
    if inp.title is not None:
        changes["title"] = _texte(inp.title, fm.MAX_LIBELLE, "title")
    if inp.page is not None:
        changes["page"] = _page(inp.page)
    if inp.prefill is not None:
        changes["prefill"] = bool(inp.prefill)
    if changes.get("title", 1) is None:
        raise AuthzDenied(400, "invalid_form", "`title` cannot be empty.")
    if inp.trigger_id is not None:
        changes["trigger_id"] = _verifier_agent(ctx, inp.trigger_id)
    if inp.daily_cap is not None:
        try:
            changes["daily_cap"] = fm.borne_du_plafond(inp.daily_cap)
        except ValueError as e:
            raise AuthzDenied(400, "invalid_form", str(e))
    if inp.expires_at is not None:
        changes["expires_at"] = _date(inp.expires_at)
    out = dbf.modifier(int(f["id"]), changes) or f
    res: dict = {"form": _vue(out)}
    if "page" in changes:
        res["note"] = (f"Page saved as the draft (draft_rev {out['draft_rev']}); the online "
                       f"page is unchanged until op=publish expected_rev={out['draft_rev']}.")
    return res


def _publish(ctx: ResolvedCtx, inp: FormInput) -> dict:
    f = _form(ctx, inp.form)
    if inp.expected_rev is None:
        raise AuthzDenied(400, "missing_rev", "Name the draft you publish: `expected_rev`, "
                          "the form's `draft_rev` from op=get.")
    note = _texte(inp.note, 500, "note")
    out = dbf.publier(int(f["id"]), expected_rev=int(inp.expected_rev), note=note)
    if out is None:
        courant = dbf.lire(int(f["id"])) or {}
        if not courant.get("has_draft"):
            raise AuthzDenied(409, "no_draft", "This form has no draft to publish.")
        raise AuthzDenied(409, "draft_conflict", "The draft changed since you read it "
                          f"(draft_rev is now {courant.get('draft_rev')}): read it again "
                          "with op=get before publishing.")
    return {"form": _vue(out)}


def _delete_draft(ctx: ResolvedCtx, inp: FormInput) -> dict:
    f = _form(ctx, inp.form)
    out = dbf.jeter_brouillon(int(f["id"]))
    if out is None:
        raise AuthzDenied(404, "no_draft", "This form has no draft.")
    return {"form": _vue(out)}


#: Un lien échu redemandé : la même adresse se rouvre, pour tous ceux qui l'avaient.
LIEN_ROUVERT = ("This link had expired: the SAME address has just been reopened, and everyone "
                "who already had it can use it again. For a new address, op=revoke_link, then "
                "op=link.")


def _link(ctx: ResolvedCtx, inp: FormInput) -> dict:
    f = _form(ctx, inp.form)
    if inp.row_id is None:
        echeance = _echeance_de_lien(inp.expires_in_days)
        pub = dbf.lien_public(int(f["id"]))
        if pub is None:
            ns = db.get_datastore_by_id(int(f["ns_id"])) or {}
            if decl.creation_refusee(ns.get("schema")):
                raise AuthzDenied(409, "no_public_link", "This table refuses new rows: "
                                  "send per-row links (row_id).")
            pub, jeton = _nouveau_lien(int(f["id"]), ctx.sub, row_id=None,
                                       single_use=False, expires_at=echeance)
            return {"link": _lien_vue(pub, jeton)}
        rouvert = pub["expired"]
        if inp.expires_in_days is not None or rouvert:
            # La même adresse, déjà remise : sa date repart d'aujourd'hui.
            pub = dbf.prolonger_lien(int(pub["id"]), echeance)
        return {"link": _lien_vue(pub), **({"note": LIEN_ROUVERT} if rouvert else {})}
    store = make_store(ctx.sub)
    try:
        store.get_row(str(f["ns_id"]), str(inp.row_id))
    except Exception:  # noqa: BLE001 — refus nommé ci-dessous
        raise AuthzDenied(404, "row_not_found", f"Row {inp.row_id} not found in this table.")
    l, jeton = _nouveau_lien(
        int(f["id"]), ctx.sub, row_id=str(inp.row_id),
        single_use=True if inp.single_use is None else bool(inp.single_use),
        expires_at=_echeance_de_lien(inp.expires_in_days))
    return {"link": _lien_vue(l, jeton),
            "note": "Shown once: store or send this URL now (op=revoke_link to cancel)."}


#: Les gestes qui ouvrent ou élargissent la porte : admin de l'org (`_exiger_admin`).
_OUVRIR = ("create", "update", "publish", "reopen", "link")


def _dispatch(ctx: ResolvedCtx, inp: FormInput) -> dict:
    if inp.op in _OUVRIR:
        _exiger_admin(ctx)
    if inp.op == "create":
        return _create(ctx, inp)
    if inp.op == "list":
        org_id = _exiger_org(ctx)
        ns_id = None
        if inp.datastore:
            ns_id = int(_tableau_de_l_org(ctx, inp.datastore)["id"])
        forms = [f for f in dbf.lister(org_id, ns_id)
                 if ownership.can_govern(ctx.sub, "datastore_namespace", str(f["ns_id"]))]
        return {"forms": [_vue(f) for f in forms]}
    if inp.op == "get":
        f = _form(ctx, inp.form, avec_page=True)
        return {"form": _vue(f), "links": [_lien_vue(l) for l in dbf.liens(int(f["id"]))]}
    if inp.op == "update":
        return _update(ctx, inp)
    if inp.op == "publish":
        return _publish(ctx, inp)
    if inp.op == "delete_draft":
        return _delete_draft(ctx, inp)
    if inp.op in ("close", "reopen"):
        f = _form(ctx, inp.form)
        return {"form": _vue(dbf.fermer(int(f["id"]), rouvrir=inp.op == "reopen") or f)}
    if inp.op == "link":
        return _link(ctx, inp)
    f = _form(ctx, inp.form)
    if not inp.link_id or not dbf.revoquer_lien(int(f["id"]), int(inp.link_id)):
        raise AuthzDenied(404, "link_not_found", f"Link {inp.link_id} not found or already "
                          "revoked.")
    return {"form": _vue(f)}


CAPABILITIES += [
    Capability(
        key="me.datastore.form", handler=_dispatch, Input=FormInput, Output=FormOut,
        authz=ORG_MEMBER_OPT("org"),
        # Fermé par défaut : ni l'outil ni la route n'existent sans `OTO_PUBLIC_FORMS`.
        gate=formulaires_ouverts.ouverts,
        description=(
            "PUBLIC FORMS: collect answers from people WITHOUT an account into an org "
            "table, through a link (client questionnaire, onboarding form, document "
            "request). Org admins only (create, update, publish, reopen, link); who governs "
            "the table reads, closes and revokes. The page is YOURS: free HTML/CSS/JS (any layout, steps, logic), "
            "served sandboxed, whose only bridge is `oto.submit(values)` / `oto.load()`; "
            "the server re-checks every answer against `fields`. op=create (datastore = "
            "table number you govern, title, page = full HTML, fields = allowlist of "
            "columns the page sends, optional hidden {column: value}, prefill, trigger_id "
            "= webhook agent started on each answer, daily_cap, expires_at) → form with "
            "public_url "
            "(each answer = a new row); the page is a DRAFT until op=publish (form, "
            "expected_rev = draft_rev): the link serves only the PUBLISHED page, an "
            "unpublished form is offline · op=update page= writes a new draft (the "
            "online page stays) · op=delete_draft · op=link (form, row_id, single_use=true, "
            "expires_in_days=30) → a URL that fills ONLY that row, shown once — put it in "
            "an email to the person concerned · op=link without row_id → the public URL "
            "(works 30 days by default; expires_in_days changes it, same URL) "
            "· op=list (optional datastore) · op=get (form) → form (published `page` + `page_rev`, `draft_page` + `draft_rev`) "
            "+ links · op=update · "
            "op=close / op=reopen · op=revoke_link (form, link_id). Only the form's fields are ever written, never other "
            "columns. No file upload, signature or booking."),
        mcp="data_form",
        rest=RestBinding(verb="POST", path="/api/me/forms", provisoire=True),
        errors=(
            DeclaredError(403, "org_admin_required", "opening or widening a form (create, "
                          "update, publish, reopen, link) is for an org admin"),
            DeclaredError(403, "forbidden", "the caller does not govern the table (or, "
                          "for trigger_id, does not own the agent and is not org admin)"),
            DeclaredError(400, "not_an_org_table", "the table is personal or a team's: "
                          "a form fills an org table"),
            DeclaredError(400, "invalid_form", "a field is not a fillable declared "
                          "column, the page is missing or too long, or a text is too long"),
            DeclaredError(409, "draft_conflict", "op=publish: the draft changed since "
                          "`expected_rev` was read"),
            DeclaredError(409, "no_draft", "op=publish: the form has no draft"),
        ),
    ),
]
