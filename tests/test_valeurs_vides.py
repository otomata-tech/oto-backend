"""Un argument facultatif reçu vide : absent là où l'absence est sans danger, refusé là où
elle viserait plus large."""
from __future__ import annotations

import re

import pytest

from tests._client_hors_reseau import appeler, envois  # noqa: F401

VIDES = ["", "   "]
_GRAPH = "https://graph.microsoft.com/v1.0"


@pytest.mark.parametrize("vide", VIDES)
@pytest.mark.parametrize("arguments", [
    {"op": "create", "subject": "s", "start": "2026-01-02T10:00:00",
     "end": "2026-01-02T11:00:00"},
    {"op": "list", "start": "2026-01-02T00:00:00Z", "end": "2026-01-03T00:00:00Z"},
])
def test_outlook_agenda_vide_vise_l_agenda_par_defaut(envois, arguments, vide):
    assert appeler("outlook_calendar", "outlook_calendar_event", **arguments)[0] is False
    sans = list(envois)
    envois.clear()
    refuse, texte, _ = appeler("outlook_calendar", "outlook_calendar_event",
                               calendar_id=vide, **arguments)
    assert refuse is False, texte
    assert envois == sans and sans[0][1].startswith(f"{_GRAPH}/me/calendar/")


@pytest.mark.parametrize("vide", VIDES)
@pytest.mark.parametrize("arguments, fin", [
    ({"op": "upload", "name": "n.txt", "content_text": "x"}, "/root:/n.txt:/content"),
    ({"op": "upload", "name": "n.txt", "content_text": "x", "path": "Dossier"},
     "/root:/Dossier/n.txt:/content"),
    ({"op": "create_folder", "name": "n"}, "/root/children"),
    ({"op": "create_folder", "name": "n", "path": "Dossier"}, "/root:/Dossier:/children"),
])
def test_sharepoint_dossier_vide_vise_la_racine_ou_le_chemin(envois, arguments, fin, vide):
    refuse, texte, _ = appeler("sharepoint", "sharepoint_file", item_id=vide,
                               drive_id="D1", **arguments)
    assert refuse is False, texte
    (_, adresse), = envois
    assert adresse.split("?")[0] == f"{_GRAPH}/drives/D1{fin}"


def _memes_requetes(envois, module, outil, arguments, vides) -> str:
    """L'appel aux arguments vides part comme celui qui les omet ; rend l'adresse."""
    refuse, texte, _ = appeler(module, outil, **arguments)
    assert refuse is False, texte
    sans = list(envois)
    envois.clear()
    refuse, texte, _ = appeler(module, outil, **arguments, **vides)
    assert refuse is False, texte
    assert envois == sans
    return sans[0][1]


@pytest.mark.parametrize("vide", VIDES)
@pytest.mark.parametrize("outil, arguments", [
    ("onenote", {"op": "notebooks"}),
    ("onenote_act", {"op": "create_notebook", "name": "n"}),
])
def test_onenote_racine_vide_vise_les_carnets_de_la_personne(envois, outil, arguments, vide):
    adresse = _memes_requetes(envois, "onenote", outil, arguments,
                              {"group_id": vide, "site_id": vide})
    assert adresse.startswith(f"{_GRAPH}/me/onenote/")


@pytest.mark.parametrize("vide", VIDES)
def test_onenote_groupe_vide_laisse_le_site_nomme(envois, vide):
    assert appeler("onenote", "onenote", op="notebooks", group_id=vide,
                   site_id="s1")[0] is False
    assert envois[0][1].startswith(f"{_GRAPH}/sites/s1/onenote/")


@pytest.mark.parametrize("vide", VIDES)
@pytest.mark.parametrize("arguments", [
    {"op": "reports"}, {"op": "datasets"}, {"op": "report_pages", "report_id": "r1"},
    {"op": "query", "dataset_id": "d1", "dax": "EVALUATE T"},
    {"op": "measures", "dataset_id": "d1"},
])
def test_powerbi_espace_vide_vise_l_espace_de_la_personne(envois, arguments, vide):
    adresse = _memes_requetes(envois, "powerbi", "powerbi", arguments, {"workspace_id": vide})
    assert "/groups/" not in adresse


@pytest.mark.parametrize("vide", VIDES)
@pytest.mark.parametrize("arguments", [
    {"op": "create_folder", "name": "n"},
    {"op": "upload", "source": {"kind": "content", "text": "x", "filename": "n.txt"}},
])
def test_drive_dossier_vide_vise_la_racine(envois, arguments, vide):
    adresse = _memes_requetes(envois, "drive", "drive_file", arguments,
                              {"parent_folder_id": vide})
    assert adresse.startswith("https://www.googleapis.com/")


@pytest.mark.parametrize("op, reste", [
    ("create_folder", {"name": "n"}),
    ("upload", {"source": {"kind": "content", "text": "x", "filename": "n.txt"}}),
])
def test_drive_dossier_qui_n_est_pas_un_identifiant(envois, op, reste):
    refuse, texte, _ = appeler("drive", "drive_file", op=op, parent_folder_id="a/b", **reste)
    assert refuse and envois == []
    assert re.match("`?parent_folder_id`? must not hold a slash", texte), texte


@pytest.mark.parametrize("vide", VIDES)
def test_sheets_destination_vide_copie_dans_le_meme_classeur(envois, vide):
    adresse = _memes_requetes(envois, "sheets", "sheets_spreadsheet",
                              {"op": "copy_sheet", "spreadsheet_id": "abc", "sheet": "S"},
                              {"to_spreadsheet_id": vide})
    assert "/spreadsheets/abc" in adresse


@pytest.mark.parametrize("vide", VIDES)
@pytest.mark.parametrize("op", ["interested", "not_interested"])
def test_lemlist_campagne_vide_refusee_avec_le_geste_large(envois, op, vide):
    refuse, texte, _ = appeler("lemlist", "lemlist_lead", op=op, lead_id="l1",
                               campaign_id=vide)
    assert refuse and envois == []
    assert "leave `campaign_id` out to mark the lead in ALL its campaigns" in texte
    assert "lemlist_list_campaigns" in texte and "Nothing was done." in texte


@pytest.mark.parametrize("op, mot", [("interested", "interested"),
                                     ("not_interested", "notinterested")])
def test_lemlist_sans_campagne_vise_toutes_les_campagnes(envois, op, mot):
    refuse, texte, _ = appeler("lemlist", "lemlist_lead", op=op, lead_id="l1")
    assert refuse is False, texte
    assert envois == [("POST", f"https://api.lemlist.com/api/leads/{mot}/l1")]


@pytest.mark.parametrize("cle", [{}, {"item_id": ""}, {"path": ""}])
def test_excel_sans_classeur_dit_ou_le_trouver(envois, cle):
    refuse, texte, _ = appeler("sharepoint", "sharepoint_excel_act", op="update_range",
                               sheet="S", address="A1", values=[["x"]], **cle)
    assert refuse and envois == []
    assert "`item_id` or `path`" in texte and "sharepoint_file" in texte


@pytest.mark.parametrize("vide", VIDES)
@pytest.mark.parametrize("arguments, nom, large", [
    ({"op": "create_coupon", "discount": {"discount_type": "percent", "percent_off": 10}},
     "event_id", "create a coupon for the WHOLE calendar"),
    ({"op": "create_coupon", "discount": {"discount_type": "percent", "percent_off": 10},
      "event_id": "evt-1"}, "ticket_type_id", "EVERY ticket type of the event"),
    ({"op": "update_coupon", "remaining_count": 3},
     "event_id", "change the coupon of the WHOLE calendar"),
])
def test_luma_un_bon_ne_s_etend_pas_a_l_agenda(envois, arguments, nom, large, vide):
    refuse, texte, _ = appeler("luma_calendar", "luma_tickets", code="C", **arguments,
                               **{nom: vide})
    assert refuse and envois == []
    assert f"`{nom}` is empty" in texte and f"leave `{nom}` out" in texte and large in texte


def test_luma_sans_evenement_le_bon_est_celui_de_l_agenda(envois):
    refuse, texte, _ = appeler("luma_calendar", "luma_tickets", op="update_coupon", code="C",
                               remaining_count=3)
    assert refuse is False, texte
    assert [a.split(".com")[1] for _, a in envois] == ["/v1/calendars/coupons/update"]


@pytest.mark.parametrize("vide", VIDES)
@pytest.mark.parametrize("essai", [{}, {"dry_run": True}])
def test_webflow_langue_vide_ne_modifie_pas_la_langue_principale(envois, essai, vide):
    refuse, texte, _ = appeler("webflow", "webflow_pages", op="update", page_id="p1",
                               title="t", locale_id=vide, **essai)
    assert refuse and envois == []
    assert "leave `locale_id` out to write the page in the site's PRIMARY locale" in texte


@pytest.mark.parametrize("vide", VIDES)
def test_sheets_plage_vide_ne_remplace_pas_dans_tout_le_classeur(envois, vide):
    demande = {"op": "find_replace", "spreadsheet_id": "abc", "find": "a", "replacement": "b"}
    refuse, texte, _ = appeler("sheets", "sheets_spreadsheet", range=vide, **demande)
    assert refuse and envois == []
    assert "leave `range` out to replace in EVERY tab" in texte
    refuse, texte, _ = appeler("sheets", "sheets_spreadsheet", **demande)
    assert refuse is False, texte
    assert [m for m, _ in envois] == ["POST"]


@pytest.mark.parametrize("vide", VIDES)
def test_forager_compte_vide_se_resout_seul(envois, monkeypatch, vide):
    """Une carte enregistrée sans numéro de compte : Forager le rend, comme sans le champ."""
    from oto_mcp import access
    cle = access.resolve_credential("forager")
    monkeypatch.setitem(cle.fields, "account_id", vide)
    _, texte, _ = appeler("forager", "forager_organization", op="search",
                           filters={"domains": ["a.test"]})
    assert "account_id must be a whole number" not in texte, texte
    assert envois and envois[0][0] == "GET"
