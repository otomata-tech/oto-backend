"""Dispatch universel `oto_call` (ADR 0036) — appeler un outil NON listé par son nom.

Vérifie les invariants de l'ADR : (1) la rédaction est ré-appliquée à l'identique du
middleware (un outil à PII dispatché ne fuite pas), (2) les méta/spine sont refusés,
(3) un argument invalide renvoie le schéma (handoff §3), (4) l'erreur de la cible est
remontée en donnée. On stub la résolution d'outil et la policy de rédaction pour ne
dépendre ni du serveur réel ni de la DB.
"""
import asyncio

import pytest
from fastmcp.tools import ToolResult
from oto_mcp.mcp_errors import McpError
from mcp.types import TextContent
from oto.tools.common import FieldFilter

from oto_mcp import db, redaction
from oto_mcp.field_filter_defaults import _CANDIDATE_PII
from _mcp_app import static_mcp

mcp = static_mcp()
from oto_mcp.tools import meta


# --- doubles ---------------------------------------------------------------

class _FakeTool:
    def __init__(self, name, *, result=None, exc=None, params=None):
        self.name = name
        self.description = f"fake {name}"
        self.parameters = params or {"type": "object", "properties": {}}
        self.output_schema = None
        self._result = result
        self._exc = exc

    async def run(self, arguments):
        if self._exc is not None:
            raise self._exc
        return self._result


class _FakeFastMCP:
    """Duck-type du Provider fastmcp : `_resolve_tool` énumère via l'UNBOUND
    `Provider.list_tools(instance)` (catalogue brut, disabled inclus — #186), qui
    ne lit que `_list_tools()` + `transforms`."""
    transforms: list = []

    def __init__(self, tools):
        self._tools = tools

    async def _list_tools(self):
        return self._tools

    async def list_tools(self, run_middleware=False):  # compat (non utilisé par le dispatch)
        return self._tools


class _FakeCtx:
    def __init__(self, tools):
        self.fastmcp = _FakeFastMCP(tools)


def _tool_result(payload: dict) -> ToolResult:
    import json
    return ToolResult(
        content=[TextContent(type="text", text=json.dumps(payload))],
        structured_content=payload,
    )


_PROFILE = {
    "first_name": "Jane",
    "last_name": "Doe",
    "email": "jane.doe@example.com",
    "phone": "+33 6 39 98 56 78",
    "photo_url": "https://media.licdn.com/jane.jpg",
    "headline": "Head of Talent",
}


@pytest.fixture
def oto_call_fn():
    """La fonction `oto_call` telle qu'enregistrée (avec son paramètre `ctx`)."""
    tools = asyncio.run(mcp.list_tools(run_middleware=False))
    return next(t.fn for t in tools if t.name == "oto_call")


def _call(fn, tools, **kw):
    return asyncio.run(fn(ctx=_FakeCtx(tools), **kw))


# --- 1. parité rédaction : PII dispatchée = PII redactée -------------------

def test_dispatch_redacts_pii_like_middleware(oto_call_fn, monkeypatch):
    # policy de rédaction candidat, injectée comme dans le test du middleware
    monkeypatch.setattr(redaction, "_resolve_field_filter",
                        lambda _s: FieldFilter(rules=_CANDIDATE_PII))
    target = _FakeTool("unipile_profile", result=_tool_result(dict(_PROFILE)))

    out = _call(oto_call_fn, [target], name="unipile_profile", arguments={})

    # sortie = ToolResult redacté sur les DEUX canaux, aucun brut résiduel
    import json
    sc = out.structured_content
    text = json.loads(out.content[0].text)
    for view in (sc, text):
        assert view["first_name"] != "Jane" and view["first_name"]
        assert view["last_name"] != "Doe"
        assert "photo_url" not in view          # ré-identifiant direct supprimé
        assert view["headline"] == "Head of Talent"   # non sensible conservé
    assert "Doe" not in out.content[0].text


def test_dispatch_passthrough_when_no_policy(oto_call_fn, monkeypatch):
    monkeypatch.setattr(redaction, "_resolve_field_filter", lambda _s: FieldFilter())
    payload = {"q": "spectacle", "count": 3}
    target = _FakeTool("fr_ccn_search", result=_tool_result(payload))

    out = _call(oto_call_fn, [target], name="fr_ccn_search", arguments={})
    # aucune policy → le ToolResult d'origine ressort INCHANGÉ (pas de re-sérialisation)
    assert out.structured_content == payload


# --- 2. refus des méta/spine ----------------------------------------------

@pytest.mark.parametrize("name", ["data_write", "run_start", "feedback", "oto_use_org"])
def test_dispatch_refuses_meta_spine(oto_call_fn, name):
    with pytest.raises(McpError) as ei:
        _call(oto_call_fn, [], name=name, arguments={})
    assert "meta/spine" in str(ei.value)


# --- 3. handoff de schéma sur argument invalide ---------------------------

def test_invalid_arguments_return_schema(oto_call_fn):
    from pydantic import BaseModel, ValidationError

    class _M(BaseModel):
        x: int

    try:
        _M(x="pas un int")
    except ValidationError as e:
        verr = e
    schema = {"type": "object", "properties": {"x": {"type": "integer"}}}
    target = _FakeTool("fr_loi_article", exc=verr, params=schema)

    with pytest.raises(McpError) as ei:
        _call(oto_call_fn, [target], name="fr_loi_article", arguments={"x": "bad"})
    data = ei.value.error.data
    assert data and data["input_schema"] == schema


# --- 4. l'erreur de la cible est remontée en donnée, SCRUBBÉE (oto-backend#566) --

def test_target_error_returned_as_data(oto_call_fn, monkeypatch):
    """Une exception interne brute ne doit JAMAIS ressortir telle quelle — même
    raison que `ErrorEnvelopeMiddleware`, hors de sa chaîne (cf. module)."""
    monkeypatch.setattr(redaction, "_resolve_field_filter", lambda _s: FieldFilter())
    target = _FakeTool("foncier_dpe", exc=RuntimeError("upstream 500"))

    out = _call(oto_call_fn, [target], name="foncier_dpe", arguments={})
    assert out == {"tool": "foncier_dpe", "ok": False,
                   "error": "Internal server error."}
    assert "upstream 500" not in out["error"]


class _Upstream(Exception):
    """Mime UpstreamHTTPError (porte .status_code) — même double que
    `tests/middleware/test_error_envelope.py`, pour comparer les deux chemins."""

    def __init__(self, status_code, msg=""):
        super().__init__(msg)
        self.status_code = status_code


def test_dispatch_error_matches_the_middleware_s_classification(oto_call_fn, monkeypatch):
    """Deux chemins vers le même outil doivent rendre la même erreur (oto-backend#566) :
    `oto_call` est HORS chaîne de middleware, donc ne peut pas être confronté à
    `ErrorEnvelopeMiddleware` en le traversant réellement — mais les deux doivent
    dériver de la MÊME classification (`error_taxonomy.classify`), pas de deux
    lectures divergentes de la même exception. On le prouve par égalité au canonique,
    pas en recalculant le même texte dans le test (ce qui passerait même si `oto_call`
    n'appelait pas `classify` du tout)."""
    from oto_mcp import error_taxonomy
    from oto_mcp.tools import lecture
    monkeypatch.setattr(redaction, "_resolve_field_filter", lambda _s: FieldFilter())
    exc = _Upstream(503, "service indisponible")
    target = _FakeTool("fr_ccn_search", exc=exc)
    target.annotations = lecture.LECTURE  # une écriture : test_ecriture_reponse_perdue.py

    out = _call(oto_call_fn, [target], name="fr_ccn_search", arguments={})

    attendu = error_taxonomy.classify(exc).message
    assert out["error"] == attendu
    assert "503" in attendu           # sanity : c'est bien le classifieur amont qui a joué


def test_an_identifier_refused_is_named_as_the_target_names_it(oto_call_fn, monkeypatch):
    """La bibliothèque dit `parent_id` ; l'outil dispatché, `item_id`. Le refus prend le
    nom de la CIBLE, pas celui d'un argument d'`oto_call`, et rien n'en reste après."""
    from oto.tools.common.path_segment import PathSegmentRefused, path_segment

    from oto_mcp import refused_identifier
    monkeypatch.setattr(redaction, "_resolve_field_filter", lambda _s: FieldFilter())
    with pytest.raises(PathSegmentRefused) as refus:
        path_segment("a/b", "parent_id")
    target = _FakeTool("sharepoint_file", exc=refus.value)

    out = _call(oto_call_fn, [target], name="sharepoint_file",
                arguments={"item_id": "a/b"})

    assert out["error"].startswith("`item_id` must not hold a slash")
    assert out["error"].endswith("This request was not sent.")
    assert refused_identifier.sentence(refus.value) == str(refus.value)


def test_unknown_tool_raises(oto_call_fn, monkeypatch):
    monkeypatch.setattr(redaction, "_resolve_field_filter", lambda _s: FieldFilter())
    with pytest.raises(McpError) as ei:
        _call(oto_call_fn, [], name="fr_nexiste_pas", arguments={})
    assert "Unknown tool" in str(ei.value)


# --- 5bis. #186 : un tool DÉSACTIVÉ par la visibilité reste dispatchable ----

def test_resolve_tool_sees_visibility_disabled_tool():
    """Régression #186 : la visibilité (connecteur non activé au handshake,
    default_hidden) désactive le tool via les transforms fastmcp — l'énumération
    interne du dispatch doit le voir QUAND MÊME (catalogue brut Provider), sinon
    l'échappatoire oto_call/oto_tool_schema ment (« Unknown tool »). VRAIE
    instance FastMCP + vraie règle de visibilité, aucun stub sur ce chemin."""
    from fastmcp import FastMCP
    from fastmcp.server.transforms.visibility import create_visibility_transforms

    real = FastMCP("t186")

    @real.tool()
    def api_get(path: str) -> str:
        return path

    for tr in create_visibility_transforms([{"enabled": False, "names": ["api_get"]}]):
        real.add_transform(tr)

    # Le listing serveur (même sans middleware) le filtre — c'était le piège…
    served = {t.name for t in asyncio.run(real.list_tools(run_middleware=False))}
    assert "api_get" not in served
    # …mais le dispatch le résout (catalogue brut).
    ctx = type("Ctx", (), {"fastmcp": real})()
    tool = asyncio.run(meta._resolve_tool(ctx, "api_get"))
    assert tool is not None and tool.name == "api_get"


# --- 6. jeton `org=` (ADR 0038) : posé pendant run, nettoyé après ----------

class _OrgCapturingTool(_FakeTool):
    """Capture l'org épinglée (`_CALL_ORG`) AU MOMENT de l'exécution du tool cible —
    l'invariant : le seam `current_org` doit voir l'org de l'appel PENDANT run."""
    def __init__(self, name):
        super().__init__(name, result=_tool_result({"ok": True}))
        self.org_during_run = None

    async def run(self, arguments):
        from oto_mcp import session_org
        self.org_during_run = session_org.current_call_org()
        return self._result


def test_dispatch_pins_org_during_run_then_resets(oto_call_fn, monkeypatch):
    from oto_mcp import call_axes, session_org
    monkeypatch.setattr(redaction, "_resolve_field_filter", lambda _s: FieldFilter())

    async def _fake_guard(org):  # court-circuite la garde DB (appartenance réelle)
        return 167
    monkeypatch.setattr(call_axes, "resolve_org_guarded", _fake_guard)

    target = _OrgCapturingTool("zoho_record")
    assert session_org.current_call_org() is None            # propre avant
    _call(oto_call_fn, [target], name="zoho_record",
          arguments={"module": "Contacts"}, _org=167)

    assert target.org_during_run == 167                      # le tool a vu l'org 167
    assert session_org.current_call_org() is None            # reset après (pas de fuite)


def test_dispatch_without_org_leaves_context_clean(oto_call_fn, monkeypatch):
    from oto_mcp import session_org
    monkeypatch.setattr(redaction, "_resolve_field_filter", lambda _s: FieldFilter())
    target = _OrgCapturingTool("zoho_record")
    _call(oto_call_fn, [target], name="zoho_record", arguments={})
    assert target.org_during_run is None                     # aucune org sans org=
    assert session_org.current_call_org() is None


def test_dispatch_org_refused_raises_before_run(oto_call_fn, monkeypatch):
    """Org non-membre : la garde lève un McpError PROPRE avant le dispatch → run
    jamais appelé, contexte inchangé (parité stricte avec l'axe plat `org=`)."""
    from oto_mcp import call_axes, session_org
    from mcp.types import ErrorData, INVALID_PARAMS

    async def _reject(org):
        raise McpError(ErrorData(code=INVALID_PARAMS, message="pas membre"))
    monkeypatch.setattr(call_axes, "resolve_org_guarded", _reject)

    target = _OrgCapturingTool("zoho_record")
    with pytest.raises(McpError):
        _call(oto_call_fn, [target], name="zoho_record", arguments={}, _org=999)
    assert target.org_during_run is None                     # dispatch jamais atteint
    assert session_org.current_call_org() is None


# --- 7. #228 : TOUS les axes-contexte (pas seulement org=) forwardés via oto_call --

class _ArgsCapturingTool(_OrgCapturingTool):
    """Capture AUSSI les arguments vus par la cible (pour prouver le strip des axes)."""
    def __init__(self, name):
        super().__init__(name)
        self.args_seen = None

    async def run(self, arguments):
        self.args_seen = dict(arguments)
        return await super().run(arguments)


def test_dispatch_org_axis_in_arguments(oto_call_fn, monkeypatch):
    """#228 : un jeton passé DANS `arguments` (ici `_org`, sans le param top-level) est
    routé au contexte d'appel via la boucle d'axes ET retiré des args de la cible."""
    from oto_mcp import call_axes, session_org
    monkeypatch.setattr(redaction, "_resolve_field_filter", lambda _s: FieldFilter())

    async def _guard(org):
        return 167
    monkeypatch.setattr(call_axes, "resolve_org_guarded", _guard)

    target = _ArgsCapturingTool("zoho_record")
    _call(oto_call_fn, [target], name="zoho_record",
          arguments={"module": "Contacts", "_org": 167})

    assert target.org_during_run == 167              # org routée (jeton dans arguments)
    assert target.args_seen == {"module": "Contacts"}  # jeton `_org` RETIRÉ des args cible
    assert session_org.current_call_org() is None


def test_dispatch_strips_nonapplicable_axis(oto_call_fn, monkeypatch):
    """Un jeton qui ne s'applique pas à la cible est ÉCARTÉ des args — pas posé, pas
    passé au tool (sinon sa validation casserait). Le préfixe `_` garantit qu'on n'écarte
    jamais un argument métier au passage (issue #250)."""
    monkeypatch.setattr(redaction, "_resolve_field_filter", lambda _s: FieldFilter())
    # folk n'est ni multi-credential ni porteur d'identités → `_account` ne s'y applique
    # pas : rien ne le consomme, le balayage doit l'écarter avant le dispatch.
    target = _ArgsCapturingTool("folk_record")
    _call(oto_call_fn, [target], name="folk_record",
          arguments={"query": "acme", "_account": "nope"})
    assert target.args_seen == {"query": "acme"}     # `_account` écarté, cible propre


# --- un ancien nom DÉPRÉCIÉ est servi par l'outil d'aujourd'hui -------------

def test_dispatch_serves_a_deprecated_name_by_today_s_tool(oto_call_fn, monkeypatch):
    """`oto_call(name="http_get")` atteint `api_get`, mêmes arguments ; l'avis rejoint
    la réponse (`session_org.noter_avis`) et l'ancien nom est lisible le temps de
    l'appel (journal), pas après."""
    from oto_mcp import deprecations, session_org
    monkeypatch.setattr(redaction, "_resolve_field_filter", lambda _s: FieldFilter())
    vus = []

    class _Cible(_FakeTool):
        async def run(self, arguments):
            vus.append((self.name, dict(arguments), session_org.nom_deprecie_de_l_appel()))
            return _tool_result({"ok": 1})

    avis: list = []
    jeton = session_org.set_call_avis(avis)
    try:
        out = _call(oto_call_fn, [_Cible("api_get")], name="http_get",
                    arguments={"path": "/teams"})
    finally:
        session_org.reset_call_avis(jeton)
    assert out.structured_content == {"ok": 1}
    assert vus == [("api_get", {"path": "/teams"}, "http_get")]
    assert avis == [deprecations.avis_d_appel("http_get")]
    assert session_org.nom_deprecie_de_l_appel() is None
