"""Culture (Ministère de la Culture open data) — MCP wrappers.

Currently exposes the LES dataset (Licences entrepreneurs spectacles vivants).
Adds composed AND filters and group_by aggregation on top of what the
official `mcp.data.gouv.fr` MCP can do.

The client downloads the ministry's daily file (~30 MB) on the first call and keeps it
24 h in a temporary SQLite base, one per process, that SQLite puts in the system
temporary directory. A failed download raises: no stale data is served.
"""

from contextlib import contextmanager
from typing import Iterator, Optional

from fastmcp import FastMCP
from mcp.types import ErrorData, INVALID_PARAMS

from ..mcp_errors import McpError


def register(mcp: FastMCP) -> None:
    from france_opendata.culture_spectacle import SpectacleClient
    from france_opendata.erreurs import ParametreInvalide

    client = SpectacleClient()

    @contextmanager
    def _refus_de_saisie() -> Iterator[None]:
        """A parameter the library refuses is an input error, in its own words."""
        try:
            yield
        except ParametreInvalide as e:
            raise McpError(ErrorData(code=INVALID_PARAMS, message=str(e))) from e

    @mcp.tool()
    def culture_spectacle_search(
        status: str = "Valide",
        categorie: Optional[str] = None,
        naf: Optional[str] = None,
        region: Optional[str] = None,
        departement: Optional[str] = None,
        code_postal: Optional[str] = None,
        siren: Optional[str] = None,
        type_declarant_like: Optional[str] = None,
        deposited_since: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict:
        """Search Licences Entrepreneurs Spectacle (LES) — French open data.

        Composed AND filters: this is the gap vs the official datagouv MCP
        which only supports one filter at a time. Returns ~63k valid licences
        as of 2026.

        Args:
            status: Valide|Invalide|Expiré|Invalidé|En instruction (case-sensitive).
            categorie: 1 (lieu), 2 (producteur), 3 (diffuseur).
            naf: NAF prefix like "90.01Z" or "9001Z" (dot optional).
            region: e.g. "Île-de-France", "Provence-Alpes-Côte d'Azur".
            departement: e.g. "Paris", "Bouches-du-Rhône".
            code_postal: 5-digit French postal code.
            siren: SIREN (9) or SIRET (14) prefix.
            type_declarant_like: substring of legal form, e.g. "privé",
                "association", "public", "EURL".
            deposited_since: YYYY-MM-DD lower bound on date_depot_dossier.
            limit: 1-100 per page.
            offset: pagination offset.
        """
        with _refus_de_saisie():
            return client.search(
                status=status, categorie=categorie, naf=naf, region=region,
                departement=departement, code_postal=code_postal, siren=siren,
                type_declarant_like=type_declarant_like, deposited_since=deposited_since,
                limit=limit, offset=offset,
            )

    @mcp.tool()
    def culture_spectacle_get(siren: str) -> dict:
        """Fetch all receipts (récépissés, L1/L2/L3 categories) for a given SIREN/SIRET.

        A single structure often holds multiple licences across categories;
        use this to pivot from a SIREN to its full LES footprint.

        Args:
            siren: SIREN (9 digits) or SIRET (14 digits) prefix.
        """
        return client.get(siren)

    @mcp.tool()
    def culture_spectacle_stats(
        group_by: str,
        status: str = "Valide",
        categorie: Optional[str] = None,
        naf: Optional[str] = None,
        region: Optional[str] = None,
        departement: Optional[str] = None,
        limit: int = 20,
    ) -> dict:
        """Group-by aggregation on LES — fills the gap of the official datagouv MCP.

        Use cases: distribution NAF among L2/L3 producers, top regions for
        active spectacle entities, count per department for territorial
        targeting.

        Args:
            group_by: Field to group on. Common: "code_naf_ape",
                "region_siret", "departement_siret", "categorie",
                "type_declarant".
            status, categorie, naf, region, departement: scope filters
                (same semantics as culture_spectacle_search).
            limit: Number of buckets to return.
        """
        with _refus_de_saisie():
            return client.stats(
                group_by,
                where_filters={
                    "status": status, "categorie": categorie, "naf": naf,
                    "region": region, "departement": departement,
                },
                limit=limit,
            )

    @mcp.tool()
    def culture_spectacle_export_url(
        fmt: str = "csv",
        status: Optional[str] = "Valide",
        categorie: Optional[str] = None,
        region: Optional[str] = None,
        departement: Optional[str] = None,
    ) -> dict:
        """Build a direct export URL for a filtered subset of LES.

        The caller (or another tool) fetches the URL. An export holds at most
        50,000 rows: the ~63k valid licences exceed it, so narrow with categorie,
        region or departement, else the call is refused. The whole file (CSV,
        every status, ~30 MB, refreshed daily) is at
        https://www.data.gouv.fr/api/1/datasets/r/fb6c3b2e-da8c-4e69-a719-6a96329e4cb2
        No NAF filter here: page through culture_spectacle_search instead.

        Args:
            fmt: csv|json.
            status, categorie, region, departement: scope filters (same
                semantics as culture_spectacle_search).
        """
        with _refus_de_saisie():
            url = client.export_url(
                fmt=fmt, status=status, categorie=categorie,
                region=region, departement=departement,
            )
        return {"url": url, "format": fmt}
