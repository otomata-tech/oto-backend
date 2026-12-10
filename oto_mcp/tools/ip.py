"""Industrial property — registered trademarks (INPI), via the FOD service.

French (FR), European Union (EU) and international (WO) marks, as the INPI
dissemination API serves them, read live by the FOD service which keeps nothing
(`fod/marques.py` → `GET /api/marques`, `/api/marques/{office}/{numero}`).

Its own namespace, `ip` (the family the shared connector descriptions use): a
trademark is looked up by its NAME, not by a company (`fr_*`), and it is a
registered right, not the law (`loi_*`). One read tool, the verb as an `op`
whose name is the shared description's function without its prefix
(`ip_search_trademarks` → `op="search_trademarks"`).

INPI grants the service a low quota shared by every user (about a hundred
requests per period; a search costs one, a record two): the tool says it, and a
spent quota is a named error with its wait, never retried here
(`fod.marques.QuotaEpuise`). Not testable from the dashboard
(`tool_visibility.TESTABLE_NAMESPACES`): a test would spend that quota.

Open-data connector: no credential. Exposed if enabled in DB (ADR 0010).
"""
from __future__ import annotations

import re
from typing import Literal, Optional

from fastmcp import FastMCP
from mcp.types import ErrorData, INVALID_PARAMS

from .lecture import LECTURE
from ..mcp_errors import McpError

_NUMERO = re.compile(r"^\d{1,12}$")


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _need(value, name: str, op: str):
    if value is None or value == "":
        raise _bad(f"op='{op}' requires {name}")
    return value


def _slim_marques(res: dict) -> dict:
    """A search by default: each mark without its raw `statut` label (INPI's or
    EUIPO's wording); `en_vigueur` already gives the verdict. `full=True` keeps it."""
    return {**res, "resultats": [{k: v for k, v in m.items() if k != "statut"}
                                 for m in res.get("resultats") or []]}


def register(mcp: FastMCP) -> None:
    @mcp.tool(annotations=LECTURE)
    def ip(
        op: Literal["search_trademarks", "get_trademark"] = "search_trademarks",
        q: Optional[str] = None,
        match: Literal["exact", "prefixe", "approche"] = "exact",
        offices: Optional[list[Literal["FR", "EU", "WO"]]] = None,
        classes: Optional[list[int]] = None,
        statut: Literal["en_vigueur", "expiree", "tous"] = "en_vigueur",
        page: int = 1,
        size: int = 20,
        office: Optional[Literal["FR", "EU", "WO"]] = None,
        numero: Optional[str] = None,
        full: bool = False,
    ) -> dict:
        """Registered trademarks in the INPI databases: French (FR), European
        Union (EU) and international (WO) marks, read live — search them by
        the words of their name, or read one record.

        Not a legal opinion on availability: the databases say what is
        registered; a conflict also turns on visual, phonetic and conceptual
        likeness, the goods and services covered and unregistered prior rights
        (company names, domain names), the work of an IP attorney. INPI's quota
        is low and shared by every user (about a hundred requests per period; a
        search costs one, a record two): run one targeted search (`classes`,
        `match`), not a series of variants, and read only the records that
        matter. A spent quota is an error that says how long to wait (often
        tens of minutes): retrying sooner fails the same way. Quote INPI and
        `source.mise_a_jour`, the update date its licence asks to cite.

        `op`:
        - **"search_trademarks"** (default): marks whose name holds every word
          of `q`, in any order, latest filing first. Returns {total, page, size,
          mots, resultats: [{office, numero, nom, classes, en_vigueur,
          date_depot, date_expiration, titulaires}], source}; `mots` are the
          words searched, `total` counts every match beyond the page.
          `full=True` adds each mark's raw `statut` label.
        - **"get_trademark"**: one mark by its `office` and `numero`, as a
          search returns them: the search fields plus nature (Word, Figurative,
          Combined…), date_enregistrement and produits_services [{classe,
          langue, libelle}], the goods and services covered by class, in French
          when the office gives them, else English. Goods and services bound the
          protection: two close names in distant fields can coexist.

        Args:
            op: search_trademarks (default) | get_trademark.
            q: op="search_trademarks" (required) — the name sought, in words:
                letters, digits, spaces and - ' . , & only; et, ou, sauf are
                dropped (INPI operators); 10 words at most. Ex "lumen",
                "terra nova".
            match: op="search_trademarks" — how each word appears in the
                name: exact (default), the whole word; prefixe, a word of the
                name starts with it (2 characters at least); approche, INPI's
                fuzzy search by stem and without accents, broad, to sort.
            offices: op="search_trademarks" — FR, EU, WO; default all three.
            classes: op="search_trademarks" — Nice classes 1 to 45, ex
                [9, 35, 42]: marks covering at least one; default all.
            statut: op="search_trademarks" — en_vigueur (default): expiry date
                not passed, INPI's criterion, which lets a few rejected or
                withdrawn applications through (their en_vigueur is false);
                expiree; tous. EU and WO hold only marks in force.
            page: op="search_trademarks" — page from 1, at most 100; beyond,
                narrow the search.
            size: op="search_trademarks" — marks per page (default 20, max 100).
            office: op="get_trademark" (required) — FR, EU or WO, as a search
                result gives it.
            numero: op="get_trademark" (required) — filing number, digits
                only, as a search result gives it.
            full: op="search_trademarks" — return each mark as the service
                serves it.
        """
        from ..fod import marques as fod_marques

        try:
            if op == "search_trademarks":
                mots = _need(q, "q", op)
                for c in classes or ():
                    if not 1 <= c <= 45:
                        raise _bad(f"classes: {c} is not a Nice class (1 to 45)")
                res = fod_marques.rechercher(mots, match=match, offices=offices,
                                             classes=classes, statut=statut,
                                             page=page, size=size)
                return res if full else _slim_marques(res)
            if op == "get_trademark":
                bureau = _need(office, "office", op)
                num = _need(numero, "numero", op).strip()
                if not _NUMERO.match(num):
                    raise _bad(f"numero: {numero!r} is not a filing number (digits only)")
                marque = fod_marques.fiche(bureau, num)
                if marque is None:
                    raise _bad(f"No trademark with filing number {num} at office {bureau}: "
                               "take both from an ip(op=\"search_trademarks\") result.")
                return marque
        except fod_marques.RequeteRefusee as e:
            raise _bad(f"INPI cannot run this request — {e}") from e
        raise _bad("op must be 'search_trademarks' or 'get_trademark'")
