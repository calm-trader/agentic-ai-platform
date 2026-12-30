"""V126 and V127. The app retains a run, the guard receives a signed envelope."""

from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.adapters import dispatch, resume
from causeway.contracts.delegation import Constraints
from causeway.contracts.store import ActionStatus
from causeway.errors import ContractViolation, PolicyDenied
from causeway.runtime import BudgetLedger, RunBudget
from causeway.sdk import AgentRun, RunStatus, StepOutcome, WorkflowRunner
from guard_kit import CLERK, LEAD, REFUND, SECOND_LEAD
from test_guard_run import workflow
from test_people import two_leads
from test_repeats import Client


@pytest.mark.parametrize("minutes", [1, 9, 10, 11, 14, 45])
@pytest.mark.parametrize("route", ["guard", "act", "tool", "dispatch"])
def test_wait(desk, minutes, route):
    if route == "dispatch":
        run = desk.run()
        first = dispatch(run, "refund_deposit", REFUND, "one")
        action = first["action_id"]
        approval = desk.queue()[0].approval_id
    else:
        run, pause = desk.waiting()
        action, approval = pause.action_id, pause.approval_id
    desk.wait(minutes=minutes)
    desk.vote(approval, signed_in=desk.now)
    if route == "guard":
        paid = desk.guard.resume(action, run_id=run.run_id, caller=run.delegation)
        assert paid.action_id == action and paid.verified
    elif route == "act":
        assert run.act("refund_deposit", REFUND, key="k-1").action_id == action
    else:
        result = (resume(run, action) if route == "tool"
                  else dispatch(run, "refund_deposit", REFUND, "one"))
        assert result["status"] == "done" and result["action_id"] == action
    assert desk.library.did("refund_deposit") == 1


def test_controllers(store):
    desk = two_leads(store)
    run, pause = desk.waiting()
    desk.vote(pause.approval_id, LEAD)
    desk.wait(minutes=10)
    with pytest.raises(ContractViolation, match="sign in again"):
        desk.vote(pause.approval_id, SECOND_LEAD)
    desk.vote(pause.approval_id, SECOND_LEAD, signed_in=desk.now)
    assert desk.resume(pause).verified
    assert desk.library.grants[-1].approvers == (LEAD.id, SECOND_LEAD.id)
    assert run.principal.authenticated_at == CLERK.authenticated_at


def test_kept(desk):
    run, pause = desk.approved()
    kept = run.delegation
    copy = AgentRun(platform=desk.platform, delegation=kept, budget=BudgetLedger(RunBudget()))
    desk.wait(minutes=10)
    for caller in (kept, copy.delegation, desk.store.action(pause.action_id).delegation):
        with pytest.raises(PolicyDenied):
            desk.guard.resume(pause.action_id, run_id=run.run_id, caller=caller)
    assert resume(copy, pause.action_id)["status"] == "refused"
    assert desk.broker.minted == 0
    assert desk.status(pause.action_id) is ActionStatus.WAITING
    assert not desk.library.landed


def test_helper(desk):
    run = desk.run()
    child = run.spawn(capabilities=frozenset({"refund_deposit"}))
    narrow = run.spawn(capabilities=child.delegation.body.capabilities,
                       constraints=Constraints(max_amount=10))
    short = child.spawn(capabilities=child.delegation.body.capabilities,
                        lifetime=timedelta(minutes=3))
    _, pause = desk.approved(run=child)
    desk.wait(minutes=14)
    for other in (narrow, short):
        assert resume(other, pause.action_id)["status"] == "refused"
        assert not desk.library.landed
    assert resume(child, pause.action_id)["status"] == "done"


def test_rights(desk):
    run, pause = desk.approved()
    desk.wait(minutes=11)
    lesser = desk.run(replace(CLERK, authenticated_at=desk.now, roles=frozenset()),
                      run_id=run.run_id)
    desk.wait(minutes=10)
    assert resume(lesser, pause.action_id)["status"] == "refused"
    assert not desk.library.landed
    assert desk.status(pause.action_id) is ActionStatus.WAITING


def test_workflow(desk):
    def refund(run, state):
        run.act("refund_deposit", REFUND, part="one")
        return StepOutcome.finish()

    run = desk.run()
    runner = WorkflowRunner(workflow(refund, "refund_deposit"))
    wait = runner.start(run, initial={"case": "A"})
    desk.wait(minutes=14)
    desk.vote(wait.pending_approval_id, signed_in=desk.now)
    assert runner.resume(run).status is RunStatus.COMPLETED
    assert desk.library.did("refund_deposit") == 1


@pytest.mark.parametrize("minutes", [14, 15, 16])
def test_session(desk, minutes):
    client = Client(desk, lifetime=timedelta(minutes=15))
    action = client.call("refund_deposit", REFUND)["action_id"]
    desk.wait(minutes=minutes)
    desk.vote(desk.queue()[0].approval_id, signed_in=desk.now)
    reply = client.call("refund_deposit", REFUND)
    if minutes >= 15:
        assert reply["status"] == "refused" and "sign in again" in reply["next"].lower()
        assert reply["action_id"] == action and not desk.library.landed
        client = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
        reply = client.call("refund_deposit", REFUND)
    assert reply["status"] == "done" and reply["action_id"] == action
    assert desk.library.did("refund_deposit") == 1


@pytest.mark.parametrize("minutes", [239, 240, 241])
def test_deadlines(desk, minutes):
    run = desk.run(until=desk.now + timedelta(hours=5))
    _, pause = desk.waiting(run=run)
    desk.wait(minutes=239)
    desk.vote(pause.approval_id, signed_in=desk.now)
    desk.wait(minutes=minutes - 239)
    if minutes < 240:
        assert desk.resume(pause).verified
    else:
        assert desk.refused(lambda: desk.resume(pause)) == "approval_expired"


def test_undated(desk):
    run = desk.run(replace(CLERK, authenticated_at=None))
    _, pause = desk.waiting(run=run)
    desk.wait(hours=2)
    desk.vote(pause.approval_id, signed_in=desk.now)
    assert desk.resume(pause).verified


def test_start(desk):
    run = desk.run(until=desk.now + timedelta(minutes=12))
    _, pause = desk.approved(run=run)
    desk.wait(minutes=11)
    desk.broker.when_asked = lambda: desk.wait(minutes=1)
    answer = resume(run, pause.action_id)
    assert answer["status"] == "refused" and "sign in again" in answer["next"].lower()
    assert desk.status(pause.action_id) is ActionStatus.WAITING
    assert not desk.library.landed
    again = desk.run(replace(CLERK, authenticated_at=desk.now), run_id=run.run_id)
    assert resume(again, pause.action_id)["status"] == "done"


def test_closed(desk):
    run, pause = desk.approved()
    desk.wait(minutes=14)
    run.end()
    answer = resume(run, pause.action_id)
    assert answer["status"] == "refused" and "run has ended" in answer["next"].lower()
    assert not desk.library.landed


def test_only_the_request(desk):
    run = desk.run()
    first = dispatch(run, "refund_deposit", REFUND, "one")
    desk.vote(desk.queue()[0].approval_id)
    desk.wait(minutes=11)
    with pytest.raises(PolicyDenied):
        run.act("refund_deposit", REFUND)
    assert dispatch(run, "refund_deposit", REFUND, "other")["status"] == "refused"
    assert len(desk.store.actions()) == 1 and not desk.library.landed
    assert dispatch(run, "refund_deposit", REFUND, "one")["action_id"] == first["action_id"]
    assert desk.library.did("refund_deposit") == 1


def test_no_new_authority(desk):
    from causeway.errors import AuthorityError
    from guard_kit import LEND

    run, pause = desk.approved(run=desk.run(replace(CLERK, authenticated_at=None)))
    desk.wait(minutes=14)
    caller = run.delegation
    copy = AgentRun(desk.platform, caller, run.budget)
    with pytest.raises(AuthorityError):
        copy.act("lend_tool", LEND, key="new")
    assert desk.guard.resume(pause.action_id, run_id=run.run_id, caller=caller).verified
    desk.wait(hours=1)
    with pytest.raises(AuthorityError):
        AgentRun(desk.platform, run.delegation, run.budget).act("lend_tool", LEND, key="again")
    assert not desk.library.did("lend_tool")


@pytest.mark.parametrize("route", ["guard", "tool", "dispatch", "pipe"])
def test_crossing(desk, route):
    run = desk.run()
    client = Client(desk)
    if route == "dispatch":
        dispatch(run, "refund_deposit", REFUND, "one")
    elif route == "pipe":
        client.call("refund_deposit", REFUND)
    else:
        _, pause = desk.waiting(run=run)
    desk.vote(desk.queue()[0].approval_id)
    desk.wait(minutes=9, seconds=59)
    desk.broker.when_asked = lambda: desk.wait(seconds=1)
    if route == "guard":
        assert desk.resume(pause).verified
    elif route == "tool":
        assert resume(run, pause.action_id)["status"] == "done"
    elif route == "pipe":
        assert client.call("refund_deposit", REFUND)["status"] == "done"
    else:
        assert dispatch(run, "refund_deposit", REFUND, "one")["status"] == "done"
    assert desk.library.did("refund_deposit") == 1


def test_other_worker_closed(desk):
    first, second = Client(desk), Client(desk)
    first.call("refund_deposit", REFUND)
    first.server.close()
    for minutes in (3, 8):
        desk.wait(minutes=minutes)
        answer = second.call("refund_deposit", REFUND)
        assert answer["status"] == "refused" and "run has ended" in answer["next"].lower()


def test_dispatch_expiry(desk):
    run = desk.run(until=desk.now + timedelta(minutes=2))
    first = dispatch(run, "refund_deposit", REFUND, "one")
    desk.vote(desk.queue()[0].approval_id)
    desk.wait(minutes=3)
    answer = dispatch(run, "refund_deposit", REFUND, "one")
    assert "sign in again" in answer["next"].lower()
    assert desk.status(first["action_id"]) is ActionStatus.WAITING
    assert answer.get("action_id") == first["action_id"]
    other = dispatch(run, "refund_deposit", REFUND, "other")
    assert "still waits" not in other["next"]
    desk.wait(hours=4)
    late = dispatch(run, "refund_deposit", REFUND, "one")
    assert "still waits" not in late["next"] and not desk.library.landed


def test_dispatch_duplicate(desk):
    run = desk.run()
    first = dispatch(run, "refund_deposit", REFUND, "one")
    desk.wait(minutes=14)
    desk.vote(desk.queue()[0].approval_id, signed_in=desk.now)
    assert dispatch(run, "refund_deposit", REFUND, "one")["status"] == "done"
    again = dispatch(run, "refund_deposit", REFUND, "one")
    assert again["code"] == "duplicate" and again["action_id"] == first["action_id"]
    assert not again["output"] and desk.library.did("refund_deposit") == 1


@pytest.mark.parametrize("minutes", [14, 15, 16])
def test_workflow_deadline(desk, minutes):
    from test_guard_run import rejoined

    def refund(run, state):
        run.act("refund_deposit", REFUND, part="one")
        return StepOutcome.finish()

    run = desk.run(until=desk.now + timedelta(minutes=15))
    runner = WorkflowRunner(workflow(refund, "refund_deposit"))
    wait = runner.start(run, initial={"case": "A"})
    desk.wait(minutes=minutes)
    desk.vote(wait.pending_approval_id, signed_in=desk.now)
    if minutes >= 15:
        with pytest.raises(PolicyDenied, match="still waits: sign in again, then resume"):
            runner.resume(run)
        assert desk.status(wait.pending_action_id) is ActionStatus.WAITING
        run = rejoined(desk, run, replace(CLERK, authenticated_at=desk.now))
    assert runner.resume(run).status is RunStatus.COMPLETED
    assert desk.library.did("refund_deposit") == 1


@pytest.mark.parametrize("minutes", [1, 9, 10, 11, 14, 45, 60, 61])
def test_reopen(tmp_path, minutes):
    from causeway.stores import SqliteStore
    from guard_kit import NOW, Desk

    path = tmp_path / "desk.db"
    with SqliteStore(path) as store:
        before = Desk(store)
        action = Client(before).call("refund_deposit", REFUND, "one")["action_id"]
    with SqliteStore(path) as store:
        after = Desk(store, before.library, now=NOW + timedelta(minutes=minutes))
        after.vote(after.queue()[0].approval_id, signed_in=after.now)
        client = Client(after)
        if minutes >= 60:
            late = client.call("refund_deposit", REFUND, "one")
            assert "sign in again" in late["next"].lower() and not after.library.landed
            client = Client(after, principal=replace(CLERK, authenticated_at=after.now))
        paid = client.call("refund_deposit", REFUND, "one")
        assert paid["status"] == "done" and paid["action_id"] == action
        assert after.library.did("refund_deposit") == 1
        store.verify()


@pytest.mark.parametrize("lost", [False, True])
def test_recorded(desk, lost):
    from guard_kit import raising

    run = desk.run(until=desk.now + timedelta(minutes=15))
    _, pause = desk.approved(run=run)
    if lost:
        desk.library.after = raising(TimeoutError())
    first = resume(run, pause.action_id)
    assert first["status"] == ("unknown" if lost else "done")
    desk.wait(minutes=16)
    late = resume(run, pause.action_id)
    assert late["status"] == first["status"] and not late.get("output")
    assert "still waits" not in late.get("next", "")
    assert desk.library.did("refund_deposit") == 1


@pytest.mark.parametrize("route", ["rejoin", "dispatch", "helper"])
def test_without_pending(desk, route):
    from test_guard_run import rejoined

    run = desk.run()
    if route == "dispatch":
        action = dispatch(run, "refund_deposit", REFUND, "first")["action_id"]
        desk.vote(desk.queue()[0].approval_id)
    elif route == "helper":
        child = run.spawn(capabilities=frozenset({"refund_deposit"}))
        _, pause = desk.approved(run=child)
        action = pause.action_id
    else:
        run.keep_budget()
        _, pause = desk.approved(run=run)
        action = pause.action_id
        run = rejoined(desk, run)
    assert run.pending is None
    desk.wait(minutes=11)
    assert desk.guard.resume(action, run_id=run.run_id, caller=run.delegation).verified
    assert desk.library.did("refund_deposit") == 1
