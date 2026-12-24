"""Apollo : un identifiant mis dans un chemin est jugé avant la clé, et part inchangé.

Aucun accès réseau : l'envoi de `requests` est remplacé.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import requests
from fastmcp import FastMCP
from requests.adapters import HTTPAdapter

from oto_mcp import access
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import apollo

API = "https://api.apollo.io/api/v1"
ID = "5e66b6381e05b4008c8331b8"
UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"

#: L'outil, ses arguments fixes, l'argument jugé, la méthode et le chemin qui partent.
APPELS = [
    ("apollo_job_postings", {}, "org_id", "GET", f"organizations/{ID}/job_postings"),
    ("apollo_contact", {"op": "get"}, "contact_id", "GET", f"contacts/{ID}"),
    ("apollo_contact", {"op": "update", "title": "CTO"}, "contact_id", "PATCH", f"contacts/{ID}"),
    ("apollo_sequence", {"op": "update", "name": "n"}, "sequence_id", "PUT", f"sequences/{ID}"),
    ("apollo_sequence", {"op": "activate"}, "sequence_id", "POST", f"emailer_campaigns/{ID}/approve"),
    ("apollo_sequence", {"op": "deactivate"}, "sequence_id", "POST", f"emailer_campaigns/{ID}/abort"),
    ("apollo_sequence", {"op": "archive"}, "sequence_id", "POST", f"emailer_campaigns/{ID}/archive"),
    ("apollo_sequence_contacts", {"op": "add", "send_email_from_email_account_id": "b", "contact_ids": ["c"]},
     "sequence_id", "POST", f"emailer_campaigns/{ID}/add_contact_ids"),
    ("apollo_email", {"op": "stats"}, "message_id", "GET", f"emailer_messages/{ID}/activities"),
    ("apollo_act", {"op": "send_email"}, "message_id", "POST", f"emailer_messages/{ID}/send_now"),
    ("apollo_conversation", {"op": "get"}, "conversation_id", "GET", f"conversations/{ID}"),
    ("apollo_conversation", {"op": "export_status"}, "export_id", "GET", f"conversations/export/{ID}"),
]
NOMS = [f"{a[0]}-{a[1].get('op', '')}" for a in APPELS]
REFUSES = ["", "../x?", "../x#", "x%2f..", "../x", "..", ".", f"{ID}/", f"{ID}?a=1",
           f"{ID}#", f"{ID} x", f"{ID}/../x", f"{ID}%2f..", f"/{ID}", f"{ID}\\.."]
#: Refusées aussi, sauf pour l'identifiant d'un export.
REFUSES_COURTS = ["x", f"{ID};a", ID[:15]]


APP = "https://app.apollo.io/#"
#: La page qui porte l'identifiant d'un argument.
PAGES = {"org_id": "organizations", "contact_id": "contacts", "sequence_id": "sequences"}


@pytest.fixture
def banc(monkeypatch):
    """Les requêtes parties et le nombre de clés résolues."""
    banc = SimpleNamespace(envois=[], cles=0)

    def cle(*a, **k):
        banc.cles += 1
        return ("k", False)

    def identifiant(*a, **k):
        banc.cles += 1
        return SimpleNamespace(key="k")

    def envoyer(self, demande, **kw):
        banc.envois.append((demande.method, demande.url))
        r = requests.Response()
        r.status_code, r.url, r.request, r._content = 200, demande.url, demande, json.dumps({"ok": 1}).encode()
        return r
    monkeypatch.setattr(access, "resolve_api_key", cle)
    monkeypatch.setattr(access, "resolve_credential", identifiant)
    monkeypatch.setattr(HTTPAdapter, "send", envoyer)
    return banc


def _appeler(nom, **arguments):
    m = FastMCP("banc")
    apollo.register(m)
    return asyncio.run(m.get_tool(nom)).fn(**arguments)


@pytest.mark.parametrize("nom,fixes,argument,methode,chemin", APPELS, ids=NOMS)
def test_un_identifiant_part_inchange(banc, nom, fixes, argument, methode, chemin):
    assert _appeler(nom, **fixes, **{argument: ID})["ok"] == 1
    (partie, adresse), = banc.envois
    assert (partie, adresse.split("?")[0]) == (methode, f"{API}/{chemin}")


@pytest.mark.parametrize("nom,fixes,argument,methode,chemin", APPELS, ids=NOMS)
def test_toute_autre_valeur_est_refusee_avant_la_cle(banc, nom, fixes, argument, methode, chemin):
    for valeur in REFUSES + (REFUSES_COURTS if argument != "export_id" else []):
        banc.cles = 0
        with pytest.raises(McpError, match=argument):
            _appeler(nom, **fixes, **{argument: valeur})
        assert banc.envois == [], valeur
        # Une valeur vide garde le refus propre à chaque outil.
        assert valeur == "" or banc.cles == 0, valeur


@pytest.mark.parametrize("valeur", [UUID, UUID.upper(), "x", ID[:15], "exp_1.2:3", "a" * 512])
def test_l_identifiant_d_un_export_est_admis_sous_toute_forme(banc, valeur):
    """L'export est payé et Apollo ne dit pas la forme de son identifiant."""
    _appeler("apollo_conversation", op="export_status", export_id=f" {valeur}\n")
    assert banc.envois == [("GET", f"{API}/conversations/export/{quote(valeur, safe='')}")]


@pytest.mark.parametrize("valeur", [f"{UUID}?a=1", f"{UUID}/x", f"{UUID}#", f"{UUID}%2f..", f"{UUID} x", f"../{UUID}",
                                    f"{UUID}\\x", f"{UUID}\x00", f"{UUID}\u200b", "a" * 513, " .. ", "...",
                                    f"https://app.apollo.io/api/v1/conversations/export/{ID}"])
def test_l_identifiant_d_un_export_tient_en_un_segment(banc, valeur):
    with pytest.raises(McpError, match="`export_id`"):
        _appeler("apollo_conversation", op="export_status", export_id=valeur)
    assert banc.envois == [] and banc.cles == 0


@pytest.mark.parametrize("nom,fixes,argument,methode,chemin", APPELS[:-1], ids=NOMS[:-1])
def test_les_autres_identifiants_ne_sont_pas_des_uuid(banc, nom, fixes, argument, methode, chemin):
    with pytest.raises(McpError, match=argument):
        _appeler(nom, **fixes, **{argument: UUID})
    assert banc.envois == [] and banc.cles == 0


def test_un_essai_a_blanc_juge_aussi_l_identifiant(banc):
    for nom, fixes, argument in (("apollo_sequence", {"op": "archive"}, "sequence_id"),
                                 ("apollo_act", {"op": "send_email"}, "message_id"),
                                 ("apollo_contact", {"op": "update", "title": "CTO"}, "contact_id")):
        with pytest.raises(McpError, match="not sent"):
            _appeler(nom, **fixes, **{argument: "../x?"}, dry_run=True)
        assert _appeler(nom, **fixes, **{argument: ID}, dry_run=True)["dry_run"] is True
    assert banc.envois == []


def test_un_identifiant_du_corps_n_est_pas_juge_ici(banc):
    """`status` met `message_id` dans le corps, `activity` y met ses deux identifiants."""
    _appeler("apollo_email", op="status", message_id="m1")
    _appeler("apollo_sequence_contacts", op="activity", contact_id="c1", sequence_id="s1")
    assert [u for _, u in banc.envois] == [f"{API}/emailer_messages/email_send_status",
                                           f"{API}/emailer_campaigns/activity_feed"]


@pytest.mark.parametrize("nom,fixes,argument,methode,chemin", APPELS, ids=NOMS)
def test_un_identifiant_se_lit_dans_l_adresse_de_sa_page_seulement(banc, nom, fixes, argument, methode, chemin):
    page = PAGES.get(argument)
    lues = [f" {ID}\n"] + ([f"{APP}/{page}/{ID}", f"app.apollo.io/#/{page}/{ID}/x?a=1"] if page else [])
    for valeur in lues:
        banc.envois.clear()
        _appeler(nom, **fixes, **{argument: valeur})
        assert [(m, u.split("?")[0]) for m, u in banc.envois] == [(methode, f"{API}/{chemin}")], valeur
    banc.envois.clear()
    autres = [f"{APP}/{p}/{ID}" for p in (*PAGES.values(), "accounts", "people", "emails", "conversations") if p != page]
    pieges = [f"https://exemple.test/#/{page}/{ID}", f"https://app.apollo.io@exemple.test/#/{page}/{ID}",
              f"https://app.apollo.io/{page}/{ID}", f"{APP}/{page}/{ID}%2f..", f"{APP}/{page}/../{ID}"]
    for valeur in autres + pieges:
        with pytest.raises(McpError, match=f"`{argument}`.*not sent"):
            _appeler(nom, **fixes, **{argument: valeur})
        assert banc.envois == [], valeur


@pytest.mark.parametrize("valeur,dit", [
    (f"{APP}/accounts/{ID}", "your own record of a company"), (f"{APP}/accounts/{ID}/people", "your own record of a company"),
    ("exemple.test", "From a domain, apollo_enrich_organization\\(domain=…\\)")])
def test_le_refus_d_une_organisation_dit_ou_la_trouver(banc, valeur, dit):
    with pytest.raises(McpError, match=dit) as refus:
        _appeler("apollo_job_postings", org_id=valeur)
    assert ID not in str(refus.value) and "exemple" not in str(refus.value)


def test_le_refus_d_une_personne_dit_ou_trouver_le_contact(banc):
    with pytest.raises(McpError, match='not of a contact: apollo_contact\\(op="search"\\)'):
        _appeler("apollo_contact", op="get", contact_id=f"{APP}/people/{ID}")


def test_un_refus_ordinaire_n_ajoute_rien(banc):
    for nom, fixes, argument, valeur in (("apollo_job_postings", {}, "org_id", "x"), ("apollo_contact", {"op": "get"}, "contact_id", "x"),
                                         ("apollo_contact", {"op": "get"}, "contact_id", "exemple.test")):
        with pytest.raises(McpError, match="returned, unchanged\\.$"):
            _appeler(nom, **fixes, **{argument: valeur})
