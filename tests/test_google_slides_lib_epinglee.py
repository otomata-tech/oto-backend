"""`google_slides` face à l'oto-core ÉPINGLÉ (v1.270.0, google_slides 1.0.0 de connectors #371).

Le connecteur n'a ni module ni client à lui : `providers/google_slides.py` sert la description de la lib par le
lecteur générique, et sa fiche (`connectors/docs/google_slides.md`) nomme des ops à l'agent. Ce qui est vérifié ici,
sur la lib installée au pin : la description existe et porte la version 1.x ; ses fonctions sont exactement celles
que la fiche nomme, avec la classe qu'elle leur prête (lecture, écriture, suppression confirmée) ; ses niveaux ne
demandent que les scopes Slides que `drive` couvre (`auth/google.SCOPE_IMPLIES`) ; ses appels ne vont qu'à
`slides.googleapis.com`, que `HOTES_GOOGLE` admet ; et la lecture ne demande jamais l'adresse d'une image.
Les ops de Drive que la fiche cite pour les commentaires sont celles que sert `google_drive`.
"""
from __future__ import annotations

import pathlib
import re
from urllib.parse import urlsplit

import pytest

from oto_mcp import providers
from oto_mcp.auth import google as google_oauth
from oto_mcp.connectors import descriptions

pytestmark = pytest.mark.exige_pin_oto_core   # la description google_slides 1.0.x vient de la lib épinglée

FICHE = pathlib.Path(descriptions.__file__).resolve().parent / "docs" / "google_slides.md"
SLIDES = "https://www.googleapis.com/auth/presentations"
SLIDES_LECTURE = "https://www.googleapis.com/auth/presentations.readonly"


def _lib() -> dict:
    from oto.connectors import descriptions as servies
    assert "google_slides" in servies.NAMES
    return servies.load("google_slides")


def _ops_de_la_fiche(outil: str) -> set[str]:
    """Les ops que la fiche fait appeler sous `outil` : `outil(op="a" | "b", …)`."""
    texte = FICHE.read_text(encoding="utf-8")
    ops: set[str] = set()
    for segment in re.findall(rf'`{outil}\(op=([^,)]+)', texte):
        ops |= set(re.findall(r'"(\w+)"', segment))
    return ops


def test_la_lib_epinglee_porte_google_slides_1():
    d = _lib()
    assert d["connector"]["name"] == "google_slides"
    assert d["connector"]["version"].split(".")[0] == "1"
    assert d["connector"]["auth"]["kind"] == "oauth2_user"


def test_les_fonctions_de_la_lib_sont_celles_que_la_fiche_nomme():
    fonctions = {f["name"]: f for f in _lib()["functions"]}
    lecture, ecriture = _ops_de_la_fiche("google_slides"), _ops_de_la_fiche("google_slides_act")
    assert lecture == {"get_presentation"}
    assert ecriture == {"replace_all_text", "insert_text", "delete_text", "add_slide", "duplicate_slide",
                        "delete_object"}
    assert set(fonctions) == lecture | ecriture
    assert {n for n, f in fonctions.items() if f["class"] == "read"} == lecture
    # « confirmed » dans la fiche : les deux suppressions, sensibles, effet destroy, avec leur résumé de confirmation.
    detruit = {n for n, f in fonctions.items() if f["class"] == "sensitive"}
    assert detruit == {"delete_text", "delete_object"}
    for nom in detruit:
        assert fonctions[nom]["effect"] == "destroy" and fonctions[nom]["confirm"]["summary"], nom
    assert {n for n, f in fonctions.items() if f["class"] == "write"} == ecriture - detruit


def test_la_paire_servie_reprend_la_fiche():
    servie = descriptions.servie(providers.REGISTRY["google_slides"])
    paire = {outil: {f["name"] for f in fs} for outil, fs in descriptions.outils(servie).items()}
    assert paire == {"google_slides": _ops_de_la_fiche("google_slides"),
                     "google_slides_act": _ops_de_la_fiche("google_slides_act")}


def test_les_commentaires_cites_sont_ceux_que_sert_google_drive():
    assert _ops_de_la_fiche("google_drive") == {"list_comments"}
    assert _ops_de_la_fiche("google_drive_act") == {"reply_comment"}
    assert set(providers.REGISTRY["google_drive"].fonctions_servies) == {"list_comments", "reply_comment"}


def test_les_niveaux_ne_demandent_que_ce_que_drive_couvre():
    niveaux = _lib()["connector"]["auth"]["access_levels"]
    assert set(niveaux) == {"read", "full"}
    slides = {s for n in niveaux.values() for s in n["scopes"] if s.startswith("https://")}
    assert slides == {SLIDES, SLIDES_LECTURE}
    assert slides <= set(google_oauth.SCOPE_IMPLIES[google_oauth.SERVICE_SCOPES["drive"][0]])


def test_un_seul_hote_admis_et_jamais_l_adresse_d_une_image():
    d = _lib()
    hote = urlsplit(d["connector"]["base_url"]).hostname
    assert hote == "slides.googleapis.com" and hote in descriptions.HOTES_GOOGLE
    for f in d["functions"]:
        assert f["call"]["path"].startswith("/presentations/"), f["name"]
    lecture = next(f for f in d["functions"] if f["name"] == "get_presentation")
    fields = lecture["call"]["constants"]["query"]["fields"]
    assert "contentUrl" not in fields and "sourceUrl" not in fields
