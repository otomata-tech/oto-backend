"""Garde-fou perf (12/12/2026) : `tools/list` ne recopie plus en profondeur les schémas.

Pourquoi : `CallContextMiddleware.on_list_tools` tourne DANS la boucle et passe chaque
outil servi (~1 000) par `call_axes.inject_schema`, puis, sous un niveau d'accès
restrictif, par `access_level_gate.restrict_schema`. Les deux faisaient un
`copy.deepcopy` du schéma entier pour n'écrire qu'à un ou deux niveaux. En prod
(v1.1002.0), 4 des 14 gels `hang_watch` des 10–11/12 avaient cette pile, ≈1,5 s de
boucle tenue à chaque `tools/list`, pour tout le monde :

    copy.py:220 _deepcopy_dict / copy.py:136 deepcopy / copy.py:196 _deepcopy_list ...
    oto_mcp/call_axes.py:825 inject_schema
    oto_mcp/middleware/call_context.py:158 on_list_tools

Le correctif copie seulement ce qui est écrit (copie-à-l'écriture) ; les sous-schémas
sont PARTAGÉS avec le registre. Ce fichier tient les trois propriétés qui rendent ce
partage sûr :

1. le schéma du registre n'est jamais muté, sous-schémas compris ;
2. la sortie est identique à celle de l'ancienne version (deepcopy) ;
3. aucun des deux n'appelle `copy.deepcopy` — le retour de la rustine casse ici.
"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest
from fastmcp import FastMCP

from oto_mcp import call_axes
from oto_mcp.connectors import access_level_gate, access_levels

OP = access_levels.OP_PARAM


# --- Références : les versions d'avant, à l'identique (deepcopy) ---------------------

def _ancien_inject(parameters, axes):
    params = copy.deepcopy(parameters) if isinstance(parameters, dict) else {
        "type": "object", "properties": {}}
    props = params.setdefault("properties", {})
    for axis in axes:
        props.setdefault(axis.param, dict(axis.schema))
    return params


def _ancien_restrict(parameters, ops):
    params = copy.deepcopy(parameters) if isinstance(parameters, dict) else {}
    prop = (params.get("properties") or {}).get(OP)
    if not isinstance(prop, dict):
        return params
    for branche in [prop, *(prop.get("anyOf") or [])]:
        if isinstance(branche, dict) and isinstance(branche.get("enum"), list):
            branche["enum"] = [v for v in branche["enum"] if v in ops]
    if "default" in prop and prop["default"] not in ops:
        del prop["default"]
        requis = params.setdefault("required", [])
        if OP not in requis:
            requis.append(OP)
    return params


# --- Schémas représentatifs ----------------------------------------------------------

_SCHEMAS = [
    None,
    {"type": "object"},
    {"type": "object", "properties": {}},
    # Outil multiplexé : `op` en enum avec un défaut, sous-objets imbriqués, $defs.
    {"type": "object", "additionalProperties": False, "required": ["query"],
     "properties": {
         OP: {"type": "string", "enum": ["list", "get", "create", "delete"],
              "default": "list"},
         "query": {"type": "object", "properties": {
             "filters": {"type": "array", "items": {"$ref": "#/$defs/Filtre"}}}},
     },
     "$defs": {"Filtre": {"type": "object", "properties": {"champ": {"type": "string"}}}}},
    # `op` en anyOf (enum + null), défaut DANS les ops gardées.
    {"type": "object", "properties": {
        OP: {"anyOf": [{"type": "string", "enum": ["list", "get", "create"]},
                       {"type": "null"}], "default": "get"}}},
    # `op` sans défaut, `required` absent.
    {"type": "object", "properties": {OP: {"type": "string", "enum": ["get", "delete"]}}},
    # Une propriété d'axe déjà déclarée (gardée telle quelle par `inject_schema`).
    {"type": "object", "properties": {"_org": {"type": "integer", "description": "à moi"}}},
]
_OPS = [frozenset({"list", "get"}), frozenset({"get"}), frozenset()]


def _axes():
    return list(call_axes.AXES)


@pytest.mark.parametrize("schema", _SCHEMAS)
@pytest.mark.parametrize("ops", _OPS)
def test_meme_sortie_et_original_intact(schema, ops):
    avant = copy.deepcopy(schema)
    servi = call_axes.inject_schema(schema, _axes())
    assert servi == _ancien_inject(schema, _axes())
    restreint = access_level_gate.restrict_schema(servi, ops)
    assert restreint == _ancien_restrict(_ancien_inject(schema, _axes()), ops)
    # Ni l'original, ni la sortie intermédiaire (servie telle quelle à un autre
    # appelant) n'ont bougé — sous-schémas compris.
    assert schema == avant
    assert servi == _ancien_inject(avant, _axes())


def test_ecrire_dans_la_sortie_au_niveau_copie_ne_touche_pas_l_original():
    schema = copy.deepcopy(_SCHEMAS[3])
    avant = copy.deepcopy(schema)
    servi = call_axes.inject_schema(schema, _axes())
    servi["properties"]["nouveau"] = {}
    servi["required"] = []
    restreint = access_level_gate.restrict_schema(schema, frozenset({"get"}))
    restreint["properties"][OP]["enum"].append("x")
    restreint["required"].append("y")
    assert schema == avant


def test_aucun_deepcopy(monkeypatch):
    """Le retour d'un `copy.deepcopy` (ici ou dans une fonction appelée) casse ici."""
    def interdit(*a, **k):
        raise AssertionError("copy.deepcopy appelé sur le chemin de tools/list")
    monkeypatch.setattr(copy, "deepcopy", interdit)
    for schema in _SCHEMAS:
        servi = call_axes.inject_schema(schema, _axes())
        for ops in _OPS:
            access_level_gate.restrict_schema(servi, ops)


def test_registre_reel_intact_et_sortie_identique():
    """Sur le montage RÉEL (`register_all`) : chaque schéma passe par les deux étapes du
    middleware ; le registre ne bouge pas et la sortie égale celle de la version deepcopy."""
    from oto_mcp.tools import register_all

    m = FastMCP("sans-deepcopy")
    try:
        register_all(m)
    except Exception as e:  # deps optionnelles absentes en CI minimal
        pytest.skip(f"register_all indisponible: {e}")
    tools = asyncio.run(m.list_tools(run_middleware=False))
    avant = {t.name: json.dumps(t.parameters, sort_keys=True) for t in tools}
    ops = frozenset({"list", "get"})
    multiplexes = 0
    for t in tools:
        axes = call_axes.axes_for(t.name)
        servi = call_axes.inject_schema(t.parameters, axes)
        attendu = _ancien_inject(t.parameters, axes)
        # `json.dumps` sans tri : l'ordre des clés servi est tenu aussi.
        assert json.dumps(servi) == json.dumps(attendu), t.name
        if OP in (servi.get("properties") or {}):
            multiplexes += 1
            assert (json.dumps(access_level_gate.restrict_schema(servi, ops))
                    == json.dumps(_ancien_restrict(attendu, ops))), t.name
    assert multiplexes, "aucun outil multiplexé : `restrict_schema` n'a rien exercé"
    apres = {t.name: json.dumps(t.parameters, sort_keys=True) for t in tools}
    assert apres == avant


@pytest.mark.asyncio
async def test_middleware_reel_deux_listings_registre_intact(monkeypatch):
    """Le middleware RÉEL, deux fois, sur le registre réel, sous un niveau d'accès qui
    restreint tout outil multiplexé : le registre ne bouge pas, et le second listing sert
    exactement le premier (aucune écriture d'un listing ne fuit dans le suivant)."""
    from oto_mcp.middleware import call_context as mwmod
    from oto_mcp.middleware.call_context import CallContextMiddleware
    from oto_mcp.tools import register_all

    m = FastMCP("sans-deepcopy-mw")
    try:
        register_all(m)
    except Exception as e:  # deps optionnelles absentes en CI minimal
        pytest.skip(f"register_all indisponible: {e}")
    tools = await m.list_tools(run_middleware=False)
    avant = [json.dumps(t.parameters) for t in tools]
    monkeypatch.setattr(mwmod, "current_user_sub_from_token", lambda: "u")
    monkeypatch.setattr(call_axes, "account_axis_advertised_for", lambda sub: {})
    monkeypatch.setattr(
        access_level_gate, "restricted_ops",
        lambda sub, names: {t.name: frozenset({"list", "get"}) for t in tools
                            if OP in ((t.parameters or {}).get("properties") or {})})

    async def _next(_ctx):
        return tools

    mw = CallContextMiddleware()
    premier = [json.dumps(t.parameters) for t in await mw.on_list_tools(None, _next)]
    second = [json.dumps(t.parameters) for t in await mw.on_list_tools(None, _next)]
    assert premier == second
    assert [json.dumps(t.parameters) for t in tools] == avant
