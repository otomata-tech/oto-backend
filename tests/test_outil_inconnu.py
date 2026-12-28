"""Ce que le journal garde d'un appel dont l'outil n'est pas au catalogue, et la ligne
inchangée de tout outil qui y est, même absent de la liste servie (`outils_connus`)."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest

from oto_mcp import calllog, outils_connus
from oto_mcp.tools import meta

VALEUR = "valeur-d-essai-0123456789"
CLE = "sk_live_abcdefgh"
#: `secret` et `op` sont des champs qu'un outil du banc déclare ; `cadre` non.
RECUS = {"op": VALEUR, "secret": VALEUR, "cadre": VALEUR, VALEUR: "x"}
REDUITS = {"op": f"[not kept: {len(VALEUR)} characters]",
           "secret": f"[not kept: {len(VALEUR)} characters]", "_undeclared": 2}
ERREUR = "withheld: unknown_tool (message withheld)"


@pytest.fixture
def banc():
    """Un serveur : `oto_call`, un outil servi, un masqué, un d'un serveur monté dessous."""
    from fastmcp import Client, FastMCP

    from oto_mcp import refus_journal
    refus_journal.installer()
    lignes: list[dict] = []

    async def sink(row):
        lignes.append(row)

    m, dessous = FastMCP("t-inconnu"), FastMCP("dessous")
    meta.register(m)

    async def outil(op: str = "", secret: str = "", note: str = "") -> dict:
        return {"ok": True}
    m.tool(outil, name="linear_webhook")
    m.tool(outil, name="gmail_message")
    dessous.tool(outil, name="distant_outil")
    m.mount(dessous)
    m.disable(names={"gmail_message"})
    m.add_middleware(calllog.ToolCallLogger(sink, server="oto"))

    def appeler(nom, arguments) -> dict:
        async def _go():
            async with Client(m) as c:
                await c.call_tool(nom, arguments, raise_on_error=False)
            while calllog._PENDING:
                await asyncio.gather(*list(calllog._PENDING), return_exceptions=True)
        lignes.clear()
        asyncio.run(_go())
        (ligne,) = [x for x in lignes if x["tool"] != "initialize"
                    and x.get("kind") != "protocol"][-1:]
        return ligne
    appeler.serveur, appeler.lignes = m, lignes
    return appeler


def _sans_client(ligne):
    return {k: v for k, v in (ligne["args"] or {}).items() if k != "_client"}


@pytest.mark.parametrize("nom", ["linear_webhok", "gmail_mesage", "linear_secret"])
def test_en_direct(banc, caplog, nom):
    with caplog.at_level(logging.DEBUG):
        ligne = banc(nom, RECUS)
    assert ligne["tool"] == nom and _sans_client(ligne) == REDUITS
    assert ligne["error"] == ERREUR and not ligne["ok"]
    assert VALEUR not in json.dumps(ligne, default=str)
    assert VALEUR not in "\n".join(f"{r.getMessage()} {r.exc_text}" for r in caplog.records
                                   if r.name.startswith(("oto_mcp", "fastmcp")))


@pytest.mark.parametrize("forme", [lambda a: a, json.dumps], ids=["objet", "texte"])
def test_par_un_relais(banc, forme):
    ligne = banc("oto_call", {"name": "linear_webhok", "arguments": forme(RECUS), "autre": VALEUR})
    assert ligne["tool"] == "oto_call" and ligne["error"] == ERREUR
    assert _sans_client(ligne) == {"name": "linear_webhok", "arguments": str(REDUITS),
                                   "_undeclared": 1}


def test_la_cible_absente_et_le_texte_illisible(banc):
    ligne = banc("oto_call", {"arguments": RECUS, "tool": "linear_webhook"})
    assert _sans_client(ligne) == {"arguments": str(REDUITS), "_undeclared": 1}
    ligne = banc("oto_call", {"name": "linear_webhok", "arguments": VALEUR})
    assert _sans_client(ligne)["arguments"] == f"[not kept: {len(VALEUR)} characters]"


@pytest.mark.parametrize("nom", [CLE, "ghp_webhook", "linear_a1b2c3d4",
                                 "linear_" + "z" * 20, "abcdefghijkl", VALEUR, "Linear_Webhok",
                                 '{"name": "linear_webhook"}', "linear_" * 12 + "webhook"])
def test_un_nom_qui_n_a_pas_la_forme_d_un_outil_ne_laisse_que_sa_taille(banc, nom):
    taille = f"[not kept: {len(nom)} characters]"
    assert banc(nom, {})["tool"] == taille
    ligne = banc("oto_call", {"name": nom, "arguments": {}})
    assert ligne["args"]["name"] == taille and nom not in json.dumps(ligne, default=str)


def test_une_recette(banc):
    contexte = _contexte(banc, "oto_recipe", {"op": "sample", "tool": "linear_webhok",
                                              "arguments": RECUS})
    outil, args = asyncio.run(outils_connus.reduire(contexte))
    assert VALEUR not in json.dumps(args) and args["tool"] == "linear_webhok"
    corps = {"tool": "linear_webhok", "arguments": RECUS, "note": VALEUR}
    for recu in (corps, json.dumps(corps)):
        contexte = _contexte(banc, "oto_recipe", {"op": "propose", "recipe": recu})
        outil, args = asyncio.run(outils_connus.reduire(contexte))
        assert outil == "oto_recipe" and VALEUR not in json.dumps(args)


def _contexte(banc, nom, arguments):
    from types import SimpleNamespace as N
    serveur = banc.serveur
    if nom == "oto_recipe":
        async def oto_recipe(op: str, tool: str = "", arguments: dict = None,
                             recipe: dict = None) -> dict:
            return {}
        serveur.tool(oto_recipe)
    return N(message=N(name=nom, arguments=arguments), fastmcp_context=N(fastmcp=serveur))


MESSAGE = {"op": "send", "to": "quelqu.un@exemple.test", "subject": "objet-d-essai",
           "body": "corps-d-essai"}


@pytest.mark.parametrize("relaye", [None, dict, json.dumps], ids=["direct", "relayé", "texte"])
@pytest.mark.parametrize("nom", ["gmail_compose", "whatsapp_send", "oto_kb", "gmail_inventee"])
def test_un_nom_retire_ou_invente(banc, caplog, nom, relaye):
    """Les champs restent nommés quand un outil du catalogue les déclare ; aucune valeur."""
    from oto_mcp import outils_retires

    async def envoi(op: str = "", to: str = "", subject: str = "", body: str = "") -> dict:
        return {}
    for acteur in ("gmail_act", "whatsapp_act"):
        banc.serveur.tool(envoi, name=acteur)
    if nom != "gmail_inventee":
        assert nom in outils_retires.RETIRES
    with caplog.at_level(logging.DEBUG):
        ligne = (banc(nom, MESSAGE) if relaye is None
                 else banc("oto_call", {"name": nom, "arguments": relaye(MESSAGE)}))
    tailles = {k: f"[not kept: {len(v)} characters]" for k, v in MESSAGE.items()}
    args = _sans_client(ligne)
    if relaye is None:
        assert ligne["tool"] == nom and args == tailles
    else:
        assert args == {"name": nom, "arguments": str(tailles)}
    assert ligne["error"] == ERREUR and not ligne["ok"]
    ecrit = json.dumps(banc.lignes, default=str) + "\n".join(
        f"{r.getMessage()} {r.exc_text}" for r in caplog.records
        if r.name.startswith(("oto_mcp", "fastmcp")))
    assert not [v for v in list(MESSAGE.values())[1:] if v in ecrit]


# --- Un outil réel garde sa ligne ----------------------------------------------------

@pytest.mark.parametrize("nom", ["linear_webhook", "gmail_message", "distant_outil"],
                         ids=["servi", "désactivé ou non installé", "serveur monté dessous"])
@pytest.mark.parametrize("relaye", [False, True])
def test_un_outil_reel(banc, nom, relaye):
    recus = {"op": "list", "note": "une note"}
    ligne = banc("oto_call", {"name": nom, "arguments": recus}) if relaye else banc(nom, recus)
    args = _sans_client(ligne)
    assert args == ({"name": nom, "arguments": str(recus)} if relaye else recus)
    assert ligne["tool"] == ("oto_call" if relaye else nom)
    assert "withheld" not in (ligne["error"] or "")


def test_un_outil_monte_apres_coup(banc):
    async def outil(op: str = "") -> dict:
        return {}
    assert banc("linear_issue", {"op": "x"})["error"] == ERREUR
    banc.serveur.tool(outil, name="linear_issue")
    assert _sans_client(banc("linear_issue", {"op": "x"})) == {"op": "x"}


def _catalogue_servi():
    from fastmcp.server.providers.base import Provider

    from oto_mcp.server import _build_mcp
    return outils_connus.Catalogue.de(
        asyncio.run(Provider.list_tools(_build_mcp("noauth"))))


def test_le_catalogue_du_serveur():
    """Sur le vrai montage : tout nom monté est connu et se garde, un nom déprécié et
    un nom au préfixe d'un tenant aussi. Un connecteur privé l'est en base : ses outils sont
    montés comme les autres."""
    from dataclasses import replace

    from oto_mcp import deprecations
    c = _catalogue_servi()
    assert not [n for n in c.noms if c.inconnu(n)]
    assert [n for n in c.noms if c.nom(n) != n] == []
    assert c.inconnu("github_pat_webhook") and c.nom("github_pat_webhook").startswith("[not kept")
    for ancien in deprecations.TOOLS:
        assert not c.inconnu(ancien)
    assert c.inconnu("acme_doc")
    from oto_mcp import outils_retires
    assert [n for n in outils_retires.RETIRES if not c.inconnu(n) or c.nom(n) != n] == []
    assert not replace(c, prefixe="acme").inconnu("acme_doc")


def test_un_nom_au_prefixe_du_tenant(banc, monkeypatch):
    """L'identité, qui se lit parfois en base, ne se demande que pour un nom absent du
    catalogue, et hors de la boucle d'événements."""
    import threading

    from oto_mcp import tool_alias
    from oto_mcp.auth import hooks
    fils = []
    monkeypatch.setattr(hooks, "current_user_sub_from_token",
                        lambda: fils.append(threading.current_thread()) or "sub-essai")
    monkeypatch.setattr(tool_alias, "prefix_for", lambda sub: "acme" if sub else "")

    async def outil(op: str = "") -> dict:
        return {}
    banc.serveur.tool(outil, name="oto_doc")

    async def juger(nom):
        return (await outils_connus.reduire(_contexte(banc, nom, {"op": "x"}))) is not None
    fils.clear()
    assert asyncio.run(juger("oto_doc")) is False and fils == []
    assert asyncio.run(juger("acme_doc")) is False and asyncio.run(juger("acme_dic")) is True
    assert fils and threading.main_thread() not in fils

    def illisible():
        raise RuntimeError("identité illisible")
    monkeypatch.setattr(hooks, "current_user_sub_from_token", illisible)
    assert asyncio.run(juger("acme_doc")) is True


def test_un_connecteur_dont_rien_n_est_monte(banc):
    """Le banc ne monte aucun outil de ce connecteur : ses noms y sont inconnus."""
    from oto_mcp import providers
    from oto_mcp.tool_visibility import namespace_of
    nom = "stripe_webhook"
    assert providers.connector_for_namespace(namespace_of(nom)) is not None
    ligne = banc(nom, RECUS)
    assert ligne["tool"] == nom and _sans_client(ligne) == REDUITS
    assert ligne["error"] == ERREUR and VALEUR not in json.dumps(ligne, default=str)
    ligne = banc("oto_call", {"name": nom, "arguments": RECUS})
    assert _sans_client(ligne) == {"name": nom, "arguments": str(REDUITS)}
    assert ligne["error"] == ERREUR


def test_la_cle_reservee_n_est_pas_un_argument():
    from oto_mcp.db import journal_calls
    assert f"'{journal_calls.ARGS_UNDECLARED_KEY}'" in journal_calls.ARG_KEYS_SQL
