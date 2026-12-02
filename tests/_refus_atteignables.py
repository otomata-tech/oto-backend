"""Les refus qu'une capacité peut RÉELLEMENT rendre, par son propre chemin (#792).

Le cliquet des refus déclarés vérifiait qu'un code **existe dans le module** du
handler. Deux défauts en découlaient, et ils sont les deux faces d'un même axe manqué —
l'existence au lieu de l'ATTEIGNABILITÉ :

- une capacité pouvait déclarer un refus qu'elle ne rend **jamais** (un homonyme vivant
  dans le même fichier, levé par une autre capacité) : le contrat promet, le serveur ne
  suit pas, et le cliquet reste vert ;
- une capacité ne pouvait **pas** déclarer un refus qu'elle rend vraiment, s'il est levé
  **ailleurs** — le cas de la pose d'une clé, dont les refus de saisie remontent du
  coffre.

Ce module remonte le graphe d'appel depuis le handler et rend ce qui y est levable.

⚠️ **Ce qu'il ne sait pas faire, dit une fois pour toutes** : il ne juge pas si une
branche est *accessible* (une condition impossible reste « atteignable » ici), et il
s'arrête à `PROFONDEUR_MAX`. C'est un filet, pas une preuve — le rejeu d'un refus sur
la route servie reste le seul contrôle sans angle mort, et il vit dans
`tests/api/test_rest_contract_front_tiers.py`.

⚠️ **La résolution se fait sur les OBJETS, pas sur les imports lus dans le source** :
`getattr(module, nom)` dit ce que le code voit vraiment à l'exécution — un alias, un
ré-export ou un import relatif y sont déjà résolus. Lire les `import` du fichier
reviendrait à réimplémenter le résolveur de Python, et à s'en écarter au premier cas
tordu.
"""
from __future__ import annotations

import ast
import collections
import inspect
import re
import types
from typing import Optional

# Profondeur du graphe d'appel suivie depuis le handler. 4 suffit largement au dépôt :
# handler → helper d'autorisation → store → garde de saisie. Au-delà, le coût grimpe et
# la pertinence tombe (on atteindrait des utilitaires que personne ne considère comme
# une source de refus).
PROFONDEUR_MAX = 4

# Le paquet dont on accepte de suivre les fonctions. Suivre `psycopg` ou la stdlib
# n'apporterait rien et ferait exploser le parcours.
PAQUET = "oto_mcp"

REFUS = "AuthzDenied"
# Le refus d'une route écrite à la main (`api.base._json_error`) — les routes de NATURE
# qui déclarent leur contrat (`ContratDeRoute`) sont jugées sur le même parcours.
REFUS_REST = "_json_error"

# Un code d'erreur est un IDENTIFIANT, pas une phrase. Sans ce filtre, le premier
# argument de n'importe quelle exception (« secret requis », « DATABASE_URL not
# set ») devenait un code acceptable, et la règle du relais ouvrait la porte à tout.
_FORME_DE_CODE = re.compile(r"^[a-z][a-z0-9_]{2,49}$")


class Atteignables:
    """Ce qu'un chemin peut lever.

    - `codes` : les `AuthzDenied(<status>, "<code>")` **littéraux** ;
    - `statuts_relayes` : les statuts dont le code est CALCULÉ (`AuthzDenied(400,
      getattr(e, "code", …))`) — on ne peut pas savoir lequel sort, seulement qu'un
      code inconnu peut sortir sous ce statut ;
    - `codes_exceptions` : les premiers arguments littéraux des exceptions métier
      levées sur le chemin (`raise CredentialFieldsInvalid("empty_api_key", …)`), qui
      sont précisément ce qu'un relais transporte.
    """

    def __init__(self):
        self.codes: set[tuple[int, str]] = set()
        self.statuts_relayes: set[int] = set()
        self.codes_exceptions: set[str] = set()
        # oto#106 — la paire (statut, code) d'une exception métier qui porte les DEUX
        # (`UploadError(403, "forbidden")`), et le relais qui transporte les deux sans
        # rien fixer (`AuthzDenied(e.status, e.code)`). Sans ces deux relevés, les refus
        # que l'upload signé rend depuis toujours restaient indéclarables.
        self.paires_exceptions: set[tuple[int, str]] = set()
        self.relais_complet = False

    def accepte(self, status: int, code: str) -> bool:
        if (status, code) in self.codes:
            return True
        # Un relais complet transporte statut ET code : on n'accepte que les PAIRES
        # levées sur le chemin — un 404 ne devient pas un 403 parce qu'il est relayé.
        if self.relais_complet and (status, code) in self.paires_exceptions:
            return True
        # Un relais ne dit pas QUEL code il transporte : on accepte alors ceux que les
        # exceptions du chemin savent porter. Sans cette règle, un refus réellement
        # servi resterait indéclarable — l'autre face du défaut.
        return status in self.statuts_relayes and code in self.codes_exceptions


def _resout(noeud: ast.AST, module: types.ModuleType) -> Optional[object]:
    """`f` ou `mod.f` → l'objet que le code voit vraiment, ou None."""
    if isinstance(noeud, ast.Name):
        return getattr(module, noeud.id, None)
    if isinstance(noeud, ast.Attribute) and isinstance(noeud.value, ast.Name):
        porteur = getattr(module, noeud.value.id, None)
        if isinstance(porteur, types.ModuleType):
            return getattr(porteur, noeud.attr, None)
    return None


def _suivable(cible, racine: str) -> bool:
    """Suit-on cette fonction ? Le paquet du produit, **ou le module de départ**.

    La seconde clause n'est pas un confort de test : elle dit la vraie règle — on suit
    le chemin du handler, où qu'il vive. Sans elle, un banc d'épreuve hors paquet ne
    serait pas parcouru, et le garde-fou ne pourrait être éprouvé que sur les
    capacités qu'il garde — c'est-à-dire sur une cible mouvante.
    """
    if not inspect.isfunction(cible):
        return False
    mod = getattr(cible, "__module__", "")
    return mod.startswith(PAQUET) or mod == racine


def _fonctions_appelees(noeud: ast.AST, module: types.ModuleType,
                        racine: str = "") -> list:
    """Les fonctions du paquet que ce corps met en marche.

    ⚠️ **Les fonctions PASSÉES EN ARGUMENT comptent**, et c'est indispensable ici :
    tout handler asynchrone de ce dépôt sort de la boucle par
    `run_in_threadpool(_le_vrai_travail, …)`. Ne suivre que `f(...)` s'arrêterait à la
    première ligne de la moitié des capacités — la plus grosse d'entre elles a été
    trouvée ainsi, avec trois refus réels jugés inatteignables.
    """
    out = []
    for n in ast.walk(noeud):
        if not isinstance(n, ast.Call):
            continue
        candidats = [n.func] + list(n.args) + [k.value for k in n.keywords]
        for c in candidats:
            cible = _resout(c, module)
            if _suivable(cible, racine):
                out.append(cible)
    return out


def _releve(noeud: ast.AST, acc: Atteignables) -> None:
    """Les refus levés — ou FABRIQUÉS — dans ce corps.

    ⚠️ **Un refus `return`é compte autant qu'un refus `raise`d** (oto#217). Le dépôt a
    un idiome, et il est délibéré : une fonction *construit* le refus, l'appelant écrit
    `raise ns_not_found(…)` — « ce qui garde le `raise` visible sur la ligne du chemin
    d'erreur », dit sa propre docstring. Ne relever que les `raise` rendait ces refus
    INDÉCLARABLES : `datastore_not_found` (par `ns_not_found`), `row_locked`,
    `row_invalid`, `invalid_row_input` (par `_write_refusal`) sont tous servis depuis
    toujours et tous fabriqués ainsi. C'est la MÊME face manquée que le relais du #792 —
    un refus réellement rendu que le parcours ne savait pas voir — et la règle reste
    bornée au chemin : la fonction qui fabrique n'est parcourue que si le handler
    l'appelle.

    On ne retient qu'un `AuthzDenied` : une fonction qui rend autre chose n'est pas un
    refus, et le premier argument d'un objet quelconque ne doit pas devenir un code.
    """
    for n in ast.walk(noeud):
        if isinstance(n, ast.Call) and (getattr(n.func, "id", None)
                                        or getattr(n.func, "attr", None)) == REFUS_REST:
            # La réponse d'erreur d'une route écrite à la main (`_json_error(request,
            # statut, code)`) : même lecture qu'un `AuthzDenied`, décalée d'un argument.
            _code_du_refus(n.args[1:], acc)
            continue
        if isinstance(n, ast.Return) and isinstance(n.value, ast.Call) \
                and (getattr(n.value.func, "id", None)
                     or getattr(n.value.func, "attr", None)) == REFUS:
            _code_du_refus(n.value.args, acc)
            continue
        if not isinstance(n, ast.Raise) or not isinstance(n.exc, ast.Call):
            continue
        nom = getattr(n.exc.func, "id", None) or getattr(n.exc.func, "attr", None)
        args = n.exc.args
        if nom == REFUS:
            _code_du_refus(args, acc)
        elif nom and nom != REFUS and args and isinstance(args[0], ast.Constant):
            # Une exception métier dont le premier argument est un code : c'est la
            # matière qu'un relais transporte jusqu'au refus servi.
            if isinstance(args[0].value, str) and _FORME_DE_CODE.match(args[0].value):
                acc.codes_exceptions.add(args[0].value)
            # …ou un STATUT suivi d'un code (`UploadError(403, "forbidden")`) : la
            # paire entière, que seul un relais complet peut transporter.
            elif (isinstance(args[0].value, int) and len(args) > 1
                  and isinstance(args[1], ast.Constant)
                  and isinstance(args[1].value, str)
                  and _FORME_DE_CODE.match(args[1].value)):
                acc.paires_exceptions.add((args[0].value, args[1].value))


def _code_du_refus(args: list, acc: Atteignables) -> None:
    """`AuthzDenied(<statut>, <code>)` → ce que ce refus apporte au relevé."""
    if len(args) < 2:
        return
    if not isinstance(args[0], ast.Constant):
        # `AuthzDenied(e.status, e.code, …)` : le relais COMPLET d'une exception métier.
        if (isinstance(args[0], ast.Attribute) and args[0].attr == "status"
                and isinstance(args[1], ast.Attribute) and args[1].attr == "code"):
            acc.relais_complet = True
        return
    statut = args[0].value
    if isinstance(args[1], ast.Constant) and isinstance(args[1].value, str):
        acc.codes.add((statut, args[1].value))
    else:
        # Code CALCULÉ : on ne sait pas lequel sort, seulement le statut sous lequel
        # un code inconnu peut sortir.
        acc.statuts_relayes.add(statut)


def _cibles_declarees(fn) -> list:
    """Les fonctions qu'un appel met en marche par une DÉCLARATION, que l'arbre ne
    montre pas : la complétion commune des retours OAuth (`auth/flow.complete`) appelle
    le `finish` du fournisseur que le state désigne. Chacun est sur son chemin — un refus
    qu'un fournisseur lève est un refus de la complétion (oto-backend#1908)."""
    from oto_mcp.auth import flow as oauth_flow
    if fn is oauth_flow.complete:
        return [r.finish for r in oauth_flow.load_returns().values()]
    return []


def atteignables(handler) -> Atteignables:
    """Ce que ce handler peut lever, lui et ce qu'il appelle."""
    acc = Atteignables()
    vus: set = set()
    racine = getattr(handler, "__module__", "")
    # En LARGEUR : chaque fonction est vue à sa profondeur MINIMALE. En profondeur
    # (`pop()`), une fonction atteinte d'abord par un long chemin était marquée vue au
    # bord de `PROFONDEUR_MAX`, et son chemin court ignoré — un refus réellement levé
    # disparaissait selon l'ORDRE des appels dans le handler (02/12/2026).
    file = collections.deque([(handler, 0)])
    while file:
        fn, profondeur = file.popleft()
        cle = (getattr(fn, "__module__", ""), getattr(fn, "__qualname__", ""))
        if cle in vus or profondeur > PROFONDEUR_MAX:
            continue
        vus.add(cle)
        module = inspect.getmodule(fn)
        if module is None:
            continue
        try:
            corps = ast.parse(inspect.getsource(fn).lstrip())
        except (OSError, SyntaxError, IndentationError):
            continue
        _releve(corps, acc)
        for appelee in _fonctions_appelees(corps, module, racine) + _cibles_declarees(fn):
            file.append((appelee, profondeur + 1))
    return acc
