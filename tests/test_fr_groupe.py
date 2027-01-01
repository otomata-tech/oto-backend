"""La chaîne capitalistique se remonte ET se descend — signal #337.

Le besoin est de qualifier l'INDÉPENDANCE : une entreprise appartient-elle, directement
ou via N intermédiaires, à un groupe ? Cas fondateur d'une campagne : 4 leads sur 5
écartés parce que l'INSEE les classait « grande entreprise » — c'étaient des FILIALES,
petites en propre (la catégorie INSEE se calcule sur le périmètre GROUPE, pas sur
l'entité). Sans la chaîne, `categorie_entreprise` fait mentir le ciblage.

La matière existe déjà côté amont, elle n'était pas assemblée :
- l'arête ENFANT → PARENT est le mandataire PERSONNE MORALE du RNE, rendu avec son
  SIREN par `entreprises.get_by_siren` (le même bloc que lit `fr_get`) ;
- l'arête PARENT → ENFANTS passe par l'index plein texte amont, qui indexe les
  DIRIGEANTS (relevé du 2026-08-28 sur l'OpenAPI de recherche-entreprises :
  « q : termes pour une recherche textuelle (dénomination et/ou adresse, dirigeants,
  élus) »). Vérifié par différentiel : `q=TREMBLAINE MORANDIN` rend FLS IMMOBILIER,
  EDITIONS LEGISTATIVES et SOCIETE CIVILE ARVIL — aucun de ces noms ne partage un
  token avec la requête, seul le mandataire les relie.

Les charges utiles ci-dessous sont FICTIVES, calquées sur la forme des réponses de
recherche-entreprises (relevé du 2026-08-28), y compris leur bruit : commissaires aux comptes mêlés aux
actionnaires, trois parents au même niveau, SAS muette sur son actionnaire.
"""
from __future__ import annotations

import pytest


class _Reg:
    """FastMCP minimal : capture les fonctions décorées par @mcp.tool()."""

    def __init__(self):
        self.tools = {}

    def tool(self, *a, **k):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn
        if a and callable(a[0]):
            return deco(a[0])
        return deco


def _pm(denom, siren, qualite):
    return {"denomination": denom, "siren": siren, "qualite": qualite,
            "type_dirigeant": "personne morale"}


def _pp(nom, qualite):
    return {"nom": nom, "prenoms": "X", "qualite": qualite,
            "type_dirigeant": "personne physique"}


# --- Répertoire amont fictif (forme relevée le 2026-08-28) --------------------------------
_CAC = _pm("AUDIT EXEMPLE SA", "000002063", "Commissaire aux comptes titulaire")

_REPERTOIRE = {
    # Chaîne à 3 étages : TREMBLAINE VAUCLAIRE → TREMBLAINE MORANDIN → BELVOR → SPTX.
    "000001883": {
        "siren": "000001883", "nom_complet": "TREMBLAINE VAUCLAIRE",
        "nature_juridique": "5710", "categorie_entreprise": "ETI",
        "etat_administratif": "A", "activite_principale": "58.11Z",
        "dirigeants": [_pm("TREMBLAINE MORANDIN", "000001644", "Président de SAS"), _CAC],
    },
    "000001644": {
        "siren": "000001644", "nom_complet": "TREMBLAINE MORANDIN",
        "nature_juridique": "5599", "categorie_entreprise": "ETI",
        "etat_administratif": "A",
        "dirigeants": [
            _pp("UNTEL", "Président du conseil d’administration"),
            _pm("BELVOR", "000001131", "Administrateur"),
            _pm("AUDITEUR EXEMPLE", "000002006", "Commissaire aux comptes suppléant"),
            _CAC,
        ],
    },
    "000001131": {
        "siren": "000001131", "nom_complet": "BELVOR", "nature_juridique": "5699",
        "categorie_entreprise": "ETI", "etat_administratif": "A",
        "dirigeants": [
            _pp("DURAND", "Président du directoire"),
            _pm("SOCIETE DEPARTICIPATION INVESTISSEMENTS TREMBLAINE \"S.P.T.X\"",
                "000001289", "Membre du conseil de surveillance"),
            _CAC,
        ],
    },
    # Tête : plus aucun mandataire personne morale hors CAC.
    "000001289": {
        "siren": "000001289", "nom_complet": "S.P.T.X", "nature_juridique": "5499",
        "etat_administratif": "A", "dirigeants": [_pp("TREMBLAINE", "Gérant")],
    },
    # Trois parents AU MÊME NIVEAU : c'est un graphe, pas une chaîne.
    "000001859": {
        "siren": "000001859", "nom_complet": "ORVAL BRUNE SA",
        "nature_juridique": "5599", "categorie_entreprise": "PME",
        "etat_administratif": "A",
        "dirigeants": [
            _pp("MARTIN", "Directeur Général"),
            _pm("SARL EXEMPLE TELEDIFFUSION", "000001164", "Administrateur"),
            _pm("QL 00 (SARL)", "000001347", "Administrateur"),
            _pm("REVISEURS ASSOCIES", "000001826", "Commissaire aux comptes titulaire"),
            _pm("SA QUILLANDRE LIVRE", "000001941", "Administrateur"),
        ],
    },
    "000001164": {"siren": "000001164", "nom_complet": "EXEMPLE TELEDIFFUSION",
                  "nature_juridique": "5499", "dirigeants": []},
    "000001347": {"siren": "000001347", "nom_complet": "QL 00",
                  "nature_juridique": "5499", "dirigeants": []},
    # `nom_complet` accole le sigle, `nom_raison_sociale` ne l'a pas : c'est la
    # seconde qui part en requête (relevé en réel sur TREMBLAINE MORANDIN).
    "000001941": {"siren": "000001941",
                  "nom_complet": "QUILLANDRE LIVRE (QUILLANDRE)",
                  "nom_raison_sociale": "QUILLANDRE LIVRE",
                  "nature_juridique": "5599", "categorie_entreprise": "GE",
                  "etat_administratif": "A", "dirigeants": []},
    # SAS dont l'actionnaire n'est PAS publié : son éditeur parent la détient à 100 %, le RNE
    # n'en dit rien. Le piège que le signal met en garde de ne jamais lire comme
    # « indépendante ».
    "000001107": {
        "siren": "000001107", "nom_complet": "EDITIONS EXEMPLE ET FILS",
        "nature_juridique": "5710", "categorie_entreprise": "PME",
        "etat_administratif": "A",
        "dirigeants": [
            _pp("PETIT", "Président de SAS"),
            _pm("CAP SUD EXPERTISE ET AUDIT", "444444444",
                "Commissaire aux comptes titulaire"),
        ],
    },
    # Deux holdings qui se détiennent en boucle — le parcours ne doit pas y tourner.
    "111111111": {"siren": "111111111", "nom_complet": "BOUCLE A",
                  "nature_juridique": "5499",
                  "dirigeants": [_pm("BOUCLE B", "222222222", "Gérant")]},
    "222222222": {"siren": "222222222", "nom_complet": "BOUCLE B",
                  "nature_juridique": "5499",
                  "dirigeants": [_pm("BOUCLE A", "111111111", "Gérant")]},
    # Deux auditeurs, deux libellés : « commissaire » et « contrôleur » des comptes.
    "444444440": {"siren": "444444440", "nom_complet": "ASSOCIATION AUDITEE",
                  "nature_juridique": "9220",
                  "dirigeants": [_CAC,
                                 _pm("CABINET X", "555555555",
                                     "Contrôleur des comptes")]},
    # Un seul mandataire personne morale, et c'est un GIE dont on est MEMBRE.
    "333333333": {"siren": "333333333", "nom_complet": "EDITEUR ADHERENT",
                  "nature_juridique": "5710",
                  "dirigeants": [_pm("GIE PROEXEMPLE", "000002097", "Membre")]},
    # Filiale d'un groupe étranger : son président est une société HORS RNE, que la
    # source rend sans SIREN (ni pays, ni forme juridique : `denomination` et `qualite`
    # seulement). Cas mesuré par oto#209 : 449 `indeterminee` sur 500 sociétés criblées.
    "666666666": {"siren": "666666666", "nom_complet": "FILIALE FRANCE",
                  "nature_juridique": "5710",
                  "dirigeants": [_pp("MARTIN", "Directeur général"),
                                 _pm("ACME HOLDING GMBH", None, "Président de SAS"),
                                 _CAC]},
    # Une société qui se désigne elle-même comme gérante (erreur de saisie au
    # registre) : le lien est rendu, il ne mène nulle part.
    "777777777": {"siren": "777777777", "nom_complet": "AUTO GEREE",
                  "nature_juridique": "5499",
                  "dirigeants": [_pm("AUTO GEREE", "777777777", "Gérant")]},
    # Le répertoire connaît le SIREN mais n'en dit RIEN (unité non diffusible, ou
    # SIREN de test) : nom_complet à None. Relevé sur 999999999.
    "999999999": {"siren": "999999999", "nom_complet": None, "dirigeants": []},
}

# --- Candidats de l'index plein texte pour `q=QUILLANDRE LIVRE` (29 amont) -------
# 4 d'entre eux n'ont AUCUN lien avec Quillandre Livre : ils ne sont là que par le
# token « QUILLANDRE » ou « LIVRE » de leur nom. C'est le bruit que la vérification
# par SIREN doit écarter — et la raison pour laquelle l'index seul ne suffit pas.
_HL = "000001941"
_CANDIDATS_HL = [
    {"siren": "000001941", "nom_complet": "QUILLANDRE LIVRE", "dirigeants": []},
    {"siren": "000001370", "nom_complet": "CSE QUILLANDRE LIVRE", "dirigeants": []},
    {"siren": "000001461", "nom_complet": "L'ATELIER LIVRE", "dirigeants": []},
    {"siren": "000001701", "nom_complet": "ATELIER QUILLANDRE", "dirigeants": []},
    {"siren": "000002212", "nom_complet": "LEA EXEMPLE", "dirigeants": []},
    {"siren": "000001974", "nom_complet": "EDITIONS DU PONT", "categorie_entreprise": "PME",
     "etat_administratif": "A",
     "dirigeants": [_pm("QUILLANDRE LIVRE", _HL, "Associé commandité")]},
    {"siren": "000001792", "nom_complet": "SOCIETE DES EDITIONS DUPONT ET DURAND",
     "categorie_entreprise": "PME", "etat_administratif": "A",
     "dirigeants": [_pm("REVISEURS ASSOCIES", "000001826",
                        "Commissaire aux comptes titulaire"),
                    _pm("QUILLANDRE LIVRE", _HL, "Administrateur")]},
    {"siren": "000001198", "nom_complet": "LES EDITIONS EXEMPLE",
     "categorie_entreprise": "PME", "etat_administratif": "A",
     "dirigeants": [_pm("QUILLANDRE LIVRE", _HL,
                        "Associé indéfiniment et solidairement responsable")]},
    # GIE professionnel : Quillandre y est MEMBRE, ce n'est ni une détention ni un
    # contrôle. Le rendre au même rang qu'une filiale fausserait le tri.
    {"siren": "000002097", "nom_complet": "GIE PROEXEMPLE", "etat_administratif": "A",
     "dirigeants": [_pm("QUILLANDRE LIVRE", _HL, "Membre")]},
]


class _Entreprises:
    """Stub du proxy FOD — compte ses appels (le fan-out est un coût réel)."""

    def __init__(self, candidats=None):
        self.appels = []
        self._candidats = candidats if candidats is not None else _CANDIDATS_HL

    def get_by_siren(self, siren):
        self.appels.append(("get", siren))
        return _REPERTOIRE.get(siren)

    def search(self, query=None, page=1, per_page=25, **kw):
        self.appels.append(("search", query, page))
        debut = (page - 1) * per_page
        lot = self._candidats[debut:debut + per_page]
        return {"results": lot, "total_results": len(self._candidats),
                "page": page, "per_page": per_page}


@pytest.fixture()
def fr_groupe(monkeypatch):
    amont = _Entreprises()
    monkeypatch.setattr("oto_mcp.fod.fr.entreprises", amont)
    from oto_mcp.tools import fr_groupe as mod
    reg = _Reg()
    mod.register(reg)
    tool = reg.tools["fr_groupe"]
    tool.amont = amont
    return tool


# --- Ascendant ----------------------------------------------------------------

def test_l_ascendant_remonte_toute_la_chaine_jusqu_a_la_tete(fr_groupe):
    out = fr_groupe(siren="000001883", op="ascendant")
    chemin = [(l["de"], l["vers"]) for l in out["liens"]]
    assert chemin == [("000001883", "000001644"),
                      ("000001644", "000001131"),
                      ("000001131", "000001289")]
    assert [t["siren"] for t in out["tetes"]] == ["000001289"]
    assert out["tetes"][0]["profondeur"] == 3


def test_le_commissaire_aux_comptes_n_est_jamais_un_parent(fr_groupe):
    """Un auditeur n'est pas un actionnaire. Sans cette exclusion, l'auditeur devient la
    tête de groupe de la moitié du CAC 40 et contamine toute la chaîne."""
    out = fr_groupe(siren="000001883", op="ascendant")
    remontes = {l["vers"] for l in out["liens"]}
    assert "000002063" not in remontes   # l'auditeur
    assert "000002006" not in remontes   # Auditeur Exemple
    # La réponse NOMME ce qu'elle a écarté, plutôt que de le faire en silence.
    assert out["exclus"]["controle_des_comptes"] >= 3


def test_le_CONTROLEUR_des_comptes_est_ecarte_comme_le_commissaire(fr_groupe):
    """Trouvé en DÉNOMBRANT les qualités réelles du registre (1 101 mandataires
    personnes morales sur 18 groupes, 2026-08-28), pas en relisant le code : la mention
    « contrôleur des comptes » — l'auditeur des associations et des mutuelles — existe
    à côté de « commissaire aux comptes », et une exclusion sur le seul mot
    « commissaire » la laissait passer pour une filiale."""
    out = fr_groupe(siren="444444440", op="ascendant")
    assert out["liens"] == []
    assert out["exclus"]["controle_des_comptes"] == 2


def test_orval_brune_est_un_GRAPHE_pas_une_chaine(fr_groupe):
    """Trois personnes morales au MÊME niveau : un parcours en profondeur en
    manquerait deux. D'où le parcours en largeur."""
    out = fr_groupe(siren="000001859", op="ascendant", max_depth=1)
    niveau1 = sorted(l["vers"] for l in out["liens"] if l["profondeur"] == 1)
    assert niveau1 == ["000001164", "000001347", "000001941"]


def test_une_SAS_muette_est_INDETERMINEE_jamais_independante(fr_groupe):
    """62 % de la cible sont des SAS, dont le registre ne publie pas l'actionnaire
    (le RBE est fermé au public depuis le 31/07/2024). Exemple & Fils ne remonte
    aucune personne morale alors qu'son éditeur parent la détient à 100 %."""
    out = fr_groupe(siren="000001107", op="ascendant")
    assert out["tetes"] == []
    assert out["confiance"] == "indeterminee"
    assert "independent" in out["caveat"].lower()


def test_l_absence_de_parent_est_une_REPONSE_pas_une_erreur(fr_groupe):
    """Leçon du signal voisin #420 : un agent qui lit `error` arrête sa ligne et la
    campagne repaie le lot. Une absence est une réponse valide."""
    out = fr_groupe(siren="000001107", op="ascendant")
    assert "error" not in out
    assert out["siren"] == "000001107"
    assert out["denomination"] == "EDITIONS EXEMPLE ET FILS"


def test_un_cycle_de_holdings_ne_boucle_pas(fr_groupe):
    """Les holdings se détiennent en boucle. Le lien qui REFERME la boucle est rendu
    (c'est une information), mais il n'ouvre pas un tour de plus."""
    out = fr_groupe(siren="111111111", op="ascendant")
    assert [(l["de"], l["vers"]) for l in out["liens"]] == [
        ("111111111", "222222222"), ("222222222", "111111111")]
    assert out["tetes"] == []          # A est déjà visité : B n'est pas une tête
    assert out["cycle"] is True
    assert len([a for a in fr_groupe.amont.appels if a[0] == "get"]) == 2


def test_max_depth_borne_le_parcours_et_le_DIT(fr_groupe):
    out = fr_groupe(siren="000001883", op="ascendant", max_depth=1)
    assert len(out["liens"]) == 1
    assert out["tronque"] is True      # il restait des nœuds à explorer


def test_un_parcours_TRONQUE_n_est_pas_INDETERMINE(fr_groupe):
    """Défaut trouvé en exerçant le tool contre l'API RÉELLE : Orval-Brune à
    max_depth=1 sortait `confiance="indeterminee"` avec TROIS parents dans `liens`,
    parce que la confiance globale ne se lisait que sur les têtes — et il n'y en a pas
    quand on s'arrête en chemin. Or `indeterminee` porte une consigne précise (« ne
    jamais lire comme indépendante ») : la rendre pour « on s'est arrêté avant »
    la vide de son sens là où elle compte."""
    out = fr_groupe(siren="000001859", op="ascendant", max_depth=1)
    assert out["tetes"] == []
    assert out["tronque"] is True
    assert out["confiance"] == "moyenne"


# --- Indétermination : dire POURQUOI (oto#209) ---------------------------------

def test_un_mandataire_sans_SIREN_est_RENDU_pas_reduit_a_un_compteur(fr_groupe):
    """Un président personne morale sans SIREN — une société étrangère, hors RNE — ne
    peut pas être suivi, mais c'est souvent le seul indice d'un groupe étranger. Réduit
    à `sans_siren: 1`, il faisait lire « aucun groupe » ; la source donne pourtant sa
    dénomination et sa qualité, rendues telles quelles, sans rien en déduire."""
    out = fr_groupe(siren="666666666", op="ascendant")
    assert out["exclus"]["sans_siren"] == [
        {"de": "666666666", "denomination": "ACME HOLDING GMBH",
         "qualite": "Président de SAS"}]
    assert out["confiance"] == "indeterminee"
    assert "sans_siren" in out["motifs_indetermination"]
    assert "aucun_mandataire_personne_morale" not in out["motifs_indetermination"]


@pytest.mark.parametrize("siren,motifs", [
    ("000001289", ["aucun_mandataire_personne_morale"]),   # S.P.T.X : gérant personne physique
    ("000001107", ["controle_des_comptes"]),               # Exemple & Fils : un CAC, rien d'autre
    ("333333333", ["liens_non_traverses"]),                # membre d'un GIE
    ("666666666", ["controle_des_comptes", "sans_siren"]),
    ("777777777", ["lien_vers_elle_meme"]),
])
def test_l_indetermination_se_distingue_MECANIQUEMENT(fr_groupe, siren, motifs):
    """`indeterminee` recouvrait cinq situations ; « aucun mandataire personne
    morale » n'est pas « des mandataires personnes morales sans SIREN »."""
    out = fr_groupe(siren=siren, op="ascendant")
    assert out["confiance"] == "indeterminee"
    assert out["motifs_indetermination"] == motifs


def test_un_parent_atteint_ne_porte_pas_de_motif_d_indetermination(fr_groupe):
    out = fr_groupe(siren="000001883", op="ascendant")
    assert out["confiance"] != "indeterminee"
    assert "motifs_indetermination" not in out
    assert out["exclus"]["sans_siren"] == []


# --- Confiance ----------------------------------------------------------------

@pytest.mark.parametrize("qualite,attendu", [
    ("Associé commandité", "forte"),
    ("Associé indéfiniment et solidairement responsable", "forte"),
    ("Gérant et associé indéfiniment et solidairement responsable", "forte"),
    ("Président de SAS", "moyenne"),
    ("Administrateur", "moyenne"),
    ("Membre du conseil de surveillance", "moyenne"),
    ("Membre", "faible"),
    ("Liquidateur", "faible"),
    ("Grand Manitou", "inconnue"),
])
def test_la_qualite_gouverne_la_confiance(qualite, attendu):
    from oto_mcp.tools.fr_groupe import confiance_du_lien
    assert confiance_du_lien(qualite) == attendu


def test_forte_prime_sur_moyenne_dans_une_qualite_composee():
    """« Gérant ET associé indéfiniment responsable » porte les deux vocabulaires :
    c'est la mention de DÉTENTION qui doit l'emporter, pas l'ordre du test."""
    from oto_mcp.tools.fr_groupe import confiance_du_lien
    assert confiance_du_lien("Gérant et associé indéfiniment responsable") == "forte"


def test_un_lien_faible_est_rendu_mais_pas_TRAVERSE(fr_groupe):
    """Être MEMBRE d'un GIE professionnel n'est ni une détention ni un contrôle :
    traverser ce lien ferait remonter vers un faux parent, et de là vers tous ses
    autres membres. Le lien est rendu — l'appelant en juge — mais pas suivi."""
    out = fr_groupe(siren="333333333", op="ascendant")
    assert [(l["vers"], l["confiance"], l["traverse"]) for l in out["liens"]] == [
        ("000002097", "faible", False)]
    assert out["tetes"] == []
    assert len([a for a in fr_groupe.amont.appels if a[0] == "get"]) == 1


# --- Descendant ---------------------------------------------------------------

def test_le_descendant_ne_garde_que_les_liens_VERIFIES_par_siren(fr_groupe):
    """L'index amont rend des candidats sur le NOM ; seul le SIREN du mandataire
    prouve le lien. 4 candidats sur 9 ne sont là que par un token de leur nom, et le
    9ᵉ est Quillandre Livre elle-même."""
    out = fr_groupe(siren="000001941", op="descendant")
    retenus = sorted(f["siren"] for f in out["filiales"])
    assert retenus == ["000001198", "000001792", "000001974", "000002097"]
    assert "000001461" not in retenus     # L'ATELIER LIVRE : token « LIVRE » seul
    assert "000001701" not in retenus     # ATELIER QUILLANDRE : token « QUILLANDRE » seul
    assert out["candidats_examines"] == 9


def test_le_descendant_ecarte_aussi_le_commissaire_aux_comptes(fr_groupe):
    """Dupont-Durand porte Réviseurs Associés ET Quillandre : c'est le lien Quillandre qui le retient,
    et il doit être qualifié par LA BONNE qualité."""
    out = fr_groupe(siren="000001941", op="descendant")
    filiale = [f for f in out["filiales"] if f["siren"] == "000001792"][0]
    assert filiale["qualite"] == "Administrateur"
    assert filiale["confiance"] == "moyenne"


def test_le_descendant_ne_se_compte_pas_lui_meme_en_filiale(fr_groupe):
    out = fr_groupe(siren="000001941", op="descendant")
    assert "000001941" not in {f["siren"] for f in out["filiales"]}


def test_le_descendant_cherche_sur_la_RAISON_SOCIALE_et_le_dit(fr_groupe):
    """`nom_complet` accole le sigle entre parenthèses (relevé en réel :
    « TREMBLAINE MORANDIN (TREMBLAINE MORANDIN) ») — du bruit pour un index plein texte.
    La requête réellement envoyée est rendue, sinon l'appelant ne peut pas juger d'un
    inventaire maigre."""
    out = fr_groupe(siren="000001941", op="descendant")
    assert out["requete"] == "QUILLANDRE LIVRE"
    assert ("search", "QUILLANDRE LIVRE", 1) in fr_groupe.amont.appels


def test_les_liens_les_plus_FORTS_arrivent_en_tete(fr_groupe):
    """L'ordre amont est un rang de pertinence TEXTUELLE : il ne dit rien de la force
    du lien, et laisserait une adhésion à un GIE devant une détention."""
    out = fr_groupe(siren="000001941", op="descendant")
    assert [f["confiance"] for f in out["filiales"]] == [
        "forte", "forte", "moyenne", "faible"]


def test_le_descendant_DIT_qu_il_a_tronque(monkeypatch):
    """L'index amont plafonne à 25 par page et 10 000 résultats au total : sur un
    grand groupe (un grand groupe = 1 476 candidats), l'exhaustivité est hors d'atteinte.
    Le taire ferait passer un échantillon pour un inventaire."""
    bruit = [{"siren": f"9000000{i:02d}", "nom_complet": f"LIVRE {i}",
              "dirigeants": []} for i in range(30)]
    amont = _Entreprises(candidats=_CANDIDATS_HL + bruit)
    monkeypatch.setattr("oto_mcp.fod.fr.entreprises", amont)
    from oto_mcp.tools import fr_groupe as mod
    reg = _Reg()
    mod.register(reg)
    out = reg.tools["fr_groupe"](siren="000001941", op="descendant", max_pages=1)
    assert out["candidats_examines"] == 25
    assert out["candidats_total_amont"] == 39
    assert out["candidats_tronques"] is True


def test_aucune_filiale_est_une_REPONSE_pas_une_erreur(monkeypatch):
    amont = _Entreprises(candidats=[
        {"siren": "000001461", "nom_complet": "L'ATELIER LIVRE", "dirigeants": []}])
    monkeypatch.setattr("oto_mcp.fod.fr.entreprises", amont)
    from oto_mcp.tools import fr_groupe as mod
    reg = _Reg()
    mod.register(reg)
    out = reg.tools["fr_groupe"](siren="000001941", op="descendant")
    assert out["filiales"] == []
    assert out["total"] == 0
    assert "error" not in out


# --- Refus nommés -------------------------------------------------------------

def test_un_siren_malforme_est_refuse_en_nommant_le_defaut(fr_groupe):
    from oto_mcp.mcp_errors import McpError
    with pytest.raises(McpError) as e:
        fr_groupe(siren="12345", op="ascendant")
    assert "9 digits" in str(e.value)


def test_un_siren_sans_denomination_est_refuse_pas_devine(fr_groupe):
    """L'amont rend une coquille (`nom_complet: null`) pour un SIREN qu'il ne
    connaît pas — et son client `get_by_siren` a un repli qui rend le PREMIER
    résultat quand le SIREN exact manque. Chercher les filiales d'une coquille
    ramènerait celles d'une entreprise homonyme."""
    from oto_mcp.mcp_errors import McpError
    with pytest.raises(McpError) as e:
        fr_groupe(siren="999999999", op="descendant")
    assert "999999999" in str(e.value)


def test_un_siren_absent_du_repertoire_est_refuse(fr_groupe):
    from oto_mcp.mcp_errors import McpError
    with pytest.raises(McpError):
        fr_groupe(siren="123456780", op="ascendant")


def test_un_op_inconnu_est_refuse(fr_groupe):
    from oto_mcp.mcp_errors import McpError
    with pytest.raises(McpError):
        fr_groupe(siren="000001941", op="lateral")


# --- Budget du handshake ------------------------------------------------------

def test_la_description_du_tool_tient_dans_son_budget(fr_groupe):
    """Recopiée dans chaque session, multipliée par ~470 outils : une phrase de plus
    ici est payée à chaque tour par chaque agent (docs/conventions.md, §budget)."""
    import inspect
    assert len(inspect.cleandoc(fr_groupe.__doc__)) < 1800


def test_le_budget_se_mesure_SANS_dependre_de_l_interpreteur():
    """⚠️ **Python 3.13 dédente `__doc__` à la compilation, pas 3.10** — et le venv
    local est en 3.13 quand la box et la CI sont en 3.10. Mesuré sur `__doc__` brut,
    ce budget passait en local et tombait en CI sur la MÊME docstring (run
    33167819440 : 1 917 caractères contre 1 719). Un test qui mesure l'interpréteur
    autant que le texte n'est pas un budget.

    Ici on relit le LITTÉRAL du source — c'est exactement ce que 3.10 stocke dans
    `__doc__` — et on vérifie qu'après `cleandoc` les deux chemins donnent la même
    valeur. Le garde-fou vaut pour tout budget mesuré sur une docstring."""
    import ast
    import inspect
    import pathlib

    src = pathlib.Path(__file__).resolve().parents[1] / "oto_mcp/tools/fr_groupe.py"
    arbre = ast.parse(src.read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(arbre)
              if isinstance(n, ast.FunctionDef) and n.name == "fr_groupe")
    litteral = ast.get_docstring(fn, clean=False)      # == __doc__ en Python 3.10

    from oto_mcp.tools.fr_groupe import register
    reg = _Reg()
    register(reg)
    charge = reg.tools["fr_groupe"].__doc__            # dépend de l'interpréteur

    assert inspect.cleandoc(litteral) == inspect.cleandoc(charge)
    assert len(inspect.cleandoc(litteral)) < 1800
