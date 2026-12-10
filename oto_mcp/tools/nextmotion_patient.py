"""Nextmotion — the patient's IDENTITY: list (with search), record, creation,
modification.

Sibling module of `nextmotion.py` (see `Connector.modules`). One tool,
`nextmotion_patient`, and it is the ONLY one of the connector that serves a person:
everywhere else, an appointment, a quote, an invoice, a payment or a journey carries the
patient only by id — this is where that id is resolved.

What comes out (`_PATIENT_IDENTITY`): last name, first name, email, phone, date of birth,
age, gender, address, postal code, city, country, contact consents, patient
number, archived. What does not come out, even here: the practitioner's comments
(`doctor_comments`, clinical text), the photograph, the GPS coordinates. What does not
go in: `doctor_comments` (refused by name, `nextmotion_entrees._IN_PATIENT`).

The medical record around the patient (history, media, prescriptions, treatments,
consultations, visits) is served by `nextmotion_dossier` alone, read only, to the org's
members; deleting a patient stays outside the connector.

**A reserved sensitive read** (`lectures_sensibles`; owner's
decision, 2026-12-03): served to a member of the call's org, on a direct call by a
person only — never a recipe, a function, a hosted or the built-in agent — and nothing
it returns is kept (a run's thread, a table). The platform writes one log line per
patient it returns (list, record, the answer of a write, the current record of a write
preview), under the call's org, BEFORE the answer leaves. A log that fails returns
nothing.

**A key held in the call's org**, so that the clinic's org is the one that sees the
log: the member's own key in that org, a key of one of its teams, or the org's key.
Any other key the cascade would resolve is refused by name, before any call.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from fastmcp import FastMCP

from .. import access, credentials_store, group_store
from ..lectures_sensibles.marque import LectureSensible, Servi, declarer
from .nextmotion_entrees import _IN_PATIENT, _REQUIRED_PATIENT
from .nextmotion_garde import _NAME, Kind, _bad, _crud, _serve
from .nextmotion_socle import _IDENTITE, _PATIENT_IDENTITY, _shape

_PATIENTS = {"patient": Kind(
    "patients", _shape(_PATIENT_IDENTITY),
    lambda c, cid, search, birth_date, phone_number, invoice_total_gt, is_archived, **p:
        c.list_patients(cid, search=search, birth_date=birth_date,
                        phone_number=phone_number, invoice_total_gt=invoice_total_gt,
                        is_archived=is_archived, **p),
    lambda c, i: c.get_patient(i),
    ("search", "birth_date", "phone_number", "invoice_total_gt", "is_archived"),
    _IDENTITE,
    _crud(lambda c, cid, b: c.create_patient(cid, body=b),
          lambda c, i, b: c.update_patient(i, body=b), None, _IN_PATIENT, _REQUIRED_PATIENT),
)}


TOOL = "nextmotion_patient"


def _servis(args: dict, charge: Any) -> list:
    """One `Servi` per patient returned: a page (`patients`), a record (`patient`: a
    read, a write's answer, or a write preview's current record). A preview without a
    current record (a creation) and a write answered 204 return none. Any other shape
    raises: the platform guard then refuses the read, nothing is returned."""
    if not isinstance(charge, dict):
        raise ValueError(f"`{TOOL}`: an answer that is not an object.")
    if "patients" in charge:
        rows = charge["patients"]
        if not isinstance(rows, list):
            raise ValueError(f"`{TOOL}`: `patients` is not a list.")
    elif "patient" in charge:
        rows = [charge["patient"]]
    elif charge.get("dry_run") is True or charge.get("done") is True:
        return []
    else:
        raise ValueError(f"`{TOOL}`: an answer that names no patient.")
    if not all(isinstance(r, dict) for r in rows):
        raise ValueError(f"`{TOOL}`: a patient that is not an object.")
    return [Servi(patient=r.get("id"), dossier=f"patient:{r.get('id')}") for r in rows]


declarer(LectureSensible(
    outil=TOOL,
    connecteur="nextmotion",
    nature=lambda args: f"patient_{(args or {}).get('op') or 'list'}",
    servis=_servis,
    # What names a person never reaches the call log in clear: the search filters, and the
    # identity a write carries (`data`: name, email, address...).
    args_empreintes=frozenset({"search", "birth_date", "phone_number", "data"}),
))


def _held_in(org: int, rc: Any) -> bool:
    """Whether the resolved key is held in `org`: the org's own, one of its teams', or
    a member's key in that org."""
    kind, owner = rc.entity_type, str(rc.entity_id or "")
    if kind == credentials_store.ORG:
        return owner == str(org)
    if kind == credentials_store.MEMBER:
        return owner.split(":", 1)[0] == str(org)
    if kind == "group" and owner.isdigit():
        team = group_store.get_group(int(owner))
        return bool(team) and team.get("org_id") == org
    return False


def _client_in_org() -> Any:
    """The client for a key held in the call's org — the org the log is written under."""
    from oto.tools.nextmotion import NextmotionClient

    org = access.current_org(access.current_user_sub_or_raise())
    rc = access.resolve_credential(_NAME, want="byo")
    if org is None or not _held_in(org, rc):
        raise _bad("Nextmotion: a patient's identity is read with a Nextmotion key held "
                   "in the org of the call (your key in this org, a team's or the "
                   "org's). The key that would serve this call is held elsewhere: set "
                   "one in this org.")
    key = rc.key.strip() if isinstance(rc.key, str) else ""
    if not key:
        raise _bad("Nextmotion: no API key set for this connector.")
    return NextmotionClient(api_key=key)


def register(mcp: FastMCP) -> None:

    @mcp.tool()
    def nextmotion_patient(
        op: Literal["list", "get", "create", "update"] = "list",
        clinic_id: Optional[str] = None,
        patient_id: Optional[str] = None,
        search: Optional[str] = None,
        birth_date: Optional[str] = None,
        phone_number: Optional[str] = None,
        invoice_total_gt: Optional[str] = None,
        is_archived: Optional[bool] = None,
        data: Optional[dict] = None,
        dry_run: Optional[bool] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
        fields: Optional[list] = None,
    ) -> dict:
        """Patients of a Nextmotion clinic — their IDENTITY only: name, email, phone,
        birth date, age, gender, postal address, zip code, city, country, contact
        consents, patient number, archived flag. This tool resolves the patient id
        served by appointments, quotes, invoices, payments and journeys.
        Never served, even here: the practitioner's comments, the photograph, GPS
        coordinates, the medical file (`nextmotion_dossier`). A patient
        cannot be deleted.

        Served to the members of the org, on a direct call by a person; every
        patient returned is logged under the org of the call. Show it to the person
        who asked; never copy it into a shared text (document, table, email, Teams
        message, run summary). The Nextmotion key must be held in that org: yours in the org, one
        of its teams', or the org's own; any other is refused.

        `op`: "list" (default, `clinic_id`; filters `search` — part of the name, birth
        date, phone or id —, `birth_date` YYYY-MM-DD or MM-DD, `phone_number`,
        `invoice_total_gt` e.g. "100.00", `is_archived`) | "get" (`patient_id`) |
        "create" (`clinic_id` + `data`) | "update" (`patient_id` + `data`); `email`,
        `first_name`, `last_name`, `gender` required on both. The contact consents
        (`has_*_contact_consent`) are read only: a consent comes from the patient.
        `doctor_comments` and any other unlisted field are refused, with the accepted
        list.

        ⚠️ Writes DEFAULT to `dry_run=True`: `data` is checked, the current object and
        what would be sent are returned, nothing is written. `dry_run=False` to act.

        Args:
            op: list (default) | get | create | update.
            clinic_id: op="list"/"create".
            patient_id: op="get"/"update".
            search / birth_date / phone_number / invoice_total_gt / is_archived: list filters.
            data: op="create"/"update" — the patient's fields.
            dry_run: writes — default True.
            limit / offset: op="list" — pagination (limit 1..100, default 50).
            fields: op="list" — keep only these keys per row (`id` kept)."""
        filters = {"search": search, "birth_date": birth_date,
                   "phone_number": phone_number, "invoice_total_gt": invoice_total_gt,
                   "is_archived": is_archived}
        return _serve(_PATIENTS, "patient", op, client=_client_in_org, clinic_id=clinic_id,
                      item_id=patient_id, filters=filters, limit=limit, offset=offset,
                      fields=fields, data=data, dry_run=dry_run, item_name="patient_id")
