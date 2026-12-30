"""Inqom — French accounting production, READ-ONLY: dossiers, reference data, balance,
entries, documents.

Credential = application keys (`client_id`/`client_secret`) + credentials of the
Inqom account on whose behalf the token acts (`username`/`password`), resolved per
call via `access.resolve_credential_fields("inqom")` (ADR 0011). The token carries
the rights of this account: what it does not see, no tool sees.

**Surface (ADR 0047 §Amendment)**:
- `inqom_company` — discovery, no parameter: the accessible firms/SMEs;
- `inqom_dossier` (list/get) — a firm's dossiers, a dossier's record;
- `inqom_ref` (kind=accounts|journals|periods) — a dossier's reference data;
- `inqom_balance` — balance over a period;
- `inqom_entry_line` (list/count) — paginated entry lines, or filtered by
  account prefixes;
- `inqom_entry_create` — the NOT WIRED write: it returns the named refusal
  `inqom_write_not_wired`, which describes the entries it would have created;
- `inqom_document` (get/export) — the download URL of a document, or the
  documents of a period as a ZIP.

**No write is wired** (decision of 30/09/2026, same treatment as PayFit):
`inqom_entry_create` does not resolve the key, does not build the client and never
calls Inqom, whatever the argument — `ecriture_non_cablee.refus`. Accounting
entry is done in Inqom itself.

**Document export** (`inqom_document op="export"`): Inqom's API serves no invoice
line (no article, quantity, unit price): that detail only exists in the attached
document. The export gathers the documents of the lines of a period whose account
starts with a prefix, one ZIP per part of `_EXPORT_PART` documents, with a
`manifest.csv` of every document of the period; the agent (or its user) reads the
files. oto does not read them: no model in a connector.

**Prefix filter**: the API only filters on ONE exact account. For "accounts
6 and 7", the tool reads all the lines of the period and keeps those
whose account starts with a prefix. Reading everything has a second use: an expense
line does not carry its supplier, it is on the third-party line (40x/41x)
of the same entry, which the tool attaches (`third_party_accounts`).

Fixed host (`api.inqom.com`): no credential field designates a destination. A
document's download link, though, is Inqom's choice (a storage host): the export
fetches it on a session of its own, pinned by the egress guard (`egress_transport`),
which `download_document` accepts because its adapter guards its connections
(`guarded_transport`); the API token never rides on it.
"""
from __future__ import annotations

import csv
import io
import zipfile
from decimal import Decimal, InvalidOperation
from typing import Literal, Optional

from fastmcp import FastMCP
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, egress, egress_transport, output_projection
from ..connectors import verify as connector_verify
from ..fichier_borne import INQOM_ZIP_MAX, poids
from ..mcp_errors import McpError
from . import ecriture_non_cablee

_NAME = "inqom"
_CHAMPS = ("client_id", "client_secret", "username", "password")
# Entries described in the refusal: beyond that, a count. The refusal is logged.
_DECRITES_MAX = 20
_PAGE = 1000  # lines per page, on the Inqom side as on the filter side
_SCAN_PAGES_MAX = 50  # bound of a filtered read: beyond it, narrow the period
_TIERS = ("40", "41")  # third-party accounts: suppliers, customers
_EXPORT_PART = 30  # documents downloaded per call of op="export"
_EXPORT_PREFIX = "inqom-exports"
_MANIFEST = ("part", "file", "status", "document_id", "reference", "date", "third_party",
             "label", "accounts", "amount", "journal")


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _need(value, name: str, op: str):
    """Required argument for THIS op — actionable error, never a fallback."""
    if value is None or value == "":
        raise _bad(f"op='{op}' requires {name}")
    return value


def _refuse_ignored(op: str, hint: str, **provided) -> None:
    """An argument provided that THIS op does not use is an error of intent.
    Tested on `is not None`: a provided `False` or `0` is an intent too."""
    for name, value in provided.items():
        if value is not None:
            raise _bad(f"op='{op}' does not use {name} — {hint}")


def _champs(fields: dict) -> dict:
    """The four fields, NON-EMPTY. An empty field passed to the client would raise a
    `MissingCredential` there in the lib's name: we refuse it here, in the connector's name."""
    vides = [n for n in _CHAMPS if not (fields.get(n) or "").strip()]
    if vides:
        raise ValueError(f"incomplete Inqom credential: {', '.join(vides)} empty")
    return {n: fields[n] for n in _CHAMPS}


def _upstream_message(e) -> str:
    status = e.status_code
    if status in (401, 403):
        return (f"Inqom: access denied (HTTP {status}) — invalid application keys or "
                "account credentials, or a right missing from this account.")
    if status == 404:
        return "Inqom: not found (HTTP 404) — dossier or resource does not exist, or is outside the account's rights."
    if status == 429:
        return "Inqom: too many requests (429) — retry in a moment."
    if status >= 500:
        return f"Inqom is temporarily unavailable (HTTP {status}) — retry later."
    return f"Inqom refused the request (HTTP {status}): {str(e.body)[:400]}"


def _verify(fields: dict, config: dict | None = None) -> None:
    """"Test the connection" probe: `list_companies()`, the smallest authenticated
    call with no parameter. An empty list is a possible state (account with no
    assignment), never a refusal."""
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.inqom import InqomClient

    try:
        champs = _champs(fields)
    except ValueError as e:
        raise connector_verify.NonAutorise(str(e))
    try:
        InqomClient(**champs).list_companies()
    except UpstreamHTTPError as e:
        if e.status_code in (401, 403):
            raise connector_verify.NonAutorise(f"Inqom HTTP {e.status_code}: {e.body}")
        raise RuntimeError(f"Inqom HTTP {e.status_code}: {e.body}")


def _total(lines: list, sens: str) -> Optional[str]:
    """Sum of the `sens` amounts (DebitAmount|CreditAmount) of the lines, or None if an
    amount is unreadable: the description refuses nothing, it describes what can be read."""
    total = Decimal(0)
    for ln in lines:
        v = ln.get(sens) if isinstance(ln, dict) else None
        if v is None:
            continue
        try:
            total += Decimal(str(v))
        except (InvalidOperation, ValueError):
            return None
    return str(total)


def _ecritures_decrites(entries) -> list[dict]:
    """What each entry would have posted: journal, date, reference, line count
    and totals. Tolerant — the refusal does not depend on the shape of the arguments. The
    labels and accounts of the lines do not appear: the refusal is logged."""
    if not isinstance(entries, list):
        return []
    out = []
    for e in entries[:_DECRITES_MAX]:
        if not isinstance(e, dict):
            continue
        lines = e.get("Lines") if isinstance(e.get("Lines"), list) else []
        out.append({k: v for k, v in {
            "JournalId": e.get("JournalId"), "Date": e.get("Date"),
            "EntryRef": e.get("EntryRef"), "lignes": len(lines),
            "total_debit": _total(lines, "DebitAmount"),
            "total_credit": _total(lines, "CreditAmount"),
        }.items() if v is not None})
    return out


def _prefixes(values) -> tuple[str, ...]:
    """The requested prefixes, cleaned: an empty list or a blank prefix is an
    error, not "all accounts"."""
    if not isinstance(values, list) or not values:
        raise _bad("account_prefixes: a non-empty list of prefixes is required (e.g. [\"6\", \"7\"])")
    nets = tuple(str(v).strip() for v in values)
    if not all(nets):
        raise _bad("account_prefixes: empty prefix")
    return nets


def _filtrer(lines: list[dict], prefixes: tuple[str, ...]) -> list[dict]:
    """The lines whose account starts with a prefix, sorted by entry date,
    each with the third-party accounts of ITS entry (`third_party_accounts`).
    `lines` must be the ENTIRE period: a cut entry would lose its third party."""
    tiers: dict = {}
    for ln in lines:
        compte = str(ln.get("AccountNumber") or "")
        if compte.startswith(_TIERS):
            tiers.setdefault((ln.get("Entry") or {}).get("Id"), set()).add(compte)
    gardees = [
        {**ln, "third_party_accounts": sorted(tiers.get((ln.get("Entry") or {}).get("Id"), ()))}
        for ln in lines if str(ln.get("AccountNumber") or "").startswith(prefixes)]
    return sorted(gardees, key=lambda ln: (str((ln.get("Entry") or {}).get("Date") or ""),
                                           (ln.get("Entry") or {}).get("Id") or 0,
                                           ln.get("Id") or 0))


def _pieces(lines: list[dict]) -> tuple[list[dict], int]:
    """The documents of filtered lines, one per `AccountingDocument.Id`, sorted by
    third party, date, id — and the number of lines without a document. `amount` =
    debit minus credit of the kept lines of that document."""
    pieces: dict = {}
    orphelines = 0
    for ln in lines:
        doc = (ln.get("AccountingDocument") or {}).get("Id")
        if not doc:
            orphelines += 1
            continue
        p = pieces.setdefault(doc, {
            "document_id": doc,
            "reference": (ln.get("AccountingDocument") or {}).get("Reference") or "",
            "date": str((ln.get("Entry") or {}).get("Date") or "")[:10],
            "label": ln.get("Label") or "", "journal": (ln.get("Journal") or {}).get("Code") or "",
            "accounts": set(), "third_party": set(), "amount": Decimal(0)})
        p["accounts"].add(str(ln.get("AccountNumber") or ""))
        p["third_party"].update(ln.get("third_party_accounts") or ())
        try:
            p["amount"] += (Decimal(str(ln.get("DebitAmount") or 0))
                            - Decimal(str(ln.get("CreditAmount") or 0)))
        except InvalidOperation:
            raise _bad(f"document {doc}: unreadable amount on line {ln.get('Id')}")
    rows = [{**p, "accounts": " ".join(sorted(p["accounts"])),
             "third_party": " ".join(sorted(p["third_party"])), "amount": str(p["amount"])}
            for p in pieces.values()]
    rows.sort(key=lambda r: (r["third_party"] or "~", r["date"], r["document_id"]))
    return rows, orphelines


def _segment(texte: str) -> str:
    """A safe path segment inside the ZIP."""
    from .. import media_store
    return media_store.nom_sur(texte)[:60] or "_"


def _chemin(piece: dict, filename: str) -> str:
    """`<third party>/<date>_<reference>_<id><ext>` — grouped by supplier."""
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    tiers = piece["third_party"].split(" ")[0] if piece["third_party"] else "no_third_party"
    nom = "_".join(x for x in (piece["date"], piece["reference"], str(piece["document_id"])) if x)
    return f"{_segment(tiers)}/{_segment(nom)}{ext[:10]}"


def _manifest_csv(rows: list[dict]) -> bytes:
    """`;`-separated, UTF-8 with BOM: opens as columns in a French spreadsheet."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=_MANIFEST, delimiter=";", extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def register(mcp: FastMCP) -> None:
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.inqom import InqomClient

    connector_verify.register("inqom", _verify)

    def _client() -> InqomClient:
        try:
            champs = _champs(access.resolve_credential_fields("inqom"))
        except ValueError as e:
            raise _bad(str(e))
        return InqomClient(**champs)

    def _run(fn):
        try:
            return fn()
        except UpstreamHTTPError as e:
            raise _bad(_upstream_message(e))
        except ValueError as e:
            raise _bad(str(e))

    @mcp.tool()
    def inqom_company() -> dict:
        """The firms (cabinets) and SMEs the connected Inqom account can access —
        start here to get a `company_id`.

        For `AccessType == "Company"` the company id is `Id`; for
        `AccessType == "Pme"` it is `CompanyId`.
        """
        return {"companies": _run(lambda: _client().list_companies())}

    @mcp.tool()
    def inqom_dossier(
        op: Literal["list", "get"] = "list",
        company_id: Optional[int] = None,
        dossier_id: Optional[int] = None,
    ) -> dict:
        """An accounting dossier (one client company's books) — the list for a
        firm, or one dossier's general record.

        `op`:
        - **"list"** (default): the dossiers of `company_id` the account is
          assigned to (all of them for a firm's system account). Each carries
          `Id` (the `dossier_id` of every other tool), `Name`, `Siren`, `Status`.
        - **"get"**: the general section of a dossier's permanent file
          (identity, SIREN/SIRET, legal form, addresses, accounting settings).

        Args:
            op: list (default) | get.
            company_id: op="list" only, required — from `inqom_company`.
            dossier_id: op="get" only, required.
        """
        client = _client()
        if op == "list":
            _refuse_ignored(op, "only exists on op='get'", dossier_id=dossier_id)
            cid = _need(company_id, "company_id", op)
            return {"dossiers": _run(lambda: client.list_dossiers(cid))}
        if op == "get":
            _refuse_ignored(op, "only exists on op='list'", company_id=company_id)
            did = _need(dossier_id, "dossier_id", op)
            return {"dossier": _run(lambda: client.get_dossier(did))}
        raise _bad("op must be 'list' or 'get'")

    @mcp.tool()
    def inqom_ref(
        kind: Literal["accounts", "journals", "periods"],
        dossier_id: int,
        number_prefix: Optional[str] = None,
        account_type: Optional[Literal["All", "Impactable"]] = None,
    ) -> dict:
        """Reference data of a dossier.

        `kind`:
        - **"accounts"**: the chart of accounts. Third parties (tiers) are
          auxiliary accounts: filter with `number_prefix` ("401" suppliers,
          "411" customers).
        - **"journals"**: the journals, with the `Id` that entries need.
        - **"periods"**: the fiscal years (dates, `Locked`).

        Args:
            kind: accounts | journals | periods.
            dossier_id: the dossier (`inqom_dossier`).
            number_prefix: kind="accounts" only — keep numbers starting with it.
            account_type: kind="accounts" only — "Impactable" (postable only) or "All".
        """
        client = _client()
        if kind == "accounts":
            rows = _run(lambda: client.list_accounts(
                dossier_id, number_prefix=number_prefix, account_type=account_type))
            return {"accounts": rows}
        _refuse_ignored(f"kind={kind}", "only exists on kind='accounts'",
                        number_prefix=number_prefix, account_type=account_type)
        if kind == "journals":
            return {"journals": _run(lambda: client.list_journals(dossier_id))}
        if kind == "periods":
            return {"periods": _run(lambda: client.list_accounting_periods(dossier_id))}
        raise _bad("kind must be 'accounts', 'journals' or 'periods'")

    @mcp.tool()
    def inqom_balance(
        dossier_id: int,
        start_date: str,
        end_date: str,
        account_numbers: Optional[list[str]] = None,
        balance_scope: Optional[Literal["Impacted", "All"]] = None,
        fields: Optional[list] = None,
    ) -> dict:
        """Trial balance of a dossier over a period: per account, debit/credit
        totals and balances, brought-forward amounts, unlettered line count.

        The per-third-party breakdown each account carries (`AuxiliaryBalance`)
        is DROPPED by default — `AuxiliaryBalance_length` says how many entries
        were cut. Pass `fields=["*"]` for the raw rows.

        Args:
            dossier_id: the dossier.
            start_date / end_date: yyyy-MM-dd.
            account_numbers: restrict to these accounts.
            balance_scope: "Impacted" (accounts with movements in the period —
                Inqom's default) or "All".
            fields: omit for the trimmed view; `["*"]` for raw rows; a list of
                names for exactly those.
        """
        rows = _run(lambda: _client().list_balances(
            dossier_id, start_date, end_date, account_numbers=account_numbers,
            balance_scope=balance_scope))
        rows, notice = output_projection.summarize(
            rows, body_fields=("AuxiliaryBalance",), fields=fields, always=("Account",))
        return {"balances": rows, **({"projection": notice} if notice else {})}

    def _periode_entiere(client, dossier_id: int, start_date: str, end_date: str,
                         journal_id: Optional[int]) -> list[dict]:
        """All the lines of the period, page after page. The upstream count bounds
        it in advance; the loop stops at the first incomplete page."""
        total = _run(lambda: client.count_entry_lines(
            dossier_id, start_date, end_date)).get("TotalPagesCount") or 0
        if total > _SCAN_PAGES_MAX:
            raise _bad(f"account_prefixes: the period has {total} pages of {_PAGE} "
                       f"lines, beyond the {_SCAN_PAGES_MAX} that a filtered read "
                       "walks — narrow start_date / end_date (a month, a quarter)")
        lines: list[dict] = []
        for n in range(1, _SCAN_PAGES_MAX + 1):
            lot = _run(lambda: client.list_entry_lines(
                dossier_id, start_date, end_date, n, journal_id=journal_id)
            ).get("EntryLines") or []
            lines.extend(lot)
            if len(lot) < _PAGE:
                return lines
        raise _bad(f"account_prefixes: more than {_SCAN_PAGES_MAX} pages read without the end of "
                   "the period — narrow start_date / end_date")

    @mcp.tool()
    def inqom_entry_line(
        dossier_id: int,
        start_date: str,
        end_date: str,
        op: Literal["list", "count"] = "list",
        page_number: Optional[int] = None,
        account_number: Optional[str] = None,
        account_prefixes: Optional[list[str]] = None,
        journal_id: Optional[int] = None,
    ) -> dict:
        """Entry lines of a dossier dated in a period — one page, or the size.

        `op`:
        - **"list"** (default): ONE page (≤ 1000 lines) — `page_number` starts
          at 1 (default). A full page means there may be more: use op="count".
        - **"count"**: `TotalLinesCount` and `TotalPagesCount` for the same
          period and accounts.

        **Several accounts at once** — `account_prefixes=["6", "7"]` (a P&L),
        `["401"]` (suppliers), `["606", "613"]`: lines whose account starts with
        one of them, sorted by entry date, paginated by 1000 over that result
        (`count` gives its size). Each line gains `third_party_accounts`: the
        40x/41x accounts of the SAME entry — an expense line does not carry its
        supplier, the supplier is on that other line. Reads the whole period
        upstream, so keep it to a month or a quarter.

        Args:
            dossier_id: the dossier.
            start_date / end_date: yyyy-MM-dd.
            op: list (default) | count.
            page_number: op="list" only — 1-indexed, default 1.
            account_number: both ops — one exact account.
            account_prefixes: both ops — account number prefixes; excludes
                `account_number`.
            journal_id: op="list" only — one journal.
        """
        if account_prefixes is not None and account_number is not None:
            raise _bad("account_number and account_prefixes are mutually exclusive — one exact account "
                       "OR prefixes")
        client = _client()
        if op == "count":
            _refuse_ignored(op, "only exists on op='list'",
                            page_number=page_number, journal_id=journal_id)
        elif op != "list":
            raise _bad("op must be 'list' or 'count'")
        page = 1 if page_number is None else page_number
        if account_prefixes is not None:
            prefixes = _prefixes(account_prefixes)
            if page < 1:
                raise _bad(f"page_number starts at 1 — got {page}")
            lines = _filtrer(_periode_entiere(client, dossier_id, start_date, end_date,
                                              journal_id), prefixes)
            count = {"TotalLinesCount": len(lines), "TotalPagesCount": -(-len(lines) // _PAGE)}
            if op == "count":
                return {"count": count}
            return {"page": {"EntryLines": lines[(page - 1) * _PAGE:page * _PAGE],
                             "CurrentPage": page}, "count": count}
        if op == "count":
            return {"count": _run(lambda: client.count_entry_lines(
                dossier_id, start_date, end_date, account_number=account_number))}
        return {"page": _run(lambda: client.list_entry_lines(
            dossier_id, start_date, end_date, page,
            account_number=account_number, journal_id=journal_id))}

    @mcp.tool()
    def inqom_entry_create(
        dossier_id: Optional[int] = None,
        entries: Optional[list[dict]] = None,
    ) -> dict:
        """Creating accounting entries in Inqom is NOT wired: this connector is
        read-only. The call never reaches Inqom — nothing is posted, whatever the
        arguments — and answers the named refusal `inqom_write_not_wired`, saying
        which entries it would have created (journal, date, reference, line count,
        totals). Entries are posted in Inqom itself.

        Args:
            dossier_id: the dossier the entries were meant for.
            entries: the entries that would have been created, each
                `{"JournalId": int, "Date": "yyyy-MM-dd", "Lines": [...],
                "EntryRef"?: str}`.
        """
        decrites = _ecritures_decrites(entries)
        n = len(entries) if isinstance(entries, list) else 0
        raise ecriture_non_cablee.refus(
            _NAME, "Inqom", "create",
            f"created {n} accounting entry(ies)"
            + (f" in dossier {dossier_id}" if dossier_id is not None else ""),
            ecritures=decrites, ecritures_non_decrites=(n - len(decrites)) or None)

    @mcp.tool()
    def inqom_document(
        dossier_id: int,
        document_id: Optional[int] = None,
        op: Literal["get", "export"] = "get",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        account_prefixes: Optional[list[str]] = None,
        part: Optional[int] = None,
    ) -> dict:
        """An accounting document (the scanned invoice attached to entry lines),
        or all the documents of a period as a ZIP.

        Inqom's API serves no invoice line (article, designation, quantity,
        unit price): that detail is only in the document itself. To work on it,
        export the documents and read them (this tool does not read them).

        `op`:
        - **"get"** (default): the download URL of ONE document — `document_id`
          is the `AccountingDocument.Id` carried by an entry line.
        - **"export"**: the documents of the lines dated in
          `start_date`..`end_date` whose account starts with one of
          `account_prefixes` (`["6"]` = expenses: the supplier invoices),
          grouped by third party, as a ZIP behind a signed URL (expires,
          `expires_in` seconds). At most 30 documents per ZIP: `part` (from 1)
          picks the slice, `parts` says how many there are — call again with
          `part=2`… Each ZIP carries `manifest.csv` (`;`, UTF-8): EVERY document
          of the period, one row each — its `part`, its `file` in the ZIP,
          `status` (`ok`, `failed: …`, or `in another part`), reference, date,
          third-party accounts, label, accounts, amount (debit − credit), journal.
          Lines without a document are counted in `lines_without_document`.
          Reads the whole period upstream: a month or a quarter.

        Args:
            dossier_id: the dossier.
            document_id: op="get" only, required.
            op: get (default) | export.
            start_date / end_date: op="export" only, required — yyyy-MM-dd.
            account_prefixes: op="export" only, required — e.g. ["6"], ["606", "611"].
            part: op="export" only — 1-indexed, default 1.
        """
        if op == "get":
            _refuse_ignored(op, "only exists on op='export'", start_date=start_date,
                            end_date=end_date, account_prefixes=account_prefixes, part=part)
            did = _need(document_id, "document_id", op)
            return {"document": _run(lambda: _client().get_accounting_document(
                dossier_id, did))}
        if op != "export":
            raise _bad("op must be 'get' or 'export'")
        from .. import media_store
        _refuse_ignored(op, "only exists on op='get'", document_id=document_id)
        debut = _need(start_date, "start_date", op)
        fin = _need(end_date, "end_date", op)
        prefixes = _prefixes(_need(account_prefixes, "account_prefixes", op))
        numero = 1 if part is None else part
        if numero < 1:
            raise _bad(f"part starts at 1 — got {numero}")
        sub = access.current_user_sub_or_raise()
        client = _client()
        rows, orphelines = _pieces(_filtrer(
            _periode_entiere(client, dossier_id, debut, fin, None), prefixes))
        if not rows:
            return {"export": None, "documents_total": 0,
                    "lines_without_document": orphelines,
                    "note": "no document attached to the lines of this period and accounts"}
        parts = -(-len(rows) // _EXPORT_PART)
        if numero > parts:
            raise _bad(f"part {numero} does not exist — {len(rows)} documents make "
                       f"{parts} part(s)")
        for i, r in enumerate(rows):
            r["part"] = i // _EXPORT_PART + 1
            r["status"] = "in another part"
        tranche = rows[(numero - 1) * _EXPORT_PART:numero * _EXPORT_PART]
        buf = io.BytesIO()
        echecs = []
        # The storage links go out on a session pinned by the egress guard. Their host is
        # Inqom's choice, never the account's: no named exception (`egress.AUCUN`).
        with egress_transport.session(connector="inqom", field="document_url",
                                      titulaire=egress.AUCUN) as liens, \
                zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for r in tranche:
                try:
                    f = client.download_document(dossier_id, r["document_id"],
                                                 session=liens)
                except UpstreamHTTPError as e:
                    erreur = f"HTTP {e.status_code}: {str(e.body)[:200]}"
                except ValueError as e:  # a download URL refused by the host check
                    erreur = str(e)[:200]
                else:
                    taille = len(f["content"])
                    if buf.tell() + taille <= INQOM_ZIP_MAX:
                        r["file"] = _chemin(r, f.get("filename") or "")
                        r["status"] = "ok"
                        z.writestr(r["file"], f["content"])
                        continue
                    erreur = (f"weighs {poids(taille)}: the ZIP would go beyond "
                              f"{poids(INQOM_ZIP_MAX)}. Take it alone: op='get', "
                              f"document_id={r['document_id']}")
                r["status"] = f"failed: {erreur}"
                echecs.append({"document_id": r["document_id"], "error": erreur})
            z.writestr("manifest.csv", _manifest_csv(rows))
        nom = f"inqom-{dossier_id}-{debut}-{fin}-part{numero}of{parts}.zip"
        try:
            url = media_store.upload_private(_EXPORT_PREFIX, sub, buf.getvalue(),
                                             "application/zip", nom)
        except media_store.MediaError as e:
            raise _bad(f"export: temporary storage unavailable ({e}).") from None
        return {"export": {"url": url, "filename": nom, "size": len(buf.getvalue()),
                           "expires_in": media_store.presign_expiry()},
                "part": numero, "parts": parts, "documents_total": len(rows),
                "documents_in_part": len(tranche) - len(echecs), "failed": echecs,
                "lines_without_document": orphelines}
