"""Costs survive a lost worker. They do not count a wait twice."""

from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.contracts.identity import DataClass
from causeway.errors import BudgetExhausted, ConfigurationError, ContractViolation, PolicyDenied
from causeway.runtime import BudgetLedger, RunBudget
from causeway.sdk import RunStatus, StepOutcome, WorkflowRunner
from causeway.stores import SqliteStore
from guard_kit import CLERK, READ
from test_guard_run import workflow
from test_retrieval_gateway import chunk
from test_true_numbers import seconds as seconds


@pytest.mark.parametrize("form", ["counter", "seconds"])
def test_old_budget(store, form):
    ledger = BudgetLedger(RunBudget())
    ledger._bind(store, "one")
    whole = ledger.snapshot()
    old = dict(whole)
    if form == "counter":
        old = {"tool_calls": 1, "max_tool_calls": 2}
    else:
        del old["active_us"]
    with pytest.raises(ContractViolation) as error:
        ledger.restore(old)
    assert str(error.value) == "budget: incomplete account: restore a current budget snapshot"
    assert ledger.snapshot() == whole


def test_restart(tmp_path, seconds):
    path = tmp_path / "charges"
    with SqliteStore(path) as store:
        before = BudgetLedger(RunBudget())
        before._bind(store, "one")
        before.resume()
        seconds[0] += 3
        saved = before.snapshot()
    seconds[0] += 2
    with SqliteStore(path) as store:
        after = BudgetLedger(RunBudget())
        after._bind(store, "one")
        after.restore(saved)
        assert after.active == timedelta(seconds=3)
        seconds[0] += 500
        after.restore(saved)
        assert after.active == timedelta(seconds=3)
        after.resume()
        seconds[0] += 1
        after.pause()
        assert after.active == timedelta(seconds=4)


@pytest.mark.parametrize("amount", [-1, 0.5, True])
def test_bad_count(amount):
    with pytest.raises(ConfigurationError, match="max_tool_calls"):
        RunBudget(max_tool_calls=amount)


def test_negative():
    ledger = BudgetLedger(RunBudget())
    with pytest.raises(ConfigurationError, match="chunks"):
        ledger.charge_retrieval(-1)


def test_last_step(desk, seconds):
    def finish(run, data):
        seconds[0] += 2
        return StepOutcome.finish()

    run = desk.run(budget=RunBudget(max_active_time=timedelta(seconds=1)))
    state = WorkflowRunner(workflow(finish)).start(run)
    assert state.status is RunStatus.FAILED


def test_time(desk, seconds):
    run = desk.run(budget=RunBudget(max_active_time=timedelta(seconds=1)))
    run.budget.resume()
    seconds[0] += 2
    for call in (lambda: run.record("app.note"), lambda: run.remember("x", "word"),
                 lambda: run.recall("x"), lambda: run.act("read_member", READ),
                 lambda: run.budget.charge_retrieval(1), run.budget.charge_subagent,
                 run.budget.check_in):
        with pytest.raises(BudgetExhausted):
            call()


def test_remember_entry(desk, seconds, monkeypatch):
    # The outer timer must stop even the first switch read, before memory.write.
    run = desk.run(budget=RunBudget(max_active_time=timedelta(seconds=1)))
    run.budget.resume()
    seconds[0] += 2
    checked = []
    monkeypatch.setattr(type(run), "_check_switches", lambda self, name: checked.append(name))
    with pytest.raises(BudgetExhausted):
        run.remember("x", "word")
    assert not checked


def test_undeclared(desk):
    run = desk.run()
    with run.limited_to(frozenset()), pytest.raises(PolicyDenied):
        run.act("read_member", READ)
    assert desk.store.load_run(run.run_id + "/tools")["tool_calls"] == 1


def test_honest(desk):
    run = desk.run()
    run.budget.charge_retrieval(0)
    assert run.act("read_member", READ).output


def test_large_search(desk):
    from causeway.evidence import events

    size = events.MAX_OPEN_ITEMS + 1
    for index in range(size):
        desk.platform.retrieval.ingest(chunk(
            str(index), tenant=CLERK.tenant, classification=DataClass.PUBLIC,
        ))
    run = desk.run(budget=RunBudget(max_retrieved_chunks=size))
    assert len(run.retrieve("asthma", limit=size).chunks) == size
    assert sum(e.payload["returned"] for e in desk.events(events.RETRIEVAL_PERFORMED)) == size
    assert run.budget.retrieved_chunks == size


def test_atomic_open(monkeypatch):
    from causeway.gateway.model_budget import ModelBudgets
    from causeway.sdk.app import Daily
    from causeway.stores import MemoryStore
    from store_helpers import NOW

    with MemoryStore() as store:
        budgets = ModelBudgets(store, Daily(runs=1), lambda: NOW)
        put = store._put_run

        def stop(db, key, text):
            put(db, key, text)
            if key.endswith("/models"):
                raise RuntimeError("stop")

        monkeypatch.setattr(store, "_put_run", stop)
        terms = dict(tenant="one", principal_id="user", max_calls=1, max_tokens=1)
        with pytest.raises(RuntimeError, match="stop"):
            budgets.open("failed", **terms)
        monkeypatch.setattr(store, "_put_run", put)
        budgets.open("honest", **terms)
        assert budgets.use("failed") is None


def test_live_clock(store, seconds):
    first, second = (BudgetLedger(RunBudget(max_active_time=timedelta(seconds=2))) for _ in "ab")
    for ledger in (first, second):
        ledger._bind(store, "shared")
    first.resume()
    checkpoint = first.snapshot()
    seconds[0] += 1
    second.restore(checkpoint)
    seconds[0] += 4
    with pytest.raises(BudgetExhausted):
        first.check_time()


def test_unfinished(desk, seconds):
    run = desk.run(budget=RunBudget(max_active_time=timedelta(seconds=2)))
    run.budget._sync(opening="interrupted")
    seconds[0] += 5
    other = desk.run(run_id=run.run_id)
    assert other.act("read_member", READ).output
    assert desk.store.load_run(run.run_id + "/tools")["active_us"] == 0


def test_reused_id(desk, monkeypatch):
    from causeway.errors import ContractViolation
    from causeway.gateway import model_gateway
    from test_core_start import ask

    run = desk.run()
    identity = model_gateway.new_id("call")
    monkeypatch.setattr(model_gateway, "new_id", lambda _: identity)
    ask(run)
    paid = run.model_use
    with pytest.raises(ContractViolation, match="reused id"):
        ask(run)
    assert run.model_use == paid
    assert len(desk.events("model.called")) == 1


def test_late_time(desk, seconds):
    from test_repeats import REFUND, Client, approve_all

    first = Client(desk)
    asked = first.call("refund_deposit", REFUND, "late")
    assert asked["status"] == "needs_approval"
    seconds[0] += 7200
    desk.wait(hours=2)
    approve_all(desk, signed_in=desk.now)
    last = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    assert last.server.run_id == first.server.run_id

    def spend():
        seconds[0] += 3

    desk.library.after = spend
    assert last.call("refund_deposit", REFUND, "late")["status"] == "done"
    assert desk.store.load_run(first.server.run_id + "/tools")["active_us"] == 3_000_000
