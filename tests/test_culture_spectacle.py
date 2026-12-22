"""Les quatre outils `culture_spectacle_*` sur la lecture de data.gouv.fr (france-opendata 0.55.0).

Le portail du ministère a fermé : la bibliothèque lit le fichier publié et refuse ce que
l'export ne sait pas faire. Ce qu'on tient ici : la forme des réponses, et un refus qui arrive
à l'agent en erreur de saisie, avec les mots de la bibliothèque.

Banc : les VRAIS outils et le vrai client, sous les deux middlewares qui écrivent le refus ;
seul le téléchargement du fichier est joué.
"""
import asyncio

import pytest
from fastmcp import Client, FastMCP
from france_opendata import culture_spectacle as lib

from oto_mcp import error_taxonomy
from oto_mcp.middleware.error_envelope import ErrorEnvelopeMiddleware
from oto_mcp.middleware.erreur_en_resultat import ErreurEnResultatMiddleware
from oto_mcp.tools import culture


def _ligne(**champs) -> str:
    defaut = {"statut_recepisse": "Valide", "categorie": "2", "code_naf_ape": "90.01Z",
              "siren_siret": "12345678900012", "region_siret": "Bretagne",
              "geoloc_cp_siret": "48.1,-1.6"}
    return ";".join(f'"{(defaut | champs).get(c, "")}"' for c in lib.CHAMPS)


@pytest.fixture()
def appel(monkeypatch):
    lignes = [";".join(lib.CHAMPS), _ligne(), _ligne(categorie="3"),
              _ligne(statut_recepisse="Expiré", siren_siret="987654321")]
    monkeypatch.setattr(lib.SpectacleClient, "_charger",
                        lambda _self: lib.charger(iter(lignes), lignes_min=1))
    mcp = FastMCP("banc", middleware=[ErreurEnResultatMiddleware(), ErrorEnvelopeMiddleware()])
    culture.register(mcp)

    def _appel(outil: str, **arguments):
        async def _joue():
            async with Client(mcp) as client:
                return await client.call_tool(outil, arguments, raise_on_error=False)
        return asyncio.run(_joue())
    return _appel


def test_search_get_et_stats_gardent_leur_forme(appel):
    trouve = appel("culture_spectacle_search", naf="9001Z", limit=1).structured_content
    assert trouve["total_count"] == 2 and len(trouve["results"]) == 1
    assert trouve["results"][0]["geoloc_cp_siret"] == {"lon": -1.6, "lat": 48.1}
    # Tous les statuts : la fiche d'une structure, pas les seules licences en cours.
    assert appel("culture_spectacle_get", siren="987654321").structured_content["total_count"] == 1
    stats = appel("culture_spectacle_stats", group_by="categorie").structured_content
    assert stats["results"] == [{"categorie": "2", "n": 1}, {"categorie": "3", "n": 1}]


def test_l_export_rend_une_adresse_filtree(appel):
    rendu = appel("culture_spectacle_export_url", fmt="json", region="Bretagne").structured_content
    assert rendu["format"] == "json"
    assert rendu["url"].startswith(f"{lib.EXPORT_URL}/json/?")
    assert "statut_recepisse__exact=Valide" in rendu["url"]
    assert "region_siret__exact=Bretagne" in rendu["url"]


def test_un_export_trop_grand_est_refuse_avec_l_adresse_du_fichier_entier(appel, monkeypatch):
    """L'appel sans filtre : le refus dit combien de lignes, quoi ajouter, et où est le tout."""
    monkeypatch.setattr(lib, "EXPORT_MAX", 1)
    res = appel("culture_spectacle_export_url")
    assert res.is_error
    assert lib.FICHIER_URL in res.content[0].text and "2 lignes" in res.content[0].text


@pytest.mark.parametrize("outil,arguments,nomme", [
    ("culture_spectacle_search", {"status": "valide"}, "status : attendu"),
    ("culture_spectacle_stats", {"group_by": "naf"}, "group_by : champ inconnu"),
    ("culture_spectacle_export_url", {"fmt": "parquet"}, "fmt : attendu"),
])
def test_un_refus_de_la_bibliotheque_est_une_erreur_de_saisie(appel, monkeypatch, outil,
                                                              arguments, nomme):
    classes = []
    vraie = error_taxonomy.classify
    monkeypatch.setattr(error_taxonomy, "classify",
                        lambda exc, *a, **k: classes.append(vraie(exc, *a, **k)) or classes[-1])
    res = appel(outil, **arguments)
    assert res.is_error
    assert res.content[0].text.startswith(nomme)
    assert classes and classes[-1].code == "invalid_input"


def test_l_adresse_du_fichier_entier_est_celle_de_la_bibliotheque():
    """La description la donne avant tout appel : elle ne doit pas s'en écarter."""
    mcp = FastMCP("banc")
    culture.register(mcp)
    outil = next(o for o in asyncio.run(mcp.list_tools())
                 if o.name == "culture_spectacle_export_url")
    assert lib.FICHIER_URL in outil.description
