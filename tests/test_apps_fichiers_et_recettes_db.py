"""Une app qui LANCE des recettes ET garde des fichiers sur ses lignes : les deux ensemble,
contre un PostgreSQL réel (stockage remplacé). Chacune seule : `test_apps_recettes*.py`,
`test_apps_fichiers_ligne.py` et `test_apps_lignes_db.py`."""
from __future__ import annotations

import uuid

import pytest

from test_apps_recettes_bout_en_bout_db import (  # noqa: F401 — `monde` est une fixture
    LANCER, _app, _call, _consent, _ctx, _ecran, _lancer, _partager, _refus,
    monde)

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
ANNONCE = {"name": "mandat.pdf", "media_type": "application/pdf", "size": len(PDF)}

# Les gestes d'avant les deux fonctions, et l'empreinte qu'ils avaient alors : un jeton
# émis avant une montée de version se brûle après.
EMPREINTES = (
    ("write_cell", dict(table="t", row_id="l1", field="status", value="won", expected_revision="3"),
     "01e0c64d38785d80cdfd13f163b98054ce8b12eecb227fb5fbf5b6c0b6a01eb5"),
    ("update_row", dict(table="t", row_id="l1", values={"a": 1}, expected_revision="3"),
     "cc2e5607e9f6d3a0904473ad10e357b8cad03035999430456ecea0b25fa1005a"),
    ("add_row", dict(table="t", values={"a": "é"}),
     "bad41fd6fb053c5d7695b38d8276c3b0da7592e8ce33f3e44981005dbed2734f"),
    ("upsert_row", dict(table="t", values={"a": 1}),
     "54fd2a353030175812e7441bdfb68f1e8f19166df932bf03cf9c6e3dbdff2207"),
    ("remove_row", dict(table="t", row_id="l1", expected_revision="3"),
     "16abcf2d529fb03d14417ba97e107b76fcfef376504db7b6fb516c33897dffd0"),
    ("start_agent", dict(agent="lire", input="x", files=[4, 5]),
     "f13002faba45a766d38b580092f8a4ad723bd31b418174f1c2fab4f957f3a5b2"),
    ("upload_file", dict(file={"name": "m.pdf", "media_type": "Application/PDF", "size": 12,
                                 "sha256": "ab"}),
     "cacbb479e7f6eddeebabc5ed00b882df9ef43af9a7aaa04be5fc2ed287bf8b4a"),
    ("write_cell", dict(table="t", row_id="l1", field="s", value="w", as_role="r", draft=True),
     "526c3525478cefc1c85e2d7ebafe0a39a1e6237110d53ed2e0a07c28adddbeb4"),
)
CIBLE = {"target": {"slug": "b", "version": 1}, "content": {"tools": ["data_write"]}}


def _empreinte(action, resume=None, **kw):
    from oto_mcp.capabilities import apps_appel as C
    return C._empreinte(C.AppCallInput(app_id=5, action=action, **kw), resume)


@pytest.mark.parametrize("action,args,attendue", EMPREINTES)
def test_l_empreinte_des_gestes_d_avant_ne_change_pas(action, args, attendue):
    assert _empreinte(action, **args) == attendue


def test_l_empreinte_tient_les_champs_des_deux():
    recette = dict(recipe="b", params={"mois": "12"})
    fichier = dict(table="t", row_id="l1", file_id=7)
    vues = [_empreinte("start_recipe", CIBLE, **recette),
            _empreinte("start_recipe", CIBLE, **{**recette, "recipe": "c"}),
            _empreinte("start_recipe", CIBLE, **{**recette, "params": {"mois": "11"}}),
            _empreinte("start_recipe", {**CIBLE, "content": {"tools": []}}, **recette),
            _empreinte("start_recipe", {**CIBLE, "target": {"slug": "b", "version": 2}},
                       **recette),
            _empreinte("start_recipe", CIBLE, **recette, file_id=7),
            _empreinte("delete_file", **fichier),
            _empreinte("delete_file", **{**fichier, "row_id": "l2"}),
            _empreinte("delete_file", **{**fichier, "file_id": 8}),
            _empreinte("delete_file", **fichier, recipe="b")]
    assert len(set(vues)) == len(vues)


@pytest.fixture
def les_deux(monde, monkeypatch):  # noqa: F811
    from oto_mcp import media_store
    from oto_mcp.datastore.core import make_store
    m, objets = monde, {}

    def upload_object(prefix, owner, data, ct, name, *, avant=None, **kw):
        cle = f"{prefix}/{owner}/{uuid.uuid4().hex}/{name}"
        if avant is not None:
            avant(cle)
        objets[cle] = data
        return cle
    monkeypatch.setattr(media_store, "upload_object", upload_object)
    monkeypatch.setattr(media_store, "supprimer_toutes_versions",
                        lambda cle: int(objets.pop(cle, None) is not None))
    m["manifest"]["tables"]["factures"]["files"] = True
    _app(m, m["auteur"], op="update", manifest=m["manifest"],
         expected_rev=_app(m, m["auteur"], op="get")["app"]["rev"])
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    m["row"] = make_store(m["auteur"]).append_row(str(m["ns"]), {"name": "F1"})["_id"]
    m["objets"] = objets
    return m


def _joindre(m):
    from oto_mcp.capabilities import apps_appel as C
    ou = dict(table="factures", row_id=m["row"])
    with _ecran(m["lecteur"]):
        ctx = _ctx(m, m["lecteur"])
        jeton = C._consent(ctx, C.AppCallInput(app_id=m["app"], action="upload_file",
                                               file=ANNONCE, **ou))["consent"]
        return C.deposer(ctx, m["app"], jeton, ANNONCE["name"], "application/pdf", PDF,
                         confirmed=True, **ou)["file"]["id"]


def _retrait(m, fid):
    return dict(action="delete_file", table="factures", row_id=m["row"], file_id=fid,
                recipe=None, params=None)


def test_la_meme_app_joint_lance_et_retire(les_deux):
    m = les_deux
    fid = _joindre(m)
    assert _lancer(m, m["lecteur"])
    vus = _call(m, m["lecteur"], action="list_files", table="factures", row_id=m["row"])["files"]
    assert [f["id"] for f in vus] == [fid]
    accord = _consent(m, m["lecteur"], **_retrait(m, fid))
    # Une recette hors de l'app exige l'écran hôte ; un retrait seul, non.
    assert accord["confirm"] is False
    _call(m, m["lecteur"], consent=accord["consent"], **_retrait(m, fid))
    assert m["objets"] == {}


def test_le_jeton_de_l_une_ne_sert_pas_a_l_autre(les_deux):
    m = les_deux
    fid = _joindre(m)
    lancer = _consent(m, m["lecteur"])["consent"]
    retirer = _consent(m, m["lecteur"], **_retrait(m, fid))["consent"]
    for jeton, geste in ((lancer, _retrait(m, fid)), (retirer, LANCER)):
        assert _refus(_call, m, m["lecteur"], consent=jeton, confirmed=True,
                      **geste).code == "consent_invalid"
    assert len(m["objets"]) == 1


def test_chaque_reglage_ne_ferme_que_sa_fonction(les_deux, monkeypatch):
    m = les_deux
    fid = _joindre(m)
    monkeypatch.setenv("OTO_APPS_RECIPES", "")
    assert _refus(_consent, m, m["lecteur"]).code == "app_recipes_closed"
    assert _consent(m, m["lecteur"], **_retrait(m, fid))["consent"]
    monkeypatch.setenv("OTO_APPS_RECIPES", "all")
    monkeypatch.setenv("OTO_APPS_ROW_FILES_DELETE", "0")
    assert _refus(_consent, m, m["lecteur"], **_retrait(m, fid)).code == "file_delete_unavailable"
    assert _lancer(m, m["lecteur"])


@pytest.mark.parametrize("recettes", [True, False])
def test_la_description_dit_les_fichiers_que_les_recettes_soient_ouvertes_ou_non(recettes):
    import inspect

    from oto_mcp.capabilities import apps as A
    kw = {p: False for p in inspect.signature(A.description_app).parameters}
    texte = A.description_app(**{**kw, "recettes": recettes})
    assert "remove, deleteFile, upload" in texte
    assert "remove and deleteFile always show the HOST screen's dialog" in texte
    assert ("runRecipe" in texte) is recettes
