"""`jev_rows(background=true)` on a real store: one call queues the job, the worker
judges the whole table slice by slice under the caller, bills every slice in the call
ledger, and stops when the key is refused. Jev itself is mocked."""
from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest

SUB = "sub-jev-jobs"
AUTRE = "sub-jev-jobs-autre"
SCHEMA = {"fields": [
    {"key": "company", "type": "text"},
    {"key": "q_fit", "type": "number"}, {"key": "q_fit_p", "type": "number"},
    {"key": "q_model", "type": "text"}]}
QS = {"fit": {"type": "score", "instructions": "fit?", "criteria": ["no", "yes"]}}
ANSWER = {"model": "typesafe/jev-1.13-20260917",
          "answers": {"fit": {"type": "score", "score": 0.7, "confidence": 0.9}},
          "usage": {"input_tokens": 300, "cost": 1.2e-05}}


def _sql(requete: str, *params):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        cur = conn.execute(requete, params or None)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def compte(live):
    from oto_mcp import db
    for s in (SUB, AUTRE):
        db.upsert_user(s, email=f"{s}@jev.invalid", name=s)
    return SUB


class _Rung:
    mode, key, is_platform = "tenant", "sk-or-test", False


@pytest.fixture
def monte(compte, monkeypatch):
    """The tools behind the served chain; the key resolves as the tenant's (and says so
    on the call trace, like the real cascade). `etat["qui"]` = the caller."""
    from fastmcp import FastMCP

    from oto_mcp import access, call_axes, session_org
    from oto_mcp.calllog import ToolCallLogger
    from oto_mcp.middleware.call_context import CallContextMiddleware
    from oto_mcp.tools import jev
    from oto_mcp.tools import jev_rows as jr

    etat = {"qui": SUB, "refus": None, "resolu_pour": []}

    def _resoudre(*a, **kw):
        etat["resolu_pour"].append(access.current_user_sub_or_raise())
        if etat["refus"] is not None:
            raise etat["refus"]
        session_org.note_call_trace(key_mode="tenant")
        return _Rung()

    reel = access.current_user_sub_or_raise
    monkeypatch.setattr(call_axes, "current_user_sub_from_token", lambda: etat["qui"])
    monkeypatch.setattr(access, "current_user_sub_or_raise",
                        lambda: etat["qui"] or reel())
    monkeypatch.setattr(access, "resolve_credential", _resoudre)
    # Two rows per slice: a 5-row table takes three slices.
    monkeypatch.setattr(jr, "MAX_ROWS", 2)

    async def sink(row):
        pass

    async def identite():
        return {"sub": etat["qui"]}

    with patch("oto.tools.jev.client.JevClient") as cls:
        cls.return_value.decide.return_value = ANSWER
        m = FastMCP("t-jev-jobs")
        jev.register(m)
        m.add_middleware(CallContextMiddleware())
        m.add_middleware(ToolCallLogger(sink, server="t", identity=identite))
        yield m, cls.return_value, etat


def _table(n: int) -> tuple[str, int, list[str]]:
    from oto_mcp import db
    from oto_mcp.datastore.core import make_store
    ns_id = db.create_datastore("user", SUB, f"jev-jobs-{uuid.uuid4().hex[:6]}")
    ns = str(ns_id)
    store = make_store(SUB)
    store.set_schema(ns, SCHEMA)
    ids = [store.append_row(ns, {"company": f"Co {i}"})["_id"] for i in range(n)]
    return ns, ns_id, ids


def _run() -> str:
    from oto_mcp import db
    run_id = uuid.uuid4().hex
    db.insert_run(run_id, sub=SUB, org_id=None, label="t-jev-jobs")
    return run_id


async def _appeler(m, nom: str, arguments: dict, *, erreur: bool = False):
    from fastmcp import Client
    async with Client(m) as c:
        r = await c.call_tool(nom, arguments, raise_on_error=not erreur)
    if erreur:
        assert r.is_error
        return r.content[0].text
    return r.structured_content or r.data


def _args(ns: str, **kw) -> dict:
    return {"datastore": ns, "questions": QS, "state_fields": ["company"],
            "output": {"fit": "q_fit"}, "model_column": "q_model",
            "background": True, **kw}


def _vider() -> int:
    """Run the worker until the queue is empty; the number of slices run."""
    from oto_mcp import jev_jobs_worker
    n = 0
    while jev_jobs_worker._un_tour():
        n += 1
        assert n < 50, "the job never ends"
    return n


def _factures(job_id: int) -> list[dict]:
    return _sql("SELECT kind, tool, ok, quantity, key_mode, run_id, call_uid, sub "
                "FROM tool_calls WHERE tool = 'jev_rows' AND args->>'jev_job_id' = %s "
                "ORDER BY id", str(job_id))


@pytest.mark.asyncio
async def test_one_call_qualifies_the_whole_table_and_bills_each_slice(monte):
    m, client, _ = monte
    ns, ns_id, _ = _table(5)
    run = _run()
    r = await _appeler(m, "jev_rows", _args(ns, _run_id=run))
    assert r["status"] == "pending" and r["remaining"] == 5
    assert client.decide.call_count == 0, "nothing is judged in the call itself"

    slices = _vider()
    assert slices >= 3

    st = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]})
    assert st["status"] == "done" and st["decided"] == 5 and st["remaining"] == 0
    assert client.decide.call_count == 5, "each row judged once"
    assert st["cost"] == pytest.approx(5 * 1.2e-05)

    rows = _sql("SELECT data FROM datastore_rows WHERE ns_id = %s", ns_id)
    assert all(x["data"]["q_fit"] == 0.7 and x["data"]["q_model"] == ANSWER["model"]
               for x in rows)
    # Billed like calls: kind mcp, the tenant's key, the job's run, µ$ of real cost.
    factures = _factures(r["job_id"])
    payees = [f for f in factures if f["quantity"]]
    assert {(f["kind"], f["ok"], f["key_mode"], f["run_id"], f["sub"])
            for f in payees} == {("mcp", True, "tenant", run, SUB)}
    assert sum(f["quantity"] for f in payees) == 5 * 12
    # Each write is stamped with the slice that made it, under the caller.
    revs = _sql("SELECT acteur, run_id, source, geste_id FROM datastore_row_revisions "
                "WHERE ns_id = %s AND diff ? %s", ns_id, "q_fit")
    assert {(x["source"], x["acteur"], x["run_id"]) for x in revs} == {("agent", SUB, run)}
    assert {x["geste_id"] for x in revs} <= {f["call_uid"] for f in factures}


@pytest.mark.asyncio
async def test_a_refused_key_stops_the_job_and_keeps_what_was_judged(monte):
    from mcp.types import ErrorData, INVALID_PARAMS

    from oto_mcp import jev_jobs_worker
    from oto_mcp.access import CredentialUnavailable
    from oto_mcp.db import jev_jobs as db_jev
    m, client, etat = monte
    ns, ns_id, _ = _table(5)
    r = await _appeler(m, "jev_rows", _args(ns))
    assert jev_jobs_worker._un_tour() == 1          # first slice: 2 rows
    etat["refus"] = CredentialUnavailable(ErrorData(code=INVALID_PARAMS,
                                                    message="No `jev` key for your org"))
    _vider()
    job = db_jev.get_jev_job(r["job_id"])
    assert job["status"] == "failed" and "No `jev` key" in job["error"]
    assert client.decide.call_count == 2, "nothing sent once the key is refused"
    decided = _sql("SELECT count(*) AS n FROM datastore_rows WHERE ns_id = %s "
                   "AND data->>'q_model' IS NOT NULL", ns_id)[0]["n"]
    assert decided == 2


@pytest.mark.asyncio
async def test_one_active_job_per_table_and_column(monte):
    m, _, _ = monte
    ns, _, _ = _table(3)
    r = await _appeler(m, "jev_rows", _args(ns))
    msg = await _appeler(m, "jev_rows", _args(ns), erreur=True)
    assert f"Job {r['job_id']} is already running" in msg
    await _appeler(m, "jev_job", {"op": "cancel", "job_id": r["job_id"]})
    r2 = await _appeler(m, "jev_rows", _args(ns))
    assert r2["job_id"] != r["job_id"]
    _vider()


@pytest.mark.asyncio
async def test_cancel_stops_a_job_before_its_next_slice(monte):
    from oto_mcp import jev_jobs_worker
    m, client, _ = monte
    ns, _, _ = _table(5)
    r = await _appeler(m, "jev_rows", _args(ns))
    assert jev_jobs_worker._un_tour() == 1
    st = await _appeler(m, "jev_job", {"op": "cancel", "job_id": r["job_id"]})
    assert st["status"] == "cancelled" and st["decided"] == 2
    assert _vider() == 0 and client.decide.call_count == 2


@pytest.mark.asyncio
async def test_overwrite_resumes_from_its_cursor_and_never_judges_twice(monte):
    m, client, _ = monte
    ns, _, _ = _table(5)
    await _appeler(m, "jev_rows", _args(ns))
    _vider()
    n = client.decide.call_count
    r = await _appeler(m, "jev_rows", _args(ns, overwrite=True))
    _vider()
    st = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]})
    assert st["status"] == "done" and st["decided"] == 5
    assert client.decide.call_count - n == 5


@pytest.mark.asyncio
async def test_another_account_sees_no_job(monte):
    m, _, etat = monte
    ns, _, _ = _table(1)
    r = await _appeler(m, "jev_rows", _args(ns))
    etat["qui"] = AUTRE
    msg = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]},
                         erreur=True)
    manquant = await _appeler(m, "jev_job", {"op": "status", "job_id": 10 ** 9},
                              erreur=True)
    assert msg.replace(str(r["job_id"]), "N") == manquant.replace(str(10 ** 9), "N")
    etat["qui"] = SUB
    _vider()


@pytest.mark.asyncio
async def test_background_refuses_a_dry_run_and_a_cursor(monte):
    m, client, _ = monte
    ns, _, _ = _table(1)
    assert "don't go together" in await _appeler(m, "jev_rows", _args(ns, dry_run=True),
                                                 erreur=True)
    assert "takes no `cursor`" in await _appeler(m, "jev_rows", _args(ns, cursor="x"),
                                                 erreur=True)
    assert client.decide.call_count == 0


def _refuse(status: int):
    from oto.tools.common.errors import UpstreamHTTPError
    return UpstreamHTTPError(status, {"message": "refused"}, service="jev")


@pytest.mark.asyncio
async def test_a_model_not_offered_stops_the_job_at_its_first_slice(monte):
    m, client, _ = monte
    ns, _, _ = _table(9)
    client.decide.side_effect = _refuse(404)
    r = await _appeler(m, "jev_rows", _args(ns, model="typesafe/other"))
    assert _vider() == 1
    st = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]})
    assert st["status"] == "failed" and "404" in st["error"] and st["decided"] == 0
    assert st["remaining"] is None or st["remaining"] == 9


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("overwrite", [False, True])
async def test_a_lasting_outage_fails_the_job_after_a_few_slices(monte, status, overwrite):
    """Moving the cursor over rows that all failed is not progress."""
    from oto_mcp import jev_jobs_worker
    m, client, _ = monte
    ns, _, _ = _table(9)                            # five slices a pass
    client.decide.side_effect = _refuse(status)
    r = await _appeler(m, "jev_rows", _args(ns, overwrite=overwrite))
    assert _vider() == jev_jobs_worker.MAX_STALLED
    st = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]})
    assert st["status"] == "failed" and f"upstream_{status}" in st["error"]
    assert "judged nothing" in st["error"]


@pytest.mark.asyncio
async def test_a_small_table_never_judged_is_not_done(monte):
    m, client, _ = monte
    ns, _, _ = _table(1)
    client.decide.side_effect = _refuse(503)
    r = await _appeler(m, "jev_rows", _args(ns))
    assert _vider() == 2, "the pass, then the last one"
    st = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]})
    assert st["status"] == "failed" and st["decided"] == 0 and st["remaining"] == 1
    assert "1 row(s) not judged after the last pass (upstream_503)" in st["error"]


@pytest.mark.asyncio
async def test_a_passing_failure_is_retried_and_the_job_is_done(monte):
    m, client, _ = monte
    ns, _, _ = _table(5)
    vus: set = set()

    def decide(state, questions, **kw):
        if state["company"] in ("Co 0", "Co 3") and state["company"] not in vus:
            vus.add(state["company"])
            raise _refuse(503)
        return ANSWER

    client.decide.side_effect = decide
    r = await _appeler(m, "jev_rows", _args(ns))
    _vider()
    st = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]})
    assert st["status"] == "done" and st["decided"] == 5 and st["error"] is None


@pytest.mark.asyncio
async def test_the_last_pass_walks_the_table_once(monte):
    """More rows left undecided than a slice holds: the last pass goes on from its own
    cursor, it does not start over at every slice. Empty states leave nothing to judge."""
    from oto_mcp.datastore.core import make_store
    m, client, _ = monte
    ns, _, ids = _table(5)
    for rid in ids:
        make_store(SUB).update_row(ns, rid, {"company": ""})
    r = await _appeler(m, "jev_rows", _args(ns))
    assert _vider() == 6, "three slices a pass, two passes"
    st = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]})
    assert st["status"] == "done" and st["remaining"] == 5 and st["empty_state"] == 10
    assert client.decide.call_count == 0


@pytest.mark.asyncio
async def test_a_leased_row_left_unjudged_is_not_done(monte):
    from oto_mcp.datastore.core import make_store
    m, _, _ = monte
    ns, _, ids = _table(3)
    make_store(SUB).claim_row(ns, ids[1], worker="someone-else")
    r = await _appeler(m, "jev_rows", _args(ns))
    _vider()
    st = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]})
    assert st["status"] == "failed" and st["decided"] == 2 and st["remaining"] == 1
    assert "1 row(s) not judged" in st["error"] and "`skipped_leased`" in st["error"]


@pytest.mark.asyncio
async def test_rows_not_sent_in_time_are_not_the_end_of_the_table(monte, monkeypatch):
    """The window closes on the last page: the rows it did not send are the next slice's."""
    import time

    from oto_mcp import jev_jobs_worker
    from oto_mcp.tools import jev_rows as jr
    m, client, _ = monte
    monkeypatch.setattr(jr, "MAX_ROWS", 10)         # the whole table in one page
    ns, _, _ = _table(2)
    monkeypatch.setattr(jev_jobs_worker, "TRANCHE_S", 0.6)

    def decide(state, questions, **kw):
        time.sleep(0.7)
        return ANSWER

    client.decide.side_effect = decide
    r = await _appeler(m, "jev_rows", _args(ns, overwrite=True, parallel=1))
    _vider()
    st = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]})
    assert st["status"] == "done" and st["decided"] == 2


def test_the_worker_acts_on_a_third_party():
    from oto_mcp import boucles_de_fond
    assert next(b for b in boucles_de_fond.BOUCLES if b.nom == "jev_jobs_worker").tiers


@pytest.mark.asyncio
async def test_the_worker_acts_as_the_caller_without_any_request(monte):
    """No token in the worker: the identity is the job's, set by `sub_override`."""
    m, _, etat = monte
    ns, ns_id, _ = _table(3)
    r = await _appeler(m, "jev_rows", _args(ns))
    etat["qui"], etat["resolu_pour"] = None, []
    try:
        _vider()
    finally:
        etat["qui"] = SUB
    assert etat["resolu_pour"] and set(etat["resolu_pour"]) == {SUB}
    from oto_mcp.db import jev_jobs as db_jev
    assert db_jev.get_jev_job(r["job_id"])["status"] == "done"
    acteurs = _sql("SELECT DISTINCT acteur FROM datastore_row_revisions "
                   "WHERE ns_id = %s AND diff ? %s", ns_id, "q_fit")
    assert [x["acteur"] for x in acteurs] == [SUB]


@pytest.mark.asyncio
@pytest.mark.parametrize("overwrite", [False, True])
async def test_a_row_that_keeps_failing_upstream_never_rebills_the_others(monte, overwrite):
    from oto.tools.common.errors import UpstreamHTTPError
    m, client, _ = monte
    ns, _, _ = _table(5)
    if overwrite:
        await _appeler(m, "jev_rows", _args(ns))
        _vider()

    def decide(state, questions, **kw):
        if state["company"] == "Co 1":
            raise UpstreamHTTPError(500, "boom")
        return ANSWER

    client.decide.side_effect = decide
    client.decide.reset_mock()
    r = await _appeler(m, "jev_rows", _args(ns, overwrite=overwrite))
    _vider()
    st = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]})
    # Never `done` over a row that was not judged: the job says how many, and why.
    assert st["status"] == "failed" and st["decided"] == 4
    assert "1 row(s) not judged after the last pass" in st["error"]
    sent = [c.args[0]["company"] for c in client.decide.call_args_list]
    assert sorted(x for x in sent if x != "Co 1") == ["Co 0", "Co 2", "Co 3", "Co 4"]
    # Retried once by the last pass without `overwrite`; never with it.
    assert sent.count("Co 1") == (1 if overwrite else 2)
    assert {e["code"] for e in st["errors"]} == {"upstream_500"}


@pytest.mark.asyncio
async def test_a_closed_run_does_not_stop_its_job(monte):
    from oto_mcp import db
    m, _, _ = monte
    ns, _, _ = _table(3)
    run = _run()
    r = await _appeler(m, "jev_rows", _args(ns, _run_id=run))
    db.finish_run(run, "done")
    _vider()
    st = await _appeler(m, "jev_job", {"op": "status", "job_id": r["job_id"]})
    assert st["status"] == "done" and st["decided"] == 3
