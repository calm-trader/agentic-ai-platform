"""Closing a pipe explicitly, at expiry or during a release switch."""

from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.errors import ContractViolation
from causeway.runtime.workflow import Case, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.sdk import Platform
from causeway.stores import SqliteStore
from guard_kit import CLERK, LEND, NOW, READ, REFUND, Desk
from test_repeats import Client

SHORT = timedelta(minutes=10)
PING = b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
PAY = "refund_deposit"
KEY = "return-É"


@pytest.mark.parametrize("changed", [
    {"capabilities": frozenset({PAY})}, {"resources": frozenset({"T-042"})},
])
def test_close(desk, changed):
    old = Client(desk, lifetime=SHORT)
    item = old.call(PAY, REFUND, KEY)
    desk.vote(desk.queue()[0].approval_id)
    desk.wait(minutes=11)
    trimmed = Client(desk, lifetime=SHORT, **changed)
    with pytest.raises(ContractViolation, match=r"different bounds: reopen.*end_run"):
        trimmed.server.close()
    assert desk.status(item["action_id"]) == "waiting"
    Client(desk, lifetime=SHORT).server.close()
    assert desk.status(item["action_id"]) == "stale"
    fresh = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    assert fresh.call(PAY, REFUND, KEY)["status"] == "refused"
    assert not desk.library.landed


@pytest.mark.parametrize("key", [None, KEY])
@pytest.mark.parametrize("elapsed", [2, 11])
def test_overlap(desk, key, elapsed):
    old = Client(desk, lifetime=SHORT)
    wait = old.call(PAY, REFUND, key)
    desk.vote(desk.queue()[0].approval_id)
    desk.wait(minutes=elapsed)
    new = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    assert old.call(PAY, REFUND, key)["code"] == "not_permitted"
    assert new.call(PAY, REFUND, key)["action_id"] == wait["action_id"]
    assert new.call("read_member", READ)["status"] == "done"
    late = old.call(PAY, REFUND, key)
    assert late["code"] == "duplicate" and not late["output"]
    assert new.call("read_member", READ)["status"] == "done"
    assert desk.library.did(PAY) == 1
    desk.store.verify()


def test_expiry_race(desk, monkeypatch):
    """Another worker signs in after the final check and before the write."""
    old = Client(desk, lifetime=SHORT)
    desk.wait(minutes=11)
    swap = desk.store.swap_run
    opened = []

    def renew(run_id, state, **kwargs):
        if getattr(kwargs.get("event"), "event_type", "") == "run.finished" and not opened:
            opened.append(Client(desk, principal=replace(CLERK, authenticated_at=desk.now)))
        return swap(run_id, state, **kwargs)

    monkeypatch.setattr(desk.store, "swap_run", renew)
    assert "result" in old.server.answer(PING)
    fresh, = opened
    assert fresh.call("read_member", READ)["status"] == "done"
    assert not desk.events("run.finished")


def test_rewind(desk):
    old = Client(desk, lifetime=SHORT)
    wait = old.call(PAY, REFUND, KEY)
    desk.wait(minutes=1)
    desk.vote(desk.queue()[0].approval_id, signed_in=desk.now)
    desk.wait(minutes=10)
    assert "sign in again" in old.call(PAY, REFUND, KEY)["next"].lower()
    desk.wait(minutes=-2)
    for pipe in old, Client(desk, lifetime=SHORT), Client(desk):
        assert pipe.call(PAY, REFUND, KEY).get("code") == "not_permitted"
    assert not desk.library.landed
    fresh = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    done = fresh.call(PAY, REFUND, KEY)
    assert done["action_id"] == wait["action_id"] and done["status"] == "done"
    assert desk.library.did(PAY) == 1


def test_restart(tmp_path):
    path = tmp_path / "loan.db"
    with SqliteStore(path) as store:
        desk = Desk(store)
        old = Client(desk, lifetime=SHORT)
        old.call(PAY, REFUND, KEY)
        desk.vote(desk.queue()[0].approval_id)
        desk.wait(minutes=10)
        assert "sign in again" in old.call(PAY, REFUND, KEY)["next"].lower()
    with SqliteStore(path) as store:
        desk = Desk(store, now=NOW + timedelta(minutes=9))
        assert Client(desk, lifetime=SHORT).call(PAY, REFUND, KEY)["code"] == "not_permitted"
        assert not desk.library.landed
        other = Client(desk, id="elsewhere", principal=replace(CLERK, authenticated_at=desk.now))
        assert other.call(PAY, REFUND, KEY)["status"] == "done"
        assert desk.library.did(PAY) == 1


def test_idle(tmp_path):
    path = tmp_path / "loan.db"
    with SqliteStore(path) as store:
        old = Client(Desk(store), lifetime=SHORT)
        assert old.call("read_member", READ)["status"] == "done"
        run_id = old.server.run_id
    with SqliteStore(path) as store:
        desk = Desk(store, now=NOW + SHORT)
        restarted = Client(desk, lifetime=SHORT)
        assert "result" in restarted.server.answer(PING)
        assert store.load_run(run_id)["status"] == "completed"
        store.verify()


def loan(run, data):
    run.act("lend_tool", LEND, part="loan")
    return StepOutcome.finish()


def test_switch(desk):
    run = desk.run()
    run.remember("order", "approved")

    def switch():
        Platform.build(replace(desk.platform.spec, version="2"), store=desk.store,
                       signer=desk.platform.signer, clock=desk.platform.clock)

    desk.library.after = switch
    step = Step("lend", loan, terminal=True, capabilities=frozenset({"lend_tool"}))
    flow = WorkflowRunner(Workflow("desk", "1", step.id, (step,), case=Case("desk", "case", "@")))
    assert flow.start(run, initial={"case": "A"}).status == "completed"
    assert run.end().status == "completed"
    assert desk.store.load_run(run.run_id)["status"] == "completed"
    assert desk.library.did("lend_tool") == 1
    assert sum(e.payload.get("operation") == "forget" for e in desk.events("memory.written")) == 1
    desk.store.verify()


def test_finish(desk):
    run = desk.run()
    run.act("lend_tool", LEND, key="loan")
    assert run.end().status == "completed"
    assert desk.library.did("lend_tool") == 1


def test_broker(desk):
    old = Client(desk)
    wait = old.call(PAY, REFUND, KEY)
    desk.vote(desk.queue()[0].approval_id)
    desk.wait(minutes=1)
    opened = []

    def renew():
        opened.append(Client(desk, principal=replace(CLERK, authenticated_at=desk.now)))

    desk.broker.when_asked = renew
    assert old.call(PAY, REFUND, KEY).get("code") == "not_permitted"
    assert desk.status(wait["action_id"]) == "waiting" and not desk.library.landed
    desk.broker.when_asked = lambda: None
    assert opened[0].call(PAY, REFUND, KEY)["status"] == "done"
    assert desk.library.did(PAY) == 1


def test_delay(desk):
    old = Client(desk, lifetime=SHORT)
    old.call(PAY, REFUND, KEY)
    desk.vote(desk.queue()[0].approval_id)
    desk.broker.when_asked = lambda: desk.wait(minutes=11)
    assert "sign in again" in old.call(PAY, REFUND, KEY)["next"].lower()
    desk.broker.when_asked = lambda: None
    desk.wait(minutes=-2)
    assert Client(desk).call(PAY, REFUND, KEY).get("code") == "not_permitted"
    assert not desk.library.landed


def test_ceiling(desk):
    assert Client(desk).call("read_member", READ)["status"] == "done"
    desk.wait(minutes=1)
    live = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    assert Client(desk, max_tool_calls=1).call("read_member", READ)["status"] == "refused"
    assert live.call("read_member", READ)["status"] == "done"


def test_until(desk):
    from causeway.adapters import resume

    run, wait = desk.approved(run=desk.run(until=desk.now + SHORT))
    desk.wait(minutes=11)
    assert "sign in again" in resume(run, wait.action_id)["next"].lower()
    desk.wait(minutes=-2)
    assert resume(run, wait.action_id)["code"] == "not_permitted"
    assert not desk.library.landed


def test_first_expired(desk):
    old = Client(desk)
    old.call(PAY, REFUND, KEY)
    desk.vote(desk.queue()[0].approval_id)
    desk.wait(minutes=4)
    person = replace(CLERK, authenticated_at=desk.now - timedelta(minutes=2))
    late = Client(desk, id="second", principal=person, lifetime=timedelta(minutes=1))
    assert "sign in again" in late.call(PAY, REFUND, KEY)["next"].lower()
    assert desk.store.load_run(late.server.run_id) is None
    desk.wait(seconds=-90)
    assert Client(desk, id="second", principal=person).call(PAY, REFUND, KEY)["status"] == "refused"
    assert not desk.library.landed
    new = Client(desk, id="second", principal=replace(CLERK, authenticated_at=desk.now))
    assert new.call(PAY, REFUND, KEY)["status"] == "done"
    assert desk.library.did(PAY) == 1
