"""Un refus nommé d'une capacité, sur la face MCP, garde son code et son statut (#2218).

L'adaptateur (`capabilities/_mcp_adapter.py`) levait `McpError(message=…)` et ne passait
`data={"code": …}` que pour un refus à `retry_after`. Le journal d'appels ne gardait donc
que le message, et `error_kind` lisait `invalid_input` pour tout refus — un 502
`sandbox_failed` ou un 504 `recipe_timeout` compris, « corrige ton appel » sur un appel
qui était juste.

Ces bancs vérifient les trois bouts : les données de l'erreur (code et statut, toujours),
le texte du journal (le code en tête), la catégorie (tirée du statut par la taxonomie).
Et que le message rendu à l'agent ne change pas.

Logique pure : sink stubbé, aucun accès DB (convention `CLAUDE.md` §Tests).
"""
import asyncio
import types

import pytest
from fastmcp.exceptions import ToolError
from mcp.types import INVALID_PARAMS
from pydantic import BaseModel

from oto_mcp import calllog, error_taxonomy
from oto_mcp.capabilities import _mcp_adapter
from oto_mcp.capabilities._types import AuthzDenied, Capability, ResolvedCtx
from oto_mcp.mcp_errors import McpError

#: (statut, code, message, error_kind attendu) — un refus d'entrée, un conflit, une
#: panne d'exécution (délai), une panne du bac à sable.
CAS = [
    (400, "invalid_params", "`params.limit` must be an integer.", "invalid_input"),
    (409, "not_published", "The recipe has no published version yet.", "invalid_input"),
    (504, "recipe_timeout", "The code recipe did not return its receipt within 75 s.",
     "upstream_timeout"),
    (502, "sandbox_failed", "The sandbox exited with status 1.", "upstream_5xx"),
]


class _In(BaseModel):
    op: str = "run"


def _refus_servi(monkeypatch, statut: int, code: str, message: str) -> McpError:
    """L'erreur que la face MCP lève pour `AuthzDenied(statut, code, message)`."""
    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: "u")

    def _handler(ctx, inp):
        raise AuthzDenied(statut, code, message)

    outil = _mcp_adapter._make_tool(Capability(
        key="t.recette", Input=_In, handler=_handler,
        authz=lambda raw, inp=None: ResolvedCtx(sub=raw.sub, org_id=None),
        mcp="t_recette"))
    with pytest.raises(McpError) as e:
        asyncio.run(outil(op="run"))
    return e.value


@pytest.mark.parametrize("statut,code,message,_kind", CAS)
def test_tout_refus_porte_son_code_et_son_statut(monkeypatch, statut, code, message,
                                                 _kind):
    erreur = _refus_servi(monkeypatch, statut, code, message)
    assert erreur.error.data == {"code": code, "status": statut}
    # Inchangés : le code JSON-RPC et le message de la capacité.
    assert erreur.error.code == INVALID_PARAMS
    assert erreur.error.message == message


def test_un_refus_a_retry_after_garde_ses_secondes(monkeypatch):
    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: "u")

    def _handler(ctx, inp):
        raise AuthzDenied(429, "sandbox_busy", "All sandbox places are taken.",
                          retry_after=30)

    outil = _mcp_adapter._make_tool(Capability(
        key="t.occupe", Input=_In, handler=_handler,
        authz=lambda raw, inp=None: ResolvedCtx(sub=raw.sub, org_id=None),
        mcp="t_occupe"))
    with pytest.raises(McpError) as e:
        asyncio.run(outil(op="run"))
    assert e.value.error.data == {"code": "sandbox_busy", "status": 429,
                                  "retry_after_seconds": 30}


@pytest.mark.parametrize("statut,code,message,kind", CAS)
def test_la_categorie_suit_le_statut_et_le_message_ne_change_pas(
        monkeypatch, statut, code, message, kind):
    """`error_kind` (journal, banc plus bas) et la catégorie de l'enveloppe (agent) :
    la même `classify`. Le message rendu reste celui de la capacité, mot pour mot."""
    erreur = _refus_servi(monkeypatch, statut, code, message)
    info = error_taxonomy.classify(erreur)
    assert info.code == kind
    assert info.message == message
    # FastMCP enveloppe l'erreur d'un outil dans un `ToolError` : même verdict.
    try:
        raise ToolError(f"Error calling tool 't_recette': {erreur}") from erreur
    except ToolError as enveloppe:
        assert error_taxonomy.classify(enveloppe).code == kind
        assert calllog.erreur_journalisable("t_recette", enveloppe).startswith(f"{code}: ")


def test_un_500_d_une_capacite_est_une_panne_interne(monkeypatch):
    """Un 500 posé par une capacité est notre propre défaut : `internal`, jamais un
    `upstream_5xx` qui inviterait à réessayer."""
    erreur = _refus_servi(monkeypatch, 500, "delete_failed", "The file could not be deleted.")
    info = error_taxonomy.classify(erreur)
    assert (info.code, info.retryable, info.message) == (
        "internal", False, "The file could not be deleted.")


def test_un_refus_sans_message_n_est_pas_double_dans_le_journal(monkeypatch):
    erreur = _refus_servi(monkeypatch, 404, "not_found", "")
    assert calllog.erreur_journalisable("t_recette", erreur) == "not_found"


# --- La ligne du journal, par le vrai middleware --------------------------------------

async def _drain():
    while calllog._PENDING:
        await asyncio.gather(*list(calllog._PENDING), return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("statut,code,message,kind", CAS[:3])
async def test_la_ligne_du_journal_garde_le_code_et_la_categorie(
        monkeypatch, statut, code, message, kind):
    erreur = await asyncio.to_thread(_refus_servi, monkeypatch, statut, code, message)
    lignes: list = []

    async def sink(row):
        lignes.append(row)

    mw = calllog.ToolCallLogger(sink, server="oto", identity=lambda: {"sub": "u-1"})
    contexte = types.SimpleNamespace(
        message=types.SimpleNamespace(name="oto_recipe", arguments={"op": "run"}))

    async def call_next(_ctx):
        raise erreur

    with pytest.raises(McpError):
        await mw.on_call_tool(contexte, call_next)
    await _drain()

    (ligne,) = lignes
    assert ligne["ok"] is False
    assert ligne["error"] == f"{code}: {message}"
    assert ligne["error_kind"] == kind


# --- Un appel SENSIBLE ne garde qu'un code à nous, en forme de jeton ------------------
# Le journal d'un appel sensible tait le message et ne garde que la nature de l'erreur.
# Un `data.code` venu d'ailleurs (une erreur amont, du texte libre, un code trop long)
# ne doit pas y faire entrer ce que la rédaction devait taire.

SECRET = "Jeanne Martin, née le 02/03/1961"


def _sensible(monkeypatch):
    monkeypatch.setattr(calllog, "_cible_sensible", lambda tool, arguments=None: True)
    monkeypatch.setattr(calllog, "_nature_tue", lambda tool, arguments=None: "withheld")


def _amont(code) -> Exception:
    """Une erreur MCP qui n'est pas à nous (celle du SDK ou de FastMCP)."""
    from mcp.types import ErrorData
    from oto_mcp.mcp_errors import ErreurAmont, McpError
    if ErreurAmont is McpError:  # pragma: no cover — le SDK n'a pas de base distincte
        pytest.skip("pas de base d'erreur amont distincte dans ce SDK")
    try:
        return ErreurAmont(ErrorData(code=INVALID_PARAMS, message=SECRET,
                                     data={"code": code}))
    except TypeError:
        return ErreurAmont(INVALID_PARAMS, SECRET, {"code": code})


@pytest.mark.parametrize("code", [
    f"refused for {SECRET}",          # une phrase
    "a" * 65,                          # trop long
    "Jeanne_Martin",                   # majuscule : pas la forme d'un jeton
])
def test_un_code_qui_n_est_pas_un_jeton_ne_passe_pas(monkeypatch, code):
    _sensible(monkeypatch)
    from mcp.types import ErrorData
    erreur = McpError(ErrorData(code=INVALID_PARAMS, message=SECRET, data={"code": code}))
    texte = calllog.erreur_journalisable("t_sensible", erreur)
    assert texte == "withheld: McpError (message withheld)"
    assert "Jeanne" not in texte and "aaaa" not in texte


def test_le_code_d_une_erreur_amont_ne_passe_pas(monkeypatch):
    _sensible(monkeypatch)
    amont = _amont("patient_jeanne_martin")
    try:
        raise ToolError("Error calling tool 't_sensible'") from amont
    except ToolError as enveloppe:
        texte = calllog.erreur_journalisable("t_sensible", enveloppe)
    assert texte == "withheld: ToolError (message withheld)"
    assert "jeanne" not in texte.lower()


def test_le_code_d_un_refus_de_capacite_passe_meme_enveloppe(monkeypatch):
    erreur = _refus_servi(monkeypatch, 504, "recipe_timeout", SECRET)
    _sensible(monkeypatch)
    try:
        raise ToolError(f"Error calling tool 't_sensible': {erreur}") from erreur
    except ToolError as enveloppe:
        texte = calllog.erreur_journalisable("t_sensible", enveloppe)
    assert texte == "withheld: recipe_timeout (message withheld)"


# --- Le code rangé sous `data.oto.code` (forme du contrat d'erreur) ---------------------
# Des refus levés avant l'outil, sous le journal, posent leur code à la forme du contrat
# d'erreur (`data.oto.code`) et non sous `data.code` : le journal le lit aux deux places.

def _refus_au_contrat(code) -> McpError:
    from mcp.types import ErrorData
    return McpError(ErrorData(code=INVALID_PARAMS, message="No datastore named `x`.",
                              data={"oto": {"code": code, "retryable": False}}))


def test_un_code_sous_data_oto_garde_sa_place_en_tete_du_journal():
    erreur = _refus_au_contrat("datastore_not_found")
    assert calllog.erreur_journalisable("data_rows", erreur) == (
        "datastore_not_found: No datastore named `x`.")
    try:
        raise ToolError("Error calling tool 'data_rows'") from erreur
    except ToolError as enveloppe:
        assert calllog.erreur_journalisable("data_rows", enveloppe).startswith(
            "datastore_not_found: ")


def test_un_code_sous_data_oto_passe_pour_un_appel_sensible(monkeypatch):
    _sensible(monkeypatch)
    texte = calllog.erreur_journalisable("t_sensible", _refus_au_contrat("connector_disabled"))
    assert texte == "withheld: connector_disabled (message withheld)"


def test_un_code_sous_data_oto_qui_n_est_pas_un_jeton_ne_passe_pas(monkeypatch):
    _sensible(monkeypatch)
    texte = calllog.erreur_journalisable("t_sensible", _refus_au_contrat(f"refused {SECRET}"))
    assert texte == "withheld: McpError (message withheld)"


# --- Le code EN TÊTE du journal, même quand le message le cite ------------------------
# Sous le journal, l'erreur d'une capacité est la `ToolError` de FastMCP : son texte
# commence par « Error calling tool '<outil>': ». Le code d'un refus dont le message le
# cite (`sandbox_busy: …`) se trouvait « dans le texte », et n'était pas mis en tête.

def _sous_la_vraie_pile(monkeypatch, handler) -> tuple[dict, object]:
    """La ligne que le VRAI `ToolCallLogger` écrit pour un appel d'une capacité
    (`_mcp_adapter._make_tool`, enregistrée sur un FastMCP), et ce que le client reçoit."""
    from fastmcp import Client, FastMCP

    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: "u")
    lignes: list = []

    async def sink(row):
        lignes.append(row)

    mcp = FastMCP("journal")
    mcp.add_middleware(calllog.ToolCallLogger(sink, server="oto",
                                              identity=lambda: {"sub": "u-1"}))
    _mcp_adapter.register(mcp, [Capability(
        key="t.occupe", Input=_In, handler=handler,
        authz=lambda raw, inp=None: ResolvedCtx(sub=raw.sub, org_id=None),
        mcp="t_occupe")])

    async def appeler():
        async with Client(mcp) as c:
            try:
                rendu = await c.call_tool_mcp("t_occupe", {"op": "run"})
            except Exception as e:  # noqa: BLE001 — la forme dépend du client
                rendu = e
        await _drain()
        return rendu

    rendu = asyncio.run(appeler())
    # Le client ouvre la session (`initialize`) : seule la ligne de l'appel compte.
    (ligne,) = [r for r in lignes if r.get("tool") == "t_occupe"]
    return ligne, rendu


def test_un_sandbox_busy_qui_cite_son_code_le_garde_en_tete(monkeypatch):
    from oto_mcp.capabilities import _bac_occupe
    from oto_mcp.functions import places

    def _plein(ctx, inp):
        raise _bac_occupe.refus(places.BacASableOccupe(
            "sandbox_busy: the sandbox is running its maximum of 2 executions"))

    ligne, _ = _sous_la_vraie_pile(monkeypatch, _plein)
    assert ligne["ok"] is False
    assert ligne["error"].startswith("sandbox_busy: Error calling tool "), ligne["error"]
    assert ligne["error_kind"] == "rate_limited"


# --- Un refus nommé de statut 429 se lit `rate_limited`, réessayable -----------------

def test_un_refus_nomme_429_est_rate_limited_et_dit_quand_reessayer(monkeypatch):
    def _handler(ctx, inp):
        raise AuthzDenied(429, "sandbox_busy", "All sandbox places are taken.",
                          retry_after=30)

    outil = _mcp_adapter._make_tool(Capability(
        key="t.occupe", Input=_In, handler=_handler,
        authz=lambda raw, inp=None: ResolvedCtx(sub=raw.sub, org_id=None),
        mcp="t_occupe"))
    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: "u")
    with pytest.raises(McpError) as e:
        asyncio.run(outil(op="run"))
    info = error_taxonomy.classify(e.value)
    assert (info.code, info.retryable) == ("rate_limited", True)
    assert info.message == "All sandbox places are taken.", "le message curé est gardé"
    assert info.hint == "retry in 30 s"


def test_un_refus_nomme_429_sans_delai_ne_se_lit_pas_reessayable(monkeypatch):
    """Un plafond du jour (`daily_spend_limit`, 429 sans `retry_after`) ne se lève pas
    en réessayant après une courte pause : il n'est pas lu `rate_limited`."""
    erreur = _refus_servi(monkeypatch, 429, "daily_spend_limit",
                          "The daily spend limit of this org is reached.")
    info = error_taxonomy.classify(erreur)
    assert info.code != "rate_limited" and info.retryable is False


def test_un_refus_structure_porte_ses_details_en_donnees(monkeypatch):
    """`details` (le standard de sécurité d'une app : chaque violation et sa correction)
    part aussi dans les données de l'erreur MCP ; le message reste celui de la capacité."""
    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: "u")
    details = {"code": "app_security_standard",
               "violations": [{"rule": "writes_without_roles", "table": "t", "op": "set",
                               "role": None, "fix": "Declare `roles`."}]}

    def _handler(ctx, inp):
        raise AuthzDenied(400, "app_security_standard", "APP_SECURITY_STANDARD: …",
                          details=details)

    outil = _mcp_adapter._make_tool(Capability(
        key="t.app", Input=_In, handler=_handler,
        authz=lambda raw, inp=None: ResolvedCtx(sub=raw.sub, org_id=None),
        mcp="t_app"))
    with pytest.raises(McpError) as e:
        asyncio.run(outil(op="run"))
    assert e.value.error.data == {"code": "app_security_standard", "status": 400,
                                  "details": details}
    assert e.value.error.message == "APP_SECURITY_STANDARD: …"
