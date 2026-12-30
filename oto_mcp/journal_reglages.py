"""Les réglages d'un connecteur au journal des appels : le geste, jamais sa valeur.

Seuls les champs reconnus de `oto_admin_connector_setting` restent en clair : `op` (une
opération de l'outil), `connector` (un connecteur du registre), `org_id` (un numéro) et
`key` (une clé de `CLES_CONNUES`). Le reste devient une empreinte (`journal_secrets.mask`),
le nom d'un argument inconnu compris.

L'outil se reconnaît à son nom (`est_un_reglage`), sous le préfixe d'un tenant comme mal
orthographié : un appel refusé avant l'outil laisse aussi sa ligne. L'appel relayé
(`oto_call`, ou toute enveloppe qui nomme sa cible) suit la même règle, que ses
`arguments` arrivent en objet ou en texte JSON.

L'erreur d'un tel appel se réduit à son code (`calllog.erreur_journalisable`, par
`concerne`), et Sentry n'en reçoit ni message ni corps (`lectures_sensibles.garde.
erreur_tue`, `sentry_setup`).
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from . import journal_secrets
from .connectors import cles_de_reglage

#: La route REST du même geste.
ROUTE = "/api/admin/connectors/settings"

_OPS = frozenset({"list", "set", "clear", "reload"})
_CHAMPS = ("op", "connector", "key", "value", "org_id")

#: Les clés de réglage que le code lit : les seules écrites en clair au journal. Une clé
#: absente d'ici est masquée, jamais l'inverse.
CLES_CONNUES = cles_de_reglage.CLES

_NOM_DE_REGLAGE = re.compile(r"connector\w*setting|setting\w*connector|admin\w*setting")
_NOM_D_OUTIL = re.compile(r"[A-Za-z0-9_]{1,64}")
#: Au-delà, un texte n'est pas un nom d'outil, même approché.
_NOM_MAX = 100
_NUMERO = re.compile(r"[0-9]{1,10}")
#: Enveloppes imbriquées suivies ; au-delà, tout est masqué.
_PROFONDEUR = 4


def est_un_reglage(outil: Any) -> bool:
    """`outil` nomme-t-il l'outil des réglages de connecteur, exactement ou à peu près ?"""
    if not isinstance(outil, str):
        return False
    return bool(_NOM_DE_REGLAGE.search(re.sub(r"[^a-z0-9]+", "_", outil.lower())))


def _objet(valeur: Any) -> Optional[dict]:
    """`valeur` si c'est un objet, ou l'objet que porte un texte JSON ; None sinon."""
    if isinstance(valeur, str):
        try:
            valeur = json.loads(valeur)
        except (ValueError, RecursionError):
            return None
    return valeur if isinstance(valeur, dict) else None


def _relais(outil: Any) -> bool:
    """`oto_call`, sous le préfixe d'un tenant compris, ou une enveloppe imbriquée (None)."""
    return outil is None or (isinstance(outil, str) and outil.endswith("_call"))


def concerne(outil: Any, arguments: Any = None, _reste: int = _PROFONDEUR) -> bool:
    """L'appel vise-t-il les réglages d'un connecteur, en direct ou relayé ?"""
    if est_un_reglage(outil):
        return True
    if not isinstance(arguments, dict):
        return False
    # Un relais nomme sa cible sous `name`, ou sous un nom d'argument inattendu ; une
    # autre enveloppe (une recette), sous `tool`.
    cibles = ([v for k, v in arguments.items() if k != "arguments"] if _relais(outil)
              else [arguments.get("name"), arguments.get("tool")])
    if any(isinstance(v, str) and len(v) <= _NOM_MAX and est_un_reglage(v) for v in cibles):
        return True
    vises = _objet(arguments.get("arguments"))
    if vises is None or _reste <= 0:
        return False
    cible = arguments.get("name")
    if not isinstance(cible, str):
        cible = None
    if not _relais(outil) or not _relais(cible):
        return False
    if cible is None:
        # Aucune cible nommée : les arguments se reconnaissent à leur forme.
        if "connector" in vises and ("key" in vises or "value" in vises):
            return True
    return concerne(None, vises, _reste - 1)


def _en_clair(champ: str, valeur: Any) -> bool:
    if champ == "op":
        return isinstance(valeur, str) and valeur in _OPS
    if champ == "key":
        return isinstance(valeur, str) and valeur in CLES_CONNUES
    if champ == "org_id":
        return ((isinstance(valeur, int) and not isinstance(valeur, bool))
                or (isinstance(valeur, str) and bool(_NUMERO.fullmatch(valeur))))
    if champ == "connector":
        from . import providers
        return isinstance(valeur, str) and valeur in providers.REGISTRY
    return False


def reduire(arguments: dict) -> dict:
    return {(k if k in _CHAMPS else journal_secrets.mask(k)):
            (v if v is None or _en_clair(k, v) else journal_secrets.mask(v))
            for k, v in arguments.items()}


def _reduire_l_enveloppe(enveloppe: dict, reste: int) -> dict:
    out: dict[str, Any] = {}
    for k, v in enveloppe.items():
        if k == "arguments":
            vises = _objet(v)
            if vises is None or reste <= 0:
                out[k] = None if v is None else journal_secrets.mask(v)
            elif "arguments" in vises:
                out[k] = _reduire_l_enveloppe(vises, reste - 1)
            else:
                out[k] = reduire(vises)
        elif k in ("name", "tool"):
            out[k] = (v if v is None or (isinstance(v, str) and _NOM_D_OUTIL.fullmatch(v))
                      else journal_secrets.mask(v))
        else:
            out[journal_secrets.mask(k)] = None if v is None else journal_secrets.mask(v)
    return out


def arguments_reduits(outil: Any, arguments: Any) -> Optional[dict]:
    """Les arguments journalisables d'un appel qui vise les réglages d'un connecteur ; None
    pour tout autre appel. Un sous-objet est rendu en texte, comme le reste du journal."""
    if not isinstance(arguments, dict) or not concerne(outil, arguments):
        return None
    if not est_un_reglage(outil) or "arguments" in arguments:
        out = _reduire_l_enveloppe(arguments, _PROFONDEUR)
    else:
        out = reduire(arguments)
    return {k: str(v) if isinstance(v, dict) else v for k, v in out.items()}
