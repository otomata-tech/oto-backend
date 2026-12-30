"""L'en-tête `X-Oto-Sub` d'une Custom API : quel compte oto fait l'appel.

Réglage de la carte (`caller_header`, absent = éteint) : allumé, chaque requête vers la
base de la carte porte l'identifiant du compte de l'appel, pour que le service distant
trace ses appelants (`docs/connector-vault.md` § L'en-tête `X-Oto-Sub`).

- **La valeur** vient de l'identité vérifiée de l'appel
  (`auth.hooks.current_user_sub_from_token`), jamais d'un argument, d'une définition ni
  de la carte. Il n'y a pas de règle propre aux agents : un travail hébergé ou planifié
  présente un jeton, et c'est le compte de ce jeton.
- **Elle se pose sur la requête préparée**, dans l'adaptateur
  (`egress_transport.AdaptateurEpingle`, `avant_envoi`) : après l'auth, les en-têtes
  constants et ce que `requests` recopie d'un saut à l'autre, donc en dernier.
- **Elle ne part que vers l'origine de la base** (schéma, hôte, port) : retirée à tout
  autre saut. Le serveur de jetons a sa propre session, qui n'a pas ce passage.
- **Jamais une adresse mail** : l'identifiant est celui que donne l'annuaire qui signe le
  jeton, préfixé du tenant (`tenancy.qualify`) ; celui d'un tenant tiers peut en être
  une. Un identifiant qui porte un `@`, même encodé, ne part pas.
- **Pas en consultation « en tant que »** : le compte de l'appel y est celui de la personne
  consultée, qui n'appelle pas. L'appel est refusé ; l'en-tête ne dit jamais ce compte, ni
  celui de qui consulte.
- **Éteint, ou sans compte**, l'en-tête est retiré quelle que soit son origine : le
  service ne lit jamais sous ce nom une valeur qu'oto n'a pas posée.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import unquote

from .. import egress_transport, session_org
from ..auth import hooks
from ..providers.api import CALLER_FIELD, CALLER_HEADER, CALLER_ON, is_caller_header

log = logging.getLogger("oto_mcp.connectors.api_appelant")

#: Un identifiant de compte admis dans un en-tête : ASCII visible, sans espace.
_COMPTE = re.compile(r"[\x21-\x7e]{1,256}")


class AppelantRefuse(ValueError):
    """L'appel ne part pas. Le message ne cite jamais la valeur de l'identifiant."""


def _porte_une_arobase(compte: str) -> bool:
    """`@`, ou sa forme encodée (`%40`), autant de fois qu'elle l'a été."""
    lu, avant = unquote(compte), compte
    while lu != avant:
        lu, avant = unquote(lu), lu
    return "@" in lu


@dataclass(frozen=True)
class EnTeteAppelant:
    """Ce qu'une session de Custom API fait de `X-Oto-Sub` sur chaque requête préparée."""
    compte: Optional[str] = field(default=None, repr=False)
    origine: Optional[tuple] = None

    def __call__(self, demande) -> None:
        for nom in [n for n in demande.headers if is_caller_header(n)]:
            del demande.headers[nom]
        if self.compte is not None and egress_transport.origine(demande.url) == self.origine:
            demande.headers[CALLER_HEADER] = self.compte


def actif(fields: dict) -> bool:
    return (fields.get(CALLER_FIELD) or "").strip().lower() == CALLER_ON


def pour(fields: dict, base_url: str) -> EnTeteAppelant:
    """Le passage à poser sur la session des appels de cette carte. `base_url` : l'adresse
    de la base, sans identifiants. Lève `AppelantRefuse`, avant tout envoi."""
    if (fields.get("auth_mode") or "").strip().lower() == "header" \
            and is_caller_header(fields.get("header_name")):
        raise AppelantRefuse(f"`header_name` cannot be `{CALLER_HEADER}`: oto reserves this "
                             "header. Set another header name on the Custom API card")
    if not actif(fields):
        return EnTeteAppelant()
    if session_org.current_view_user() is not None:
        raise AppelantRefuse(f"this card tells the service which account calls "
                             f"(`{CALLER_HEADER}`), and a call made while viewing oto as "
                             "someone else cannot say it. Nothing was sent. Leave this "
                             f"view, or turn `{CALLER_FIELD}` off on the Custom API card")
    compte = hooks.current_user_sub_from_token()
    if compte is None:
        if hooks.requete_authentifiee():
            raise AppelantRefuse(f"this card sends `{CALLER_HEADER}`, and the account of "
                                 "this call could not be read. Nothing was sent")
        log.warning("api : appel sans compte, `%s` non envoyé", CALLER_HEADER)
        return EnTeteAppelant()
    if not _COMPTE.fullmatch(compte):
        raise AppelantRefuse(f"the account id of this call cannot be sent as "
                             f"`{CALLER_HEADER}`: it holds a character a header does not "
                             "take. Nothing was sent")
    if _porte_une_arobase(compte):
        raise AppelantRefuse(f"the account id of this call holds an `@`, as an email address "
                             f"does, and is never sent as `{CALLER_HEADER}`. Nothing was "
                             f"sent. Turn `{CALLER_FIELD}` off on the Custom API card, or "
                             "ask the administrator of your sign-in server for opaque "
                             "account ids")
    return EnTeteAppelant(compte, egress_transport.origine(base_url))
