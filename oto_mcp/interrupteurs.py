"""Les interrupteurs oui/non d'une instance (et ses entiers bornés), lus dans son
environnement.

Une seule grammaire pour tous : `1`, `true`, `yes`, `on` ouvrent ; absente, vide, `0`,
`false`, `no`, `off` ferment ; toute autre valeur LÈVE — un `yes` mal orthographié
trancherait sinon en silence, et l'exploitation n'en saurait rien.

L'appelant lit la variable LUI-MÊME, par son nom littéral (`os.environ.get("…")`) :
l'inventaire (`env_inventory.py`) trouve les lectures d'environnement par l'AST, et
une lecture faite ici, par un nom passé en argument, lui échapperait.
"""
from __future__ import annotations

OUI = ("1", "true", "yes", "on")
NON = ("", "0", "false", "no", "off")


class InterrupteurIllisible(RuntimeError):
    """Une variable d'instance porte une valeur qui n'est ni un oui ni un non, ou
    n'est pas un entier dans ses bornes."""


def oui_non(nom: str, brut: str | None) -> bool:
    """La valeur `brut` de la variable `nom`, lue comme un interrupteur."""
    valeur = (brut or "").strip().lower()
    if valeur in OUI:
        return True
    if valeur in NON:
        return False
    raise InterrupteurIllisible(
        f"{nom}={valeur!r} n'est ni un oui ({', '.join(OUI)}) ni un non "
        f"(absente, vide, {', '.join(n for n in NON if n)}) : corrige la déclaration "
        "de l'instance.")


def entier_borne(nom: str, brut: str | None, *, defaut: int, mini: int, maxi: int) -> int:
    """La valeur `brut` de la variable `nom`, lue comme un entier de `mini` à `maxi` ;
    absente ou vide = `defaut`. Toute autre valeur LÈVE, comme `oui_non` : la ramener
    dans les bornes ferait tourner l'instance sur un réglage que personne n'a écrit."""
    valeur = (brut or "").strip()
    if not valeur:
        return defaut
    if valeur.isascii() and valeur.isdigit() and mini <= int(valeur) <= maxi:
        return int(valeur)
    raise InterrupteurIllisible(
        f"{nom}={valeur!r} n'est pas un entier de {mini} à {maxi} (absente ou vide = "
        f"{defaut}) : corrige la déclaration de l'instance.")
