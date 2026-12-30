"""The run ends by event. One waiting part pauses the whole attempt."""

from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.contracts.human import ApprovalRequirement
from causeway.errors import ApprovalRequired, ContractViolation
from causeway.evidence import reconstruct
from causeway.runtime.budgets import RunBudget
from causeway.runtime.workflow import Case, Step, StepOutcome, Workflow, WorkflowRunner
from guard_kit import LEND, REFUND, Desk
from test_true_numbers import SAY, Writer, begin, library


def test_app_data(desk):
    run = desk.run()
    app = {run.run_id: {"status": "来週\r\n", "revision": 7}}
    assert not hasattr(desk.store, "save_run")
    run.end()
    assert app[run.run_id]["status"] == "来週\r\n"
    assert reconstruct(desk.store, run.run_id).status == "completed"


def test_plain_end(desk):
    run = desk.run()
    with pytest.raises(ContractViolation, match="checkpoint: unexpected status"):
        desk.store.swap_run(run.run_id, {"status": "completed"}, was=None)
    assert desk.store.load_run(run.run_id) is None
    assert reconstruct(desk.store, run.run_id).status == "plain"


def test_call_reads(store):
    run = begin(library(store), budget=RunBudget(max_model_calls=100, max_model_tokens=100000))
    for _ in range(30):
        run.complete("writer", Writer(5, 3), SAY)
    # Capture the actual reservation query, then count candidates in two histories.
    queries = []
    db = store._db
    db.set_trace_callback(queries.append)
    try:
        run.complete("writer", Writer(5, 3), SAY)
    finally:
        db.set_trace_callback(None)
    reads = []
    db.create_function("visited", 1, lambda key: reads.append(key) or 1)
    lookup = next(q for q in queries if q.startswith("SELECT payload FROM events WHERE run_id")
                  and "$.call_id" in q)
    oldest = db.execute(
        "SELECT json_extract(payload, '$.call_id') FROM events WHERE domain = 'model'"
        " ORDER BY sequence LIMIT 1"
    ).fetchone()[0]
    # The traced id is already settled. A reservation looks up an id absent from history.
    sql = lookup.replace(" WHERE ", " WHERE visited(sequence) AND ")
    sql = sql.split(" = 'call_")[0] + " = ? ORDER BY sequence DESC LIMIT 1"
    try:
        assert not db.execute(sql, ("call_absent",)).fetchall()
        assert not reads
        assert db.execute(sql, (oldest,)).fetchone()
        assert len(reads) == 1
    finally:
        db.create_function("visited", 1, None)


@pytest.mark.parametrize("first", [True, False])
def test_parts(desk, first):
    seen = []
    parts = [("refund_deposit", REFUND, "money"), ("lend_tool", LEND, "loan")]

    def step(run, data):
        waiting = None
        for cap, args, part in parts if first else reversed(parts):
            try:
                run.act(cap, args, part=part)
            except ApprovalRequired as pause:
                seen.append(str(pause))
                waiting = pause
        if waiting:
            raise waiting
        return StepOutcome.finish()

    both = Step("s", step, capabilities=frozenset(p[0] for p in parts), terminal=True)
    runner = WorkflowRunner(Workflow("two", "1", "s", (both,), case=Case("req", "case", "R-#+")))
    run = desk.run()
    saved = runner.start(run, initial={"case": "R-1"})
    assert saved.status == "waiting"
    if first:
        assert seen[-1] == "one part waits: return from the step"
    item, *_ = desk.store.approval(saved.pending_approval_id)
    assert item.packet.respond_by == desk.now + timedelta(hours=4)
    desk.vote(saved.pending_approval_id)
    assert runner.resume(run).status == "completed"
    assert len(desk.library.landed) == 2


def test_window(store):
    def weekend(cap):
        return replace(cap, approval=replace(cap.approval, window=timedelta(days=14))) if (
            cap.approval
        ) else cap

    desk = Desk(store, change=weekend)
    _, pause = desk.waiting()
    item, *_ = store.approval(pause.approval_id)
    assert item.packet.respond_by == item.expires_at == desk.now + timedelta(days=14)
    desk.wait(hours=60)
    with pytest.raises(ContractViolation, match="sign in again"):
        desk.vote(pause.approval_id)
    desk.vote(pause.approval_id, signed_in=desk.now)


@pytest.mark.parametrize("value", [None, 0, timedelta(0), timedelta(days=14, microseconds=1)])
def test_bad_window(value):
    with pytest.raises(ContractViolation, match=r"approval\.window: invalid duration"):
        ApprovalRequirement("desk", frozenset({"lead"}), window=value)
