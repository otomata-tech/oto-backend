"""Un appel d'outil est-il celui d'une PERSONNE, dans sa session interactive ?

Quelques écritures ne partent que d'une personne qui les voit partir, jamais d'une
routine : remplacer des heures de paie, confirmer les saisies d'un mois
(`tools/silae_act.py`). Ce module dit, pour l'appel en cours, ce qui fait qu'il n'en
est pas une — ou rien :

- un appel RELAYÉ (`relaye`, posé par `tools/meta.executer_cible` autour de la cible) :
  recette, fonction, cascade, agent intégré — tout sauf `oto_call` d'une personne
  (`direct=True`), fail-closed pour un relais ajouté demain QUI PASSE PAR
  `executer_cible`. Un nouveau répartiteur qui appellerait `tool.run` directement ne
  poserait pas la marque : son appel serait lu comme celui d'une personne. Tout relais
  neuf passe donc par `executer_cible` ;
- ce que la garde des lectures sensibles refuse déjà (`lectures_sensibles.garde.
  appel_indirect`) : jeton de délégation d'un agent hébergé, travail porté par le
  jeton, clé d'org, worker, service, opérateur qui « voit en tant que » ;
- le jeton d'API d'une personne (`token_kind="user"`) : il nomme une personne, mais
  tourne aussi bien sans elle (un script planifié) — seule une session interactive
  (OAuth au bord MCP, session au bord REST : aucun jeton nommé) passe.

Ce que ce module ne voit pas : une routine hébergée ailleurs qui revient par une
session OAuth ordinaire. Le client déclaré (`client_name`) se lit, il ne s'oppose pas.
"""
from __future__ import annotations

import contextlib
import contextvars
from typing import Iterator, Optional

_RELAYE: contextvars.ContextVar[bool] = contextvars.ContextVar("oto_appel_relaye",
                                                               default=False)


@contextlib.contextmanager
def relaye(direct: bool) -> Iterator[None]:
    """Marque l'appel de la cible comme relayé, sauf l'appel direct d'une personne."""
    jeton = _RELAYE.set(not direct)
    try:
        yield
    finally:
        _RELAYE.reset(jeton)


def hors_session() -> Optional[str]:
    """Ce qui fait que l'appel en cours n'est pas celui d'une personne dans sa session
    interactive, en anglais (le refus le cite), ou None."""
    if _RELAYE.get():
        return "a recipe, a function, a cascade or the in-app agent"
    from .auth import hooks
    from .lectures_sensibles import garde
    indirect = garde.appel_indirect()
    if indirect is not None:
        return indirect
    porteur = hooks.porteur_rest()
    types = {hooks.current_token_axes().get("token_kind"),
             *((porteur.get("token_kind"),) if porteur is not None else ())}
    if "user" in types:
        return "a personal API key (it runs unattended as well)"
    return None
