"""Les bornes du nom et de l'icône d'un projet — deux libellés d'affichage, servis dans
les listes et la barre du haut de chaque écran de projet.

Même forme que le dossier (`_dossier.py`) : une seule définition par champ, appliquée
AVANT toute écriture par chaque geste qui reçoit la valeur de l'appelant (`create`,
`update`, `copy`), avec un refus nommé. Un projet existant hors borne reste lisible et
modifiable : seule la valeur ÉCRITE se juge, jamais celle que la ligne porte."""
from __future__ import annotations

from typing import Optional

from ._types import AuthzDenied

# Un nom, pas un paragraphe.
NAME_MAX = 200
# Un emoji ou un nom d'icône court, pas une phrase. Compté en points de code : un emoji
# composé (séquence ZWJ, drapeau, teinte de peau) en porte plusieurs, la plus longue
# séquence courante une dizaine ; des agents en place écrivent aussi des noms d'icône
# en texte, jusqu'à 23 caractères relevés — 32 les laisse passer, pas un paragraphe.
ICON_MAX = 32


def nom_valide(name: Optional[str]) -> Optional[str]:
    """Le nom à écrire : `None` = champ non fourni ; sinon le nom rogné.

    Refus nommés AVANT toute écriture : `name_empty` pour un nom fait seulement de
    blancs (il effaçait le nom), `name_too_long` au-delà de `NAME_MAX` caractères après
    rognage. `""` reste « non fourni » à op=update, comme il l'a toujours été ; à create
    et copy, l'absence de nom est le refus `missing_name` de l'appelant."""
    if name is None:
        return None
    nom = name.strip()
    if name and not nom:
        raise AuthzDenied(400, "name_empty",
                          "`name` ne peut pas être fait seulement d'espaces, et rien "
                          "n'a été modifié.")
    if len(nom) > NAME_MAX:
        raise AuthzDenied(400, "name_too_long",
                          f"`name` est un nom d'au plus {NAME_MAX} caractères, et rien "
                          "n'a été modifié.")
    return nom


def icone_valide(icon: Optional[str]) -> Optional[str]:
    """L'icône à écrire, telle que reçue : `None` = champ non fourni, `""` = retirer
    l'icône (la couche db la stocke NULL).

    Refus nommé `icon_too_long` au-delà de `ICON_MAX` points de code, AVANT toute
    écriture."""
    if icon is not None and len(icon) > ICON_MAX:
        raise AuthzDenied(400, "icon_too_long",
                          f"`icon` est un emoji ou un nom d'icône court, au plus {ICON_MAX} "
                          "points de code, et "
                          "rien n'a été modifié.")
    return icon
