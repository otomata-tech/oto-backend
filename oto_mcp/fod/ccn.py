"""Client HTTP mince vers le service FOD — capacité « CCN » (conventions collectives).

Le stock KALI DILA (~290k articles, ~1,4k conteneurs) est ingéré et indexé (FTS
`french` + filtre IDCC) **par le service FOD** (france-opendata-service#6) — JAMAIS
dans le chemin d'une requête MCP. Ce module sert la recherche d'articles, le texte
intégral et la résolution IDCC→convention depuis ce stock partagé.

Pas de fallback (même parti pris qu'ADR 0028) : service indisponible/mal configuré
⟹ erreur actionnable.

Config (env de process) : `FOD_BASE_URL` + `FOD_API_TOKEN` — le service FOD unique
(box fod-0, VPC) sert SIRENE et le DILA (CCN/LOI/JURIS/règlement).
"""
from __future__ import annotations

import os
from typing import Any, Optional

import httpx

from .segment import segment as _segment

_BASE = os.environ.get("FOD_BASE_URL")
_TOKEN = os.environ.get("FOD_API_TOKEN")
# Recherche = FTS indexé GIN : timeout court.
_TIMEOUT = httpx.Timeout(connect=5.0, read=60.0, write=10.0, pool=5.0)

_client: Optional[httpx.Client] = None


def _c() -> httpx.Client:
    global _client
    if not _BASE or not _TOKEN:
        raise RuntimeError(
            "Service FOD non configuré (FOD_BASE_URL / "
            "FOD_API_TOKEN absents). Les conventions collectives sont "
            "servies par le service FOD dédié (france-opendata-service#6)."
        )
    if _client is None:
        _client = httpx.Client(
            base_url=_BASE,
            headers={"Authorization": f"Bearer {_TOKEN}"},
            timeout=_TIMEOUT,
        )
    return _client


def search(query: str, *, idcc: Optional[str] = None, en_vigueur: bool = True,
           limit: int = 20, sort: str = "relevance") -> dict[str, Any]:
    """Recherche FTS dans les articles de CCN, filtrable par IDCC."""
    params: dict[str, Any] = {"query": query, "en_vigueur": en_vigueur,
                              "limit": limit, "sort": sort}
    if idcc:
        params["idcc"] = idcc
    r = _c().get("/api/ccn/search", params=params)
    r.raise_for_status()
    return r.json()


def article(kali_id: str) -> dict[str, Any]:
    """Texte intégral d'un article (KALIARTI…) + contexte convention/avenant."""
    ident = _segment("kali_id", kali_id, source="the article id a search returns (KALIARTI…)")
    r = _c().get(f"/api/ccn/article/{ident}")
    r.raise_for_status()
    return r.json()


def accords_text(acco_id: str, *, offset: int = 0) -> dict[str, Any]:
    """Texte intégral d'un accord d'entreprise (ACCOTEXT…) — proxy Légifrance du FOD.

    Rendu par tranches : `offset` reprend là où la précédente s'est arrêtée
    (`next_offset` dans la réponse, absent = fin du texte)."""
    ident = _segment("acco_id", acco_id, source="the agreement id a search returns (ACCOTEXT…)")
    params = {"offset": int(offset)} if offset else None
    r = _c().get(f"/api/accords/text/{ident}", params=params)
    r.raise_for_status()
    return r.json()


def conventions(*, idcc: Optional[str] = None, query: Optional[str] = None,
                limit: int = 20) -> dict[str, Any]:
    """Conventions (conteneurs KALI) par IDCC exact ou substring de titre."""
    params: dict[str, Any] = {"limit": limit}
    if idcc:
        params["idcc"] = idcc
    if query:
        params["query"] = query
    r = _c().get("/api/ccn/conventions", params=params)
    r.raise_for_status()
    return r.json()
