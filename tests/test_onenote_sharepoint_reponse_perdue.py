"""Une écriture OneNote ou SharePoint dont la réponse est perdue : l'agent doit vérifier
avant de recommencer, là où recommencer ferait un doublon (page, passage ajouté, fichier).

Les écritures qui se rejouent sans dommage gardent l'erreur ordinaire, et le disent ici :
remplacer un élément ou un fichier, écrire une plage Excel (mêmes cellules, mêmes valeurs),
créer un carnet ou une section (OneNote exige des noms uniques : la seconde est refusée).
Même montage que Outlook : vrai client, vraie enveloppe d'erreur, HTTP doublé.
"""
import pytest

from test_outlook_brouillon_laisse import (  # noqa: F401 — `graph` est une fixture
    CERTAIN, DOUTEUX, FICHIER, OBJET, _dit_le_doute, _refusee, graph)

PAGE = {"op": "update_page", "page_id": "p1", "body": OBJET}
DEPOT = {"op": "upload", "drive_id": "d", "name": FICHIER, "content_text": "x"}
DOSSIER = {"op": "create_folder", "drive_id": "d", "name": OBJET}

DOUBLONS = pytest.mark.parametrize("outil, arguments, sur, dit, relire", [
    ("onenote_act", {"op": "create_page", "section_id": "s1", "title": OBJET, "body": "x"},
     "POST", "page MAY have been created", "op='pages'"),
    ("onenote_act", PAGE, "PATCH", "content MAY have been added", "op='page'"),
    ("onenote_act", {**PAGE, "action": "prepend"}, "PATCH", "MAY have been added", "op='page'"),
    ("onenote_act", {**PAGE, "action": "insert", "target": "#e1"}, "PATCH",
     "MAY have been added", "op='page'"),
    ("sharepoint_file", DEPOT, "PUT", "file MAY have been uploaded", "op='list'"),
    ("sharepoint_file", {**DEPOT, "conflict": "rename"}, "PUT",
     "file MAY have been uploaded", "op='list'"),
    ("sharepoint_file", DOSSIER, "POST", "folder MAY have been created", "op='list'"),
    ("sharepoint_file", {**DOSSIER, "conflict": "rename"}, "POST",
     "folder MAY have been created", "op='list'")],
    ids=["page", "ajout", "en-tete", "insertion", "fichier", "fichier-renomme", "dossier",
         "dossier-renomme"])


@DOUTEUX
@DOUBLONS
def test_sans_reponse_l_ecriture_a_pu_aboutir(graph, panne, outil, arguments, sur, dit,
                                              relire):
    recues = graph(panne, sur=sur)
    message, suite = _refusee(outil, **arguments)
    _dit_le_doute(message, suite)
    assert dit in message and relire in message
    assert sum(methode == sur for methode, _ in recues) == 1


@CERTAIN
@DOUBLONS
def test_echouee_a_coup_sur_aucun_doute(graph, panne, outil, arguments, sur, dit, relire):
    graph(panne, sur=sur)
    message, _ = _refusee(outil, **arguments)
    assert " MAY have " not in message


def test_un_nom_deja_pris_garde_son_refus(graph):
    from test_outlook_brouillon_laisse import _refus
    graph(_refus(409), sur="PUT")
    message, _ = _refusee("sharepoint_file", **DEPOT)
    assert "already has this name" in message


@DOUTEUX
@pytest.mark.parametrize("outil, arguments, sur", [
    ("onenote_act", {**PAGE, "action": "replace", "target": "#e1"}, "PATCH"),
    ("onenote_act", {"op": "create_section", "notebook_id": "n1", "name": "S"}, "POST"),
    ("onenote_act", {"op": "create_notebook", "name": "N"}, "POST"),
    ("sharepoint_file", {**DEPOT, "conflict": "replace"}, "PUT"),
    ("sharepoint_file", {**DOSSIER, "conflict": "replace"}, "POST"),
    ("sharepoint_excel_act", {"op": "update_range", "drive_id": "d", "item_id": "i",
                              "sheet": "F", "address": "A1", "values": [[1]]}, "PATCH")],
    ids=["element-remplace", "section", "carnet", "fichier-remplace", "dossier-remplace",
         "plage-excel"])
def test_ce_qui_se_rejoue_sans_dommage_garde_l_erreur_ordinaire(graph, panne, outil,
                                                                arguments, sur):
    recues = graph(panne, sur=sur)
    message, _ = _refusee(outil, **arguments)
    assert " MAY have " not in message
    assert any(methode == sur for methode, _ in recues), "l'écriture a bien été tentée"
