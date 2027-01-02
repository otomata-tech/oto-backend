"""Un connecteur dont le jeton se renouvelle passe par le mécanisme commun : l'issue d'un
renouvellement ne s'écrit que sur la ligne du coffre qui a été lue (`auth/ligne_relue.py`,
docs/connector-vault.md).

Lecture du SOURCE, sans liste à tenir pour les connecteurs en règle. Un module neuf qui
parle d'un jeton de renouvellement, ou un paquet de la bibliothèque qui en renouvelle un,
fait rougir cet essai tant qu'il n'emploie pas les gestes communs, ou n'est pas rangé ici
avec sa raison. Le comportement : `test_renouvellement_ligne_relue.py`.
"""
from __future__ import annotations

import ast
from pathlib import Path

import oto.tools

RACINE = Path(__file__).resolve().parent.parent / "oto_mcp"

#: Écrire un secret renouvelé, ou marquer un refus, à condition que la ligne soit la même.
GESTES = {"remplacer_secret", "mark_rejected_if_unchanged"}
#: Ce qui trahit un renouvellement, en nom, en argument ou en texte.
JETON = {"refresh_token", "refresh_long_lived"}

#: Les modules qui parlent d'un jeton de renouvellement sans en renouveler un.
SANS_RENOUVELER: dict[str, str] = {
    "auth/anon.py": "nous sommes l'émetteur : jeton anonyme, sans ligne au coffre",
    "auth/inscription_dynamique.py": "nous sommes l'émetteur : inscription d'un client MCP",
    "auth/mcp_discovery.py": "nous sommes l'émetteur : métadonnées annoncées",
    "auth/salesforce.py": "le consentement ; le renouvellement est dans salesforce_session",
    "auth/slack.py": "refuse une app dont les jetons tournent",
    "auth/zoho.py": "le consentement ; le renouvellement est dans zoho_session",
    "connectors/api_apps.py": "refuse un jeton personnel sur une app partagée ; api_oauth renouvelle",
    "connectors/destination_de_carte.py": "nomme le champ d'un secret posé, sans le renouveler",
    "tools/hubspot.py": "la sonde lit l'état du jeton sans le renouveler",
    "tools/posthog.py": "le client prend son jeton d'auth/posthog, qui renouvelle",
    "tools/sellsy.py": "le client prend son jeton d'auth/sellsy, qui renouvelle",
    "tools/stripe.py": "le client prend son jeton d'auth/stripe, qui renouvelle",
}

#: Les marquages d'un refus sans relire la ligne : aucun ne suit un renouvellement.
MARQUAGES_DIRECTS: dict[str, str] = {
    "auth/linkedin_ads.py": "un 401 de l'API après un renouvellement réussi (`marquer_rejet`)",
    "connectors/api_apps.py": "l'app a changé d'adresse depuis la pose de la clé",
    "tools/crunchbase.py": "session de navigateur expirée : elle ne se renouvelle pas",
    "tools/meta_ads_session.py": "jeton sans renouvellement",
}

#: Un paquet de la bibliothèque qui renouvelle un jeton → le module d'ici qui l'emploie.
BIBLIOTHEQUE: dict[str, str] = {
    "instagram_meta": "tools/instagram_meta_session.py",
    "jefacture": "auth/jefacture.py",
    "linkedin_ads": "auth/linkedin_ads.py",
    "microsoft": "auth/microsoft.py",
    "planity": "ouvre une session par identifiants : aucun jeton au coffre",
    "salesforce": "tools/salesforce_session.py",
    "sellsy": "auth/sellsy.py",
    "ubersuggest": "auth/ubersuggest.py",
    "zoho": "tools/zoho_session.py",
    "zohoanalytics": "tools/zohoanalytics.py",
    "zohodesk": "tools/zohodesk.py",
    "zohosign": "tools/zohosign.py",
}


def _modules() -> dict[str, ast.AST]:
    return {str(p.relative_to(RACINE)): ast.parse(p.read_text(encoding="utf-8"))
            for d in ("auth", "tools", "connectors") for p in sorted((RACINE / d).rglob("*.py"))}


def _mots(arbre: ast.AST) -> set[str]:
    """Les noms, attributs, arguments, imports et textes entiers d'un module."""
    mots: set[str] = set()
    for n in ast.walk(arbre):
        if isinstance(n, ast.Name):
            mots.add(n.id)
        elif isinstance(n, ast.Attribute):
            mots.add(n.attr)
        elif isinstance(n, (ast.keyword, ast.arg)) and n.arg:
            mots.add(n.arg)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            mots.add(n.value)
        elif isinstance(n, ast.alias):
            mots.add(n.name.rsplit(".", 1)[-1])
    return mots


def _en_regle(mots: set[str], sessions: set[str]) -> bool:
    return bool(mots & (GESTES | sessions))


def _etat() -> tuple[set[str], set[str]]:
    """Les modules en règle, et ceux qui parlent d'un jeton de renouvellement sans l'être."""
    mots = {nom: _mots(a) for nom, a in _modules().items()}
    # Un outil délègue à son module `<x>_session`, qui porte les gestes.
    sessions = {Path(nom).stem for nom, m in mots.items()
                if nom.endswith("_session.py") and m & GESTES}
    en_regle = {nom for nom, m in mots.items() if _en_regle(m, sessions)}
    return en_regle, {nom for nom, m in mots.items() if m & JETON} - en_regle


def test_un_module_qui_renouvelle_emploie_les_gestes_communs():
    _, hors = _etat()
    assert hors == set(SANS_RENOUVELER), (
        "modules qui parlent d'un jeton de renouvellement hors du mécanisme commun, ou "
        f"entrée périmée : {sorted(hors ^ set(SANS_RENOUVELER))}")


def test_un_refus_se_marque_sur_la_ligne_relue():
    """`mark_rejected` sans `conn` n'a pas relu la ligne sous son verrou."""
    directs = {nom for nom, arbre in _modules().items() for n in ast.walk(arbre)
               if isinstance(n, (ast.Attribute, ast.Name))
               and (n.attr if isinstance(n, ast.Attribute) else n.id) == "mark_rejected"
               and not _sous_verrou(arbre, n)} - {"connectors/health.py"}
    assert directs == set(MARQUAGES_DIRECTS), sorted(directs ^ set(MARQUAGES_DIRECTS))


def _sous_verrou(arbre: ast.AST, fonction: ast.AST) -> bool:
    return any(isinstance(c, ast.Call) and c.func is fonction
               and any(k.arg == "conn" for k in c.keywords) for c in ast.walk(arbre))


def test_un_paquet_qui_renouvelle_est_branche_en_regle():
    en_regle, _ = _etat()
    paquets = set()
    for racine in map(Path, oto.tools.__path__):
        for p in racine.glob("*/*.py"):
            if _mots(ast.parse(p.read_text(encoding="utf-8"))) & JETON:
                paquets.add(p.parent.name)
    inconnus = paquets - set(BIBLIOTHEQUE)
    assert not inconnus, f"paquets qui renouvellent un jeton, à ranger : {sorted(inconnus)}"
    hors = {p: m for p, m in BIBLIOTHEQUE.items()
            if m.endswith(".py") and m not in en_regle}
    assert not hors, f"branchés hors du mécanisme commun : {hors}"


def test_l_essai_voit_un_connecteur_neuf():
    """Un module d'essai qui renouvelle à sa façon n'est pas en règle ; avec les gestes, si."""
    maison = _mots(ast.parse("def f(row):\n    lib.refresh(refresh_token=row['secret'])\n"
                             "    set_credential(row)\n"))
    assert maison & JETON and not _en_regle(maison, {"zoho_session"})
    assert _en_regle(maison | {"remplacer_secret"}, set())
    assert _en_regle(maison | {"zoho_session"}, {"zoho_session"})
