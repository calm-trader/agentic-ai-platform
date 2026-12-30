"""Entry, restart and late work at the actual store boundary."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
from threading import Barrier, Event

import pytest

from causeway.adapters.tools import dispatch
from causeway.contracts.judgment import Noul
from causeway.errors import (
    BudgetExhausted,
    ConfigurationError,
    ContractViolation,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    StoreUnavailable,
)
from causeway.evidence import events
from causeway.registry.capability import RiskTier
from causeway.runtime import Case, RunStatus, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.runtime.budgets import RunBudget
from causeway.sdk import NOBODY
from guard_kit import CLERK, LEND, OPERATOR, READ, REFUND, WORKLOAD, DecisionOutcome, Desk, raising
from test_guard_run import rejoined
from test_guard_run import workflow as desk_workflow

HELD = "workflow: another worker holds this run: wait or close the run"
CASE = {"case": "request-1"}


def workflow(step, *capabilities):
    flow = desk_workflow(step, *capabilities)
    return replace(flow, case=JOURNEY.case) if capabilities else flow


def prepare(run, data):
    run.record("app.prepared")
    return StepOutcome.go("send")


def send(run, data):
    receipt = run.act("lend_tool", LEND, part="loan")
    return StepOutcome.go("finish", lent=receipt.action_id)


def finish(run, data):
    return StepOutcome.finish()


JOURNEY = Workflow("desk", "1", "prepare", (
    Step("prepare", prepare, edges={"send"}),
    Step("send", send, edges={"finish"}, capabilities={"lend_tool"}),
    Step("finish", finish, terminal=True),
), case=Case("desk", "case", "request-#+"))


def interrupt_save(store, moment, stop):
    swap = store.swap_run

    def save(key, state, **kwargs):
        last = kwargs.get("step") and state["current_step"] == "finish"
        if last and moment == "before save":
            stop()
        result = swap(key, state, **kwargs)
        if last and moment == "after save":
            stop()
        return result

    store.swap_run = save


def pay(run, data):
    receipt = run.act("refund_deposit", REFUND, part="payment")
    return StepOutcome.finish(paid=receipt.action_id)


PAYMENT = workflow(pay, "refund_deposit")


def test_case_required(desk):
    runner = WorkflowRunner(replace(PAYMENT, case=None))
    with pytest.raises(ConfigurationError, match='write case=Case'):
        runner.start(desk.run(), initial=CASE)
    assert not desk.store.actions()


def test_case_field():
    for field in ("", "two words", True, ["request"]):
        with pytest.raises(ConfigurationError, match=r"workflow\.case"):
            replace(PAYMENT, case=field)


def test_bad_case(desk):
    run = desk.run()
    for case in (None, 0, b"id", "  ", run.run_id, f"prefix:{run.run_id}"):
        with pytest.raises(ContractViolation, match="supply plain text"):
            WorkflowRunner(PAYMENT).start(run, initial={"case": case})
    assert desk.store.load_run(run.run_id) is None


def test_raw(desk):
    def serve(run, data):
        with pytest.raises(ContractViolation, match="raw key"):
            run.act("lend_tool", LEND, key="raw", part="loan")
        with pytest.raises(ContractViolation, match="raw key"):
            desk.guard.submit(capability_id="lend_tool", arguments=LEND,
                              delegation=desk.envelope(run, "lend_tool"),
                              idempotency_key="raw", part="loan")
        for part in (None, " ", run.run_id):
            with pytest.raises(ContractViolation, match="unstable part"):
                run.act("lend_tool", LEND, part=part)
        return StepOutcome.finish()

    result = WorkflowRunner(workflow(serve, "lend_tool")).start(desk.run(), initial=CASE)
    assert result.status is RunStatus.COMPLETED and not desk.store.actions()


def test_cases(desk):
    for name in ("request-1", "request-2"):
        result = WorkflowRunner(JOURNEY).start(desk.run(), initial={"case": name})
        assert result.status is RunStatus.COMPLETED and not result.earlier
    assert desk.library.did("lend_tool") == 2


def test_replay(desk):
    first = WorkflowRunner(JOURNEY).start(desk.run(), initial=CASE)
    changed = replace(JOURNEY, id="other", version="2")
    again = WorkflowRunner(changed).start(desk.run(), initial=CASE)
    assert again.status is RunStatus.COMPLETED and again.earlier == [first.data["lent"]]
    assert again.data == first.data and desk.library.did("lend_tool") == 1


def test_graph(desk):
    run = desk.run()
    WorkflowRunner(PAYMENT).start(run, initial=CASE)
    with pytest.raises(ConfigurationError, match="graph"):
        WorkflowRunner(replace(PAYMENT, case=replace(PAYMENT.case, field="other"))).resume(run)


def test_handles(desk):
    handle = desk.run()
    helper = handle.spawn(capabilities=frozenset({"lend_tool"}))

    def serve(run, data):
        a = handle.act("lend_tool", LEND, part="loan")
        assert helper.act("lend_tool", LEND, part="loan").action_id == a.action_id
        assert dispatch(handle, "lend_tool", LEND, "loan")["status"] == "refused"
        return StepOutcome.finish()

    state = WorkflowRunner(workflow(serve, "lend_tool")).start(handle, initial=CASE)
    assert state.status is RunStatus.COMPLETED and desk.library.did("lend_tool") == 1


@pytest.mark.parametrize("operator", [True, False])
def test_close(desk, operator):
    """A live process gets its late receipt but cannot do more work."""
    handle = desk.run()
    helper = handle.spawn(capabilities=frozenset({"read_member", "lend_tool"}))
    kept = desk.envelope(handle, "lend_tool")
    vault = desk.guard.vault(handle.run_id)
    entered, release = Event(), Event()

    def slow():
        entered.set()
        assert release.wait(10)

    desk.library.after = slow
    runner = WorkflowRunner(JOURNEY)
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(runner.start, handle, initial=CASE)
        try:
            assert entered.wait(10)
            alias = rejoined(desk, handle)
            if operator:
                desk.platform.end_run(alias.run_id, person=OPERATOR,
                                      reason="the original process stopped responding")
            else:
                runner.cancel(alias, reason="left")
            for call in (
                lambda: helper.act("read_member", READ),
                lambda: helper.act("lend_tool", LEND, part="another"),
                lambda: runner.start(handle, initial=CASE),
                lambda: runner.resume(handle),
                lambda: handle.recall("k"),
                lambda: handle.quote("x", part="another"),
                lambda: desk.guard.submit(capability_id="read_member", arguments=READ,
                                          delegation=desk.envelope(handle, "read_member")),
                lambda: handle.record("app.other"),
                lambda: alias.spawn(capabilities=frozenset({"read_member"})),
                lambda: alias.remember("k", "note"),
                lambda: alias.ask("state", {"q": Noul("Read?")},
                                  risk_tier=RiskTier.R1_INTERNAL_READ),
                lambda: desk.guard.submit(capability_id="lend_tool", arguments=LEND,
                                          delegation=kept, part="new"),
                lambda: desk.platform.memory.write(delegation=kept, vault=vault, key="k",
                                                   value="note", provenance="app", now=desk.now),
            ):
                with pytest.raises((PolicyDenied, ContractViolation)):
                    call()
            assert dispatch(alias, "read_member", READ, "other")["status"] != "done"
        finally:
            release.set()
        assert task.result().status is RunStatus.CANCELLED
    assert not desk.platform.memory._entries
    assert len(desk.library.grants) == 1 and desk.store.actions()[0].receipt
    again = WorkflowRunner(JOURNEY).start(desk.run(), initial=CASE)
    assert again.status is RunStatus.COMPLETED
    assert desk.library.did("lend_tool") == 1


def peer(desk, tmp_path, open_store):
    other = open_store(tmp_path / "s.db") if desk.store.durable else desk.store
    return Desk(other, desk.library)


def snapshot(desk, run):
    budget = run.budget
    return (desk.store.load_run(run.run_id), desk.store.load_run(run.run_id + "/tools"),
            desk.store.load_run(run.run_id + "/models"), desk.store.head(), desk.broker.minted,
            len(desk.library.grants), id(budget), budget.keep, budget.working_since,
            budget.steps, budget.tool_calls, budget.active, run.pending, run._step_capabilities,
            run._delegation, tuple(run._done))


def test_held(desk, tmp_path, open_store):
    other = peer(desk, tmp_path, open_store)
    entered, release = Event(), Event()
    calls = []

    def serve(run, data):
        calls.append(run)
        entered.set()
        if len(calls) == 1:
            assert release.wait(10)
        run.act("read_member", READ)
        return StepOutcome.finish()

    flow = workflow(serve, "read_member")
    runner = WorkflowRunner(flow)
    handle = desk.run()
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(runner.start, handle, initial=CASE)
        try:
            assert entered.wait(10)
            fresh = other.platform.rejoin(handle.run_id, principal=CLERK, workload=WORKLOAD)
            for place, run in ((desk, handle), (desk, calls[0]), (other, fresh)):
                before = snapshot(place, run)
                for call in (runner.start, WorkflowRunner(flow).resume):
                    with pytest.raises(PolicyDenied) as refused:
                        call(run)
                    assert str(refused.value) == HELD
                    assert snapshot(place, run) == before
                assert len(calls) == 1
        finally:
            release.set()
        assert first.result().status is RunStatus.COMPLETED
    assert len(desk.library.grants) == 1


def test_independent(desk, tmp_path, open_store):
    other = peer(desk, tmp_path, open_store)
    both = Barrier(2)

    def serve(run, data):
        both.wait(10)
        run.act("read_member", READ)
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "read_member"))
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda r: runner.start(r, initial=CASE), [desk.run(), other.run()]))
    assert all(r.status is RunStatus.COMPLETED for r in results)
    assert results[0].run_id != results[1].run_id and len(desk.library.grants) == 2


def test_race(desk, monkeypatch):
    runner = WorkflowRunner(PAYMENT)
    first = desk.run()
    waiting = runner.start(first, initial=CASE)
    desk.vote(waiting.pending_approval_id)
    handles = [rejoined(desk, first) for _ in range(2)]
    before = [snapshot(desk, h)[6:] for h in handles]
    ready = Barrier(2)
    swap = desk.store.swap_run

    def together(key, state, **kwargs):
        if kwargs.get("step"):
            ready.wait(10)
        return swap(key, state, **kwargs)

    monkeypatch.setattr(desk.store, "swap_run", together)

    def try_once(i):
        try:
            return runner.resume(handles[i]).status
        except (PolicyDenied, ContractViolation) as refused:
            assert str(refused) == HELD or "run ended" in str(refused)
            assert snapshot(desk, handles[i])[6:] == before[i]
            return "refused"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(try_once, [0, 1])) == ["completed", "refused"]
    assert len(desk.events(events.RUN_RESUMED)) == 1
    assert desk.store.load_run(first.run_id + "/tools")["steps"] == 2
    assert desk.library.did("refund_deposit") == 1


@pytest.mark.parametrize("lost", [events.RUN_STARTED, events.RUN_RESUMED, events.RUN_FINISHED])
def test_lost_answer(desk, monkeypatch, lost):
    run = desk.run()
    runner = WorkflowRunner(PAYMENT)
    waiting = runner.start(run, initial=CASE) if lost == events.RUN_RESUMED else None
    swap = desk.store.swap_run
    losses = []

    def drop(key, state, *, event=None, **kwargs):
        result = swap(key, state, event=event, **kwargs)
        if result and event and event.event_type == lost:
            losses.append(event)
            raise StoreUnavailable("answer lost")
        return result

    monkeypatch.setattr(desk.store, "swap_run", drop)
    waiting = waiting or runner.start(run, initial=CASE)
    desk.vote(waiting.pending_approval_id)
    state = runner.resume(run)
    assert state.status is RunStatus.COMPLETED and len(losses) == 1
    assert len(desk.events(lost)) == 1 and desk.library.did("refund_deposit") == 1


def test_paused_writer(desk):
    callbacks = []

    def serve(run, data):
        callbacks.append(run.budget.keep)
        run.act("refund_deposit", REFUND, part="refund")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "refund_deposit"))
    run = desk.run()
    waiting = runner.start(run, initial=CASE)
    before = snapshot(desk, run)
    with pytest.raises(PolicyDenied):
        callbacks[0]()
    assert snapshot(desk, run) == before
    desk.vote(waiting.pending_approval_id)
    assert runner.resume(run).status is RunStatus.COMPLETED



def test_watcher(desk):
    """Y3. The task inherits the old Python context and resumes after the vote."""
    async def main():
        voted, tasks = asyncio.Event(), []

        async def watch(run):
            await voted.wait()
            return runner.resume(rejoined(desk, run))

        def listen(run, data):
            tasks.append(asyncio.create_task(watch(run)))
            return StepOutcome.go("serve")

        def serve(run, data):
            run.act("refund_deposit", REFUND, part="refund")
            return StepOutcome.finish()

        runner = WorkflowRunner(Workflow("desk", "1", "listen", (
            Step("listen", listen, edges={"serve"}),
            Step("serve", serve, capabilities={"refund_deposit"}, terminal=True),
        ), case=Case("desk", "case", "request-#+")))
        paused = runner.start(desk.run(), initial=CASE)
        desk.vote(paused.pending_approval_id)
        voted.set()
        done = await tasks[0]
        assert done.status is RunStatus.COMPLETED

    asyncio.run(main())
    assert desk.library.did("refund_deposit") == 1


@pytest.mark.parametrize("again", [False, True])
def test_first_handle(desk, tmp_path, open_store, again):
    """Y4. A peer advanced the run. The first handle can cancel or collect."""
    other = peer(desk, tmp_path, open_store)

    def serve(run, data):
        run.act("lend_tool", LEND, part="loan")
        run.act("refund_deposit", REFUND, part="refund")
        if again:
            address = {"member_id": "M-1001", "address": "New street 1"}
            run.act("change_address", address, part="move")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "lend_tool", "refund_deposit", "change_address"))
    handle = desk.run()
    paused = runner.start(handle, initial=CASE)
    desk.vote(paused.pending_approval_id)
    state = runner.resume(rejoined(other, handle))
    if again:
        assert state.status is RunStatus.WAITING
        assert runner.cancel(handle, reason="left").status is RunStatus.CANCELLED
    else:
        assert state.status is RunStatus.COMPLETED
        receipt = handle.act("lend_tool", LEND, part="loan")
        assert receipt.action_id == desk.library.landed[0]["action"]
        assert handle.end().status is RunStatus.COMPLETED
    assert desk.library.did("lend_tool") == 1


def test_lost_read(desk, monkeypatch):
    """Y5. Lose the step entry reply and the first read back."""
    swap, load = desk.store.swap_run, desk.store.load_run
    lost = []

    def drop(key, state, **kwargs):
        saved = swap(key, state, **kwargs)
        if saved and kwargs.get("step") and state["current_step"] == "send":
            lost.append("reply")
            raise StoreUnavailable("lost")
        return saved

    def read(key):
        if lost == ["reply"]:
            lost.append("read")
            raise StoreUnavailable("down")
        return load(key)

    monkeypatch.setattr(desk.store, "swap_run", drop)
    monkeypatch.setattr(desk.store, "load_run", read)
    state = WorkflowRunner(JOURNEY).start(desk.run(), initial=CASE)
    assert state.status is RunStatus.COMPLETED and lost == ["reply", "read"]
    assert state.history == ["prepare", "send", "finish"]
    assert desk.library.did("lend_tool") == 1


def test_nested(desk):
    def serve(run, data):
        child = run.spawn(capabilities=frozenset({"read_member"}))
        with ThreadPoolExecutor(1) as pool:
            pool.submit(child.act, "read_member", READ).result()
        assert run.budget.tool_calls == 1
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "read_member"))
    assert runner.start(desk.run(), initial=CASE).status is RunStatus.COMPLETED
    assert len(desk.library.grants) == 1


def test_reopened_step_limit(desk):
    first = desk.run()
    desk.run(run_id=first.run_id, budget=RunBudget(max_steps=1))
    state = WorkflowRunner(JOURNEY).start(first, initial=CASE)
    assert state.status is RunStatus.FAILED and state.error == BudgetExhausted.reason_code
    assert state.history == ["prepare"] and not desk.library.landed


def test_unknown_after_pause(desk):
    def serve(run, data):
        run.act("lend_tool", LEND, part="loan")
        return StepOutcome.finish()

    runner, handle = WorkflowRunner(workflow(serve, "lend_tool")), desk.run()
    desk.library.after = raising(TimeoutError())
    blocked = runner.start(handle, initial=CASE)
    assert blocked.status is RunStatus.BLOCKED
    assert runner.resume(rejoined(desk, handle)).status is RunStatus.BLOCKED
    assert desk.library.did("lend_tool") == 1 and len(desk.store.actions()) == 1


def test_cancel_pause(desk):
    def serve(run, data):
        run.act("refund_deposit", REFUND, part="refund")
        return StepOutcome.finish()

    runner, handle = WorkflowRunner(workflow(serve, "refund_deposit")), desk.run()
    assert runner.start(handle, initial=CASE).status is RunStatus.WAITING
    assert runner.cancel(rejoined(desk, handle), reason="left").status is RunStatus.CANCELLED


@pytest.mark.parametrize("moment", ["before", "during", "after"])
def test_payment(tmp_path, store, moment, open_store):
    """SIGKILL before delivery, after debit without reply, or after receipt."""
    import sqlite3
    from contextlib import closing

    from guard_kit import CRASHED
    from test_guard_crash import crash

    def reopened(path):
        if not store.durable:
            with closing(sqlite3.connect(path)) as source:
                source.backup(store._db)
        return store

    opener = open_store if store.durable else reopened
    desk = crash(tmp_path, moment, "sqlite" if store.durable else "memory", opener)
    desk.platform.end_run(CRASHED, person=OPERATOR, reason="the original process has stopped")
    runner, run = WorkflowRunner(PAYMENT), desk.run()
    state = runner.start(run, initial=CASE)
    (payment,) = desk.store.actions(run_id=CRASHED)
    assert state.earlier == [payment.intent.action_id]
    if moment != "after":
        assert state.status is RunStatus.BLOCKED
        assert state.pending_action_id == payment.intent.action_id
        desk.guard.recover()
        if moment == "before":
            with pytest.raises(NotExecuted):
                desk.guard.reconcile(state.pending_action_id)
            state = runner.resume(run)
            desk.vote(state.pending_approval_id)
        else:
            desk.guard.reconcile(state.pending_action_id)
        state = runner.resume(run)
    assert state.status is RunStatus.COMPLETED
    assert state.data["paid"] == desk.library.landed[0]["action"]
    assert desk.library.did("refund_deposit") == 1
    desk.store.verify()


def test_busy_rejoin(desk):
    """Z5. A cancellation handle leaves the live session and budget alone."""
    handle = desk.run(until=desk.now + timedelta(minutes=5))

    def serve(run, data):
        tools = run.run_id + "/tools"
        before = desk.store.load_run(tools)
        desk.wait(seconds=1)
        with ThreadPoolExecutor(1) as pool:
            pool.submit(desk.platform.rejoin, run.run_id, workload=WORKLOAD,
                        principal=replace(CLERK, authenticated_at=desk.now),
                        budget=RunBudget(max_tool_calls=1)).result()
        assert desk.store.load_run(tools) == before
        for _ in range(2):
            run.act("read_member", READ)
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "read_member"))
    assert runner.start(handle, initial=CASE).status is RunStatus.COMPLETED
    assert len(desk.library.grants) == 2


def test_other_running(desk):
    """Z4. A refused nested resume cannot strand the calling workflow."""
    def crash(run, data):
        raise SystemExit

    busy, handle = WorkflowRunner(workflow(crash)), desk.run()
    with pytest.raises(SystemExit):
        busy.start(handle)

    def other(run, data):
        busy.resume(handle)
        return StepOutcome.finish()

    state = WorkflowRunner(workflow(other)).start(desk.run())
    assert state.status is RunStatus.FAILED
    assert busy.cancel(handle, reason="close").status is RunStatus.CANCELLED


def test_old_clock(desk):
    """Y6. A stale checkpoint callback cannot restart the clock."""
    kept = []

    def stop(run, data):
        kept.append(run.budget.keep)
        raise SystemExit

    runner, run = WorkflowRunner(workflow(stop)), desk.run()
    with pytest.raises(SystemExit):
        runner.start(run)
    runner.cancel(run, reason="stop")
    before = snapshot(desk, run)
    with pytest.raises(PolicyDenied):
        kept[0]()
    assert snapshot(desk, run) == before


COLLEAGUE = replace(CLERK, id="second-clerk")


@pytest.mark.parametrize("visible", [False, True])
@pytest.mark.parametrize("stop", ["crash", "closed", "paused"])
def test_handover(desk, monkeypatch, visible, stop):
    first = desk.run()
    replies = []

    def serve(run, data):
        replies.append(run.act("refund_deposit", REFUND, part="payment"))
        if run.run_id == first.run_id:
            if stop == "crash":
                raise SystemExit
            run.act("change_address", {"member_id": "M-1001", "address": "New street 1"},
                    part="move")
        else:
            run.act("lend_tool", LEND, part="loan")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "refund_deposit", "change_address", "lend_tool"))
    pending = runner.start(first, initial=CASE)
    desk.vote(pending.pending_approval_id)
    if stop == "crash":
        with pytest.raises(SystemExit):
            runner.resume(first)
    else:
        assert runner.resume(first).status is RunStatus.WAITING
        if stop == "closed":
            runner.cancel(first, reason="shift ended")
    monkeypatch.setattr(desk.platform.approvals, "_can_read", lambda *args: visible)
    state = runner.start(desk.run(COLLEAGUE), initial=CASE)
    assert state.status is RunStatus.COMPLETED
    assert desk.library.did("refund_deposit") == desk.library.did("lend_tool") == 1
    original, reply = replies
    assert not reply.output and not reply.external_ref and not reply.approval_id
    assert reply.executed_at is None
    assert not reply.output_digest and not reply.idempotency_key and not reply.decision_id
    assert first.run_id not in repr(reply)
    if visible:
        assert reply.action_id == original.action_id and reply.action_id in state.earlier
    else:
        assert not reply.action_id and not state.earlier
        assert original.action_id not in repr(state)
        assert reply.notes == ("this part of the case is taken, ask the case owner",)


@pytest.mark.parametrize("visible", [False, True])
def test_open_vote(desk, monkeypatch, visible):
    runner = WorkflowRunner(PAYMENT)
    first, next_run = desk.run(), desk.run(COLLEAGUE)
    waiting = runner.start(first, initial=CASE)
    desk.vote(waiting.pending_approval_id)
    with monkeypatch.context() as patch:
        patch.setattr(desk.platform.approvals, "_can_read", lambda *args: visible)
        state = runner.start(next_run, initial=CASE)
    assert state.status is RunStatus.BLOCKED and not desk.library.landed
    assert state.pending_action_id == (waiting.pending_action_id if visible else None)
    runner.cancel(first, reason="shift ended")
    fresh = runner.resume(next_run)
    assert fresh.status is RunStatus.WAITING
    assert fresh.pending_approval_id != waiting.pending_approval_id
    desk.vote(fresh.pending_approval_id)
    assert runner.resume(next_run).status is RunStatus.COMPLETED
    assert desk.library.did("refund_deposit") == 1


def test_tenants(desk):
    for tenant in (CLERK.tenant, "other-town"):
        handle = desk.run(replace(CLERK, tenant=tenant))
        state = WorkflowRunner(JOURNEY).start(handle, initial=CASE)
        assert state.status is RunStatus.COMPLETED and not state.earlier
    assert desk.library.did("lend_tool") == 2


def test_case_subject(desk):
    runner = WorkflowRunner(JOURNEY)
    assert runner.start(desk.run(), initial=CASE).status is RunStatus.COMPLETED
    for subject in ("M-1002", NOBODY):
        run = desk.run(COLLEAGUE, subject=subject)
        message = "use the original subject or check the case number"
        with pytest.raises(ContractViolation, match=message):
            runner.start(run, initial=CASE)
        assert desk.store.load_run(run.run_id) is None
    assert desk.library.did("lend_tool") == 1


def test_case_pattern(desk):
    for pattern in (None, "", "[", ".*", 1, r"REQ-\d+", "(?i)req-[0-9]+", "##\n"):
        with pytest.raises(ConfigurationError, match=r"workflow\.case\.form"):
            Case("loan", "case", pattern)
    for case in ("request-01", " request-1", "REQUEST-1", "request-1\n", "request-\uff11\uff12"):
        with pytest.raises(ContractViolation, match="plain text matching"):
            WorkflowRunner(JOURNEY).start(desk.run(), initial={"case": case})


def test_direct_keys(desk):
    for who in (CLERK, COLLEAGUE):
        desk.run(who).act("lend_tool", LEND, key="same")
    assert desk.library.did("lend_tool") == 2


def test_case_conflict(desk):
    def serve(run, data):
        if not data.get("again"):
            run.act("lend_tool", LEND, part="loan")
        else:
            for name, args in (("lend_tool", dict(LEND, days=2)), ("refund_deposit", REFUND)):
                with pytest.raises(PolicyDenied, match="check the original") as failure:
                    run.act(name, args, part="loan")
                assert failure.value.reason_code == "idempotency_key_conflict"
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "lend_tool", "refund_deposit"))
    for again in (False, True):
        state = runner.start(desk.run(), initial=dict(CASE, again=again))
        assert state.status is RunStatus.COMPLETED
    assert len(desk.library.landed) == 1


def test_private_unknown(desk):
    runner = WorkflowRunner(JOURNEY)
    desk.library.after = raising(TimeoutError())
    blocked = runner.start(desk.run(), initial=CASE)
    second = desk.run(COLLEAGUE)
    other = runner.start(second, initial=CASE)
    assert other.status is RunStatus.BLOCKED and not other.pending_action_id
    assert blocked.pending_action_id not in repr(other)
    desk.guard.reconcile(blocked.pending_action_id)
    assert runner.resume(second).status is RunStatus.COMPLETED
    assert desk.library.did("lend_tool") == 1


def test_private_tool(desk):
    def serve(run, data):
        return StepOutcome.finish(reply=dispatch(run, "lend_tool", LEND, data["call"]),
                                  read=dispatch(run, "read_member", READ, data["call"]))

    flow = workflow(serve, "lend_tool", "read_member")
    bad = replace(flow, steps=(replace(flow.steps[0], tools={"lend_tool"}),))
    with pytest.raises(ConfigurationError, match="read the model proposal as data"):
        WorkflowRunner(bad).start(desk.run(), initial=CASE)
    good = replace(flow, steps=(replace(flow.steps[0], tools={"read_member"}),))
    for call in ("m-1", "m-2"):
        state = WorkflowRunner(good).start(desk.run(), initial=dict(CASE, call=call))
        assert state.data["reply"]["status"] == "refused"
        assert "named part" in state.data["reply"]["next"]
        assert state.data["read"]["status"] == "done"
    assert not desk.library.did("lend_tool")
    assert dispatch(desk.run(), "lend_tool", LEND, "m-1")["status"] == "done"


@pytest.mark.parametrize("who", [CLERK, COLLEAGUE])
def test_case_race(desk, who):
    runner = WorkflowRunner(JOURNEY)
    handles = [desk.run(), desk.run(who)]
    with ThreadPoolExecutor(2) as pool:
        states = list(pool.map(lambda r: runner.start(r, initial=CASE), handles))
    for run, state in zip(handles, states, strict=True):
        if state.status is RunStatus.BLOCKED:
            state = runner.resume(run)
        assert state.status is RunStatus.COMPLETED
    assert desk.library.did("lend_tool") == 1


def test_idle_subject(desk):
    def idle(run, data):
        raise ValueError("no work")

    bad = desk.run(subject="M-1002")
    assert WorkflowRunner(workflow(idle, "lend_tool")).start(bad, initial=CASE).status == "failed"
    assert WorkflowRunner(JOURNEY).start(desk.run(), initial=CASE).status == "completed"


def test_subject_race(desk):
    # Both entered before either acted. A different part cannot escape the binding.
    def later(run, data):
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(lambda: WorkflowRunner(JOURNEY).start(desk.run(), initial=CASE))
            assert job.result().status == "completed"
        run.act("lend_tool", dict(LEND, member_id="M-1002"), part="second")
        return StepOutcome.finish()

    state = WorkflowRunner(workflow(later, "lend_tool")).start(desk.run(subject="M-1002"),
                                                              initial=CASE)
    assert state.status == "failed"
    assert desk.library.did("lend_tool") == 1


def test_case_kinds(desk):
    for kind in ("order", "repair", "order"):
        flow = replace(JOURNEY, id=kind, case=Case(kind, "case", "請求-@@-####"))
        result = WorkflowRunner(flow).start(desk.run(), initial={"case": "請求-AB-0017"})
        assert result.status == "completed"
    assert desk.library.did("lend_tool") == 2


@pytest.mark.parametrize("waiting", [False, True])
def test_swallowed(desk, waiting, monkeypatch):
    monkeypatch.setattr(desk.platform.approvals, "_can_read", lambda *args: False)

    def serve(run, data):
        with suppress(OutcomeUnknown):
            run.act(name, args, part="task")
        return StepOutcome.finish(skipped=True)

    name, args = ("refund_deposit", REFUND) if waiting else ("lend_tool", LEND)
    desk.library.after = raising(TimeoutError())
    runner = WorkflowRunner(workflow(serve, name))
    runner.start(desk.run(), initial=CASE)
    other = desk.run(COLLEAGUE)
    for state in (runner.start(other, initial=CASE), runner.resume(other)):
        assert state.status == "blocked" and "skipped" not in state.data
        assert not state.pending_action_id


def test_hidden_content(store):
    from causeway.contracts import Obligation
    from causeway.policy import Rule, RuleEffect

    phone = frozenset({"lending_phone"})
    desk = Desk(store, rules=(
        Rule("phone-loan", RuleEffect.ALLOW, purposes=phone, capabilities=frozenset({"lend_tool"})),
        Rule("phone-key", RuleEffect.REQUIRE, purposes=phone,
             obligations=frozenset({Obligation.REQUIRE_IDEMPOTENCY_KEY})),
    ))

    def serve(run, data):
        reply = run.act("lend_tool", dict(LEND, days=data["days"]), part="loan")
        return StepOutcome.finish(notes=list(reply.notes), ref=reply.action_id)

    runner = WorkflowRunner(workflow(serve, "lend_tool"))
    runner.start(desk.run(), initial=dict(CASE, days=7))
    for days, purpose in ((7, "lending"), (2, "lending"), (7, "lending_phone")):
        run = desk.run(COLLEAGUE, purpose=purpose)
        state = runner.start(run, initial=dict(CASE, days=days))
        assert state.status == "completed" and not state.data["ref"]
        assert state.data["notes"] == ["this part of the case is taken, ask the case owner"]
    assert desk.library.did("lend_tool") == 1


def test_case_no(desk):
    def serve(run, data):
        run.act("refund_deposit", dict(REFUND, amount=data["amount"]), part="payment")
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(serve, "refund_deposit"))
    first = desk.run()
    original = dict(CASE, amount="40.00")
    vote = runner.start(first, initial=original)
    desk.vote(vote.pending_approval_id, outcome=DecisionOutcome.DENIED)
    assert runner.resume(first).status == "failed"
    assert runner.start(desk.run(COLLEAGUE), initial=original).status == "failed"
    fresh = runner.start(desk.run(COLLEAGUE), initial=dict(CASE, amount="31.00"))
    assert fresh.status == "waiting"
    packet = desk.store.approval(fresh.pending_approval_id)[0].packet
    assert "earlier no" in str(packet.facts) and "changed amount" in str(packet.facts)
    assert not desk.library.landed


def test_settled_no(desk):
    desk.library.before = raising(TimeoutError())
    runner = WorkflowRunner(JOURNEY)
    blocked = runner.start(desk.run(), initial=CASE)
    with pytest.raises(NotExecuted):
        desk.guard.reconcile(blocked.pending_action_id)
    desk.library.before = lambda: None
    other = desk.run(COLLEAGUE, subject="M-1002")

    def changed(run, data):
        run.act("lend_tool", dict(LEND, member_id="M-1002"), part="loan")
        return StepOutcome.go("finish")

    flow = replace(JOURNEY, steps=(JOURNEY.steps[0], replace(JOURNEY.steps[1], handler=changed),
                                   JOURNEY.steps[2]))
    state = WorkflowRunner(flow).start(other, initial=CASE)
    assert state.status == "completed" and desk.library.did("lend_tool") == 1


def test_loop(desk):
    def serve(run, data):
        index = data.get("index", 0)
        run.act("lend_tool", dict(LEND, tool_id=f"T-00{index}"), part=f"loan-{index}")
        return StepOutcome.go("serve" if index < 2 else "done", index=index + 1)

    flow = Workflow("desk", "1", "serve", (
        Step("serve", serve, edges={"serve", "done"}, capabilities={"lend_tool"}),
        Step("done", finish, terminal=True),
    ), case=JOURNEY.case)
    for who in (CLERK, COLLEAGUE):
        state = WorkflowRunner(flow).start(desk.run(who), initial=CASE)
        assert state.status == "completed" and desk.library.did("lend_tool") == 3


def test_renamed_case(desk, monkeypatch):
    import guard_kit as kit

    first = desk.run()
    runner = WorkflowRunner(PAYMENT)
    desk.vote(runner.start(first, initial=CASE).pending_approval_id)
    assert runner.resume(first).status == "completed"
    pack = kit.PolicyPack
    monkeypatch.setattr(kit, "PolicyPack", lambda name, v, *a, **k: pack(name, "2", *a, **k))
    monkeypatch.setattr(kit, "RULES", tuple(replace(rule, capabilities=frozenset(
        "deposit_back" if c == "refund_deposit" else c for c in rule.capabilities
    )) for rule in kit.RULES))
    newer = Desk(desk.store, desk.library, change=lambda c: replace(
        c, id="deposit_back", formerly=(c.id,)
    ) if c.id == "refund_deposit" else c)

    def renamed(run, data):
        run.act("deposit_back", REFUND, part="payment")
        return StepOutcome.finish()

    flow = replace(workflow(renamed, "deposit_back"), id="new", version="9")
    for who in (CLERK, COLLEAGUE):
        run = newer.run(who, capabilities=frozenset({"deposit_back"}))
        assert WorkflowRunner(flow).start(run, initial=CASE).status == "completed"
    assert len(desk.library.landed) == 1


def race_worker(folder, rendezvous, colleague):
    from causeway.stores import SqliteStore
    from guard_kit import NOW, ToolLibrary

    with SqliteStore(folder / "race.db", clock=lambda: NOW) as store:
        desk = Desk(store, ToolLibrary(folder / "landed"))
        def lend(run, data):
            run.act("lend_tool", dict(LEND, member_id=data["member"]), part="loan")
            return StepOutcome.finish()

        runner = WorkflowRunner(workflow(lend, "lend_tool"))
        for index in range(6):
            who = COLLEAGUE if colleague and index % 2 else CLERK
            member = f"M-{1001 + index}"
            run = desk.run(who, subject=member)
            rendezvous.wait(timeout=20)
            initial = {"case": f"request-{index + 1}", "member": member}
            state = runner.start(run, initial=initial)
            assert state.status in (RunStatus.COMPLETED, RunStatus.BLOCKED)
            rendezvous.wait(timeout=20)


def test_process_race(tmp_path):
    import multiprocessing

    context = multiprocessing.get_context("spawn")
    rendezvous = context.Barrier(2)
    worker = context.Process(target=race_worker, args=(tmp_path, rendezvous, True))
    worker.start()
    try:
        race_worker(tmp_path, rendezvous, False)
    finally:
        worker.join(25)
        if worker.is_alive():
            worker.terminate()
            worker.join()
    assert worker.exitcode == 0
    assert len((tmp_path / "landed").read_text().splitlines()) == 6
