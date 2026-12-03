"""Instructions injectées au `initialize` — artefact composé A/C (#50).

Bloc A (secret sauce DB→seed + catalogue dérivé, toujours injecté), bloc C (contexte
résolu + fiche profil + guide d'org avec variables). L'onboarding n'est plus un bloc
(c'est un projet, ADR 0032 §7). Style `asyncio.run` + monkeypatch des seams.
"""
import asyncio

import oto_mcp.access as access
import oto_mcp.db as db
import oto_mcp.group_store as group_store
import oto_mcp.org_store as org_store
import oto_mcp.providers as providers
import oto_mcp.roles as roles
from oto_mcp import guide_store
from oto_mcp import instructions as instr
from oto_mcp.middleware import dynamic_instructions as mw


# ── bloc plateforme A (DB override → seed) + catalogue dérivé toujours appendé ─
def test_block_a_db_override(monkeypatch):
    monkeypatch.setattr(db, "get_init_guide_db",
                        lambda scope, owner, slug: {"body_md": "POSTURE ÉDITÉE"})
    monkeypatch.setattr(providers, "render_namespace_catalog", lambda: "• fr_* — entreprises")
    out = instr._block_a()
    assert "POSTURE ÉDITÉE" in out                 # la prose éditée
    assert "• fr_* — entreprises" in out           # + le catalogue dérivé, toujours


def test_block_a_seed_fallback(monkeypatch):
    monkeypatch.setattr(db, "get_init_guide_db", lambda scope, owner, slug: None)
    monkeypatch.setattr(providers, "render_namespace_catalog", lambda: "CATALOGUE")
    out = instr._block_a()
    assert "TA boîte à outils" in out          # le seed constant
    assert "Encadre et remonte" in out
    assert "CATALOGUE" in out                  # catalogue appendé


def test_block_a_fail_open_to_seed(monkeypatch):
    def boom(scope, owner, slug):
        raise RuntimeError("db down")
    monkeypatch.setattr(db, "get_init_guide_db", boom)
    monkeypatch.setattr(providers, "render_namespace_catalog", lambda: "CATALOGUE")
    assert "TA boîte à outils" in instr._block_a()


# ── substitution de variables (bloc C) ───────────────────────────────────────
def test_apply_vars():
    ctx = {"org_name": "Acme", "user_name": "Jean", "group_name": "Sales",
           "connectors": ["folk", "serpapi"]}
    body = "Org {{org}}, user {{user}}, équipe {{équipe}}, outils {{connecteurs_actifs}}. {{inconnu}}"
    out = instr._apply_vars(body, ctx)
    assert "Org Acme" in out and "user Jean" in out and "équipe Sales" in out
    assert "outils folk, serpapi" in out
    assert "{{inconnu}}" in out                # token inconnu laissé tel quel


def test_apply_vars_empty_dashes():
    ctx = {"org_name": "Acme", "user_name": "", "group_name": "", "connectors": []}
    out = instr._apply_vars("{{user}}/{{équipe}}/{{connecteurs_actifs}}", ctx)
    assert out == "—/—/—"


def test_format_context_optional_lines():
    ctx = {"org_name": "Acme", "role": "org_admin", "group_name": "",
           "connectors": [], "projects": ["Projet exemple"],
           "runs": [{"label": "prospection", "guide": "scout", "outcome": "done"}]}
    out = instr._format_context(ctx)
    assert "## Your oto context" in out
    assert "Organization: Acme (your role: org_admin)" in out
    assert "Active team" not in out          # vide → ligne omise
    assert "Active connectors" not in out
    assert "Recent projects: Projet exemple" in out
    assert "Recent runs: prospection [scout] → done" in out


# ── composition de session ───────────────────────────────────────────────────
def _wire_context(monkeypatch, *, org_readme="Readme de {{org}}.",
                  group_readme=None, user_readme=""):
    # TOUS les readmes init lisent guides delivery='init' (ADR 0042) via db.get_init_guide_db :
    # dispatch par scope — platform → None (seed fallback), org/group/user → le readme fourni.
    bodies = {"org": org_readme, "group": group_readme or "", "user": user_readme}
    def _init_guide_db(scope, owner, slug):
        body = bodies.get(scope)
        return {"body_md": body} if body else None
    monkeypatch.setattr(db, "get_init_guide_db", _init_guide_db)
    monkeypatch.setattr(providers, "render_namespace_catalog", lambda: "CATALOGUE")
    monkeypatch.setattr(org_store, "get_org", lambda oid: {"name": "Acme"})
    monkeypatch.setattr(db, "get_user", lambda sub: {"name": "Jean"})
    monkeypatch.setattr(roles, "effective_org_role", lambda sub, oid: "member")
    monkeypatch.setattr(access, "current_group",
                        lambda sub: 3 if group_readme is not None else None)
    monkeypatch.setattr(group_store, "get_group",
                        lambda gid: {"name": "Sales"} if group_readme is not None else None)
    monkeypatch.setattr(access, "status_for",
                        lambda sub: {"providers": {"folk": {"mode": "user"},
                                                   "x": {"mode": "forbidden"}}})
    monkeypatch.setattr(db, "list_projects_for_owners", lambda owners: [{"id": 1, "name": "P1"}])
    monkeypatch.setattr(db, "recent_runs", lambda sub, oid, limit=5: [])
    monkeypatch.setattr(db, "get_account_profile",
                        lambda sub: {"profile": {"role": "fondateur"}})


def test_compose_session_full(monkeypatch):
    _wire_context(monkeypatch)
    out = instr.compose_session("u1", 7)
    assert "TA boîte à outils" in out                       # bloc A
    assert "CATALOGUE" in out                               # catalogue (bloc A, toujours)
    assert "## Your oto context" in out                     # bloc C contexte
    assert "Active connectors: folk" in out               # forbidden exclu
    assert "What you know about the user" in out         # fiche profil injectée
    assert "Role: fondateur" in out
    assert "## Your organization's README (Acme)" in out    # bloc C readme d'org
    assert "Readme de Acme." in out                         # variable {{org}} substituée
    assert "## Your team's README" not in out             # pas d'équipe active
    assert "## Your user's README" not in out        # readme user vide → omis


def test_compose_session_cumulates_group_and_user_readmes(monkeypatch):
    # agent_readme cumulable : org → équipe active → user, dans cet ordre.
    _wire_context(monkeypatch, group_readme="Consignes équipe {{équipe}}.",
                  user_readme="Mes préférences perso.")
    out = instr.compose_session("u1", 7)
    i_org = out.index("## Your organization's README (Acme)")
    i_group = out.index("## Your team's README (Sales)")
    i_user = out.index("## Your user's README")
    assert i_org < i_group < i_user                         # du général au spécifique
    assert "Consignes équipe Sales." in out                 # variables aussi substituées
    assert "Mes préférences perso." in out


def test_compose_session_catalog_always_present(monkeypatch):
    _wire_context(monkeypatch)
    out = instr.compose_session("u1", 7)
    assert "CATALOGUE" in out                               # plus de gate onboarded
    assert "TA boîte à outils" in out
    assert "## Your oto context" in out


def test_compose_session_no_org(monkeypatch):
    monkeypatch.setattr(db, "get_init_guide_db", lambda scope, owner, slug: None)
    monkeypatch.setattr(providers, "render_namespace_catalog", lambda: "CATALOGUE")
    out = instr.compose_session("u1", None)
    assert "TA boîte à outils" in out
    assert "## Your oto context" not in out                 # pas d'org → pas de bloc C


def test_compose_session_readme_fail_open(monkeypatch):
    # Résolution du contexte qui casse → fallback readme d'org seul, jamais d'exception.
    _wire_context(monkeypatch)
    def boom(sub):
        raise RuntimeError("status down")
    monkeypatch.setattr(access, "status_for", boom)
    out = instr.compose_session("u1", 7)
    assert "## Your organization's README (Acme)" in out    # readme encore servi


# ── middleware on_initialize ─────────────────────────────────────────────────
def _run(result, sub, monkeypatch):
    monkeypatch.setattr(mw, "current_user_sub_from_token", lambda: sub)

    async def call_next(ctx):
        return result
    return asyncio.run(mw.DynamicInstructionsMiddleware().on_initialize(object(), call_next))


def _resultat(instructions: str):
    """Un vrai `InitializeResult` : le middleware en rend une copie (`model_copy`)."""
    from mcp.types import Implementation, InitializeResult, ServerCapabilities
    return InitializeResult(protocol_version="2025-11-25", capabilities=ServerCapabilities(),
                            server_info=Implementation(name="oto", version="0"),
                            instructions=instructions)


def test_middleware_composes_session(monkeypatch):
    monkeypatch.setattr(access, "current_org", lambda sub: 7)
    monkeypatch.setattr(instr, "compose_session",
                        lambda sub, org: f"[A/C org={org}]")
    res = _resultat("BASE")
    out = _run(res, "u1", monkeypatch)
    assert out.instructions == "[A/C org=7]"


def test_middleware_noop_without_sub(monkeypatch):
    res = _resultat("BASE")
    out = _run(res, None, monkeypatch)
    assert out.instructions == "BASE"


def test_middleware_noop_when_no_instructions(monkeypatch):
    res = _resultat("")
    out = _run(res, "u1", monkeypatch)
    assert out.instructions == ""


def test_middleware_fail_open(monkeypatch):
    monkeypatch.setattr(access, "current_org", lambda sub: 7)
    def boom(sub, org):
        raise RuntimeError("compose down")
    monkeypatch.setattr(instr, "compose_session", boom)
    res = _resultat("BASE")
    out = _run(res, "u1", monkeypatch)
    assert out.instructions == "BASE"            # composition échoue → statique gardé


# ── index des skills (description dynamique de oto_get_doctrine) ──────────────
# ⚠️ Le RENDU de `skills_index_md` (cumul des trois paliers, marques, ordre, fail-open)
# vit dans `tests/test_index_paliers_perso.py` depuis le 09/09/2026 : la fonction a pris
# un paramètre `sub` et le palier personnel, et deux fichiers qui figent le même texte
# divergent au premier changement. Ce qui reste ici est le CÂBLAGE du middleware.


class _FakeTool:
    def __init__(self, name, description=""):
        self.name, self.description = name, description

    def model_copy(self, update):
        return _FakeTool(self.name, update.get("description", self.description))


def _run_list(tools, sub, monkeypatch):
    monkeypatch.setattr(mw, "current_user_sub_from_token", lambda: sub)

    async def call_next(ctx):
        return tools
    return asyncio.run(mw.DynamicInstructionsMiddleware().on_list_tools(object(), call_next))


def test_on_list_tools_enriches_get_guide(monkeypatch):
    monkeypatch.setattr(access, "current_org", lambda sub: 7)
    monkeypatch.setattr(instr, "skills_index_md", lambda sub, org: "INDEX-BLOCK")
    monkeypatch.setattr(guide_store, "guides_index_md", lambda sub, org: "")
    tools = [_FakeTool("fr_get", "search"), _FakeTool("oto_procedure", "load guide")]
    out = {t.name: t for t in _run_list(tools, "u1", monkeypatch)}
    assert out["fr_get"].description == "search"
    assert "load guide" in out["oto_procedure"].description
    assert "INDEX-BLOCK" in out["oto_procedure"].description


def test_on_list_tools_enriches_guide_per_caller(monkeypatch):
    # oto_guide reçoit l'index per-(sub, org) — plateforme ∪ org ∪ user — pas le guide.
    monkeypatch.setattr(access, "current_org", lambda sub: 7)
    monkeypatch.setattr(instr, "skills_index_md", lambda sub, org: "")
    monkeypatch.setattr(guide_store, "guides_index_md", lambda sub, org: "GUIDES-BLOCK")
    tools = [_FakeTool("fr_get", "search"), _FakeTool("oto_guide", "load guide")]
    out = {t.name: t for t in _run_list(tools, "u1", monkeypatch)}
    assert out["fr_get"].description == "search"
    assert "load guide" in out["oto_guide"].description
    assert "GUIDES-BLOCK" in out["oto_guide"].description


def test_on_list_tools_noop_without_index(monkeypatch):
    monkeypatch.setattr(access, "current_org", lambda sub: 7)
    monkeypatch.setattr(instr, "skills_index_md", lambda sub, org: "")
    monkeypatch.setattr(guide_store, "guides_index_md", lambda sub, org: "")
    tools = [_FakeTool("oto_get_doctrine", "load")]
    assert _run_list(tools, "u1", monkeypatch) is tools


def test_on_list_tools_noop_without_sub(monkeypatch):
    tools = [_FakeTool("oto_get_doctrine", "load")]
    assert _run_list(tools, None, monkeypatch) is tools
