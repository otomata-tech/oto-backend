"""Le réglage d'installation `OTO_CONTENUS_REDUITS` (`oto_mcp/contenus_reduits.py`), au journal.

Les essais `test_eteint_*` disent la ligne d'AVANT la réduction, au caractère près : ils ne
citent aucun module neuf et passent tels quels sur la version qui la précède (v1.1122.0). Les
essais de la réduction elle-même posent la fixture `contenus_reduits`
(`test_journal_messages.py`, `test_journal_envois.py`). Toutes les valeurs sont inventées.
"""
from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest

from oto_mcp import calllog
from oto_mcp.tools import meta

ENVOI = {"op": "send", "to": "personne@exemple.invalid", "subject": "Objet inventé",
         "body": "Bonjour, le compte rendu inventé", "reply_to_thread": "fil-7"}
TEXTE = json.dumps(ENVOI)
SECRET = "valeur-d-essai-0123456789"
#: Un appel qui porte un secret déclaré.
AVEC_SECRET = {"name": "linear_webhook", "arguments": {"op": "create", "secret": SECRET}}


class _Refus(Exception):
    status_code = 422


ERREUR = "invalid recipient personne@exemple.invalid: Objet inventé"

# ── Éteint : la ligne d'avant ─────────────────────────────────────────────────────


@pytest.mark.parametrize("outil, recus", [
    ("gmail_act", ENVOI),
    ("email_send", {"to": "a@exemple.invalid", "subject": "Objet", "body": "Corps"}),
    ("oto_call", {"name": "gmail_act", "arguments": TEXTE}),
    ("oto_recipe", {"op": "sample", "tool": "gmail_act", "arguments": TEXTE}),
    ("oto_recipe", {"op": "publish",
                    "recipe": json.dumps({"tool": "gmail_act", "arguments": TEXTE})}),
    ("oto_run_thread", {"turn": json.dumps([{"name": "gmail_act", "arguments": TEXTE}])}),
], ids=["direct", "plateforme", "relayé", "essai", "recette", "déroulé"])
def test_eteint_la_ligne_garde_le_message_tel_que_recu(monkeypatch, outil, recus):
    monkeypatch.setattr(calllog, "MAX_ARG_CHARS", 5000)
    assert calllog.truncated_args(recus, tool=outil, max_chars=5000) == recus
    assert calllog.erreur_journalisable(outil, _Refus(ERREUR), recus) == ERREUR


def test_eteint_un_relais_en_objet_et_son_enveloppe():
    recus = {"name": "gmail_act", "arguments": ENVOI}
    assert calllog.truncated_args(recus, tool="oto_call", max_chars=5000) == {
        "name": "gmail_act", "arguments": str(ENVOI)}
    assert calllog._erreur_de_l_enveloppe(ERREUR, recus) == ERREUR


def test_eteint_le_refus_d_un_schema_garde_la_valeur_recue():
    from pydantic import BaseModel, ValidationError

    class _Args(BaseModel):
        to: int
    with pytest.raises(ValidationError) as e:
        _Args(to="personne@exemple.invalid")
    for outil, recus in (("gmail_act", ENVOI),
                         ("oto_call", {"name": "gmail_act", "arguments": TEXTE})):
        assert calllog.erreur_journalisable(outil, e.value, recus) == (
            str(e.value)[:calllog.MAX_ERROR_CHARS])


@pytest.fixture
def lignes(monkeypatch):
    """Le vrai `oto_call` et le vrai journal ; rend `appeler(nom, arguments) -> {outil: ligne}`."""
    from fastmcp import Client, FastMCP
    ecrites: list[dict] = []

    async def ecrire(row):
        ecrites.append(row)
    monkeypatch.setattr(calllog, "ecrire_ligne", ecrire)
    m = FastMCP("t-contenus")
    meta.register(m)

    async def gmail_act(op: str = "", to: str = "", subject: str = "", body: str = "",
                        reply_to_thread: str = "") -> dict:
        raise _Refus(ERREUR)
    m.tool(gmail_act)
    m.add_middleware(calllog.ToolCallLogger(ecrire, server="oto"))

    def appeler(nom, arguments):
        async def _go():
            async with Client(m) as c:
                await c.call_tool(nom, arguments, raise_on_error=False)
            while calllog._PENDING:
                await asyncio.gather(*list(calllog._PENDING), return_exceptions=True)
        ecrites.clear()
        asyncio.run(_go())
        return {x["tool"]: {**x, "args": {k: v for k, v in (x["args"] or {}).items()
                                          if k != "_client"}}
                for x in ecrites if x.get("kind") != "protocol" and x["tool"] != "initialize"}
    return appeler


def test_eteint_l_enveloppe_et_la_cible_gardent_le_message(lignes):
    directe = lignes("gmail_act", ENVOI)["gmail_act"]
    assert directe["args"] == ENVOI and ERREUR in directe["error"]
    relayee = lignes("oto_call", {"name": "gmail_act", "arguments": ENVOI})
    assert relayee["oto_call"]["args"] == {"name": "gmail_act",
                                           "arguments": str(ENVOI)[:calllog.MAX_ARG_CHARS]}
    assert relayee["gmail_act"]["args"] == ENVOI
    assert all(ERREUR in x["error"] for x in relayee.values())


@pytest.mark.parametrize("statut", [403, 422, None])
def test_eteint_le_journal_du_serveur_dit_le_destinataire_ou_la_reponse(
        monkeypatch, caplog, statut):
    from oto_mcp import email

    def post(url, **kw):
        if statut is None:
            raise httpx.ConnectError("panne")
        return httpx.Response(statut, text="refus de personne@exemple.invalid")
    monkeypatch.setattr(httpx, "post", post)
    with caplog.at_level(logging.DEBUG, logger="oto_mcp.email"):
        assert not email.send_via_resend("personne@exemple.invalid", "o", "c", api_key="k",
                                         from_email="a@exemple.test")
    dit = [r.getMessage() for r in caplog.records if r.name == "oto_mcp.email"]
    assert dit == ["resend email to personne@exemple.invalid not sent (httpx.ConnectError)"
                   if statut is None else f"resend → {statut} refus de personne@exemple.invalid"]


# ── Un secret : masqué dans les deux positions ─────────────────────────────────────


@pytest.mark.parametrize("texte", [False, True], ids=["objet", "texte"])
@pytest.mark.parametrize("recus", [
    {"name": "gmail_act", "arguments": {**ENVOI, "body": json.dumps(AVEC_SECRET)}},
    {"name": "gmail_act", "arguments": {**ENVOI, "attachments": [AVEC_SECRET]}},
    {"name": "oto_call", "arguments": AVEC_SECRET},
    AVEC_SECRET,
], ids=["cité dans le corps", "cité à côté", "relais de relais", "relayé"])
def test_un_secret_relaye_ou_cite_reste_masque(contenus_deux_positions, recus, texte):
    if texte:
        recus = {**recus, "arguments": json.dumps(recus["arguments"])}
    args = calllog.truncated_args(recus, tool="oto_call", max_chars=5000)
    assert SECRET not in json.dumps(args)
    if recus["name"] == "gmail_act":
        assert ("Objet inventé" in args["arguments"]) is not contenus_deux_positions
        # Son erreur, que le fournisseur peut recopier, se tait aussi dans les deux cas.
        assert calllog.erreur_journalisable("oto_call", _Refus(SECRET), recus) == (
            "withheld: _Refus HTTP 422 (message withheld)")
        assert SECRET not in calllog._erreur_de_l_enveloppe(SECRET, recus)


def test_la_cible_relayee_tait_l_erreur_d_un_appel_qui_porte_un_secret(contenus_deux_positions):
    recus = {**ENVOI, "body": json.dumps(AVEC_SECRET)}
    assert SECRET not in calllog.erreur_journalisable("gmail_act", _Refus(SECRET), recus,
                                                     relaye=True)
    releve: dict = {}
    calllog.noter_refus_de_la_cible(releve, "gmail_act", _Refus(SECRET), recus)
    assert releve[calllog._MESSAGE_DE_LA_CIBLE] is True


def test_un_outil_de_message_qui_declare_un_secret(contenus_deux_positions):
    """`instantly_act` : l'adresse est déclarée secrète, le texte est un message."""
    from oto_mcp import journal_secrets
    a = {"email": "personne@exemple.invalid", "text": "Bonjour"}
    for recus, outil in ((a, "instantly_act"),
                         ({"name": "instantly_act", "arguments": json.dumps(a)}, "oto_call")):
        ecrit = json.dumps(calllog.truncated_args(recus, tool=outil))
        assert "personne@" not in ecrit and journal_secrets.mask(a["email"]) in ecrit
        assert ("Bonjour" in ecrit) is not contenus_deux_positions


def test_un_relais_illisible_ne_garde_que_sa_taille(contenus_deux_positions):
    """Rien ne dit s'il porte un secret : la règle ne dépend pas du réglage."""
    args = calllog.truncated_args({"name": "gmail_act", "arguments": TEXTE[:-1]},
                                  tool="oto_call")
    assert ENVOI["body"] not in args["arguments"] and "characters" in args["arguments"]


@pytest.mark.parametrize("relaye", [False, True])
def test_un_catalogue_illisible(lignes, monkeypatch, contenus_deux_positions, relaye):
    """Un outil de messagerie se reconnaît sans le catalogue, à sa déclaration."""
    from fastmcp.server.providers.base import Provider

    from oto_mcp import outils_connus
    lister, pannes = Provider.list_tools, []

    async def en_panne(self, *a, **k):
        if not pannes:                 # la lecture du journal, la première de l'appel
            pannes.append(1)
            raise RuntimeError("panne")
        return await lister(self, *a, **k)
    monkeypatch.setattr(Provider, "list_tools", en_panne)
    outils_connus._CATALOGUES.clear()
    nom = "oto_call" if relaye else "gmail_act"
    ligne = lignes(nom, {"name": "gmail_act", "arguments": ENVOI} if relaye else ENVOI)[nom]
    assert pannes and ligne["tool"] == nom
    if contenus_deux_positions:
        assert ligne["args"] == {"_undeclared": 2 if relaye else len(ENVOI)}
        assert "withheld" in ligne["error"]
    else:
        assert ligne["args"] == (
            {"name": "gmail_act", "arguments": str(ENVOI)[:calllog.MAX_ARG_CHARS]}
            if relaye else ENVOI)
        assert ERREUR in ligne["error"]


# ── Le réglage ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("brut, actif", [(None, False), ("", False), ("0", False),
                                         ("off", False), ("1", True), (" True ", True)])
def test_le_reglage_et_ce_qu_il_ecrit_au_demarrage(monkeypatch, caplog, brut, actif):
    from oto_mcp import contenus_reduits
    if brut is None:
        monkeypatch.delenv("OTO_CONTENUS_REDUITS", raising=False)
    else:
        monkeypatch.setenv("OTO_CONTENUS_REDUITS", brut)
    with caplog.at_level(logging.INFO, logger="oto_mcp.contenus_reduits"):
        contenus_reduits.verifier_reglage()
    assert contenus_reduits.actif() is actif
    (dit,) = [r for r in caplog.records if r.name == "oto_mcp.contenus_reduits"]
    assert dit.levelno == logging.INFO and dit.getMessage() == (
        f"contenus gardés : {'réduits' if actif else 'entiers, sans durée'} "
        "(OTO_CONTENUS_REDUITS)")


@pytest.mark.parametrize("brut", ["oui", "2", "réduits"])
def test_une_valeur_mal_formee_refuse_de_demarrer(monkeypatch, brut):
    """Par le vrai `server.main`, avant toute autre étape du démarrage."""
    from oto_mcp import config, interrupteurs, sentry_setup, server
    monkeypatch.setenv("OTO_CONTENUS_REDUITS", brut)
    monkeypatch.setattr(config, "verifier_repli_identite_dev", lambda: None)
    monkeypatch.setattr(server.sys, "setswitchinterval", lambda s: None)

    def _trop_loin():
        raise AssertionError("le démarrage a continué")
    monkeypatch.setattr(sentry_setup, "init_sentry", _trop_loin)
    with pytest.raises(interrupteurs.InterrupteurIllisible, match="OTO_CONTENUS_REDUITS"):
        server.main()
