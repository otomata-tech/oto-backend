"""Les réglages d'un connecteur sont journalisés sans leur valeur.

Règle (`oto_mcp/journal_reglages.py`) : `op`, `connector`, `org_id` et une `key` connue
restent en clair ; tout le reste est une empreinte, et l'erreur se réduit à son code. La
valeur est cherchée dans la ligne ENTIÈRE, arguments et erreur, sur un vrai serveur MCP."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import pathlib
import re

import pytest

from oto_mcp import calllog, journal_reglages, sentry_setup

VALEUR = "valeur-d-essai-0123456789"
OUTIL = "oto_admin_connector_setting"
RACINE = pathlib.Path(__file__).resolve().parent.parent / "oto_mcp"

SET = {"op": "set", "connector": "hubspot", "key": "client_secret"}

APPELS = {
    "value": {**SET, "value": VALEUR},
    "en liste": {**SET, "value": [VALEUR]},
    "en objet": {**SET, "value": {"v": VALEUR}},
    "mal nommé": {**SET, "valeur": VALEUR},
    "mal nommé, imbriqué": {**SET, "reglage": {"client_secret": VALEUR}},
    "dans le nom d'un argument": {**SET, VALEUR: "x"},
    "clé inconnue": {"op": "set", "connector": "hubspot", "key": VALEUR, "value": VALEUR},
    "op inconnue": {"op": VALEUR, "connector": "hubspot"},
    "connecteur inconnu": {"op": "set", "connector": VALEUR, "value": VALEUR},
    "org_id d'un autre type": {**SET, "org_id": VALEUR},
    "cardinalité refusée": {"op": "set", "connector": "hubspot", "key": "cardinality",
                            "value": VALEUR},
}


@pytest.fixture
def serveur(monkeypatch):
    """Le vrai outil des réglages et le vrai `oto_call`, sous le journal des appels."""
    from fastmcp import FastMCP

    import oto_mcp.capabilities  # noqa: F401 — peuple le registre
    from oto_mcp import credentials_store
    from oto_mcp.capabilities import _mcp_adapter
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.capabilities.registry import caps_with_mcp
    from oto_mcp.tools import meta

    lignes: list[dict] = []
    monkeypatch.setattr(credentials_store, "set_app_secret", lambda *a, **k: None)
    cap = next(c for c in caps_with_mcp() if c.mcp == OUTIL)
    cap = dataclasses.replace(
        cap, authz=lambda raw, inp=None: ResolvedCtx(sub="u-1", org_id=None))

    async def sink(row):
        lignes.append(row)

    async def identite():
        return {"sub": "u-1"}

    m = FastMCP("t-reglages")
    meta.register(m)
    m.tool(_mcp_adapter._make_tool(cap), name=OUTIL)
    m.add_middleware(calllog.ToolCallLogger(sink, server="oto", identity=identite))

    def appeler(nom: str, arguments: dict) -> dict:
        from fastmcp import Client

        async def _go():
            async with Client(m) as c:
                r = await c.call_tool(nom, arguments, raise_on_error=False)
                appeler.message = repr((r.content, r.data, r.structured_content))
            while calllog._PENDING:
                await asyncio.gather(*list(calllog._PENDING), return_exceptions=True)
        lignes.clear()
        asyncio.run(_go())
        (ligne,) = [x for x in lignes if x["tool"] == nom]
        return ligne
    return appeler


def _texte(ligne: dict) -> str:
    return json.dumps(ligne, default=str, ensure_ascii=False)


@pytest.mark.parametrize("cas", APPELS)
def test_en_direct(serveur, cas):
    ligne = serveur(OUTIL, APPELS[cas])
    assert VALEUR not in _texte(ligne)
    if not ligne["ok"]:
        assert ligne["error"].startswith("withheld: ")
        assert ligne["error"].endswith("(message withheld)")


@pytest.mark.parametrize("forme", [lambda a: a, json.dumps], ids=["objet", "texte"])
@pytest.mark.parametrize("cas", APPELS)
def test_par_oto_call(serveur, cas, forme):
    ligne = serveur("oto_call", {"name": OUTIL, "arguments": forme(APPELS[cas])})
    assert VALEUR not in _texte(ligne)
    assert ligne["args"]["name"] == OUTIL


@pytest.mark.parametrize("enveloppe", [
    {"name": OUTIL, "arguments": "value=" + VALEUR},
    {"name": OUTIL, "arguments": [VALEUR]},
    {"name": OUTIL, "value": VALEUR},
    {"name": OUTIL, "args": {"value": VALEUR}},
    {"name": "acme_admin_connector_setting", "arguments": APPELS["value"]},
    {"name": "oto_admin_connector_settings", "arguments": APPELS["value"]},
    {"tool": OUTIL, "arguments": APPELS["value"]},
    {"nom": OUTIL, "arguments": APPELS["value"]},
    {"arguments": APPELS["value"]},
    {"name": "oto_call", "arguments": {"name": OUTIL, "arguments": APPELS["value"]}},
    {"name": "oto_call",
     "arguments": json.dumps({"name": OUTIL, "arguments": json.dumps(APPELS["value"])})},
], ids=lambda e: "-".join(e))
def test_une_enveloppe_refusee_avant_l_outil(serveur, enveloppe):
    ligne = serveur("oto_call", enveloppe)
    assert not ligne["ok"]
    assert VALEUR not in _texte(ligne)


def test_un_outil_mal_orthographie(serveur):
    ligne = serveur("oto_admin_connector_settings", APPELS["value"])
    assert not ligne["ok"]
    assert VALEUR not in _texte(ligne)


def test_l_echec_rendu_en_donnee_ne_garde_que_son_code():
    """La ligne d'enveloppe d'une cible en échec, et celle de la cible."""
    arguments = {"name": OUTIL, "arguments": APPELS["value"]}
    assert VALEUR not in calllog._erreur_de_l_enveloppe(f"got {VALEUR}", arguments)
    assert (calllog.erreur_journalisable(OUTIL, RuntimeError(f"got {VALEUR}"), {})
            == "withheld: RuntimeError (message withheld)")


REFUS = {
    "cardinalité": {"key": "cardinality", "value": VALEUR},
    "clé exigée": {"key": "runner.org_key_required", "value": VALEUR},
    "liste d'opérations": {"connector": "forager", "key": "platform.ops", "value": VALEUR},
    "à la place du connecteur": {"connector": VALEUR, "value": "x"},
    "à la place de l'opération": {"op": VALEUR, "value": "x"},
    "à la place de la clé, sans valeur": {"key": f"secret-{VALEUR}", "value": " "},
    "à la place de la clé, avec org": {"key": f"secret-{VALEUR}", "value": "x", "org_id": 3},
}


@pytest.mark.parametrize("cas", REFUS)
def test_un_refus_ne_laisse_la_valeur_nulle_part(serveur, caplog, cas):
    import sentry_sdk
    miettes: list = []
    client = sentry_sdk.Client(before_breadcrumb=lambda c, h: miettes.append(c) or c)
    arguments = {"op": "set", "connector": "hubspot", **REFUS[cas]}
    with caplog.at_level("DEBUG"), sentry_sdk.new_scope() as portee:
        portee.set_client(client)
        ligne = serveur(OUTIL, arguments)
    assert not ligne["ok"]
    assert VALEUR not in _texte(ligne)
    assert VALEUR not in serveur.message, "message"
    assert VALEUR not in caplog.text + "".join(repr(r.args) for r in caplog.records)
    assert VALEUR not in repr(miettes)


def test_une_recette_qui_nomme_l_outil():
    args = calllog.truncated_args({"op": "sample", "tool": OUTIL,
                                   "arguments": APPELS["value"]}, tool="oto_recipe")
    assert VALEUR not in _texte(args)


def test_l_outil_refuse_une_cle_de_forme_secrete(serveur):
    ligne = serveur(OUTIL, APPELS["value"])
    assert ligne["error"] == "withheld: secret_by_rest_only (message withheld)"


@pytest.mark.parametrize("canal,op", [("rest", "set"), ("mcp", "clear")])
def test_la_voie_rest_pose_et_l_outil_retire(monkeypatch, canal, op):
    from oto_mcp import credentials_store
    from oto_mcp.capabilities import platform_connectors as pc
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.connectors import cardinality
    poses: list = []
    monkeypatch.setattr(cardinality, "overrides_snapshot", dict)
    monkeypatch.setattr(credentials_store, "set_app_secret",
                        lambda *a, **k: poses.append(("set", *a)))
    monkeypatch.setattr(credentials_store, "clear_app_secret",
                        lambda *a, **k: poses.append(("clear", *a)) or True)
    r = pc._connector_setting(ResolvedCtx(sub="u-1", org_id=None, channel=canal),
                              pc.ConnectorSettingInput(**{**APPELS["value"], "op": op}))
    assert r["changed"] and poses[0][:3] == (op, "hubspot", "client_secret")


APPLICATIONS = sorted(f.stem for f in RACINE.glob("auth/*.py")
                      if "import commande" in f.read_text(encoding="utf-8"))


@pytest.mark.parametrize("module", APPLICATIONS)
def test_un_reglage_manquant_renvoie_vers_la_voie_rest(monkeypatch, caplog, module):
    import importlib

    from oto_mcp.auth import app_instance
    monkeypatch.setattr(app_instance, "reglages", lambda connector, cles: {})
    monkeypatch.setattr(app_instance, "manquantes", lambda connector, cles: list(cles))
    with pytest.raises(RuntimeError) as e:
        importlib.import_module(f"oto_mcp.auth.{module}").app()
    # Microsoft's refusal is shown as is on the person's card: the operator's gesture
    # goes to the logs instead, and the refusal names neither route nor tool.
    geste = caplog.text if module == "microsoft" else str(e.value)
    assert f"POST {journal_reglages.ROUTE}" in geste
    assert f'"connector": "{module}"' in geste
    assert OUTIL not in geste and OUTIL not in str(e.value)


def test_aucun_mode_d_emploi_ne_passe_par_l_outil():
    """Seule exception : une clé publique par conception (`EXCEPTIONS_PUBLIQUES`)."""
    from oto_mcp.db.connector_settings import EXCEPTIONS_PUBLIQUES
    fautes = {}
    for f in [*RACINE.rglob("*.py"), *RACINE.rglob("*.md"), *RACINE.parent.glob("docs/**/*.md")]:
        texte = f.read_text(encoding="utf-8")
        for m in re.finditer(OUTIL + r"[\s(`]+op=.?set.{0,40}?connector=[\"']?(\w+)", texte, re.S):
            if m[1] not in {c for c, _ in EXCEPTIONS_PUBLIQUES}:
                fautes.setdefault(str(f.relative_to(RACINE.parent)), []).append(m[1])
    assert fautes == {}


def test_ce_qui_reste_lisible():
    args = calllog.truncated_args({**APPELS["value"], "org_id": 12}, tool=OUTIL)
    assert {k: v for k, v in args.items() if k != "value"} == {**SET, "org_id": 12}
    assert args["value"].startswith("#")
    enveloppe = calllog.truncated_args({"name": OUTIL, "arguments": APPELS["value"]},
                                       tool="oto_call")
    assert "'connector': 'hubspot'" in enveloppe["arguments"]
    assert "'key': 'client_secret'" in enveloppe["arguments"]


@pytest.mark.parametrize("outil,arguments", [
    ("data_write", {"rows": [{"connector": "a", "key": "b", "value": "c"}]}),
    ("oto_call", {"name": "data_write", "arguments": {"key": "b", "connector": "c"}}),
    ("oto_call", {"name": "oto_doc", "arguments": {"body_md": f"voir {OUTIL}"}}),
    ("threecx_act", {"resource": "connector_settings", "arguments": {"a": "b"}}),
    ("nextmotion_setting", {"op": "list"}),
])
def test_un_autre_appel_garde_ses_arguments(outil, arguments):
    assert journal_reglages.arguments_reduits(outil, arguments) is None


def test_aucun_autre_outil_servi_n_est_pris_pour_celui_des_reglages():
    import oto_mcp.capabilities  # noqa: F401
    from oto_mcp.capabilities.registry import caps_with_mcp
    assert [c.mcp for c in caps_with_mcp()
            if journal_reglages.est_un_reglage(c.mcp)] == [OUTIL]


# ── Sentry : ni message ni corps ─────────────────────────────────────────────

@pytest.mark.parametrize("event", [
    {"tags": {"mcp.tool": OUTIL}},
    {"request": {"url": "https://exemple.test/api/admin/connectors/settings",
                 "data": {"value": VALEUR}, "query_string": f"value={VALEUR}"}},
], ids=["outil", "route"])
def test_sentry_ne_recoit_pas_la_valeur(event):
    event = {**event, "exception": {"values": [{"type": "X", "value": f"got {VALEUR}"}]},
             "breadcrumbs": {"values": [{"message": VALEUR}]}}
    assert VALEUR not in _texte(sentry_setup._before_send(event, {}))


def test_la_route_est_celle_de_la_capacite():
    import oto_mcp.capabilities  # noqa: F401
    from oto_mcp.capabilities.registry import caps_with_mcp
    cap = next(c for c in caps_with_mcp() if c.mcp == OUTIL)
    assert cap.rest.path == journal_reglages.ROUTE
