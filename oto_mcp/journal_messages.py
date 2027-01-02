"""Un message envoyé, préparé ou planifié est journalisé SANS son contenu.

Les outils de messagerie (mail, chat, SMS, LinkedIn, campagnes, demandes de signature)
déclarent, près de leur connecteur, les arguments qui portent le message : corps, objet,
destinataires, pièces jointes (`MESSAGES` dans `providers/<connecteur>.py`, réuni par
`providers.MESSAGES_PAR_OUTIL` ; ceux de la plateforme, ci-dessous). Le journal garde de
chacun une empreinte et une taille — `#3f7a91c04e2b (128 characters)` : deux appels vers le
même destinataire se rapprochent, rien ne se relit. L'outil, l'opération, le compte, les
identifiants techniques (fil, brouillon, canal), l'issue et le code d'erreur restent lisibles.

L'ERREUR d'un appel qui porte ou envoie un message ne garde que sa nature (code nommé ou
type, statut HTTP) : celle d'un fournisseur recopie volontiers une adresse ou un texte.

**La règle suit le réglage d'installation `OTO_CONTENUS_REDUITS`** (`contenus_reduits`).
Éteint, la ligne garde le message tel qu'il est reçu, relayé compris, et l'erreur son texte ;
les secrets restent masqués (`tels_que_recus`, `calllog._message_tu`).

Celle des champs LIBRES (`journal_valeurs`), que ce module applique aux mêmes endroits, ne
dépend pas du réglage.

La règle vaut pour les lignes à venir. La purge rétroactive (`journal_secrets.
secret_arg_names_by_tool`, `oto-mcp maintenance`) ne lit pas ces déclarations : les lignes
déjà écrites restent telles quelles.

`tests/test_journal_messages.py` échoue sur un outil d'envoi dont un champ libre n'est ni
déclaré ici ni laissé lisible par écrit.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from . import appels_relayes, contenus_reduits, journal_secrets, journal_valeurs

#: Les outils de messagerie de la plateforme, qui n'ont pas de connecteur.
DE_LA_PLATEFORME = {
    "email_send": "to subject body cc reply_to cta_text cta_url image_url image_alt",
}

_DEJA_REDUIT = re.compile(r"#[0-9a-f]{12} \(\d+ (?:items|characters)\)")


def outils() -> dict[str, frozenset]:
    """`{outil → arguments qui portent un message}`."""
    from . import providers
    return {**providers.MESSAGES_PAR_OUTIL,
            **{o: frozenset(c.split()) for o, c in DE_LA_PLATEFORME.items()}}


def champs(outil: Optional[str]) -> frozenset:
    """Les arguments de `outil` qui portent un message. Vide pour tout autre outil."""
    return outils().get(outil, frozenset()) if isinstance(outil, str) else frozenset()


def reduire(valeur: Any) -> str:
    """L'empreinte et la taille d'une valeur. Idempotent."""
    if isinstance(valeur, str) and _DEJA_REDUIT.fullmatch(valeur):
        return valeur
    taille = (f"{len(valeur)} items" if isinstance(valeur, (list, tuple))
              else f"{len(str(valeur))} characters")
    return f"{journal_secrets.mask(valeur)} ({taille})"


#: Un appel porté par des arguments (la cible d'un `oto_call`, le corps d'une recette, le
#: tour d'un déroulé) : ce qui nomme l'outil, et ce qui porte ses arguments.
_NOMS = ("name", "tool", "tool_name", "function")
_CHARGES = ("arguments", "input", "args", "params", "parameters")
_TEXTE_MAX = 100_000
_PROFONDEUR = 64


def masquer(tool: Optional[str], arguments: dict, *, messages: bool = True) -> dict:
    """`arguments`, ce qui porte un message ou une valeur libre réduit : les champs de
    l'outil, et ceux de tout appel porté dedans, en objet ou en texte JSON. Un argument déjà
    déclaré secret garde sa seule empreinte, posée par l'appelant. `messages=False` : les
    valeurs libres seules."""
    return _champs_reduits(tool, _parcourir(arguments, _PROFONDEUR, messages), messages)


def au_journal(tool: Optional[str], recus: dict, masques: dict) -> dict:
    """Les arguments que la ligne garde : `recus`, les arguments de l'appel, `masques`, les
    mêmes sans leurs secrets (`appels_relayes.masquer`)."""
    return (masquer(tool, masques) if contenus_reduits.actif()
            else masquer(tool, tels_que_recus(tool, recus, masques), messages=False))


def tels_que_recus(tool: Optional[str], recus: dict, masques: dict) -> dict:
    """Réglage éteint : `masques`, où chaque argument qui porte un message sans aucun secret
    garde la forme reçue. Le masquage des secrets lit un texte JSON en objet, et ne laisse que
    la taille d'un relais dans un relais : ici, il n'y avait rien à y masquer."""
    out = dict(masques)
    relais = appels_relayes.RELAIS.get(tool)
    for champ, recu in recus.items():
        if champ not in out or out[champ] == recu:
            continue
        if relais and champ == "arguments":
            cible = recus.get(relais.cible)
            message = porte_un_message(tool, {relais.cible: cible, champ: recu})
            sur = appels_relayes.sans_secret(cible, recu)
        else:
            message = porte_un_message(tool, {champ: recu})
            sur = appels_relayes.rien_a_masquer(recu)
        if message and sur:
            out[champ] = recu
    return out


def porte_un_message(tool: Optional[str], arguments: Any) -> bool:
    """L'appel, ou un appel porté dedans, vise un outil de messagerie avec des arguments que
    la réduction des messages toucherait."""
    return (isinstance(arguments, dict)
            and masquer(tool, arguments) != masquer(tool, arguments, messages=False))


def _champs_reduits(outil: Optional[str], arguments: dict, messages: bool) -> dict:
    declares = champs(outil) - journal_secrets.secret_arg_names(outil) if messages else frozenset()
    arguments = journal_valeurs.reduire(outil, arguments)
    return {k: reduire(v) if k in declares and v is not None else v
            for k, v in arguments.items()} if declares else arguments


def _lire(texte: str) -> Any:
    if len(texte) > _TEXTE_MAX:
        return None
    try:
        lu = json.loads(texte)
    except (ValueError, RecursionError):
        return None
    return lu if isinstance(lu, (dict, list)) else None


def _parcourir(valeur: Any, reste: int, messages: bool) -> Any:
    if isinstance(valeur, str):
        return _parcourir_un_texte(valeur, reste, messages)
    if not isinstance(valeur, (dict, list)):
        return valeur
    if reste <= 0:
        return reduire(valeur)
    if isinstance(valeur, list):
        return [_parcourir(v, reste - 1, messages) for v in valeur]
    vises = [valeur[c] for c in _NOMS
             if messages and champs(valeur.get(c)) or journal_valeurs.champs(valeur.get(c))]
    out = {k: _charge(vises, v, reste, messages) if vises and k in _CHARGES and v is not None
           else _parcourir(v, reste - 1, messages) for k, v in valeur.items()}
    for outil in vises:                    # les arguments posés à côté du nom
        nommes = {k: out[k] for k in _NOMS if k in out}
        out = {**_champs_reduits(outil, out, messages), **nommes}
    return out


def _charge(vises: list, charge: Any, reste: int, messages: bool) -> Any:
    lu = _lire(charge) if isinstance(charge, str) else charge
    if not isinstance(lu, dict):
        return reduire(charge)
    lu = _parcourir(lu, reste - 1, messages)
    for outil in vises:
        lu = _champs_reduits(outil, lu, messages)
    return lu


def _parcourir_un_texte(texte: str, reste: int, messages: bool) -> str:
    if not (texte.lstrip().startswith(("{", "["))
            and any(n in texte for n in _NOMS) and any(c in texte for c in _CHARGES)):
        return texte
    lu = _lire(texte)
    if lu is None:
        from . import providers
        cites = {**(outils() if messages else {}), **providers.VALEURS_LIBRES_PAR_OUTIL,
                 **journal_valeurs.DE_LA_PLATEFORME}
        return reduire(texte) if any(o in texte for o in cites) else texte
    masque = _parcourir(lu, reste - 1, messages)
    return texte if masque == lu else json.dumps(masque, ensure_ascii=False)


def tait_l_erreur(outil: Optional[str], arguments: Any) -> bool:
    """L'erreur de cet appel ne garde que sa nature : l'outil déclare un message, et l'appel
    en porte un ou fait autre chose que lire. Une lecture sans message garde la sienne."""
    declares = champs(outil)
    if not declares:
        return False
    if not isinstance(arguments, dict):
        return True
    if any(arguments.get(c) not in (None, "", [], {}) for c in declares):
        return True
    from .tools import effets
    op = arguments.get("op")
    if op is not None and not isinstance(op, str):
        return True
    try:
        return effets.effet(outil, arguments)[0] != "lire"
    except effets.EffetNonDeclare:
        return True
