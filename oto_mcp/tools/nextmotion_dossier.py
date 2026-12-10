"""Nextmotion — the patient's FILE, read only, for the members of the org.

Sibling module of `nextmotion.py` (see `Connector.modules`). One tool,
`nextmotion_dossier`, the only one of the connector that serves health content:
visits (notes, BoltNote answers, transcription), consultations, treatments (notes, zone,
free text, written by the AI assistant or not), prescriptions, medical history and the
signature state of consent forms; photos, recordings and documents as METADATA only
(count, type, size, date), never a URL nor the bytes (decision of the org's DPO,
2026-11-29).

What leaves Nextmotion is cut down by the library (`oto.tools.nextmotion.records`, an
allow-list per record): this module adds no field and removes none. Every record names
its patient by id (`patient`), which the declaration below reads back.

**A sensitive read** (`lectures_sensibles`, `docs/lectures-sensibles.md`): the tool is
declared at import, and its call is guarded and logged by the platform, on every path —
direct MCP, `oto_call`, REST: a member of the call's org only, a direct call by a person
only (never a recipe, a function, a hosted or integrated agent), one log line per patient
served, written BEFORE the answer leaves, nothing of the answer kept. The tool checks the
membership again itself (defence in depth): a path the platform guard would miss tomorrow
still refuses. That check reads the caller's MEMBERSHIP of the org, never a platform role.

**The org's key only**: the file is read with the Nextmotion key held by the call's
org, never a personal or team key that the cascade would put first — a member of an
org reads that org's clinic, not one a key of their own opens. An upstream rejection
never quotes Nextmotion's answer.

`patient_exige` is not declared: the library names the patient on every record (it
copies the `patient_id` asked for onto the treatments, media and documents, whose
answer does not name it), and the tool requires `patient_id` for those ops itself. A
record served without a patient is refused by the platform guard, never returned.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Literal, Optional

from fastmcp import FastMCP

from .. import access, output_projection
from ..lectures_sensibles.marque import LectureSensible, Servi, declarer
from .nextmotion_garde import _NAME, _bad, _need, _paging, _refuse_ignored, _run

TOOL = "nextmotion_dossier"

#: Per op: the kind of record (the `dossier` reference prefix), what the op needs, which
#: filters it takes, and the client call. `paged`: a list, paginated by limit/offset.
_Op = Dict[str, Any]
_OPS: Dict[str, _Op] = {
    "visits": {"kind": "visit", "needs": ("clinic_id",), "filters": ("patient_id", "visit_date"),
               "paged": True,
               "call": lambda c, a, p: c.list_visits(a["clinic_id"], patient_id=a["patient_id"],
                                                     visit_date=a["visit_date"], **p)},
    "visit": {"kind": "visit", "needs": ("item_id",), "filters": (), "paged": False,
              "call": lambda c, a, p: c.get_visit(a["item_id"])},
    "consultations": {"kind": "consultation", "needs": ("clinic_id", "patient_id"),
                      "filters": (), "paged": True,
                      "call": lambda c, a, p: c.list_consultations(
                          a["clinic_id"], patient_id=a["patient_id"], **p)},
    "consultation": {"kind": "consultation", "needs": ("item_id",), "filters": (),
                     "paged": False, "call": lambda c, a, p: c.get_consultation(a["item_id"])},
    "treatments": {"kind": "treatment", "needs": ("patient_id",), "filters": ("consultation_id",),
                   "paged": True,
                   "call": lambda c, a, p: c.list_patient_treatments(
                       a["patient_id"], consultation_id=a["consultation_id"], **p)},
    "prescriptions": {"kind": "prescription", "needs": ("patient_id",), "filters": (),
                      "paged": True,
                      "call": lambda c, a, p: c.list_prescriptions(a["patient_id"], **p)},
    "prescription": {"kind": "prescription", "needs": ("item_id",), "filters": (),
                     "paged": False, "call": lambda c, a, p: c.get_prescription(a["item_id"])},
    "medical_history": {"kind": "medical_history", "needs": ("patient_id",), "filters": (),
                        "paged": False,
                        "call": lambda c, a, p: c.get_medical_history(a["patient_id"])},
    "consents": {"kind": "consent_signature", "needs": ("clinic_id",),
                 "filters": ("consent_form_id", "modified_since"), "paged": True,
                 "call": lambda c, a, p: c.list_consent_signatures(
                     a["clinic_id"], consent_form_id=a["consent_form_id"],
                     modified_since=a["modified_since"], **p)},
    "media": {"kind": "media_record", "needs": ("patient_id",), "filters": (), "paged": True,
              "call": lambda c, a, p: c.list_media_records(a["patient_id"], **p)},
    "documents": {"kind": "patient_document", "needs": ("patient_id",), "filters": (),
                  "paged": True,
                  "call": lambda c, a, p: c.list_patient_documents(a["patient_id"], **p)},
}


def _servis(args: dict, charge: Any) -> list:
    """One `Servi` per record of the answer: its patient, and `<kind>:<id>` (the medical
    history has no id of its own: `medical_history:<patient>`). An answer of another
    shape raises: the platform guard then refuses the read, nothing is returned."""
    spec = _OPS[(args or {}).get("op") or "visits"]
    data = charge.get("data") if isinstance(charge, dict) else None
    rows = data if isinstance(data, list) else [data]
    if not all(isinstance(r, dict) for r in rows):
        raise ValueError(f"`{TOOL}`: an answer without records as objects.")
    return [Servi(patient=r.get("patient"),
                  dossier=f"{spec['kind']}:{r.get('id') or r.get('patient')}")
            for r in rows]


declarer(LectureSensible(
    outil=TOOL,
    connecteur="nextmotion",
    nature=lambda args: (args or {}).get("op") or "visits",
    servis=_servis,
))


def _member_or_refuse() -> int:
    """Defence in depth: the call is a person's direct call (`garde.appel_indirect`), and
    that person is a member of the call's org (`garde.membre`: their membership row,
    never the org's API key), never `roles.is_org_admin` nor a platform role: the
    platform's staff is not a member of a clinic and does not read its patients' files."""
    from ..auth.hooks import current_user_sub_from_token
    from ..lectures_sensibles import garde

    indirect = garde.appel_indirect()
    if indirect is not None:
        raise _bad(f"Nextmotion: the patient file is served to a person calling it "
                   f"directly, not to {indirect}.")
    sub = current_user_sub_from_token()
    org = access.current_org(sub) if sub else None
    if not sub or org is None or not garde.membre(sub, org):
        raise _bad("Nextmotion: the patient file is served to the members of the org.")
    return org


def _org_client(org: int) -> Any:
    """The client for the Nextmotion key of the call's ORG — refused when the cascade
    would resolve another one (a personal or team key comes first)."""
    from oto.tools.nextmotion import NextmotionClient

    rc = access.resolve_credential(_NAME, want="byo")
    key = rc.key.strip() if isinstance(rc.key, str) else ""
    if rc.entity_type != "org" or str(rc.entity_id) != str(org) or not key:
        raise _bad("Nextmotion: the patient file is read with the org's own Nextmotion "
                   "key only. The key that would serve this call is a personal or team "
                   "key: remove it, or ask an admin to set the key at the org level.")
    return NextmotionClient(api_key=key)


#: Always kept by `fields`: the record's id, and its patient — what the log reads.
_KEPT = frozenset({"id", "patient"})


def _read(op: str, args: Dict[str, Optional[str]], limit: Optional[int],
          offset: Optional[int], fields: Optional[list]) -> Any:
    spec = _OPS[op]
    _need(op, **{n: args[n] for n in spec["needs"]})
    used = set(spec["needs"]) | set(spec["filters"])
    _refuse_ignored(op, **{n: v for n, v in args.items() if n not in used})
    if not spec["paged"]:
        _refuse_ignored(op, limit=limit, offset=offset, fields=fields)
    org = _member_or_refuse()
    paging = _paging(limit, offset) if spec["paged"] else {}
    call: Callable[..., Any] = spec["call"]
    out = _run(lambda: call(_org_client(org), args, paging))
    if fields is None or output_projection.RAW in fields:
        return out
    # `fields` only REMOVES from what the library kept: never a way around its allow-list.
    return output_projection.project(out, items_path="data", fields=set(fields) | _KEPT)


def register(mcp: FastMCP) -> None:

    @mcp.tool()
    def nextmotion_dossier(
        op: Literal["visits", "visit", "consultations", "consultation", "treatments",
                    "prescriptions", "prescription", "medical_history", "consents",
                    "media", "documents"] = "visits",
        clinic_id: Optional[str] = None,
        patient_id: Optional[str] = None,
        item_id: Optional[str] = None,
        visit_date: Optional[str] = None,
        consultation_id: Optional[str] = None,
        consent_form_id: Optional[str] = None,
        modified_since: Optional[str] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
        fields: Optional[list] = None,
    ) -> dict:
        """A patient's medical file in a Nextmotion clinic, READ ONLY — health data.
        Served to the members of the org, on a direct call by a person; every read is
        logged, one line per patient served.

        What comes out: visits (clinical notes, BoltNote answers with their questions,
        transcription of the recording), consultations, treatments (notes, zone, free
        text, `is_copilot_ai`, practitioner by name), prescriptions (title and text),
        medical-history answers with their questions, consent-form signatures (status,
        sent and signed dates). Photos, recordings and documents: METADATA only
        (count, type, size, date) — never a link, a preview nor the file. An image
        pasted in a note or an answer is replaced by a marker. Each record names its
        patient by id; the identity is read with `nextmotion_patient(op="get")`, under the
        same rule.

        `op`: "visits" (default; `clinic_id` + `patient_id` and/or `visit_date`
        YYYY-MM-DD) | "visit" (`item_id`) | "consultations" (`clinic_id` +
        `patient_id`) | "consultation" (`item_id`) | "treatments" (`patient_id`,
        optional `consultation_id`) | "prescriptions" (`patient_id`) | "prescription"
        (`item_id`) | "medical_history" (`patient_id`) | "consents" (`clinic_id`,
        optional `consent_form_id` — a treatment's `consent_form` — and
        `modified_since`, ISO 8601) | "media" (`patient_id`) | "documents"
        (`patient_id`). An argument the op does not use is refused.

        Show it to the person who asked; never copy it into a shared text (document,
        table, email, Teams message, run summary).

        Args:
            op: what to read (default "visits").
            clinic_id: op="visits"/"consultations"/"consents".
            patient_id: the patient (UUID), from `nextmotion_patient` or an appointment.
            item_id: op="visit"/"consultation"/"prescription" — the record's id.
            visit_date: op="visits" — one day, YYYY-MM-DD.
            consultation_id: op="treatments" — one consultation's treatments.
            consent_form_id / modified_since: op="consents" — filters.
            limit / offset: list ops — pagination (limit 1..100, default 50).
            fields: list ops — keep only these keys per record (`id` and `patient`
                always kept; `["*"]` = the whole record as served)."""
        args = {"clinic_id": clinic_id, "patient_id": patient_id, "item_id": item_id,
                "visit_date": visit_date, "consultation_id": consultation_id,
                "consent_form_id": consent_form_id, "modified_since": modified_since}
        if op == "visits" and patient_id is None and visit_date is None:
            raise _bad("op='visits' requires `patient_id` or `visit_date`.")
        return _read(op, args, limit, offset, fields)
