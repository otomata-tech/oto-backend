"""Ce que le journal garde d'un appel dont l'outil n'est pas au catalogue du serveur.

Le nom demandé s'il a la forme d'un nom d'outil (sinon sa taille), les noms de champs qu'un
outil du catalogue déclare avec leur taille, le nombre des autres (`ARGS_UNDECLARED_KEY`), et
`unknown_tool` pour erreur. Le catalogue est celui du serveur AVANT filtrage
(`tools.meta.resoudre_outil` lit le même) ; un ancien nom et un nom au préfixe d'un tenant
valent leur outil.
"""
from __future__ import annotations

import logging
import re
import weakref
from dataclasses import dataclass, replace
from typing import Any, Optional

from starlette.concurrency import run_in_threadpool

from .appels_relayes import RELAIS, lire_json, taille_seule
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


@dataclass(frozen=True)
class Catalogue:
    noms: frozenset
    champs: frozenset
    morceaux: frozenset
    #: Le préfixe de noms du tenant de l'appelant, résolu par `catalogue`.
    prefixe: str = ""

    @classmethod
    def de(cls, outils) -> "Catalogue":
        noms = frozenset(t.name for t in outils)
        return cls(
            noms=noms,
            champs=frozenset(p for t in outils
                             for p in ((t.parameters or {}).get("properties") or {})),
            morceaux=frozenset(m for n in noms for m in n.split("_")))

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
        outils = await Provider.list_tools(serveur)
        if connu is None or connu.noms != {t.name for t in outils}:
            connu = _CATALOGUES[serveur] = Catalogue.de(outils)
        # L'identité ne se demande que pour un nom que le catalogue ne porte pas.
        if any(connu.inconnu(v) for v in vises):
            prefixe = await run_in_threadpool(_prefixe_de_l_appelant)
            return replace(connu, prefixe=prefixe) if prefixe else connu
    return connu


async def reduire(context: Any) -> Optional[tuple[str, Optional[dict]]]:
    """`(outil, arguments)` à journaliser pour un appel, direct ou relayé, vers un outil
    inconnu ; None pour tout autre appel, journalisé comme avant."""
    outil, recus = context.message.name, context.message.arguments
    relais = RELAIS.get(outil)
    recus = recus if isinstance(recus, dict) else {}
    vises = _cibles(relais, recus) if relais else {}
    connus = await catalogue(context, outil, *vises.values())
    if connus is None:
        return None
    if connus.inconnu(outil):
        return connus.nom(outil), connus.arguments(recus) or None
    vises = {c: v for c, v in vises.items() if connus.inconnu(v)}
    if not vises:
        return None
    from .calllog import truncated_args
    relayes = {"arguments", *vises}
    reste = {k: v for k, v in recus.items() if k in connus.champs and k not in relayes}
    out = truncated_args(reste, tool=outil) or {}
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
    return outil, out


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
