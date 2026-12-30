"""W20 to W22. A second handle and a direct caller have the run's limits."""

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from causeway.adapters import resume
from causeway.errors import BudgetExhausted, PolicyDenied
from causeway.runtime import RunBudget
from causeway.sdk import Case, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.stores import SqliteStore
from guard_kit import LEND, REFUND, Desk
from test_guard_run import workflow

PAY = "refund_deposit"
LEND_TOOL = "lend_tool"


def test_quota(desk):
    run, wait = desk.approved(run=desk.run(budget=RunBudget(max_tool_calls=1)))
    with pytest.raises(BudgetExhausted, match="1 tool call"):
        desk.guard.resume(wait.action_id, run_id=run.run_id, caller=run.delegation)
    assert not desk.library.landed
    assert desk.status(wait.action_id) == "waiting"


@pytest.mark.parametrize("route", ["sdk", "guard", "adapter"])
def test_last_call(desk, route):
    run, wait = desk.approved(run=desk.run(budget=RunBudget(max_tool_calls=2)))
    if route == "sdk":
        assert run.act(PAY, REFUND, key="k-1").verified
    elif route == "guard":
        assert desk.guard.resume(wait.action_id, run_id=run.run_id, caller=run.delegation).verified
    else:
        assert resume(run, wait.action_id)["status"] == "done"
    again = desk.guard.resume(wait.action_id, run_id=run.run_id, caller=run.delegation)
    assert again.action_id == wait.action_id and not again.output
    assert run.budget.snapshot()["tool_calls"] == 2
    assert desk.library.did(PAY) == 1


def test_restart(tmp_path):
    path = tmp_path / "desk.db"
    with SqliteStore(path) as store:
        desk = Desk(store)
        run = desk.run(budget=RunBudget(max_tool_calls=1))
        envelope = desk.envelope(run, LEND_TOOL)
        assert run.act(LEND_TOOL, LEND, key="first").verified
    with SqliteStore(path) as store:
        other = Desk(store, desk.library)
        with pytest.raises(BudgetExhausted):
            other.guard.submit(capability_id=LEND_TOOL, arguments=LEND, delegation=envelope,
                               idempotency_key="second")
        assert desk.library.did(LEND_TOOL) == 1


def test_slow(desk):
    budget = RunBudget(max_active_time=timedelta(milliseconds=400))
    run, wait = desk.approved(run=desk.run(budget=budget))
    desk.broker.when_asked = lambda: time.sleep(.45)
    with pytest.raises(PolicyDenied) as spent:
        desk.guard.resume(wait.action_id, run_id=run.run_id, caller=run.delegation)
    assert spent.value.reason_code == "limit_reached"
    assert not desk.library.landed


def test_wait_for_store(desk, monkeypatch):
    budget = RunBudget(max_active_time=timedelta(milliseconds=400))
    run = desk.run(budget=budget)
    begin = desk.store.begin_action

    def delayed(*args, **kwargs):
        time.sleep(.45)
        return begin(*args, **kwargs)

    monkeypatch.setattr(desk.store, "begin_action", delayed)
    with pytest.raises(PolicyDenied) as spent:
        run.act(LEND_TOOL, LEND, key="loan")
    assert spent.value.reason_code == "limit_reached"
    assert not desk.library.landed


def worker(desk, allowed, later):
    other, wait = desk.approved()
    current = desk.run(run_id=other.run_id)

    def prepare(run, data):
        return StepOutcome.go("finish")

    def finish(run, data):
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(resume, other, wait.action_id).result()
        return StepOutcome.finish(reply=result["status"])

    steps = (Step("finish", finish, capabilities=frozenset({allowed}), terminal=True),)
    if later:
        first = Step("prepare", prepare, edges=frozenset({"finish"}), capabilities=frozenset({PAY}))
        steps = (first, *steps)
    flow = Workflow("desk", "1", steps[0].id, steps, case=Case("desk", "case", "@"))
    return WorkflowRunner(flow).start(current, initial={"case": "A"})


@pytest.mark.parametrize("later", [False, True], ids=["first", "later"])
def test_worker(desk, later):
    result = worker(desk, "read_member", later)
    assert not desk.library.landed
    assert result.status == "blocked" and result.error == "work_open"


@pytest.mark.parametrize("later", [False, True], ids=["first", "later"])
def test_allowed(desk, later):
    result = worker(desk, PAY, later)
    assert result.data.get("reply") == "done"
    assert desk.library.did(PAY) == 1


def two_tools(run, state):
    run.act(PAY, REFUND, part="k-1")
    run.act(LEND_TOOL, LEND, part="new")
    return StepOutcome.finish()


def test_late(desk):
    run = desk.run()
    runner = WorkflowRunner(workflow(two_tools, PAY, LEND_TOOL))
    state = runner.start(run, initial={"case": "A"})
    desk.wait(minutes=11)
    desk.vote(state.pending_approval_id, signed_in=desk.now)
    finished = runner.resume(run)
    assert desk.library.did(PAY) == 1
    assert desk.library.did(LEND_TOOL) == 0
    assert finished.status == "failed"


@pytest.mark.parametrize("route", ["workflow", "direct", "helper"])
def test_live(desk, route):
    run = desk.run(until=desk.now + timedelta(minutes=30))
    if route == "workflow":
        runner = WorkflowRunner(workflow(two_tools, PAY, LEND_TOOL))
        state = runner.start(run, initial={"case": "A"})
        desk.wait(minutes=11)
        desk.vote(state.pending_approval_id, signed_in=desk.now)
        assert runner.resume(run).status == "completed"
        assert desk.library.did(PAY) == 1
    else:
        desk.wait(minutes=11)
        if route == "helper":
            run = run.spawn(capabilities=frozenset({LEND_TOOL}))
        assert run.act(LEND_TOOL, LEND, key="new").verified
    assert desk.library.did(LEND_TOOL) == 1


def test_late_step(desk):
    """A read step begins after the guard's look but before the store starts the refund."""
    from threading import Event

    original, wait = desk.approved()
    current = desk.run(run_id=original.run_id)
    entered, finished = Event(), Event()

    def read(run, data):
        entered.set()
        assert finished.wait(10)
        return StepOutcome.finish()

    runner = WorkflowRunner(workflow(read, "read_member"))
    with ThreadPoolExecutor(1) as pool:
        def begin():
            pool.submit(runner.start, current, initial={"case": "A"})
            assert entered.wait(10)

        desk.broker.when_asked = begin
        try:
            with pytest.raises(PolicyDenied) as refusal:
                desk.guard.resume(wait.action_id, run_id=original.run_id,
                                  caller=original.delegation)
            assert desk.why(refusal.value.action_id) == "undeclared_in_step"
        finally:
            finished.set()
    assert not desk.library.landed


def test_nested(desk):
    """A direct guard call from the broker cannot borrow the outer charge."""
    run = desk.run(budget=RunBudget(max_tool_calls=1))
    answers = []

    def nested():
        desk.broker.when_asked = lambda: None
        try:
            desk.guard.submit(capability_id=LEND_TOOL, arguments=LEND,
                              delegation=desk.envelope(run, LEND_TOOL),
                              idempotency_key="second")
        except BudgetExhausted:
            answers.append("spent")

    desk.broker.when_asked = nested
    assert run.act(LEND_TOOL, LEND, key="first").verified
    assert answers == ["spent"] and desk.library.did(LEND_TOOL) == 1


def test_cross(desk):
    from causeway.adapters import dispatch

    old = desk.run()
    assert dispatch(old, PAY, REFUND, "other")["status"] == "needs_approval"
    desk.wait(minutes=11)
    _, wait = desk.approved(signed_in=desk.now)
    with pytest.raises(PolicyDenied) as expired:
        old.act(PAY, REFUND, key="k-1")
    assert expired.value.action_id == wait.action_id
    assert not desk.library.landed and desk.status(wait.action_id) == "waiting"


def test_fresh(desk):
    from causeway.adapters import dispatch

    run = desk.run()
    assert dispatch(run, PAY, REFUND, "other")["status"] == "needs_approval"
    desk.wait(minutes=9, seconds=59)
    desk.broker.when_asked = lambda: desk.wait(seconds=1)
    assert dispatch(run, LEND_TOOL, LEND, "new")["status"] == "refused"
    assert not desk.library.landed


def test_judge(desk):
    from causeway.contracts.judgment import Noul
    from causeway.contracts.risk import RiskTier

    run = desk.run(until=desk.now + timedelta(minutes=30))
    judge = run.judge(risk_tier=RiskTier.R1_INTERNAL_READ)
    desk.wait(minutes=11)
    judge.ask("state", {"q": Noul("Read?")})
    assert run.model_use.calls == 1


def test_signed_key(desk):
    run = desk.run(budget=RunBudget(max_tool_calls=1))
    paid = run.act(LEND_TOOL, LEND, key="loan")
    caller = desk.platform.issuer.attenuate(
        run.delegation, capabilities=frozenset({LEND_TOOL}), idempotency_key="loan", now=desk.now,
    )
    repeat = desk.guard.submit(capability_id=LEND_TOOL, arguments=LEND, delegation=caller)
    assert repeat.action_id == paid.action_id and not repeat.output
    assert desk.library.did(LEND_TOOL) == 1


def output(desk, until):
    from causeway.adapters import dispatch

    run = desk.run(until=until)
    loan = dispatch(run, LEND_TOOL, LEND, "loan")
    assert loan["output"]
    assert dispatch(run, PAY, REFUND, "open")["status"] == "needs_approval"
    desk.wait(minutes=11)
    found = desk.guard.resume(loan["action_id"], run_id=run.run_id, caller=run.delegation)
    assert found.action_id == loan["action_id"]
    assert found.output == resume(run, loan["action_id"])["output"]
    return found.output


def test_late_output(desk):
    assert not output(desk, None)


def test_live_output(desk):
    assert output(desk, desk.now + timedelta(minutes=20))


def test_early(desk):
    from causeway.adapters import dispatch

    run = desk.run()
    loan = dispatch(run, LEND_TOOL, LEND, "loan")
    assert dispatch(run, PAY, REFUND, "open")["status"] == "needs_approval"
    desk.wait(minutes=7)
    caller = run.delegation

    def previous():
        return desk.guard.resume(loan["action_id"], run_id=run.run_id, caller=caller)

    assert previous().output == loan["output"]
    assert desk.envelope(run, LEND_TOOL).body.expires_at == caller.body.expires_at
    assert resume(run, loan["action_id"])["output"] == loan["output"]
    desk.wait(minutes=3)
    assert not previous().output


def test_kept(desk):
    run, wait = desk.approved()
    desk.wait(minutes=7)
    caller = run.delegation
    desk.wait(minutes=4)
    with pytest.raises(PolicyDenied):
        desk.guard.resume(wait.action_id, run_id=run.run_id, caller=caller)
    assert not desk.library.landed
    assert resume(run, wait.action_id)["status"] == "done"
