"""Client HTTP mince vers le service FOD — capacité « marques » (INPI).

Les marques françaises, de l'Union européenne et internationales, que FOD lit en direct
dans l'API de diffusion de l'INPI et ne conserve pas (`GET /api/marques`,
`/api/marques/{office}/{numero}`).

Le quota de l'INPI est bas et PARTAGÉ par tous les utilisateurs du service (une
centaine de requêtes par période ; une recherche en coûte une, une fiche deux). Épuisé,
FOD rend 429 avec un `Retry-After` qui peut atteindre plusieurs dizaines de minutes :
le reprendre comme `http._request` le fait (trois fois, à quelques secondes) ne servirait
à rien et dirait « réessayez dans un instant ». L'appel passe donc par `http.etat`, sans
reprise, et le 429 se nomme avec le délai demandé (`QuotaEpuise`). Un 422 de FOD dit
quel paramètre il refuse (`{"detail": {"parametre", "message"}}`) : il devient
`RequeteRefusee`, que l'outil sert en paramètre invalide. Un numéro inconnu rend `null`.
"""
from __future__ import annotations

from typing import Any, Optional

from .http import FodError, etat as _etat
from .segment import segment as _segment

_CHEMIN = "/api/marques"


class QuotaEpuise(FodError):
    """Le quota INPI du service est épuisé : réessayer avant `retry_after_s` échoue pareil."""

    def __init__(self, retry_after_s: Optional[int], detail: str = "") -> None:
        quand = (f"in about {max(1, round(retry_after_s / 60))} minute(s) "
                 f"(Retry-After: {retry_after_s} s)" if retry_after_s is not None
                 else "later (no Retry-After given)")
        super().__init__(
            429,
            "INPI's trademark quota, shared by every user of the data service, is spent: "
            f"it returns {quand}. Retrying sooner fails the same way and is not a fact "
            "about the trademark sought.",
            detail)
        self.retry_after_s = retry_after_s


class RequeteRefusee(ValueError):
    """FOD refuse un paramètre (422) ; `parametre` le nomme quand FOD le dit."""

    def __init__(self, parametre: Optional[str], message: str) -> None:
        super().__init__(f"{parametre}: {message}" if parametre else message)
        self.parametre = parametre


def _retry_after(r) -> Optional[int]:
    brut = (r.headers.get("Retry-After") or "").strip()
    return int(brut) if brut.isdigit() else None


def _lire(r) -> Any:
    if r.status_code == 429:
        raise QuotaEpuise(_retry_after(r), r.text[:200])
    if r.status_code == 422:
        detail = r.json().get("detail")
        if isinstance(detail, dict):
            raise RequeteRefusee(detail.get("parametre"), str(detail.get("message") or ""))
        # Validation de FastAPI (liste de {loc, msg}) : le dernier élément de `loc` est le
        # paramètre.
        premier = detail[0] if isinstance(detail, list) and detail else {}
        loc = premier.get("loc") or []
        raise RequeteRefusee(str(loc[-1]) if loc else None, str(premier.get("msg") or detail))
    return r.json()


def rechercher(q: str, *, match: str = "exact", offices: Optional[list[str]] = None,
               classes: Optional[list[int]] = None, statut: str = "en_vigueur",
               page: int = 1, size: int = 20) -> dict[str, Any]:
    params: dict[str, Any] = {"q": q, "match": match, "statut": statut,
                              "page": page, "size": size}
    if offices:
        params["offices"] = ",".join(offices)
    if classes:
        params["classes"] = ",".join(str(c) for c in classes)
    return _lire(_etat("GET", _CHEMIN, (200, 422, 429), params=params))


def fiche(office: str, numero: str) -> Optional[dict[str, Any]]:
    bureau = _segment("office", office, source="FR, EU or WO")
    depot = _segment("numero", numero, source="the filing number a search returns")
    return _lire(_etat("GET", f"{_CHEMIN}/{bureau}/{depot}", (200, 422, 429)))
