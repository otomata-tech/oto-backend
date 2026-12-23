"""Un identifiant qui entre dans le chemin d'un appel au service FOD : jugé avant l'envoi,
échappé, et refusé dans les mots de l'outil. Sans réseau : le transport httpx est remplacé."""
from __future__ import annotations

import ast
import asyncio
import pathlib

import httpx
import pytest

from oto_mcp.fod import (bofip, ccn, client, fr, frenchtech, http, juris, marques, reglement,
                         sante, urba)
from oto_mcp.mcp_errors import McpError

SIREN, SIRET, COMMUNE = "552032534", "55203253400646", "2A004"

#: (appel, argument nommé au refus, valeur réelle, chemin attendu)
APPELS = [
    (client.lookup_siege, "siren", SIREN, f"/api/sirene/siege/{SIREN}"),
    (client.list_establishments, "siren", SIREN, f"/api/sirene/etablissements/{SIREN}"),
    (client.lookup_siret, "siret", SIRET, f"/api/sirene/siret/{SIRET}"),
    (fr.entreprises.get_by_siren, "siren", SIREN, f"/api/fr/entreprises/{SIREN}"),
    (fr.entreprises.get_directors, "siren", SIREN, f"/api/fr/entreprises/{SIREN}/directors"),
    (fr.bodacc.search_by_siren, "siren", SIREN, f"/api/fr/bodacc/{SIREN}"),
    (fr.inpi.list_exercises, "siren", SIREN, f"/api/fr/inpi/{SIREN}/exercises"),
    (lambda v: fr.inpi.get_bilan(v, "2024-12-31"), "siren", SIREN,
     f"/api/fr/inpi/{SIREN}/bilan"),
    (lambda v: fr.egapro.declaration(v, 2024), "siren", SIREN,
     f"/api/fr/egapro/{SIREN}/declaration"),
    (fr.egapro.latest_declaration, "siren", SIREN, f"/api/fr/egapro/{SIREN}/latest"),
    (fr.get_boamp, "idweb", "26-50647", "/api/fr/tenders/26-50647"),
    (fr.get_aide, "id_aid", "10731", "/api/fr/aides/10731"),
    (fr.get_acco, "id_or_numero", "ACCOTEXT000052404634",
     "/api/fr/accords/ACCOTEXT000052404634"),
    (fr.get_acco, "id_or_numero", "T07523067890", "/api/fr/accords/T07523067890"),
    (lambda v: fr.insee_siret(v, "k"), "siret", SIRET, f"/api/fr/insee/siret/{SIRET}"),
    (lambda v: fr.insee_headquarters(v, "k"), "siren", SIREN,
     f"/api/fr/insee/headquarters/{SIREN}"),
    (ccn.article, "kali_id", "KALIARTI000005769628", "/api/ccn/article/KALIARTI000005769628"),
    (ccn.accords_text, "acco_id", "ACCOTEXT000052404634",
     "/api/accords/text/ACCOTEXT000052404634"),
    (juris.decision, "decision_id", "JURITEXT000007023096",
     "/api/juris/decision/JURITEXT000007023096"),
    (juris.decision, "decision_id", "001-123456", "/api/juris/decision/001-123456"),
    (juris.decision, "decision_id", "62023CJ0123(01)",
     "/api/juris/decision/62023CJ0123%2801%29"),
    (juris.decision, "decision_id", "_x6fca01b2-e19c", "/api/juris/decision/_x6fca01b2-e19c"),
    (juris.decision, "decision_id", "ECLI:FR:CCASS:2021:C100123",
     "/api/juris/decision/ECLI%3AFR%3ACCASS%3A2021%3AC100123"),
    (bofip.bofip_lire, "identifiant", "BOI-ENR-DMTG-20-30-20-20-20240319",
     "/api/doctrine/bofip/BOI-ENR-DMTG-20-30-20-20-20240319"),
    (frenchtech.ft.get_annuaire, "slug", "ma-start-up", "/api/frenchtech/annuaire/ma-start-up"),
    (frenchtech.ft.get_annuaire, "slug", "%e3%82%aa-lab",
     "/api/frenchtech/annuaire/%25e3%2582%25aa-lab"),
    (frenchtech.ft.get_annuaire, "slug", "société", "/api/frenchtech/annuaire/soci%C3%A9t%C3%A9"),
    (lambda v: marques.fiche("FR", v), "numero", "5096177", "/api/marques/FR/5096177"),
    (lambda v: marques.fiche(v, "5096177"), "office", "WO", "/api/marques/WO/5096177"),
    (lambda v: reglement.ingestion(v, lancer=True), "idurba", "200054807_PLUi_20260306_B",
     "/api/reglements/200054807_PLUi_20260306_B/ingestion"),
    (lambda v: reglement.texte(v, max_chars=1000), "idurba", "80021_PLU_20251211",
     "/api/reglements/80021_PLU_20251211/raw"),
    (sante.finess.by_code, "finess", "2A0000014", "/api/sante/finess/2A0000014"),
    (sante.medicaments.fiche, "cis", "60234100", "/api/sante/medicaments/60234100"),
    (sante.essais.clinicaltrial, "nct", "NCT01234567",
     "/api/sante/essais/clinicaltrials/NCT01234567"),
    (sante.essais.ctis_essai, "eu_ct_number", "2022-500014-26-00",
     "/api/sante/essais/ctis/2022-500014-26-00"),
    (sante.publications.pubmed_article, "pmid", "38000001",
     "/api/sante/publications/pubmed/38000001"),
    (urba.georisques.risques_commune, "code_insee", COMMUNE,
     f"/api/urba/georisques/risques/{COMMUNE}"),
    (urba.qpv.by_commune, "code_insee", COMMUNE, f"/api/urba/qpv/{COMMUNE}"),
    (urba.epfif.lookup, "code_insee", "75056", "/api/urba/epfif/75056"),
    (urba.insee.revenus, "code_insee", COMMUNE, f"/api/urba/insee/{COMMUNE}/revenus"),
    (urba.iris.by_iris, "code", "2A0040101", "/api/urba/iris/by_iris/2A0040101"),
    (urba.iris.by_commune, "code", "75101", "/api/urba/iris/by_commune/75101"),
]
CAS = pytest.mark.parametrize("appel, argument, valeur, chemin", APPELS,
                              ids=[f"{c}" for _, _, _, c in APPELS])


@pytest.fixture
def vus(monkeypatch):
    """Les requêtes parties : le chemin tel qu'il est écrit, pas décodé."""
    chemins: list[str] = []

    def repond(requete: httpx.Request) -> httpx.Response:
        chemins.append(requete.url.raw_path.decode().split("?")[0])
        return httpx.Response(200, json={})

    for module in (http, ccn, juris):
        monkeypatch.setattr(module, "_BASE", "http://fod.invalid")
        monkeypatch.setattr(module, "_TOKEN", "jeton")
        monkeypatch.setattr(module, "_client", httpx.Client(
            base_url="http://fod.invalid", transport=httpx.MockTransport(repond)))
    return chemins


@CAS
def test_une_valeur_reelle_part_entiere(vus, appel, argument, valeur, chemin):
    appel(valeur)
    appel(f"  {valeur} ")
    assert vus == [chemin, chemin]


@CAS
@pytest.mark.parametrize("mauvaise", ["", "   ", ".", "..", "a/b", "../search", "a\\b", "a?b=1",
                                      "a#b", "a\nb", 'a"b', "a" * 300])
def test_ce_que_le_service_ne_rend_pas_n_est_pas_envoye(vus, appel, argument, valeur, chemin,
                                                        mauvaise):
    with pytest.raises(McpError) as refus:
        appel(mauvaise)
    assert vus == []
    assert refus.value.error.message.startswith(f"`{argument}`: ")


PAR_LEUR_FORME = [c for c in APPELS if c[1] in ("siren", "siret", "code_insee")]


@pytest.mark.parametrize("appel, argument, valeur, chemin", PAR_LEUR_FORME,
                         ids=[c for _, _, _, c in PAR_LEUR_FORME])
def test_siren_siret_et_commune_par_leur_forme(vus, appel, argument, valeur, chemin):
    for autre in (valeur[:-1], valeur + "1", "X" + valeur[1:], valeur[:-1] + "٣"):
        with pytest.raises(McpError, match=f"`{argument}`"):
            appel(autre)
    assert vus == []


@pytest.mark.parametrize("espace", [" ", "\u00a0", "\u202f", "\t"])
def test_les_espaces_qui_groupent_les_chiffres_sont_retires(vus, espace):
    fr.entreprises.get_by_siren(espace.join(("552", "032", "534")))
    client.lookup_siret(espace.join(("552", "032", "534", "00646")))
    assert vus == [f"/api/fr/entreprises/{SIREN}", f"/api/sirene/siret/{SIRET}"]


def test_la_corse_en_minuscules(vus):
    urba.qpv.by_commune("2a004")
    urba.qpv.by_commune("2b033")
    assert vus == ["/api/urba/qpv/2A004", "/api/urba/qpv/2B033"]


@CAS
@pytest.mark.parametrize("mauvaise", ["..;", "..;x=1", ".;", "..%3b", "%2e%2e", "%252e%252e",
                                      "%2f", "a%2Fb", "..?x", "..#x"])
def test_ni_parametre_ni_echappement(vus, appel, argument, valeur, chemin, mauvaise):
    with pytest.raises(McpError):
        appel(mauvaise)
    assert vus == []


#: Ce qui rend un segment jugé et échappé ; `urlencode` pour ce qui suit le `?`.
JUGES = {"_segment", "_siren", "_siret", "_commune", "_document", "urlencode"}
#: Écrits par le module, jamais par l'appelant : `(fichier, nom)`.
CONSTANTES = {("urba.py", "block")}


def _constante_de_chemin(noeud) -> bool:
    return isinstance(noeud, ast.Constant) and str(noeud.value).startswith("/api/")


def _est_juge(valeur) -> bool:
    return isinstance(valeur, ast.Call) and getattr(valeur.func, "id", "") in JUGES


def _chemins_non_juges(source: str, fichier: str) -> list[str]:
    """Ce qui entre dans un chemin sans passer par un des `JUGES`, fonction par fonction."""
    nus = []
    for fonction in ast.walk(ast.parse(source)):
        if not isinstance(fonction, ast.FunctionDef):
            continue
        juges = {c.id for n in ast.walk(fonction) if isinstance(n, ast.Assign)
                 and _est_juge(n.value) for c in n.targets if isinstance(c, ast.Name)}
        for n in ast.walk(fonction):
            if isinstance(n, ast.BinOp) and _constante_de_chemin(n.left) or (
                    isinstance(n, ast.Attribute) and _constante_de_chemin(n.value)):
                nus.append(f"{fichier}:{fonction.name}:{ast.unparse(n)}")
            if not isinstance(n, ast.JoinedStr):
                continue
            debut = n.values[0]
            racine = (isinstance(debut, ast.FormattedValue)
                      and getattr(debut.value, "id", "") == "_CHEMIN")
            if not (racine or _constante_de_chemin(debut)):
                continue
            nus += [f"{fichier}:{fonction.name}:{ast.unparse(v.value)}"
                    for v in n.values[racine:] if isinstance(v, ast.FormattedValue)
                    and not _est_juge(v.value)
                    and getattr(v.value, "id", "") not in juges
                    and (fichier, getattr(v.value, "id", "")) not in CONSTANTES]
    return nus


def test_aucun_chemin_du_dossier_ne_contourne_le_controle():
    dossier = pathlib.Path(http.__file__).parent
    assert [n for f in sorted(dossier.glob("*.py"))
            for n in _chemins_non_juges(f.read_text(), f.name)] == []


@pytest.mark.parametrize("corps", [
    'return _get(f"/api/x/{ident}")', 'return _get(f"/api/x/{ident.strip()}/y")',
    'return _get("/api/x/" + ident)', 'return _get("/api/x/{}".format(ident))',
    'return _get(f"{_CHEMIN}/{quote(ident)}")',
    'ident = ident.strip()\n    return _get(f"/api/x/{ident}")',
])
def test_un_appel_qui_le_contourne_se_voit(corps):
    assert _chemins_non_juges(f"def f(ident):\n    {corps}\n", "x.py")


def _outil(module, nom):
    from fastmcp import FastMCP

    m = FastMCP("t")
    module.register(m)
    return asyncio.run(m.get_tool(nom)).fn


def test_un_profil_de_commune_refuse_le_code_au_lieu_de_cinq_blocs_en_erreur(vus):
    from oto_mcp.tools import urba as outils

    with pytest.raises(McpError, match="code_insee"):
        _outil(outils, "urba_socio")("75/056")
    assert vus == []


def test_la_route_rest_d_un_accord_rend_400(vus):
    from starlette.requests import Request

    from oto_mcp.api import accords

    async def authentifie(_requete, _verificateur):
        return "sub", None

    routes = accords.make_routes(
        None, authentifie, lambda r, corps, status=200: (status, corps),
        lambda r, status, code, message=None: (status, code, message), None)
    lire = next(r.endpoint for r in routes if r.path.endswith("{id_or_numero}")
                and "GET" in r.methods)
    requete = Request({"type": "http", "method": "GET", "headers": [], "query_string": b"",
                       "path": "/", "path_params": {"id_or_numero": "a?b"}})
    status, code, message = asyncio.run(lire(requete))
    assert (status, code) == (400, "invalid_id")
    assert "id_or_numero" in message
    assert vus == []
