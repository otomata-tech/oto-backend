"""Les arguments d'un appel relayé sont journalisés selon la règle de l'outil visé, qu'ils
arrivent en objet ou en texte JSON (`oto_mcp/appels_relayes.py`)."""
from __future__ import annotations

import ast
import asyncio
import json
import logging
import pathlib

import pytest

from oto_mcp import appels_relayes, calllog, db, journal_reglages, journal_secrets
from oto_mcp.tools import meta

pytestmark = pytest.mark.usefixtures("contenus_deux_positions")

VALEUR = "valeur-d-essai-0123456789"
CIBLE = "linear_webhook"
RACINE = pathlib.Path(__file__).resolve().parent.parent / "oto_mcp"
ARGS = {"op": "create", "secret": VALEUR}
IMBRIQUES = {"op": "connect", "smtp_imap": {"smtp_password": VALEUR}}


def _texte(ligne) -> str:
    return json.dumps(ligne, default=str, ensure_ascii=False)


@pytest.fixture
def appeler():
    """Le vrai `oto_call` sous le journal des appels ; rend sa ligne."""
    from fastmcp import Client, FastMCP

    from oto_mcp import refus_journal
    refus_journal.installer()               # comme au démarrage du serveur
    lignes: list[dict] = []

    async def sink(row):
        lignes.append(row)

    m = FastMCP("t-relais")
    meta.register(m)

    async def cible(op: str = "", secret: str = "", smtp_imap: dict = None) -> dict:
        raise RuntimeError("refus d'essai")
    for nom in (CIBLE, "lemlist_mailbox"):     # un outil non monté est inconnu
        m.tool(cible, name=nom)
    m.add_middleware(calllog.ToolCallLogger(sink, server="oto"))

    def _appeler(arguments):
        async def _go():
            async with Client(m) as c:
                await c.call_tool("oto_call", arguments, raise_on_error=False)
            while calllog._PENDING:
                await asyncio.gather(*list(calllog._PENDING), return_exceptions=True)
        lignes.clear()
        asyncio.run(_go())
        (ligne,) = [x for x in lignes if x["tool"] == "oto_call"]
        return ligne
    return _appeler


def test_un_texte_se_masque_comme_l_objet():
    for nom, args in ((CIBLE, ARGS), ("lemlist_mailbox", IMBRIQUES)):
        objet, texte = (calllog.truncated_args({"name": nom, "arguments": a}, tool="oto_call")
                        for a in (args, json.dumps(args)))
        assert objet == texte
        assert VALEUR not in _texte(texte) and journal_secrets.mask(VALEUR) in texte["arguments"]


ILLISIBLES = {
    "coupé": json.dumps(ARGS)[:-1],
    "autre forme": f"secret={VALEUR}",
    "deux fois en texte": json.dumps(json.dumps(ARGS)),
    "liste": [ARGS],
    "liste en texte": json.dumps([ARGS]),
    "trop long": json.dumps({**ARGS, "reste": "x" * 200_000}),
    "trop imbriqué": "[" * 50_000 + VALEUR,
}


@pytest.mark.parametrize("cas", ILLISIBLES)
def test_ce_qui_ne_se_lit_pas_ne_laisse_que_sa_taille(appeler, cas):
    recu = ILLISIBLES[cas]
    ligne = appeler({"name": CIBLE, "arguments": recu})
    assert ligne["args"]["arguments"] == f"[not kept: {len(str(recu))} characters]"
    assert not ligne["ok"] and VALEUR not in _texte(ligne)


@pytest.mark.parametrize("enveloppe", [
    {"name": CIBLE, "arguments": json.dumps(ARGS)},
    {"name": "lemlist_mailbox", "arguments": json.dumps(
        {"op": "connect", "smtp_imap": json.dumps(IMBRIQUES["smtp_imap"])})},
    {"name": CIBLE, "secret": VALEUR},
    {"name": CIBLE, "args": json.dumps(ARGS)},
    {"name": "oto_call", "arguments": {"name": CIBLE, "arguments": ARGS}},
    {"name": "oto_call", "arguments": json.dumps({"name": CIBLE, "arguments": json.dumps(ARGS)})},
    {"tool": CIBLE, "arguments": ARGS},
    {"arguments": ARGS},
    {"name": json.dumps({"name": CIBLE, "arguments": ARGS})},
    {"name": {"name": CIBLE, "arguments": ARGS}},
], ids=range(10))
def test_ni_la_ligne_ni_les_journaux_ne_gardent_la_valeur(appeler, caplog, enveloppe):
    with caplog.at_level(logging.DEBUG):
        ligne = appeler(enveloppe)
    assert not ligne["ok"] and ligne["error"]
    assert VALEUR not in _texte(ligne)
    ecrits = [f"{r.getMessage()} {r.exc_text}" for r in caplog.records
              if r.name.startswith(("oto_mcp", "fastmcp"))]
    assert VALEUR not in "\n".join(ecrits)


def test_un_refus_de_validation_nomme_le_champ_et_le_type(appeler):
    ligne = appeler({"name": CIBLE, "arguments": json.dumps(ARGS)})
    assert "arguments" in ligne["error"] and "[type=dict_type]" in ligne["error"]


def test_un_refus_direct_ne_recopie_pas_la_valeur():
    from pydantic import BaseModel, ValidationError

    class Entree(BaseModel):
        op: str
        secret: int
    with pytest.raises(ValidationError) as e:
        Entree(secret=VALEUR)
    assert VALEUR in str(e.value)
    trace = calllog.erreur_journalisable(CIBLE, e.value, {"secret": VALEUR})
    assert VALEUR not in trace and "missing" in trace and "int_parsing" in trace


def test_une_lecture_sensible_visee_en_texte_tait_son_erreur(monkeypatch):
    from oto_mcp.lectures_sensibles import garde
    monkeypatch.setattr(garde, "sans_conservation", lambda o: o == "outil_reserve")
    ecriture = {"via": "outil_reserve", "datastore": 3, "row": {"nom": VALEUR}}
    for a in (ecriture, json.dumps(ecriture)):
        enveloppe = {"name": "data_write", "arguments": a}
        assert VALEUR not in _texte(calllog.truncated_args(enveloppe, tool="oto_call"))
        erreur = calllog.erreur_journalisable("oto_call", RuntimeError(VALEUR), enveloppe)
        assert VALEUR not in erreur and "message withheld" in erreur


def test_le_suivi_des_erreurs_ne_recoit_rien_d_un_relais_refuse():
    import sentry_sdk

    from oto_mcp.sentry_setup import SentryToolErrorMiddleware
    envois: list = []

    class Collecteur(sentry_sdk.transport.Transport):
        def capture_envelope(self, enveloppe):
            envois.append(enveloppe.serialize().decode("utf-8", "replace"))

    class Contexte:
        class message:
            name = "oto_call"
            arguments = {"name": CIBLE, "arguments": json.dumps(ARGS)}

    from fastmcp import FastMCP
    from fastmcp.exceptions import ValidationError as Refus
    m = FastMCP("t-relais")
    meta.register(m)

    async def _refuser(contexte):
        outil = await m.get_tool("oto_call")
        await outil.run(contexte.message.arguments)
    with sentry_sdk.isolation_scope() as portee:
        portee.set_client(sentry_sdk.Client(dsn="https://k@exemple.test/1",
                                            transport=Collecteur()))
        with pytest.raises(Refus):
            asyncio.run(SentryToolErrorMiddleware().on_call_tool(Contexte, _refuser))
    assert VALEUR not in "".join(envois)


# --- Chaque endroit qui relaie ------------------------------------------------------

CORPS = {"tool": CIBLE, "arguments": ARGS, "source": {"items": "x"}}
BLOC = {"type": "tool_use", "id": "a", "name": CIBLE, "input": ARGS}

#: (outil, arguments) : un exemplaire par argument d'un outil servi qui porte un appel.
PORTEURS = {
    ("oto_call", "arguments"): {"name": CIBLE, "arguments": ARGS},
    ("oto_recipe", "arguments"): {"op": "sample", "tool": CIBLE, "arguments": ARGS},
    ("oto_recipe", "recipe"): {"op": "propose", "slug": "r", "recipe": CORPS},
    ("oto_run_thread", "content"): {"op": "append", "content": {"tool_calls": [
        {"id": "a", "function": {"name": CIBLE, "arguments": json.dumps(ARGS)}}]}},
    ("oto_run_thread", "provider_raw"): {"op": "append", "provider_raw": {"content": [BLOC]}},
}

#: Les arguments libres qui ne portent PAS l'appel d'un outil d'oto.
HORS_RELAIS = {
    **{(o, "arguments"): "les paramètres d'une opération du standard téléphonique"
       for o in ("threecx_config", "threecx_act")},
    ("amplemarket_act", "call"): "la fiche d'un appel téléphonique",
    **{("api_act", a): "les paramètres d'une API extérieure" for a in ("args", "params")},
    ("oto_recipe", "params"): "des valeurs nommées par l'auteur de la recette",
    ("oto_trigger", "recipe"): "une recette publiée et ses valeurs, sans outil nommé",
    ("oto_function", "input"): "l'entrée d'un code, sans outil nommé",
    ("oto_org_settings", "payload"): "un réglage d'org",
    **{(o, "payload"): "les champs d'une fiche" for o in ("brevo_crm_create",
                                                          "brevo_crm_update")},
    ("notion_create_page", "content"): "les blocs d'une page",
}
#: Les noms sous lesquels un argument libre peut porter un appel.
NOMS_DE_PORTEUR = {"arguments", "args", "input", "tool_input", "recipe", "call", "calls",
                   "steps", "payload", "content", "provider_raw"}


@pytest.mark.parametrize("porteur", PORTEURS, ids=".".join)
def test_chaque_porteur_en_objet_et_en_texte(porteur):
    outil, champ = porteur
    objet = PORTEURS[porteur]
    for a in (objet, {**objet, champ: json.dumps(objet[champ])}):
        assert VALEUR not in _texte(calllog.truncated_args(a, tool=outil))
        assert VALEUR in _texte(a), "l'essai ne prouve rien"


def test_un_reglage_porte_par_une_recette_suit_sa_regle():
    corps = {"tool": "oto_admin_connector_setting",
             "arguments": {"op": "set", "connector": "hubspot", "value": VALEUR}}
    for r in (corps, json.dumps(corps)):
        args = calllog.truncated_args({"op": "propose", "recipe": r}, tool="oto_recipe")
        assert VALEUR not in _texte(args)


@pytest.mark.parametrize("args", [ARGS, {"cadre": json.dumps(ARGS)}], ids=["objet", "texte"])
def test_la_ligne_de_la_cible(monkeypatch, args):
    """La ligne qu'écrit `executer_cible`, pour chacun des modules qui l'appellent."""
    lignes: list = []
    monkeypatch.setattr(db, "insert_tool_call", lignes.append)
    monkeypatch.setattr(meta.access, "current_org", lambda sub: 7)
    asyncio.run(meta._trace_target_call("u-1", CIBLE, dict(args), True, None, 1))
    assert VALEUR not in _texte(lignes[0]["args"])


def _porte_un_objet(schema: dict) -> bool:
    if "anyOf" in schema:
        return any(_porte_un_objet(s) for s in schema["anyOf"])
    return schema.get("type") in (None, "object") or (
        schema.get("type") == "array" and _porte_un_objet(schema.get("items") or {}))


def test_aucun_outil_servi_ne_relaie_sans_etre_couvert():
    """Un nouvel argument libre au nom d'un porteur se range ici : porteur, avec son
    exemplaire, ou hors relais, avec sa raison."""
    from oto_mcp.server import _build_mcp
    outils = asyncio.run(_build_mcp("noauth").list_tools(run_middleware=False))
    trouves = {(t.name, a) for t in outils
               for a, s in ((t.parameters or {}).get("properties") or {}).items()
               if _porte_un_objet(s) and (a in NOMS_DE_PORTEUR or (t.name, a) in HORS_RELAIS)}
    assert trouves == set(PORTEURS) | set(HORS_RELAIS)
    declares = {(o, a) for o, r in appels_relayes.RELAIS.items() for a in r.portes}
    assert declares <= set(PORTEURS)


#: Les modules qui font tourner un outil depuis le serveur, et ce qu'ils journalisent.
MODULES = {
    "tools/meta.py": "la ligne de la cible (`_trace_target_call`)",
    "middleware/error_envelope.py": "résout l'outil en échec pour juger son effet, sans le lancer",
    "recipes/moteur.py": "par `executer_cible`",
    "recipes/pont.py": "par `moteur._appeler`",
    "waterfall/appel.py": "par `executer_cible`",
    "capabilities/copilot/outils.py": "par `executer_cible`",
    "capabilities/tools_me.py": "face REST : la ligne de route, sans arguments",
}
_LANCEURS = {"executer_cible", "resoudre_outil", "_tool_by_name"}


def test_aucun_module_ne_lance_un_outil_sans_etre_releve():
    trouves = set()
    for f in RACINE.rglob("*.py"):
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if not isinstance(n, ast.Call):
                continue
            nom = getattr(n.func, "attr", None) or getattr(n.func, "id", None)
            sur = getattr(getattr(n.func, "value", None), "id", None)
            if nom in _LANCEURS or (nom == "run" and sur == "tool"):
                trouves.add(f.relative_to(RACINE).as_posix())
    assert trouves == set(MODULES)


def test_un_appel_ordinaire_garde_ses_arguments():
    assert calllog.truncated_args({"name": "fr_get", "arguments": {"siren": "1"}},
                                  tool="oto_call") == {"name": "fr_get",
                                                       "arguments": "{'siren': '1'}"}
    ligne = {"name": "Marie", "input": "bonjour", "note": "[Prénom] suite"}
    assert calllog.truncated_args(ligne, tool="data_write") == ligne
    assert calllog.truncated_args({"text": "[Prénom] suite"}, tool=CIBLE) == {
        "text": "[Prénom] suite"}
    assert "oto_admin_connector_setting" not in appels_relayes.RELAIS
    assert journal_reglages.est_un_reglage("oto_admin_connector_setting")
