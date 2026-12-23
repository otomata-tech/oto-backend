"""Client HTTP mince vers le service FOD — capacité SIRENE stock (ADR 0028, barreau 4).

Le backend n'exécute plus le scan SIRENE in-process : il appelle le service FOD
dédié (box `fod-0`) qui porte le parquet partitionné par dept + les durcissements
(sémaphore de concurrence + timeout). Ce module **réplique la surface de
`france_opendata.sirene_stock`** (mêmes noms/signatures/retours) → les appelants
(`tools/fr_stock`, `api/sirene`) ne changent que leur import.

La plomberie HTTP (client, auth, retry, erreurs) vit dans `http` (partagée avec
les autres clients FOD). Pas de fallback in-process (ADR 0028).
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from .http import get as _get, post as _post
from .segment import siren as _siren, siret as _siret


# --- Surface identique à france_opendata.sirene_stock ----------------------

def search(
    naf: Optional[str] = None,
    code_commune: Optional[str] = None,
    code_postal: Optional[str] = None,
    departement: Optional[str] = None,
    denomination: Optional[str] = None,
    enseigne: Optional[str] = None,
    active_only: bool = True,
    sieges_only: bool = False,
    limit: int = 100,
    offset: int = 0,
    tranche_effectifs: Optional[Iterable[str]] = None,
) -> list[dict[str, Any]]:
    body = {
        "naf": naf,
        "code_commune": code_commune,
        "code_postal": code_postal,
        "departement": departement,
        "denomination": denomination,
        "enseigne": enseigne,
        "active_only": active_only,
        "sieges_only": sieges_only,
        "tranche_effectifs": list(tranche_effectifs) if tranche_effectifs else None,
        "limit": limit,
        "offset": offset,
    }
    return _post("/api/sirene/search", body)["items"]


def lookup_siege(siren: str) -> Optional[dict[str, Any]]:
    return _get(f"/api/sirene/siege/{_siren(siren)}")


def lookup_sieges(sirens: Iterable[str]) -> dict[str, dict[str, Any]]:
    return _post("/api/sirene/sieges", {"sirens": list(sirens)})


def headquarters_addresses(sirens: Iterable[str]) -> dict[str, dict[str, Any]]:
    return _post("/api/sirene/enrich", {"sirens": list(sirens)})


def lookup_sirets(sirets: Iterable[str]) -> dict[str, Any]:
    """Établissements d'une liste de SIRET en un scan — forme de `headquarters_addresses`
    avec l'effectif de l'établissement (`tranche_effectifs`, `annee_effectifs`) et son
    `caractere_employeur`. Rend `{items: {siret: …}, erreurs: [{siret, code}], count}` :
    une erreur par élément (`siret_invalide`, `introuvable`), jamais pour le lot."""
    return _post("/api/sirene/sirets", {"sirets": list(sirets)})


def lookup_unites_legales(sirens: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Unités légales d'une liste de SIREN — porte `categorie_entreprise`
    (PME/ETI/GE), calculée par l'INSEE sur le périmètre GROUPE. Les SIREN
    inconnus sont absents du dict rendu."""
    return _post("/api/sirene/unites-legales", {"sirens": list(sirens)})["items"]


def list_establishments(siren: str, active_only: bool = True) -> list[dict[str, Any]]:
    return _get(f"/api/sirene/etablissements/{_siren(siren)}", {"active_only": active_only})


def lookup_siret(siret: str) -> Optional[dict[str, Any]]:
    return _get(f"/api/sirene/siret/{_siret(siret)}")


def parquet_info() -> dict[str, Any]:
    return _get("/api/sirene/info")
