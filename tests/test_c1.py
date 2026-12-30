"""Regression cases from an earlier review."""

from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from causeway.contracts.risk import RiskTier
from causeway.errors import (
    BudgetExhausted,
    ContractViolation,
    CredentialUnavailable,
    LimitReached,
    PolicyDenied,
)
from causeway.gateway.model_gateway import ModelReply, ModelUnavailable
from causeway.registry.models import ModelRefused
from causeway.runtime import RunBudget
from causeway.sdk.app import Daily
from guard_kit import AUDITOR
from store_helpers import checkpoint as run_checkpoint
from test_true_numbers import QUESTION, SAY, Writer, begin, library, of
from test_true_numbers import seconds as seconds


def test_measured():
    with library() as platform:
        run = begin(platform)
        run.complete("writer", Writer(5, 3), SAY)
        run.end()
        assert run.model_use.tokens == 8
        assert not run.model_use.open_calls


def test_late():
    with library() as platform:
        run = begin(platform)
        client = Writer(5, 3)
        client.before = run.end
        run.complete("writer", client, SAY)
        assert run.model_use.tokens == 1000
        assert run.model_use.unmeasured_calls == 1 and not run.model_use.open_calls
        assert of(platform, "model.refused")[0]["lost"]
        assert of(platform, "run.finished")[0]["open_model_calls"] == 0
        assert of(platform, "model.answered")[0]["late"]


def test_daily():
    with library(daily=Daily(model_tokens=20)) as platform:
        run = begin(platform)
        for _ in range(3):
            with pytest.raises(LimitReached):
                run.complete("writer", Writer(), SAY)
            with pytest.raises(LimitReached):
                run.ask("news", QUESTION, risk_tier=RiskTier.R1_INTERNAL_READ)
        assert run.model_use.refused_calls == len(of(platform, "model.refused")) == 6
        assert not run.model_use.calls


def test_outage():
    with library(most=400, fallbacks=("spare",)) as platform:
        run = begin(platform, budget=RunBudget(max_model_tokens=750))
        with pytest.raises(ModelUnavailable):
            run.complete("writer", Writer(error=TimeoutError()), SAY)
        assert len(of(platform, "model.refused")) == 1
        with pytest.raises(BudgetExhausted):
            run.complete("writer", Writer(), SAY)
        assert of(platform, "model.refused")[-1]["model_id"] == "writer"
        assert len(of(platform, "model.refused")) == 2


@pytest.mark.parametrize("name", ["other", "bad\ud800"])
def test_wrong_model(name):
    class Changed:
        def complete(self, *args, **kwargs):
            return ModelReply("secret", 5, 3, served_by=name)

    with library() as platform:
        run = begin(platform)
        with pytest.raises(ModelRefused):
            run.complete("writer", Changed(), SAY)
        assert run.model_use.tokens == 1000
        event = platform.store.events(run_id=run.run_id)[-1]
        detail = platform._store.protected(event.protected_ref, reader=AUDITOR, reason="check")
        assert detail["served_by"] == (name if name == "other" else None)
        assert (detail.get("input_tokens"), detail.get("output_tokens")) == (5, 3)
        assert "secret" not in str(detail)


@pytest.mark.parametrize("daily", [True, False])
def test_fallback_race(daily):
    with library(most=10, daily=Daily(model_tokens=20 if daily else 100),
                 fallbacks=("spare",)) as platform:
        run = begin(platform, budget=RunBudget(max_model_tokens=20))
        peer = begin(platform) if daily else begin(platform, run_id=run.run_id)
        budgets = platform.models._budgets
        reserve = budgets.reserve

        def race(*args, **kwargs):
            if kwargs["refused"].payload["model_id"] == "spare":
                budgets.reserve = reserve
                peer.complete("writer", Writer(8, 2), SAY)
            return reserve(*args, **kwargs)

        budgets.reserve = race
        with pytest.raises(ModelUnavailable):
            run.complete("writer", Writer(error=TimeoutError()), SAY)
        assert len(of(platform, "model.refused")) == 1
        assert not run.model_use.refusal_noted


def test_client_step():
    from functools import partial

    from test_code_digest import OtherClient, PayClient
    from test_guard_run import workflow

    def use(client, run, data):
        return client.pay()

    a, b, other = (workflow(partial(use, c)).fingerprint()
                   for c in (PayClient(), PayClient(), OtherClient()))
    assert a == b != other


def test_blocked(desk):
    from causeway.errors import OutcomeUnknown
    from causeway.sdk import StepOutcome, WorkflowRunner
    from guard_kit import LEND, raising
    from test_guard_run import rejoined, workflow

    def loan(run, data):
        with suppress(OutcomeUnknown):
            run.act("lend_tool", LEND, part=data["key"])
        return StepOutcome.finish(key="next", count=data["count"] + 1)

    run = desk.run()
    runner = WorkflowRunner(workflow(loan, "lend_tool"))
    initial = {"case": "A", "count": 0, "key": "first"}
    desk.library.after = raising(TimeoutError())
    blocked = runner.start(run, initial=initial)
    assert blocked.status == "blocked" and blocked.data == initial
    desk.library.after = lambda: None
    assert desk.guard.reconcile(blocked.pending_action_id).verified
    final = runner.resume(rejoined(desk, run))
    assert final.status == "completed" and final.data == {"case": "A", "count": 1, "key": "next"}
    assert desk.library.did("lend_tool") == 1


def test_finish(desk):
    from causeway.sdk import StepOutcome, WorkflowRunner
    from test_guard_run import workflow

    def finish(run, data):
        run.record("app.note")
        return StepOutcome.finish(total=1)

    final = WorkflowRunner(workflow(finish)).start(desk.run())
    assert final.status == "completed" and final.data == {"total": 1}


def test_terminal():
    from causeway.errors import ConfigurationError
    from causeway.sdk import Step

    with pytest.raises(ConfigurationError, match=r"step.terminal: invalid switch: expected"):
        Step("review", lambda *_: None, edges={"send"}, terminal="false")


def test_bad_text(desk):
    from causeway.sdk import WorkflowRunner
    from test_guard_run import workflow

    def broken(*args):
        raise ValueError("bad input " + chr(0xd800))

    state = WorkflowRunner(workflow(broken)).start(desk.run(), initial={"case": "A"})
    assert state.status == "failed" and state.error == "step_error"
    assert len(desk.events("run.failed")) == 1


def test_pause(desk, seconds):
    from causeway.sdk import WorkflowRunner
    from guard_kit import REFUND
    from test_guard_run import workflow

    def ask(run, data):
        run.act("refund_deposit", REFUND, part="pay")

    create = desk.store.create_action

    def slow(*args, **kwargs):
        seconds[0] += 7
        return create(*args, **kwargs)

    desk.store.create_action = slow
    state = WorkflowRunner(workflow(ask, "refund_deposit")).start(desk.run(), initial={"case": "A"})
    event, = desk.events("run.paused")
    assert event.payload["active_seconds"] == state.budget["active_seconds"] == 7


def test_statement(store):
    from test_speech import FIXED, office

    desk = office(FIXED, store=store)
    run = desk.run(capabilities=frozenset({"say.hours"}), budget=RunBudget(max_tool_calls=0))
    with pytest.raises(BudgetExhausted):
        run.say("absent")
    assert run.budget.tool_calls == 1


def test_known_statement(store):
    from test_speech import FIXED, office

    desk = office(FIXED, store=store)
    run = desk.run(capabilities=frozenset({"say.hours"}), budget=RunBudget(max_tool_calls=1))
    assert run.say("hours")
    assert run.budget.tool_calls == 1


def test_false_end(store):
    from causeway.contracts.evidence import EventDomain
    from store_helpers import draft, events

    run_checkpoint(store, "r", {}, "run.finished")
    with pytest.raises(ContractViolation, match=r"run.failed: missing checkpoint: use swap_run"):
        store.append(draft(events.RUN_FAILED, "r", domain=EventDomain.AGENT,
                           payload={"status": "failed"}))


WEST = ZoneInfo("America/Los_Angeles")
SECOND = timedelta(seconds=1)


@pytest.mark.parametrize("way", ["act", "again", "adapter", "session"])
def test_slow_broker(desk, seconds, way):
    from causeway.adapters.tools import resume
    from guard_kit import CLERK, LEND, REFUND
    from test_repeats import Client, approve_all

    def slow():
        seconds[0] += 700

    if way == "session":
        assert Client(desk).call("refund_deposit", REFUND, "late")["status"] == "needs_approval"
        desk.wait(hours=2)
        approve_all(desk, signed_in=desk.now)
        desk.broker.when_asked = slow
        fresh = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
        assert fresh.call("refund_deposit", REFUND, "late")["status"] == "refused"
    elif way == "act":
        desk.broker.when_asked = slow
        with pytest.raises(PolicyDenied, match="limit"):
            desk.run().act("lend_tool", LEND, key="one")
    else:
        run, pause = desk.approved()
        desk.broker.when_asked = slow
        if way == "adapter":
            assert resume(run, pause.action_id)["status"] == "refused"
        else:
            with pytest.raises(PolicyDenied, match="limit"):
                run.act("refund_deposit", REFUND, key="k-1")
    assert not desk.library.landed and not desk.events("tool.action_started")


def test_timely_broker(desk, seconds):
    from guard_kit import LEND

    def slow():
        seconds[0] += 500

    desk.broker.when_asked = slow
    run = desk.run()
    assert run.act("lend_tool", LEND, key="one").verified
    assert run.budget.snapshot()["active_seconds"] == 500


def test_late_lock(desk, seconds, monkeypatch):
    """The store looks again under its own lock."""
    from guard_kit import LEND

    begin = desk.store.begin_action

    def wait(*args, **kwargs):
        seconds[0] += 700
        return begin(*args, **kwargs)

    monkeypatch.setattr(desk.store, "begin_action", wait)
    with pytest.raises(PolicyDenied, match="limit"):
        desk.run().act("lend_tool", LEND, key="one")
    assert not desk.library.landed


def test_last_scan(desk, seconds, monkeypatch):
    from causeway.sdk import StepOutcome, WorkflowRunner
    from causeway.stores import codec
    from test_guard_run import workflow

    # The last work before pausing the clock is now the snapshot of the step's answer.
    outcome = StepOutcome.finish(result="done")
    encode = codec.dumps

    def slow(value):
        if value is outcome.data:
            seconds[0] += 3
        return encode(value)

    monkeypatch.setattr(codec, "dumps", slow)
    run = desk.run(budget=RunBudget(max_active_time=2 * SECOND))
    state = WorkflowRunner(workflow(lambda *_: outcome)).start(run)
    assert (state.status, state.error) == ("failed", "budget_exhausted")
    assert not desk.events("run.finished")


@pytest.mark.parametrize("fold", [0, 1])
def test_fold(fold):
    from causeway.stores import MemoryStore
    from guard_kit import CLERK, LEND, Broker, Desk

    start = datetime(2026, 11, 1, 1, 55, tzinfo=WEST, fold=fold)
    with MemoryStore(clock=lambda: start) as store:
        broker = Broker(lifetime=timedelta(minutes=10))
        desk = Desk(store, now=start, broker=broker)
        run = desk.run(replace(CLERK, authenticated_at=start))
        assert run.act("lend_tool", LEND, key="loan").verified
        grant, = desk.library.grants
        assert grant.expires_at.astimezone(UTC) - start.astimezone(UTC) == timedelta(minutes=10)
        assert grant.expires_at == broker.mint(
            intent=store.actions()[0].intent, capability=desk.platform.registry.get("lend_tool"),
            fields=None, audience="a:b:c", now=start,
        ).expires_at


@pytest.mark.parametrize("zone", [UTC, WEST])
@pytest.mark.parametrize("late", [9, 16])
def test_expired_across_fold(zone, late):
    from causeway.stores import MemoryStore
    from guard_kit import LEND, Broker, Desk

    start = datetime(2026, 11, 1, 8, 59, 45, tzinfo=UTC)
    with MemoryStore() as store:
        broker = Broker(lifetime=10 * SECOND)
        desk = Desk(store, now=start.astimezone(zone), broker=broker)

        def delay():
            desk.now = (start + late * SECOND).astimezone(zone)

        broker.when_asked = delay
        run = desk.run()
        if late < 10:
            assert run.act("lend_tool", LEND, key="loan").verified
        else:
            with pytest.raises((PolicyDenied, CredentialUnavailable)):
                run.act("lend_tool", LEND, key="loan")
        assert len(desk.library.landed) == (late < 10)


@pytest.mark.parametrize("zone", [UTC, WEST])
@pytest.mark.parametrize("minutes, effects", [(20, 1), (40, 0)])
def test_approval_across_fold(zone, minutes, effects):
    """A declared half-hour window lasts thirty minutes when the clocks go back."""
    from causeway.errors import CausewayError
    from causeway.stores import MemoryStore
    from guard_kit import AUTHORITY, REFUND, Desk, fields_only

    start = datetime(2026, 11, 1, 8, 50, tzinfo=UTC)
    short = replace(AUTHORITY, window=timedelta(minutes=30))
    change = fields_only("refund_deposit", lambda cap: replace(cap, approval=short))
    with MemoryStore() as store:
        desk = Desk(store, now=start.astimezone(zone), change=change)
        run, _ = desk.approved(signed_in=desk.now)
        desk.now = (start + timedelta(minutes=minutes)).astimezone(zone)
        with suppress(CausewayError):
            desk.run(run_id=run.run_id).act("refund_deposit", REFUND, key="k-1")
        assert desk.library.did("refund_deposit") == effects


@pytest.mark.parametrize("zone", [UTC, WEST])
@pytest.mark.parametrize("minutes", [20, 31])
def test_window_across_spring(zone, minutes):
    from causeway.stores import MemoryStore
    from guard_kit import LEND, Desk, fields_only

    first = datetime(2026, 3, 8, 9, 45, tzinfo=UTC)

    def one(cap):
        limit = replace(cap.limits[0], max_count=1, window=timedelta(minutes=30))
        return replace(cap, limits=(limit,))

    with MemoryStore() as store:
        desk = Desk(store, now=first.astimezone(zone), change=fields_only("lend_tool", one))
        assert desk.run().act("lend_tool", LEND, key="one").verified
        desk.now = (first + timedelta(minutes=minutes)).astimezone(zone)
        if minutes > 30:
            assert desk.run().act("lend_tool", LEND, key="two").verified
        else:
            with pytest.raises(PolicyDenied):
                desk.run().act("lend_tool", LEND, key="two")


@pytest.mark.parametrize("order", ["slow last", "slow first"])
def test_second_clock(store, order):
    from guard_kit import Desk
    from test_core_start import ask

    desk = Desk(store)
    slow = Desk(store, now=desk.now - 2 * SECOND)
    if order == "slow first":
        desk = Desk(store, judge=desk.judge)
    run = desk.run()
    ask(run)
    assert run.model_use.calls == 1
    desk.now = run.delegation.body.expires_at + SECOND
    slow.now = desk.now - 2 * SECOND
    with pytest.raises(PolicyDenied):
        ask(run)
    assert run.model_use.calls == 1


@pytest.mark.parametrize("change", [
    {"tool_calls": 0}, {"active_us": -1}, {"ceilings": {}}, {"tool_calls": None},
])
def test_refund(desk, change):
    from guard_kit import READ

    run = desk.run()
    run.act("read_member", READ)
    key = run.run_id + "/tools"
    was = desk.store.load_run(key)
    state = {k: v for k, v in {**was, **change}.items() if v is not None}
    with pytest.raises(ContractViolation, match="refund"):
        desk.store.swap_run(key, state, was=was)
    assert desk.store.load_run(key) == was
    tighter = desk.run(run_id=run.run_id, budget=RunBudget(
        max_tool_calls=2, max_active_time=timedelta(seconds=1, milliseconds=500)))
    assert tighter.act("read_member", READ).output
    with pytest.raises(BudgetExhausted):
        desk.run(run_id=run.run_id).act("read_member", READ)


def test_account_stays_small(desk):
    from guard_kit import READ

    run = desk.run()
    for _ in range(5):
        run.act("read_member", READ)
    state = desk.store.load_run(run.run_id + "/tools")
    assert state["tool_calls"] == 5
    assert "charges" not in state and "settled" not in state and not state["clocks"]


@pytest.mark.parametrize("workflow_run", [True, False])
def test_dead_worker(tmp_path, workflow_run):
    """A real process dies inside the handler. Four hours later the run goes on."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    script = tmp_path / "dies.py"
    script.write_text(f"""
import os, sys
from datetime import timedelta
from guard_kit import LEND, Desk, NOW, SqliteStore, ToolLibrary
from causeway.runtime import budgets
from causeway.sdk import StepOutcome, WorkflowRunner
from test_guard_run import workflow
time = [0]
class Clock(budgets.datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW + timedelta(seconds=time[0])
budgets.datetime = Clock
desk = Desk(SqliteStore({str(tmp_path / 'store.db')!r}))
def slow():
    time[0] += 3
desk.broker.when_asked = slow
desk.library.after = lambda: os._exit(9)
run = desk.run(run_id="run_01J00000000000000000000000")
def loan(run, data):
    run.act("lend_tool", LEND, part="one")
    return StepOutcome.finish()
if {workflow_run}:
    WorkflowRunner(workflow(loan, "lend_tool")).start(run, initial={{"case": "A"}})
else:
    run.act("lend_tool", LEND, key="one")
""")
    paths = os.pathsep.join([str(Path(__file__).parent), os.environ.get("PYTHONPATH", "")])
    done = subprocess.run([sys.executable, str(script)], env={**os.environ, "PYTHONPATH": paths},
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 9, done.stderr
    from causeway.runtime import BudgetLedger
    from causeway.stores import SqliteStore

    with SqliteStore(tmp_path / "store.db") as store:
        ledger = BudgetLedger(RunBudget())
        ledger._bind(store, "run_01J00000000000000000000000")
        ledger.check_time()  # hours or months later on the real clock
        # Three seconds of work were on file when it died. The wait since was not work.
        assert ledger.active == 3 * SECOND


def test_last_call(desk, seconds):
    """What a call of a step cost is on file when it returns, should nothing follow."""
    from causeway.sdk import StepOutcome, WorkflowRunner
    from guard_kit import LEND
    from test_guard_run import workflow

    def work():
        seconds[0] += 3

    def loan(run, data):
        run.act("lend_tool", LEND, part="one")
        assert desk.store.load_run(run.run_id + "/tools")["active_us"] == 3_000_000
        return StepOutcome.finish()

    desk.library.after = work
    runner = WorkflowRunner(workflow(loan, "lend_tool"))
    assert runner.start(desk.run(), initial={"case": "A"}).status == "completed"


def test_unwritable_words(desk):
    run = desk.run(capabilities=frozenset({"read_member"}))
    with pytest.raises(Exception, match="not registered"):
        run.say("bad" + chr(0xd800))
    with suppress(Exception):
        run.end(reason="stopped by é " + chr(0xd800))
    assert len(desk.events("run.finished")) == 1
    event, = desk.events("run.finished")
    said = desk.store.protected(event.protected_ref, reader=AUDITOR, reason="check")
    assert said["detail"] == "stopped by é \\ud800"


def test_note_beside_end(desk):
    """An ordinary event of a live run, and a start without a checkpoint, still go through."""
    run = desk.run()
    run.record("app.note")
    with pytest.raises(ContractViolation, match="use swap_run"):
        run._record("run.finished", {"status": "completed"})
    run.end()
    assert len(desk.events("run.finished")) == 1
