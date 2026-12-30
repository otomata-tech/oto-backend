"""L'outil visé existe-t-il ? Ce que le journal garde d'un appel vers un outil INCONNU.

Rien ne déclare alors ce qui est secret : la ligne garde le nom de l'outil s'il en a la forme
sans ressembler à une clé (sinon sa taille), les noms de champs qu'un outil connu déclare
avec leur taille, et le nombre des autres (`ARGS_UNDECLARED_KEY`). Aucune valeur, et l'erreur
se réduit à `unknown_tool`.

**Connu** = présent au catalogue BRUT du serveur (`tools.meta.resoudre_outil` lit le même) :
tout ce qui est monté, y compris masqué, désactivé, d'un connecteur privé ou non installé, ou
d'un serveur monté sous celui-ci. Un ancien nom et un nom au préfixe d'un tenant valent leur
outil. S'il ne se lit pas (`Catalogue.illisible`), l'appel suit son cours : sa ligne ne garde
que le nom de l'outil et le nombre de ses champs, et de l'erreur que sa nature. Un outil de
messagerie se reconnaît alors à sa déclaration (`journal_messages`), si l'installation garde
les messages entiers (`contenus_reduits`) : sa ligne suit la règle ordinaire.

Pour un outil inconnu, ce réglage ne change rien : rien n'y distingue un message d'un secret.

**Un appel cité** plus profond dans les arguments (relais dans un relais, corps et étapes d'une
recette, tour d'un déroulé) suit la même règle s'il vise un outil inconnu : ses valeurs, et
celles posées à côté du nom, se réduisent, et l'erreur se réduit à sa nature. Les outils de la
plateforme (`oto_*`) portent des appels : tout objet qui en a la forme y est jugé. Ailleurs un
tel objet est une donnée : seul un nom RETIRÉ (`outils_retires`) y est reconnu.

**Inconnu** = tout le reste, même au nom d'un connecteur du registre dont aucun outil n'est
monté (son module n'a pas pu se charger, ou l'instance ne le sert pas).
"""
from __future__ import annotations

import json
import logging
import re
import weakref
from dataclasses import dataclass, replace
from typing import Any, NamedTuple, Optional

from starlette.concurrency import run_in_threadpool

from .appels_relayes import (_CHARGES, _NOMS, _PROFONDEUR, RELAIS, lire_json, outil_vise,
                             taille_seule)
from .db.journal_calls import ARGS_UNDECLARED_KEY

logger = logging.getLogger(__name__)

ERREUR = "withheld: unknown_tool (message withheld)"

_FORME = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")
_NOM_MAX = 64
#: Un morceau de nom qu'aucun outil connu ne porte : court, et sans chiffre.
_MORCEAU_INCONNU = re.compile(r"[a-z]{1,12}")
#: Les débuts de clés d'API usuels.
_DEBUTS_DE_CLE = ("sk_", "pk_", "rk_", "pat_", "ghp_", "gho_", "ghs_", "github_pat_", "glpat_",
                  "xoxb_", "xoxp_", "whsec_", "key_", "token_", "secret_", "bearer_")

_PLATEFORME = frozenset(("oto", "data", "run", "feedback"))


class Reduit(NamedTuple):
    """Ce que la ligne garde d'un appel réduit."""
    outil: str
    arguments: Optional[dict]
    #: None : la nature de l'échec (`calllog`).
    erreur: Optional[str] = ERREUR


@dataclass(frozen=True)
class Catalogue:
    noms: frozenset
    champs: frozenset
    morceaux: frozenset
    #: Le préfixe de noms du tenant de l'appelant, résolu par `catalogue`.
    prefixe: str = ""
    illisible: bool = False

    @classmethod
    def de(cls, outils) -> "Catalogue":
        noms = frozenset(t.name for t in outils)
        return cls(
            noms=noms,
            champs=frozenset(p for t in outils
                             for p in ((t.parameters or {}).get("properties") or {})),
            morceaux=frozenset(m for n in noms for m in n.split("_")))

    @classmethod
    def en_panne(cls) -> "Catalogue":
        """Aucun outil ni champ ; un nom se garde s'il relève d'un connecteur du registre ou
        de la plateforme."""
        from . import providers
        return cls(noms=frozenset(), champs=frozenset(), illisible=True,
                   morceaux=_PLATEFORME.union(*(ns.split("_") for con in providers.REGISTRY.values()
                                                 for ns in con.namespaces)))

    def inconnu(self, outil: Any) -> bool:
        return not isinstance(outil, str) or not _formes(outil, self.prefixe) & self.noms

    def nom(self, outil: Any) -> str:
        """Le nom d'un outil inconnu, ou sa taille."""
        if isinstance(outil, str) and len(outil) <= _NOM_MAX and _FORME.fullmatch(outil):
            morceaux = outil.split("_")
            if (not outil.startswith(_DEBUTS_DE_CLE)
                    and any(m in self.morceaux for m in morceaux)
                    and all(m in self.morceaux or _MORCEAU_INCONNU.fullmatch(m)
                            for m in morceaux)):
                return outil
        return taille_seule(outil)

    def arguments(self, recus: Any) -> Any:
        """Les champs déclarés quelque part, avec leur taille ; le nombre des autres."""
        if recus is None:
            return None
        lus = lire_json(recus) if isinstance(recus, str) else recus
        if not isinstance(lus, dict):
            return taille_seule(recus)
        out: dict = {k: v if v is None else taille_seule(v)
                     for k, v in lus.items() if k in self.champs}
        if len(out) < len(lus):
            out[ARGS_UNDECLARED_KEY] = len(lus) - len(out)
        return out


def _formes(outil: str, prefixe: str) -> set:
    """`outil`, et le nom qu'il désigne : sans le préfixe du tenant, puis renommé."""
    from . import deprecations, tool_alias
    nom = tool_alias.canonical(outil, prefixe)
    return {outil, nom, deprecations.tool_canonique(nom)}


def _prefixe_de_l_appelant() -> str:
    """Lit la base si l'identité du message n'est pas encore résolue : jamais dans la boucle."""
    from . import tool_alias
    from .auth.hooks import current_user_sub_from_token
    try:
        return tool_alias.prefix_for(current_user_sub_from_token())
    except Exception as e:  # noqa: BLE001 — ne décide que du nom au journal ; l'appel est refusé plus loin
        logger.warning("outil inconnu : identité illisible, préfixe du tenant non lu (%s)",
                       type(e).__name__)
        return ""


_CATALOGUES: "weakref.WeakKeyDictionary[Any, Catalogue]" = weakref.WeakKeyDictionary()


async def catalogue(context: Any, *vises: Any) -> Optional[Catalogue]:
    """Le catalogue du serveur de l'appel, relu si l'un de `vises` n'y est pas (un outil a
    pu être monté depuis). None hors d'un serveur."""
    from fastmcp.server.providers.base import Provider
    serveur = getattr(getattr(context, "fastmcp_context", None), "fastmcp", None)
    if serveur is None:
        return None
    connu = _CATALOGUES.get(serveur)
    if connu is None or any(connu.inconnu(v) for v in vises):
        try:
            outils = await Provider.list_tools(serveur)
        except Exception as e:  # noqa: BLE001 — le journal n'arrête pas l'appel qu'il observe
            logger.warning("journal : catalogue des outils illisible (%s), arguments réduits",
                           type(e).__name__)
            return Catalogue.en_panne()
        if connu is None or connu.noms != {t.name for t in outils}:
            connu = _CATALOGUES[serveur] = Catalogue.de(outils)
        # L'identité ne se demande que pour un nom que le catalogue ne porte pas.
        if any(connu.inconnu(v) for v in vises):
            prefixe = await run_in_threadpool(_prefixe_de_l_appelant)
            return replace(connu, prefixe=prefixe) if prefixe else connu
    return connu


async def reduire(context: Any) -> Optional[Reduit]:
    """Ce que la ligne garde d'un appel, direct ou relayé, vers un outil inconnu ; None pour
    tout autre appel, journalisé comme avant."""
    outil, recus = context.message.name, context.message.arguments
    relais = RELAIS.get(outil)
    recus = recus if isinstance(recus, dict) else {}
    vises = _cibles(relais, recus) if relais else {}
    connus = await catalogue(context, outil, *vises.values())
    if connus is None:
        return None
    if connus.illisible:
        connus = _avec_la_messagerie(connus, outil, outil_vise(outil, recus))
    if connus.inconnu(outil):
        return Reduit(connus.nom(outil), connus.arguments(recus) or None,
                      None if connus.illisible else ERREUR)
    from .calllog import truncated_args
    vises = {c: v for c, v in vises.items() if connus.inconnu(v)}
    if not vises:
        lus = await sans_les_cites(connus, context, outil, recus)
        return None if lus is recus else Reduit(outil, truncated_args(lus, tool=outil), None)
    relayes = {"arguments", *vises}
    reste = {k: v for k, v in recus.items() if k in connus.champs and k not in relayes}
    out = truncated_args(await sans_les_cites(connus, context, outil, reste), tool=outil) or {}
    if len(reste) + len(relayes & set(recus)) < len(recus):
        out[ARGS_UNDECLARED_KEY] = len(recus) - len(reste) - len(relayes & set(recus))
    if relais.cible in vises and vises[relais.cible] is not None:
        out[relais.cible] = connus.nom(vises[relais.cible])
    if recus.get("arguments") is not None:
        out["arguments"] = str(connus.arguments(recus["arguments"]))
    if "recipe" in vises:
        corps = recus["recipe"]
        corps = lire_json(corps) if isinstance(corps, str) else corps
        out["recipe"] = str({"tool": connus.nom(corps["tool"]),
                             "arguments": connus.arguments(corps.get("arguments"))})
    return Reduit(outil, out)


def _avec_la_messagerie(connus: Catalogue, outil: str, vise: Optional[str]) -> Catalogue:
    """Catalogue illisible, messages gardés entiers : `outil` et sa cible `vise` valent
    connus si la cible est un outil de messagerie, dont les secrets sont déclarés."""
    from . import contenus_reduits, journal_messages
    if contenus_reduits.actif() or not journal_messages.champs(vise):
        return connus
    return replace(connus, noms=frozenset((outil, vise)))


async def sans_les_cites(connus: Catalogue, context: Any, outil: str, recus: dict) -> dict:
    """`recus`, chaque appel cité vers un outil inconnu réduit ; `recus` lui-même s'il n'en
    cite aucun."""
    cites: set = set()
    lus = _Cites(connus, cites).arguments(outil, recus)
    if cites:
        # Un nom absent du catalogue gardé peut être monté depuis, ou au préfixe du tenant.
        connus = await catalogue(context, *cites) or connus
        lus = _Cites(connus, set()).arguments(outil, recus)
    return recus if lus == recus else lus


async def arguments_de_la_cible(serveur: Any, outil: str, recus: dict) -> dict:
    """Les arguments de la cible d'un relais, pour sa propre ligne."""
    connus = _CATALOGUES.get(serveur)
    if connus is None:
        return recus
    from types import SimpleNamespace
    return await sans_les_cites(
        connus, SimpleNamespace(fastmcp_context=SimpleNamespace(fastmcp=serveur)), outil, recus)


_NOMME = re.compile(rf"""["'](?:{'|'.join(_NOMS)})\\*["']|\\u""")


def _se_lit(relais: str, recus: Any) -> bool:
    """Les arguments d'un relais sont un objet qui nomme sa cible par un texte. Une recette
    peut n'en nommer aucune si elle ne porte pas d'arguments."""
    lu = lire_json(recus) if isinstance(recus, str) else recus
    if not isinstance(lu, dict):
        return False
    cible = lu.get(RELAIS[relais].cible)
    if cible is None or cible == "":
        return relais != "oto_call" and lu.get("arguments") is None
    return isinstance(cible, str)


class _Cites:
    """Le parcours des arguments d'un appel. `vus` recueille les noms inconnus rencontrés."""

    def __init__(self, connus: Catalogue, vus: set):
        self.connus, self.vus = connus, vus

    def arguments(self, outil: Optional[str], recus: Any, reste: int = _PROFONDEUR,
                  cite: bool = False) -> Any:
        """Les arguments de `outil`, connu : ceux d'un relais suivent la règle de sa cible."""
        porteur = isinstance(outil, str) and outil.startswith("oto_")
        lu = lire_json(recus) if isinstance(recus, str) else recus
        if not isinstance(lu, dict) or reste <= 0:
            return self.valeur(recus, porteur, reste)
        cible = outil_vise(outil, lu) if outil in RELAIS else None
        if cible and self._inconnu(cible, True):
            nomme, portes = RELAIS[outil].cible, {"arguments"} & set(lu)
            return {nomme: self.connus.nom(cible),
                    **{k: self.connus.arguments(lu[k]) for k in portes},
                    **self.connus.arguments(
                        {k: v for k, v in lu.items() if k != nomme and k not in portes})}
        out = {}
        for k, v in lu.items():
            if cite and outil in RELAIS and k in RELAIS[outil].portes and v is not None and not isinstance(
                    lire_json(v) if isinstance(v, str) else v, dict):
                out[k] = taille_seule(v)
            elif k == "arguments" and cible:
                out[k] = self.charge(cible, v, reste - 1)
            else:
                out[k] = self.valeur(v, porteur, reste - 1)
        return recus if out == lu else out

    def charge(self, outil: str, recus: Any, reste: int) -> Any:
        if self._inconnu(outil, True) or (outil in RELAIS and not _se_lit(outil, recus)):
            return self.connus.arguments(recus)
        return self.arguments(outil, recus, reste, cite=True)

    def _inconnu(self, nom: str, porteur: bool) -> bool:
        from .outils_retires import RETIRES
        if (porteur or nom in RETIRES) and self.connus.inconnu(nom):
            self.vus.add(nom)
            return True
        return False

    def valeur(self, valeur: Any, porteur: bool, reste: int) -> Any:
        if isinstance(valeur, str):
            return self._texte(valeur, porteur, reste)
        if not isinstance(valeur, (dict, list)):
            return valeur
        if reste <= 0:
            return taille_seule(valeur)
        if isinstance(valeur, list):
            return [self.valeur(v, porteur, reste - 1) for v in valeur]
        noms = {c: valeur[c] for c in _NOMS if isinstance(valeur.get(c), str)}
        charges = {c: valeur[c] for c in _CHARGES if valeur.get(c) is not None}
        # `name` seul nomme bien autre chose qu'un outil ; `tool` non.
        appel = noms if charges else {c: n for c, n in noms.items() if c.startswith("tool")}
        cote = {k: v for k, v in valeur.items() if k not in noms and k not in charges}
        illisible = porteur and (
            any(n in RELAIS and not _se_lit(n, c)
                for n in appel.values() for c in (charges.values() or [cote]))
            or (charges and any(c in valeur and c not in noms and valeur[c] is not None
                                for c in _NOMS)))
        if any([self._inconnu(n, porteur) for n in appel.values()]) or illisible:
            return {**{c: self.connus.nom(n) if n in self.vus else n for c, n in noms.items()},
                    **{c: self.connus.arguments(v) for c, v in charges.items()},
                    **self.connus.arguments(cote)}
        vise = next(iter(appel.values()), None)
        return {k: (self.charge(vise, v, reste - 1) if k in charges and porteur
                    else self.valeur(v, porteur, reste - 1)) for k, v in valeur.items()}

    def _texte(self, texte: str, porteur: bool, reste: int) -> str:
        if not texte.lstrip().startswith(("{", "[", '"')) or not _NOMME.search(texte):
            return texte
        lu = lire_json(texte)
        if lu is None:                     # illisible ou trop long
            from .outils_retires import RETIRES
            return (taille_seule(texte) if porteur or any(r in texte for r in RETIRES)
                    else texte)
        out = self.valeur(lu, porteur, reste - 1)
        return texte if out == lu else json.dumps(out, ensure_ascii=False)


def _cibles(relais: Any, recus: dict) -> dict:
    """{champ qui nomme la cible: nom reçu} : la cible d'un relais, et l'outil du corps
    d'une recette. La cible d'`oto_call` compte même absente."""
    out: dict = {}
    if relais.cible in recus or relais.cible == "name":
        out[relais.cible] = recus.get(relais.cible)
    corps = recus.get("recipe") if "recipe" in relais.portes else None
    corps = lire_json(corps) if isinstance(corps, str) else corps
    if isinstance(corps, dict) and corps.get("tool") is not None:
        out["recipe"] = corps["tool"]
    return out
