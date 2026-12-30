"""Ce que le journal garde d'un appel dont l'outil n'est pas au catalogue, et la ligne
inchangée de tout outil qui y est, même absent de la liste servie (`outils_connus`)."""
from __future__ import annotations

import asyncio
import json
import logging
import random

import pytest

from oto_mcp import calllog, outils_connus
from oto_mcp.tools import meta

pytestmark = pytest.mark.usefixtures("contenus_deux_positions")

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


@pytest.mark.parametrize("nom", [["linear_webhook"], {"name": "linear_webhook"}, 5, True])
def test_un_nom_qui_n_est_pas_un_texte(banc, nom):
    """L'appel est refusé comme avant, et sa ligne s'écrit."""
    ligne = banc("oto_call", {"name": nom, "arguments": RECUS})
    assert ligne["tool"] == "oto_call" and not ligne["ok"] and ligne["error"] == ERREUR
    assert _sans_client(ligne) == {"name": f"[not kept: {len(str(nom))} characters]",
                                   "arguments": str(REDUITS)}


def test_une_recette(banc):
    contexte = _contexte(banc, "oto_recipe", {"op": "sample", "tool": "linear_webhok",
                                              "arguments": RECUS})
    outil, args, _ = asyncio.run(outils_connus.reduire(contexte))
    assert VALEUR not in json.dumps(args) and args["tool"] == "linear_webhok"
    corps = {"tool": "linear_webhok", "arguments": RECUS, "note": VALEUR}
    for recu in (corps, json.dumps(corps)):
        contexte = _contexte(banc, "oto_recipe", {"op": "propose", "recipe": recu})
        outil, args, _ = asyncio.run(outils_connus.reduire(contexte))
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


@pytest.mark.parametrize("echoue", [False, True])
@pytest.mark.parametrize("relaye", [False, True])
def test_un_catalogue_illisible_n_arrete_pas_l_appel(banc, monkeypatch, caplog, relaye, echoue):
    from fastmcp.server.providers.base import Provider
    vus = []

    async def envoi(op: str = "", secret: str = "") -> dict:
        vus.append((op, secret))
        if echoue:
            raise RuntimeError(f"refus de {secret}")
        return {"ok": True}
    banc.serveur.tool(envoi, name="linear_envoi")
    lister, pannes = Provider.list_tools, []

    async def en_panne(self, *a, **k):
        if not pannes:                 # la lecture du journal, la première de l'appel
            pannes.append(1)
            raise RuntimeError(f"panne {VALEUR}")
        return await lister(self, *a, **k)
    monkeypatch.setattr(Provider, "list_tools", en_panne)
    outils_connus._CATALOGUES.clear()
    recus = {"op": "x", "secret": VALEUR}
    with caplog.at_level(logging.DEBUG, logger="oto_mcp.outils_connus"):
        ligne = (banc("oto_call", {"name": "linear_envoi", "arguments": recus}) if relaye
                 else banc("linear_envoi", recus))
    assert vus == [("x", VALEUR)] and pannes
    assert ligne["tool"] == ("oto_call" if relaye else "linear_envoi")
    assert _sans_client(ligne) == {"_undeclared": 2} and ligne["ok"] is not echoue
    if echoue:
        assert ligne["error"].endswith("(message withheld)") and "unknown" not in ligne["error"]
    else:
        assert ligne["error"] is None
    dit = [r for r in caplog.records if r.name == "oto_mcp.outils_connus"]
    assert [r.levelname for r in dit] == ["WARNING"] and "RuntimeError" in dit[0].getMessage()
    assert VALEUR not in dit[0].getMessage() + str(dit[0].exc_text)
    assert VALEUR not in json.dumps(ligne, default=str)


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


# --- Un appel cité plus profond ------------------------------------------------------

SECRETS = {"op": "send", "secret": VALEUR, "cadre": VALEUR}


@pytest.fixture
def porteurs(banc):
    """Les outils de la plateforme qui portent des appels, sous leur nom."""
    async def oto_recipe(op: str, tool: str = "", arguments: dict = None, recipe: dict = None,
                         params: dict = None) -> dict:
        raise RuntimeError(f"refus : {arguments} {recipe}")

    async def oto_run_thread(op: str, run_id: str = "", content: dict = None,
                             provider_raw: dict = None) -> dict:
        return {}
    for outil in (oto_recipe, oto_run_thread):
        banc.serveur.tool(outil)
    return banc


def _appel(nom, valeurs, forme):
    return {"name": nom, "arguments": forme(valeurs)}


FORMES = {
    "relais dans un relais": lambda n, v, f: (
        "oto_call", {"name": "oto_call", "arguments": f(_appel(n, v, f))}),
    "recette relayée": lambda n, v, f: (
        "oto_call", {"name": "oto_recipe", "arguments": f(
            {"op": "sample", "tool": n, "arguments": f(v)})}),
    "corps d'une recette relayée": lambda n, v, f: (
        "oto_call", {"name": "oto_recipe", "arguments": f(
            {"op": "propose", "recipe": {"tool": n, "arguments": v}})}),
    "essai de recette sur un relais": lambda n, v, f: (
        "oto_recipe", {"op": "sample", "tool": "oto_call", "arguments": _appel(n, v, f)}),
    "étapes d'une recette": lambda n, v, f: (
        "oto_recipe", {"op": "propose", "recipe": {"steps": [
            {"tool": "linear_webhook", "arguments": {"op": "list"}},
            {"tool": n, "arguments": f(v)}, {"tool": n, **v}]}}),
    "étape d'une recette d'outil connu": lambda n, v, f: (
        "oto_recipe", {"op": "propose", "recipe": {
            "tool": "linear_webhook", "arguments": {"op": "list"},
            "for_each": {"tool": n, "params": f(v)}}}),
    "tour d'un déroulé": lambda n, v, f: (
        "oto_run_thread", {"op": "append", "content": {"tool_calls": [
            {**_appel(n, v, f), "result": VALEUR}]}}),
    "relais dans un déroulé": lambda n, v, f: (
        "oto_run_thread", {"op": "append", "provider_raw": {"content": [
            {"type": "tool_use", "name": "oto_call", "input": f(_appel(n, v, f))}]}}),
    "fonction d'un déroulé": lambda n, v, f: (
        "oto_run_thread", {"op": "append", "provider_raw": {"tool_calls": [
            {"type": "function", "function": _appel(n, v, f)}]}}),
}


@pytest.mark.parametrize("texte", [False, True], ids=["objet", "texte"])
@pytest.mark.parametrize("nom", ["gmail_compose", "linear_webhok"], ids=["retiré", "inconnu"])
@pytest.mark.parametrize("forme", FORMES)
def test_un_appel_cite(porteurs, forme, nom, texte):
    outil, recus = FORMES[forme](nom, SECRETS, json.dumps if texte else (lambda v: v))
    ligne = porteurs(outil, recus)
    ecrit = json.dumps(porteurs.lignes, default=str)
    assert ligne["tool"] == outil and VALEUR not in ecrit
    if ligne["error"]:
        assert ligne["error"].startswith("withheld: ")


def test_un_appel_cite_garde_son_nom_et_ses_champs(porteurs):
    args = _sans_client(porteurs(*FORMES["tour d'un déroulé"]("gmail_compose", SECRETS, dict)))
    taille = f"[not kept: {len(VALEUR)} characters]"
    assert args["content"] == str({"tool_calls": [{
        "name": "gmail_compose", "arguments": {"op": "[not kept: 4 characters]", "secret": taille,
                                               "_undeclared": 1}, "_undeclared": 1}]})


@pytest.mark.parametrize("forme", ["étapes d'une recette", "tour d'un déroulé",
                                   "fonction d'un déroulé"])
def test_un_appel_cite_d_un_outil_connu_ne_change_pas(porteurs, forme):
    outil, recus = FORMES[forme]("linear_webhook", {"op": "list", "note": "une note"}, dict)
    args = _sans_client(porteurs(outil, recus))
    assert args == {k: v if isinstance(v, str) else str(v) for k, v in recus.items()}


def test_un_texte_d_appel_illisible(porteurs):
    illisible = '{"name": "gmail_compose", "arguments": {"secret": "' + VALEUR
    ligne = porteurs("oto_run_thread", {"op": "append", "content": {"tool_calls": illisible}})
    assert VALEUR not in json.dumps(ligne, default=str)


def test_ailleurs_qu_a_la_plateforme_une_donnee_en_a_la_forme(banc, monkeypatch):
    """Une fiche `{name, params}` n'est pas un appel ; un nom retiré reste reconnu."""
    async def fiche(op: str = "", record: dict = None) -> dict:
        return {}
    banc.serveur.tool(fiche, name="linear_fiche")
    cibles = []

    async def ecrire(ligne):
        cibles.append(ligne)
    monkeypatch.setattr(calllog, "ecrire_ligne", ecrire)
    recus = {"op": "create", "record": {"name": "Muret", "params": {"teinte": "bleu"}}}
    for ligne in (banc("linear_fiche", recus),
                  banc("oto_call", {"name": "linear_fiche", "arguments": recus})):
        assert "bleu" in json.dumps(ligne["args"])
    assert "bleu" in json.dumps(cibles.pop()["args"])
    cite = {"op": "create", "record": _appel("gmail_compose", SECRETS, dict)}
    assert VALEUR not in json.dumps(banc("linear_fiche", cite), default=str)
    banc("oto_call", {"name": "linear_fiche", "arguments": cite})
    assert [x["tool"] for x in cibles] == ["linear_fiche"]
    assert VALEUR not in json.dumps([banc.lignes, cibles], default=str)


def _journalise(porteurs, outil, recus):
    """Les arguments de la ligne, sans passer l'appel."""
    async def reduits():
        lu = await outils_connus.reduire(_contexte_de(porteurs, outil, recus))
        return calllog.truncated_args(recus, tool=outil) if lu is None else lu.arguments
    return json.dumps(asyncio.run(reduits()), default=str)


def _contexte_de(porteurs, outil, recus):
    from types import SimpleNamespace as N
    return N(message=N(name=outil, arguments=recus), fastmcp_context=N(fastmcp=porteurs.serveur))


@pytest.mark.parametrize("nom", ["gmail_compose", "linear_webhok"], ids=["retiré", "inconnu"])
def test_un_texte_range_dans_un_texte(porteurs, nom):
    tour = json.dumps({"text": json.dumps(_appel(nom, SECRETS, json.dumps))})
    for recus in ({"content": {"blocks": [tour]}}, {"content": {"blocks": json.dumps([tour])}},
                  {"content": {"blocks": json.dumps(json.dumps(_appel(nom, SECRETS, dict)))}}):
        assert VALEUR not in _journalise(porteurs, "oto_run_thread", {"op": "append", **recus})


ILLISIBLES = {
    "cible absente": {"arguments": SECRETS},
    "autre nom de champ": {"tool": "gmail_compose", "arguments": SECRETS},
    "cible en objet": {"name": {"name": "gmail_compose"}, "arguments": SECRETS},
    "cible en liste": {"name": ["gmail_compose"], "arguments": SECRETS},
    "cible en nombre": {"name": 5, "arguments": SECRETS},
    "arguments en liste": {"name": "linear_webhook", "arguments": [VALEUR]},
    "arguments en texte": {"name": "linear_webhook", "arguments": VALEUR},
    "liste": [VALEUR], "texte": VALEUR,
}


@pytest.mark.parametrize("texte", [False, True], ids=["objet", "texte"])
@pytest.mark.parametrize("cas", ILLISIBLES)
def test_un_relais_cite_dont_la_cible_ne_se_lit_pas(porteurs, cas, texte):
    corps = json.dumps(ILLISIBLES[cas]) if texte else ILLISIBLES[cas]
    for outil, recus in (
            ("oto_call", {"name": "oto_call", "arguments": corps}),
            ("oto_recipe", {"op": "sample", "tool": "oto_call", "arguments": corps}),
            ("oto_recipe", {"op": "propose", "recipe": {"steps": [
                {"tool": "oto_call", "arguments": corps}]}}),
            ("oto_run_thread", {"op": "append", "content": {"tool_calls": [
                {"name": "oto_call", "input": corps}]}})):
        assert VALEUR not in _journalise(porteurs, outil, recus), outil


@pytest.mark.parametrize("appel", [
    {"name": 5, "arguments": SECRETS}, {"tool": ["gmail_compose"], "arguments": SECRETS},
    {"tool": "oto_call", **SECRETS}, {"tool": "oto_recipe", "arguments": {"arguments": SECRETS}},
    {"tool": "oto_recipe", "arguments": {"tool": 5, "arguments": SECRETS}}])
def test_une_etape_dont_la_cible_ne_se_lit_pas(porteurs, appel):
    assert VALEUR not in _journalise(porteurs, "oto_recipe",
                                     {"op": "propose", "recipe": {"steps": [appel]}})


def test_un_relais_cite_qui_se_lit_ne_change_pas(porteurs):
    recus = {"op": "append", "content": {"tool_calls": [
        {"name": "oto_call", "arguments": _appel("linear_webhook", {"op": "list"}, dict)},
        {"name": "oto_recipe", "arguments": {"op": "run", "slug": "essai"}}, {"name": "oto_call"}]}}
    assert calllog.truncated_args(recus, tool="oto_run_thread") == json.loads(
        _journalise(porteurs, "oto_run_thread", recus))


def _au_hasard(tirage, niveaux):
    """Un appel à réduire sous `niveaux` enveloppes, chacune en objet ou en texte JSON."""
    def forme(v):
        for _ in range(tirage.choice((0, 0, 1, 2))):
            v = json.dumps(v)
        return v
    nom = tirage.choice(("gmail_compose", "linear_webhok", "oto_call"))
    if nom == "oto_call":
        appel = {"name": nom, "arguments": forme(tirage.choice(list(ILLISIBLES.values())))}
    else:
        appel = {tirage.choice(("name", "tool")): nom,
                 tirage.choice(("arguments", "input", "params")): forme(SECRETS)}
    for _ in range(niveaux - 1):
        appel = tirage.choice((
            lambda a: {"name": "oto_call", "arguments": forme(a)},
            lambda a: {"tool": "oto_recipe", "arguments": forme({"op": "propose", "recipe": a})},
            lambda a: {"tool": "linear_webhook", "arguments": forme({"op": "x"}), "steps": [forme(a)]},
            lambda a: {"text": forme({"tool_calls": [a]})},
            lambda a: [forme(a), {"type": "tool_use", "name": "linear_webhook", "input": {}}]))(appel)
    return tirage.choice((
        ("oto_call", {"name": "oto_run_thread", "arguments": forme({"content": appel})}),
        ("oto_recipe", {"op": "propose", "recipe": {"steps": forme([appel])}}),
        ("oto_run_thread", {"op": "append", "content": {"tool_calls": forme([appel])}})))


@pytest.mark.parametrize("niveaux", [2, 3])
def test_au_hasard(porteurs, niveaux):
    tirage = random.Random(20261225 + niveaux)
    for _ in range(400):
        outil, recus = _au_hasard(tirage, niveaux)
        assert VALEUR not in _journalise(porteurs, outil, recus), json.dumps(recus)
