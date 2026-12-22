"""Rédaction des champs à la frontière des tools (middleware unique, ADR 0009/0015).

Vérifie que `FieldRedactionMiddleware` redacte les DEUX canaux d'un `ToolResult`
(structured_content + content texte) sans laisser fuiter de brut, applique le défaut
candidat (anonymisation profil), respecte le passe-through (no-op / is_error) et reste
**fail-closed** si la rédaction plante.
"""
import asyncio
import json

import pytest
from fastmcp.tools import ToolResult
from mcp.types import TextContent
from oto.tools.common import FieldFilter

from oto_mcp import redaction
from oto_mcp.middleware import field_redaction
from oto_mcp.field_filter_defaults import _CANDIDATE_PII


class _Msg:
    def __init__(self, name):
        self.name = name


class _Ctx:
    def __init__(self, name):
        self.message = _Msg(name)


def _result(payload: dict, *, is_error=False, structured=True) -> ToolResult:
    return ToolResult(
        content=[TextContent(type="text", text=json.dumps(payload))],
        structured_content=payload if structured else None,
        is_error=is_error,
    )


def _run(name, result, *, ff=None, raises=False):
    """Exécute le middleware en patchant la résolution de FieldFilter."""
    mw = field_redaction.FieldRedactionMiddleware()

    if raises:
        def _resolve(_service):
            raise RuntimeError("DB down")
    else:
        def _resolve(_service):
            return ff if ff is not None else FieldFilter()

    orig = redaction._resolve_field_filter
    redaction._resolve_field_filter = _resolve
    try:
        async def call_next(_ctx):
            return result
        return asyncio.run(mw.on_call_tool(_Ctx(name), call_next))
    finally:
        redaction._resolve_field_filter = orig


_PROFILE = {
    "first_name": "Jane",
    "last_name": "Doe",
    "email": "jane.doe@example.com",
    "phone": "+33 6 12 34 56 78",
    "photo_url": "https://media.licdn.com/jane.jpg",
    "public_profile_url": "https://linkedin.com/in/janedoe",
    "headline": "Head of Talent",
    "location": "Paris, Île-de-France",
}


def test_candidate_default_redacts_both_channels():
    ff = FieldFilter(rules=_CANDIDATE_PII)
    out = _run("unipile_profile", _result(_PROFILE), ff=ff)

    sc = out.structured_content
    text = json.loads(out.content[0].text)
    for view in (sc, text):
        # identité pseudonymisée (≠ original, non vide)
        assert view["first_name"] != "Jane" and view["first_name"]
        assert view["last_name"] != "Doe" and view["last_name"]
        # email masqué mais format préservé
        assert view["email"] != _PROFILE["email"] and "@" in view["email"]
        # téléphone masqué
        assert view["phone"] != _PROFILE["phone"]
        # ré-identifiants directs supprimés
        assert "photo_url" not in view
        assert "public_profile_url" not in view
        # non sensibles conservés
        assert view["headline"] == "Head of Talent"
        assert view["location"] == "Paris, Île-de-France"
    # cohérence inter-canaux : aucun brut résiduel
    assert sc["first_name"] == text["first_name"]
    assert "Doe" not in out.content[0].text


def test_pseudonym_is_stable():
    ff = FieldFilter(rules=_CANDIDATE_PII)
    a = _run("unipile_profile", _result(dict(_PROFILE)), ff=ff).structured_content
    b = _run("unipile_profile", _result(dict(_PROFILE)), ff=ff).structured_content
    assert a["last_name"] == b["last_name"]  # même source → même pseudonyme


def test_empty_filter_passthrough():
    out = _run("fr_search", _result({"first_name": "Jean"}), ff=FieldFilter())
    assert out.structured_content == {"first_name": "Jean"}


def test_error_result_untouched():
    err = _result({"first_name": "Jean"}, is_error=True)
    out = _run("unipile_profile", err, ff=FieldFilter(rules=_CANDIDATE_PII))
    assert out is err


def test_fail_closed_when_apply_raises():
    class _Boom(FieldFilter):
        @property
        def is_empty(self):
            return False

        def apply(self, _data):
            raise RuntimeError("faker missing")

    out = _run("unipile_profile", _result(dict(_PROFILE)), ff=_Boom())
    assert out.is_error
    assert "Doe" not in out.content[0].text  # aucun brut ne fuit


def test_resolve_failure_withholds_every_service():
    """#1045 : une policy qu'on n'a pas pu LIRE n'est pas une policy absente. Sur un
    échec de résolution, la sortie est retenue pour TOUT service — pas seulement ceux
    qui portent un défaut serveur — et rien du brut ne sort."""
    for name in ("fr_search", "unipile_profile", "data_rows"):
        out = _run(name, _result(dict(_PROFILE)), raises=True)
        assert out.is_error
        assert "Doe" not in out.content[0].text
        assert out.structured_content is None


def test_org_filter_unreadable_serves_nothing_of_the_filtered_data(monkeypatch):
    """#1045, par le chemin RÉEL de résolution (`access.resolve_field_filter`) : une org
    filtre `unipile` (service SANS défaut serveur) ; `get_org_field_filters` lève pour
    une raison étrangère à la rédaction (incident du 21/09). Rien du brut ne sort."""
    sentinelle = "SENTINELLE-NOM-1045"
    politique = {"unipile": {"rules": [{"fields": ["last_name"], "action": "drop"}]}}
    monkeypatch.setattr("oto_mcp.access.current_user_sub_from_token", lambda: "sub-test")
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: 1)
    monkeypatch.setattr("oto_mcp.access.rbac.org_store.get_org_field_filters",
                        lambda org_id: politique)
    monkeypatch.setattr(field_redaction, "_observe_schema", lambda *_a: None)
    payload = dict(_PROFILE, last_name=sentinelle)
    # Témoin : la politique lue masque bien la sentinelle — l'org FILTRE ce service.
    assert sentinelle not in json.dumps(redaction.redact_payload("unipile", dict(payload)))

    def _boom(org_id):
        raise AttributeError("'code' object has no attribute 'co_qualname'")

    monkeypatch.setattr("oto_mcp.access.rbac.org_store.get_org_field_filters", _boom)
    with pytest.raises(redaction.RedactionWithheld):
        redaction.redact_payload("unipile", dict(payload))
    out = asyncio.run(field_redaction.FieldRedactionMiddleware().on_call_tool(
        _Ctx("unipile_profile"), lambda _c: _async(_result(dict(payload)))))
    assert out.is_error and sentinelle not in out.content[0].text


async def _async(value):
    return value
