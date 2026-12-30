"""An instant belongs to its vote, its worker and its saved step."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from functools import partial
from zoneinfo import ZoneInfo

import pytest

from causeway.adapters import dispatch, resume
from causeway.errors import ApprovalRequired, ConfigurationError, PolicyDenied, ReplayDetected
from causeway.sdk import Case, Platform, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.stores import SqliteStore
from guard_kit import (
    AUDITOR,
    CLERK,
    LEAD,
    NOW,
    READ,
    REFUND,
    SECOND_LEAD,
    WORKLOAD,
    Desk,
    fields_only,
)
from test_code_digest import app, identify
from test_core_start import ask
from test_true_numbers import seconds as seconds


def two(desk, minutes):
    def change(cap):
        return replace(cap, approval=replace(cap.approval, quorum=2))

    d = Desk(desk.store, change=fields_only("refund_deposit", change))
    run = d.run()
    waiting = dispatch(run, "refund_deposit", REFUND, "order-é")
    key = d.queue()[0].approval_id
    d.vote(key)
    d.wait(minutes=minutes)
    d.vote(key, SECOND_LEAD, signed_in=d.now)
    return d, run, key, waiting["action_id"]


def test_disjoint(desk):
    d, run, key, action = two(desk, 31)
    d.wait(minutes=-2)
    count = d.platform.approvals.tally(key, reader=AUDITOR, now=d.now)
    assert count.deciders == (LEAD.id,)
    assert resume(run, action)["status"] == "needs_approval"
    assert not d.library.landed


def test_overlap(desk):
    d, run, _key, action = two(desk, 1)
    assert resume(run, action)["status"] == "done"
    assert d.library.did("refund_deposit") == 1


def test_start_before_vote(desk):
    run, wait = desk.waiting()
    desk.wait(seconds=2)
    desk.vote(wait.approval_id)
    desk.broker.when_asked = lambda: desk.wait(seconds=-1)
    with pytest.raises(ApprovalRequired):
        run.act("refund_deposit", REFUND, key="k-1")
    assert not desk.library.landed
    with pytest.raises(ReplayDetected):
        desk.vote(wait.approval_id)


@dataclass
class Clock:
    at: datetime = NOW

    def __call__(self):
        return self.at


@pytest.mark.parametrize("slow_first", [False, True])
@pytest.mark.parametrize("model", [False, True])
def test_clocks(desk, slow_first, model):
    slow, fast = Clock(), Clock()
    for clock in ((slow, fast) if slow_first else (fast, slow)):
        worker = Platform.build(desk.platform.spec, clock=clock, store=desk.store,
                                signer=desk.platform.signer)
        if clock is slow:
            reader = worker

    run = reader.begin(principal=CLERK, workload=WORKLOAD, purpose="lending", subject="M-1001",
                       capabilities=frozenset({"read_member"}))
    read = partial(ask, run) if model else partial(run.act, "read_member", READ)
    read()
    fast.at = run.delegation.body.expires_at
    with pytest.raises(PolicyDenied):
        read()
    assert run.model_use.calls == 1 if model else len(desk.events("tool.action_started")) == 1


def test_reopen(tmp_path, seconds):
    path = tmp_path / "loan"
    with SqliteStore(path) as s:
        run = Desk(s).run()
        run.keep_budget()
        run.budget.resume()
        seconds[0] += 3
        run.budget.check_time()
    seconds[0] += 3600
    with SqliteStore(path) as s:
        d = Desk(s)
        again = d.platform.rejoin(run.run_id, principal=CLERK, workload=WORKLOAD)
        account = s.load_run(run.run_id + "/tools")
        assert not account["clocks"]
        assert account["active_us"] == 3_000_000
        assert again.act("read_member", READ).output


def test_end(desk, seconds):
    run = desk.run()
    peer = desk.run(run_id=run.run_id)
    run.budget.resume()
    seconds[0] += 3
    run.budget.check_time()
    seconds[0] += 500
    peer.end()
    account = desk.store.load_run(run.run_id + "/tools")
    assert not account["clocks"]
    assert account["active_us"] == 3_000_000


def test_peer(desk, seconds):
    run = desk.run()
    run.budget.resume()
    seconds[0] += 2
    desk.run(run_id=run.run_id)
    if desk.store.durable:
        with SqliteStore(desk.store.path) as other:
            Desk(other).run(run_id=run.run_id)
    seconds[0] += 1
    run.budget.pause()
    assert desk.store.load_run(run.run_id + "/tools")["active_us"] == 3_000_000


def refund(run, data, *, deadline):
    run.act("refund_deposit", REFUND, part="pay")
    return StepOutcome.finish()


def plan(deadline):
    work = Step("pay", partial(refund, deadline=deadline),
                capabilities=frozenset({"refund_deposit"}), terminal=True)
    return WorkflowRunner(Workflow("desk", "1", "pay", (work,), case=Case("desk", "case", "@")))


class Bound(datetime):
    pass


@pytest.mark.parametrize("when", [NOW, Bound.fromtimestamp(NOW.timestamp(), tz=NOW.tzinfo)])
def test_deadline(desk, when):
    run = desk.run()
    first = plan(when)
    state = first.start(run, initial={"case": "A"})
    desk.vote(state.pending_approval_id)
    with pytest.raises(ConfigurationError, match="workflow: graph changed"):
        plan(when + timedelta(seconds=1)).resume(run)
    assert not desk.library.landed


def test_same_deadline(desk):
    run = desk.run()
    state = plan(NOW).start(run, initial={"case": "A"})
    desk.vote(state.pending_approval_id)
    assert plan(NOW).resume(run).status == "completed"
    assert desk.library.did("refund_deposit") == 1


def test_build_deadline():
    spec = app()
    cap, = spec.capabilities

    def build(at):
        def handler(intent, grant):
            if at > NOW:
                return cap.handler(intent, grant)
            raise TimeoutError

        return identify(replace(spec, capabilities=(replace(cap, handler=handler),))).all

    assert build(NOW) == build(NOW)
    assert build(NOW) != build(NOW.replace(fold=1))
    assert build(NOW) != build(NOW + timedelta(microseconds=1))


def test_zone_rules():
    winter = NOW.replace(month=2).astimezone(ZoneInfo("America/New_York"))
    other = winter.astimezone(ZoneInfo("America/Lima"))
    fixed = winter.astimezone(timezone(timedelta(hours=-5)))
    assert winter.isoformat() == other.isoformat() == fixed.isoformat()
    assert winter + timedelta(days=90) != other + timedelta(days=90)
    assert len({plan(at).workflow.fingerprint() for at in (winter, other, fixed)}) == 3


def test_late_answer(desk, seconds):
    run = desk.run()
    peer = desk.run(run_id=run.run_id)

    def late():
        seconds[0] += 2
        run.budget.check_time()
        peer.end()
        seconds[0] += 10

    desk.judge.when_asked = late
    ask(run)
    account = desk.store.load_run(run.run_id + "/tools")
    assert account["active_us"] == 2_000_000
    assert not account["clocks"]
