"""HubSpot — `hubspot_object(op="update", associations=[…])`: link an EXISTING record.

No tool here: `hubspot_object` hands the `associations` of an update to `associate()`,
like `hubspot_merge` serves its `merge` op.

**Why a second request.** The v3 update (`PATCH /crm/v3/objects/{type}/{id}`) takes
`properties` only: an `associations` key in its body is ignored by HubSpot, which still
answers 200. Forwarding it there would report a link that was never made — the record
looks updated, the association is not there. Creating a link on an existing record is
its own endpoint, the v4 association PUT, one request per target:

- `PUT /crm/v4/objects/{type}/{id}/associations/{to_type}/{to_id}` with the
  association `types` as body (a labelled association), or
- `PUT /crm/v4/objects/{type}/{id}/associations/default/{to_type}/{to_id}` when no
  `types` is given (HubSpot's default, unlabelled association).

**The target type comes from `to_object_type`.** A v3 association object
(`{"to": {"id": …}, "types": […]}`, the form `op="create"` takes) does not name the
type of its target — create infers it from the association type id; the v4 path
needs it in the URL. One `to_object_type` per call, the same parameter as
`op="associations"`.

**A target never stops the batch, and nothing is reported done that was not.** Each
target gets its own verdict (`applied` / `failed` with HubSpot's reason); the
properties, when given, are written first. When EVERY association failed and no
property was written, nothing changed: the call raises instead of answering a
success. An error that is not HubSpot's answer (connection lost) stops the targets left,
named in `not_attempted`. ≤ 100 targets per call; the 429 retry is the client's
(`HubSpotClient._request`).

**These two paths are built here**, not by the client: every type and id they carry is
judged (`judge`) before the key is resolved, hence before the properties are written.
"""
from __future__ import annotations

from typing import Any

from .. import interrupted_write, path_ids

MAX_TARGETS = 100
#: What to pass instead of the address of a record's page.
NOT_AN_ADDRESS = ("Not the address of its page: the number alone, the one after the object "
                  "type in it, of a record of the connected account.")


def parse(value: Any) -> list[tuple[str, list | None]]:
    """`associations` of an update → [(to_id, types or None)], or ValueError naming
    the expected form. `types`, when present, goes to HubSpot verbatim."""
    if not isinstance(value, list) or not value:
        raise ValueError(
            "op='update' expects associations = non-empty list of "
            "{\"to\": {\"id\": \"<target id>\"}, \"types\": [...]} (types optional: "
            "omitted = HubSpot's default association), with to_object_type naming "
            "the target type")
    if len(value) > MAX_TARGETS:
        raise ValueError(f"op='update' takes at most {MAX_TARGETS} associations per call")
    out: list[tuple[str, list | None]] = []
    for item in value:
        to = item.get("to") if isinstance(item, dict) else None
        to_id = to.get("id") if isinstance(to, dict) else None
        if to_id in (None, ""):
            raise ValueError(
                "each association needs {\"to\": {\"id\": \"<target id>\"}}; got "
                f"{item!r}")
        types = item.get("types")
        if types is not None and (not isinstance(types, list) or not types
                                  or not all(isinstance(t, dict) for t in types)):
            raise ValueError(
                "association `types` = non-empty list of {\"associationCategory\": …, "
                "\"associationTypeId\": …}, or omit it for the default association")
        out.append((str(to_id).strip(), types))
    return out


def record_id(name: str, value: Any) -> str:
    """The id of a record, without the spaces around it, or a refusal naming the argument.
    The address of a record's page is never read: it carries an account's number, and the
    same id names another record in the connected account."""
    return path_ids.segment(
        name, str(value).strip(), form=path_ids.WORD,
        source="the record's `id`, as hubspot_object returns it", hint=NOT_AN_ADDRESS)


def judge(object_type: str, to_object_type: str, to_ids: list[str]) -> None:
    """Refuse, naming the argument, any type or target id that is not one word."""
    for name, value in (("object_type", object_type), ("to_object_type", to_object_type)):
        path_ids.segment(name, str(value), form=path_ids.WORD, source=(
            "an object type (`contacts`, `companies`, `deals`, `tickets`, or `2-<number>`)"))
    for i in to_ids:
        record_id("associations.to.id", i)


def associate(c, object_type: str, object_id: str, to_object_type: str,
              targets: list[tuple[str, list | None]], *, written: bool = False) -> dict:
    """Create each association; returns {"applied": [...], "failed": [...]}, and what was
    not attempted when the call is cut short. `written`: the record's properties already
    were, so an error on the first target must not lose that."""
    from oto.tools.common.errors import UpstreamHTTPError

    applied: list[dict] = []
    failed: list[dict] = []
    base = f"/crm/v4/objects/{object_type}/{object_id}/associations"
    stop: dict = {}
    for n, (to_id, types) in enumerate(targets):
        if types is None:
            path, body = f"{base}/default/{to_object_type}/{to_id}", None
        else:
            path, body = f"{base}/{to_object_type}/{to_id}", types
        try:
            if body is None:
                c._request("PUT", path)
            else:
                c._request("PUT", path, json=body)
        except UpstreamHTTPError as e:
            failed.append({"to_id": to_id, "error": str(e)})
            continue
        except Exception as e:  # noqa: BLE001 — named in the answer, a fault is logged
            if not applied and not written:
                raise
            read = interrupted_write.read(e)
            failed.append(read.failure(to_id=to_id))
            stop = {**read.receipt(), "not_attempted": [i for i, _ in targets[n + 1:]]}
            break
        applied.append({"to_id": to_id,
                        "types": types if types is not None else "default"})
    return {"to_object_type": to_object_type, "applied": applied, "failed": failed,
            **stop}
