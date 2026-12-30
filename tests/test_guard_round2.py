"""Recorded requests on every return to the desk. See changes/guard-round2.toml."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from functools import partial
from unittest.mock import patch

import pytest

from causeway.adapters import dispatch, mcp, resume
from causeway.authority.signer import HmacSigner
from causeway.contracts.delegation import Constraints
from causeway.contracts.identity import DataClass
from causeway.errors import (
    ApprovalRequired,
    ConfigurationError,
    ContractViolation,
    OutcomeUnknown,
    PolicyDenied,
)
from causeway.knowledge import Chunk
from causeway.runtime.budgets import RunBudget
from causeway.sdk import Platform, StepOutcome, WorkflowRunner
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import (
    AUTHORITY,
    CLERK,
    KEY,
    LEAD,
    LEND,
    NOW,
    READ,
    REFUND,
    SECOND_LEAD,
    Desk,
    ToolLibrary,
    raising,
    tool_capabilities,
)
from test_guard_run import rejoined, workflow
from test_guard_stuck import emergency
from test_people import NO, two_leads
from test_repeats import READS_WAIT, Client, approve_all
from test_speech import COUNT, READ_AND_COUNT, office


@pytest.mark.parametrize("state", ["done", "late", "unknown", "unverified", "denied"])
@pytest.mark.parametrize("key", ["one", None])
def test_late(state, key):
    desk = Desk(MemoryStore())
    client = Client(desk)
    first = client.call("refund_deposit", REFUND, key)
    if state == "unknown":
        desk.library.after = raising(TimeoutError())
    if state == "unverified":
        desk.library.confirms = False
    if state == "late":
        desk.wait(hours=2)
    if state == "denied":
        desk.vote(desk.queue()[0].approval_id, outcome=NO)
    else:
        approve_all(desk, signed_in=desk.now)
    if state == "late":
        assert client.call("refund_deposit", REFUND, key)["status"] == "refused"
        client = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    client.call("refund_deposit", REFUND, key)
    desk.wait(hours=2)
    again = Client(desk)
    assert "action_id" not in again.call("refund_deposit", dict(REFUND, amount="41"), key)
    answer = again.call("refund_deposit", dict(REFUND, amount="40.00"), key)
    assert answer.get("action_id") == first["action_id"]
    if state == "denied":
        assert answer["code"] == "denied"
    elif state in ("unknown", "unverified"):
        assert answer["status"] == "unknown"
    else:
        assert answer["code"] == "duplicate"
    assert not answer.get("output")
    assert desk.library.did("refund_deposit") == (state != "denied")


@pytest.mark.parametrize("mode", ["direct", "tool", "pipe"])
def test_ceiling(desk, mode):
    if mode == "pipe":
        client = Client(desk, max_tool_calls=1)
        call = partial(client.call, "lend_tool", LEND)
    else:
        run = desk.run(budget=RunBudget(max_tool_calls=1))
        if mode == "direct":
            first = run.act("lend_tool", LEND, key="k")
            again = run.act("lend_tool", LEND, key="k")
            assert again.action_id == first.action_id and not again.output
            return
        call = partial(dispatch, run, "lend_tool", LEND)
    first = call("one")
    assert call("other")["code"] == "limit_reached"
    again = call("one")
    assert again["code"] == "duplicate" and again["action_id"] == first["action_id"]
    assert again["output"] == {} and desk.library.did("lend_tool") == 1


def test_read():
    desk = Desk(MemoryStore(), rules=(READS_WAIT,), change=lambda c: replace(c, approval=AUTHORITY))
    waiting = Client(desk).call("read_member", READ)
    desk.wait(hours=2)
    approve_all(desk, signed_in=desk.now)
    signed_in = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    done = signed_in.call("read_member", READ)
    assert done["status"] == "done" and done["action_id"] == waiting["action_id"]
    assert done["output"]["name"] and not desk.queue()


@pytest.mark.parametrize("approved", [False, True])
def test_outage(desk, approved):
    run = desk.run()
    if approved:
        first = dispatch(run, "refund_deposit", REFUND, "one")
        approve_all(desk)
        call = partial(resume, run, first["action_id"])
    else:
        call = partial(dispatch, run, "lend_tool", LEND, "one")
    desk.library.facts_down = True
    answer = call()
    assert answer["status"] == "refused" and answer["code"] == "unavailable"
    assert "same" in answer["next"] and not desk.library.landed
    desk.library.facts_down = False
    assert call()["status"] == "done" and len(desk.library.landed) == 1


def test_timeout(desk):
    desk.library.after = raising(TimeoutError())
    assert dispatch(desk.run(), "lend_tool", LEND, "one")["status"] == "unknown"
    assert desk.library.did("lend_tool") == 1


def test_last(desk):
    client = Client(desk, max_tool_calls=1)
    answer = client.call("refund_deposit", REFUND)
    assert answer["status"] == "needs_approval" and "same call" not in answer["next"]
    approve_all(desk)
    assert client.call("refund_deposit", REFUND)["code"] == "limit_reached"
    desk.wait(hours=2)
    assert "sign in again" in client.call("refund_deposit", REFUND)["next"].lower()
    again = Client(desk, principal=replace(CLERK, authenticated_at=desk.now), max_tool_calls=1)
    assert again.call("refund_deposit", REFUND)["code"] == "limit_reached"
    assert not desk.library.landed


@pytest.mark.parametrize("waiting", [True, False])
def test_close(tmp_path, waiting):
    path = tmp_path / "desk.db"
    with SqliteStore(path) as store:
        desk = Desk(store)
        client = Client(desk)
        if waiting:
            assert client.call("refund_deposit", REFUND)["status"] == "needs_approval"
        run_id = client.server.run_id
    with SqliteStore(path) as store:
        desk = Desk(store, now=NOW + timedelta(hours=2))
        server = Client(desk).server
        assert bool(desk.queue()) == waiting
        server.close()
        server.close()
    with SqliteStore(path) as store:
        assert store.load_run(run_id)["status"] == ("cancelled" if waiting else "completed")
        assert not store.approvals()
        store.verify()


@pytest.mark.parametrize("body", [None, [], ["x"]])
def test_shape(desk, body):
    run = desk.run()
    with pytest.raises(Exception) as caught:
        run.act("read_member", body)
    assert isinstance(caught.value, PolicyDenied) and "arguments" in str(caught.value)
    assert run.budget.tool_calls == len(run.report().lines) == 1
    assert not run.report().all_done


def memo(desk, level):
    page = Chunk("p", "Memo number seven", "guide", "1", "desk", level, NOW,
                 tenant=CLERK.tenant, subject="M-1001", read_via="read_member", label="personal",
                 purposes=frozenset({"lending"}))
    old = desk.platform
    card, = old.catalog.all()
    desk.platform = Platform.build(replace(old.spec, agent_model=card.id, knowledge=(page,)),
                                   store=desk.store, signer=old.signer, clock=old.clock)
    run = desk.run(constraints=Constraints(data_classes=frozenset(x.value for x in DataClass)))
    assert run.retrieve("memo", allowed_labels=frozenset({"personal"})).chunks == (page,)
    return desk.store.raise_run_class(run.run_id)


def test_strong_memo(desk):
    assert memo(desk, DataClass.REGULATED) == DataClass.REGULATED


def test_memo(desk):
    assert memo(desk, DataClass.RESTRICTED).rank <= DataClass.RESTRICTED.rank


def test_frame(monkeypatch):
    rows = ['café "next"\nshipment'] * 10000
    result = {"status": "done", "action_id": "a", "output": {"rows": rows}}
    monkeypatch.setattr(mcp, "dispatch", lambda *args: result)
    server = Client(Desk(MemoryStore())).server
    line = mcp.frame(dict(jsonrpc="2.0", id="é", method="tools/call", params={
        "name": "read_member", "arguments": READ, "_meta": {
            "io.modelcontextprotocol/protocolVersion": mcp.CURRENT,
            "io.modelcontextprotocol/clientCapabilities": {},
        },
    }))
    reply = server.answer(line)
    assert reply["result"]["structuredContent"] == result
    size = len(mcp.frame(reply))
    assert size <= mcp.MAX_MESSAGE
    monkeypatch.setattr(mcp, "MAX_MESSAGE", size)
    assert server.answer(line) == reply
    monkeypatch.setattr(mcp, "MAX_MESSAGE", size - 1)
    assert server.answer(line)["result"]["structuredContent"]["output"] == {}


def finish(run, state):
    answer = resume(run, state["id"])
    return StepOutcome.finish(answer=answer["status"])


def step(desk, name, fresh):
    run, pause = desk.approved()
    if fresh:
        run = desk.run(run_id=run.run_id)
    runner = WorkflowRunner(workflow(finish, name))
    return runner.start(run, initial={"case": "A", "id": pause.action_id})


def test_wrong_step(desk):
    result = step(desk, "read_member", True)
    assert result.status == "blocked" and result.error == "work_open"
    assert not desk.library.landed and desk.queue()


@pytest.mark.parametrize("fresh", [False, True])
def test_payment_step(desk, fresh):
    result = step(desk, "refund_deposit", fresh)
    assert result.status == "completed" and result.data["answer"] == "done"
    assert desk.library.did("refund_deposit") == 1


@pytest.mark.parametrize("more", [True, False])
def test_roles(desk, more):
    extra = replace(CLERK, roles=CLERK.roles | {"first_aider"})
    run, pause = desk.approved(run=desk.run(CLERK if more else extra))
    renewed = desk.run(extra if more else CLERK, run_id=run.run_id)
    assert resume(renewed, pause.action_id)["status"] == "done"
    assert desk.library.did("refund_deposit") == 1


def south(desk, **changes):
    old = desk.platform
    return Platform.build(replace(old.spec, name="south", **changes), store=desk.store,
                          signer=old.signer, clock=old.clock,
                          shares_store_with=frozenset({old.spec.name}))


def test_foreign(desk):
    desk.library.after = raising(TimeoutError())
    _, pause = desk.approved()
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    other = south(desk, capabilities=tool_capabilities(ToolLibrary()))
    with pytest.raises(ContractViolation, match="app"):
        other.guard.reconcile(pause.action_id)
    with pytest.raises(ContractViolation, match="app"):
        other.approvals.settle(action_id=pause.action_id, person=LEAD, happened=False,
                               reason="No refund in the register", now=desk.now)
    assert desk.guard.reconcile(pause.action_id).verified
    assert desk.library.did("refund_deposit") == 1


def test_citation():
    desk = office(COUNT, store=MemoryStore())
    source = desk.run(capabilities=READ_AND_COUNT).act("read_member", READ)
    desk.platform = south(desk)
    run = desk.run(capabilities=READ_AND_COUNT)
    assert desk.refused(lambda: run.say("count", action=source.action_id)) == "no_such_action"


def test_local():
    desk = office(COUNT, store=MemoryStore())
    source = desk.run(capabilities=READ_AND_COUNT).act("read_member", READ)
    assert "2" in desk.run(capabilities=READ_AND_COUNT).say("count", action=source.action_id).text


def test_graph(desk):
    old = desk.platform
    parent, phone = old.spec.purposes
    change = replace(old.spec, purposes=(parent, replace(phone, parent=parent.parent)))
    desk.platform = Platform.build(change, store=desk.store, signer=old.signer, clock=old.clock)
    assert desk.run(purpose=parent.id)
    desk.platform = old
    with pytest.raises(PolicyDenied):
        desk.run(purpose=phone.id)


def refund(run, state, *, amount):
    run.act("refund_deposit", REFUND, part="test")
    return StepOutcome.finish(total=amount + amount)


def test_partial(desk):
    number = workflow(partial(refund, amount=Decimal("40")), "refund_deposit")
    text = workflow(partial(refund, amount="40"), "refund_deposit")
    run = desk.run()
    waiting = WorkflowRunner(number).start(run, initial={"case": "A"})
    desk.vote(waiting.pending_approval_id)
    with pytest.raises(ConfigurationError, match="graph"):
        WorkflowRunner(text).resume(rejoined(desk, run))
    assert WorkflowRunner(number).resume(rejoined(desk, run)).data["total"] == 80


def test_deciders():
    desk = two_leads(MemoryStore())
    _, waiting = desk.waiting()
    desk.vote(waiting.approval_id, LEAD)
    desk.wait(minutes=31)
    desk.vote(waiting.approval_id, SECOND_LEAD, NO, signed_in=desk.now)
    tally = desk.platform.approvals.tally(waiting.approval_id, reader=LEAD, now=desk.now)
    assert tally.deciders == (SECOND_LEAD.id,)


def test_rotation(tmp_path):
    path = tmp_path / "desk.db"
    with SqliteStore(path) as store:
        with patch("guard_kit.HmacSigner", return_value=HmacSigner({"k1": KEY}, "k1", tag_key=KEY)):
            desk = Desk(store)
        run, _ = emergency(desk)
        run.act("lend_tool", LEND, key="first")
        desk.vote(desk.queue()[0].approval_id)
        assert not desk.queue()
    keys = {"k2": bytes(range(32, 64))}
    with SqliteStore(path) as store:
        with (
            patch("guard_kit.HmacSigner", return_value=HmacSigner(keys, "k2", tag_key=KEY)),
            pytest.raises(ConfigurationError, match=r"restore.*k1"),
        ):
            Desk(store)
        keys["k1"] = KEY
        with patch("guard_kit.HmacSigner", return_value=HmacSigner(keys, "k2", tag_key=KEY)):
            assert not Desk(store).queue()


def test_broker():
    class Missing:
        sandbox = True

    with MemoryStore() as store, pytest.raises(ConfigurationError, match=r"mint.*synchronous"):
        Desk(store, broker=Missing())


def test_renewed_status(desk):
    first = Client(desk)
    done = first.call("lend_tool", LEND, "first")
    desk.wait(hours=2)
    renewed = replace(CLERK, authenticated_at=desk.now, roles=CLERK.roles | {"first_aider"})
    other = Client(desk, principal=renewed)
    desk.wait(hours=2)
    result = other.call("lend_tool", LEND, "first")
    assert result["code"] == "duplicate" and result["action_id"] == done["action_id"]
    assert not result["output"]
    current = Client(desk, principal=replace(renewed, authenticated_at=desk.now))
    with pytest.raises(PolicyDenied, match="session: ended"):
        current.server._run.current()
    assert current.call("lend_tool", LEND, "first")["code"] == "duplicate"
    assert desk.library.did("lend_tool") == 1


def test_late_race(desk, monkeypatch):
    a = Client(desk)
    waiting = a.call("refund_deposit", REFUND)
    desk.wait(hours=2)
    approve_all(desk, signed_in=desk.now)
    b = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    real = desk.guard.known

    def peer(*args):
        answer = real(*args)
        monkeypatch.setattr(desk.guard, "known", real)
        done = b.call("refund_deposit", REFUND)
        assert done["status"] == "done"
        return answer

    monkeypatch.setattr(desk.guard, "known", peer)
    result = a.call("refund_deposit", REFUND)
    assert result["code"] == "duplicate" and result["action_id"] == waiting["action_id"]
    assert not result["output"] and desk.library.did("refund_deposit") == 1


def test_disposed():
    from causeway.profiles import load_profile
    from test_store_disposal import Clock, dispose

    clock = Clock()
    clock.now = NOW
    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=30)
    with MemoryStore(clock=clock) as store:
        desk = Desk(store, profile=replace(profile, retention=(schedule,)))
        client = Client(desk)
        first = client.call("lend_tool", LEND, "loan")
        client.server.close()
        clock.now = desk.now = NOW + timedelta(days=45)
        dispose(store, schedule.id, NOW + timedelta(days=1))
        assert store.action(first["action_id"]).redacted
        client = Client(desk)
        assert "action_id" not in client.call("lend_tool", dict(LEND, days=2), "loan")
        again = client.call("lend_tool", LEND, "loan")
        assert again["code"] == "duplicate" and not again["output"]


def test_adapter_limit(desk):
    run = desk.run(budget=RunBudget(max_tool_calls=1))
    first = dispatch(run, "refund_deposit", REFUND, "first")
    approve_all(desk)
    assert resume(run, first["action_id"]).get("code") == "limit_reached"
    assert not desk.library.landed


def test_outage_limit(desk):
    run = desk.run(budget=RunBudget(max_tool_calls=1))
    desk.library.facts_down = True
    answer = dispatch(run, "lend_tool", LEND, "one")
    assert answer["code"] == "unavailable" and "retry" not in answer["next"]


def test_helper_limit(desk):
    from causeway.errors import BudgetExhausted

    run = desk.run(budget=RunBudget(max_tool_calls=1))
    run.act("lend_tool", LEND, key="one")
    helper = run.spawn(capabilities=frozenset({"read_member"}))
    with pytest.raises(BudgetExhausted):
        helper.act("lend_tool", LEND, key="one")


def test_guard_step(desk):
    run, pause = desk.approved()
    with run.limited_to(frozenset({"read_member"})), pytest.raises(PolicyDenied):
        desk.guard.resume(pause.action_id, run_id=run.run_id, caller=run.delegation)
    assert not desk.library.landed
    with run.limited_to(frozenset({"refund_deposit"})):
        assert desk.resume(pause).verified


@pytest.mark.parametrize("reverse", [False, True])
def test_two_waits(reverse):
    desk = Desk(MemoryStore(), rules=(READS_WAIT,), change=lambda c: replace(c, approval=AUTHORITY))
    calls = [("read_member", READ), ("refund_deposit", REFUND)]
    first = Client(desk)
    for args in calls:
        assert first.call(*args)["status"] == "needs_approval"
    desk.wait(hours=2)
    approve_all(desk, signed_in=desk.now)
    second = Client(desk)
    renewed = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    for args in reversed(calls) if reverse else calls:
        expired = second.call(*args)
        assert "sign in again" in expired["next"].lower() and not expired.get("output")
        assert renewed.call(*args)["status"] == "done"
    assert not desk.queue() and desk.library.did("refund_deposit") == 1


def test_same_grant():
    from guard_kit import RULES

    also = replace(RULES[0], id="lead-lends", principal_roles=frozenset({"lead"}))
    desk = Desk(MemoryStore(), rules=(also,))
    run, pause = desk.approved()
    renewed = desk.run(replace(CLERK, roles=CLERK.roles | {"lead"}), run_id=run.run_id)
    assert resume(renewed, pause.action_id)["status"] == "done"


def test_close_race(tmp_path, monkeypatch):
    path = tmp_path / "desk.db"
    with SqliteStore(path) as first, SqliteStore(path) as second:
        old = Desk(first)
        Client(old)
        old.wait(hours=2)
        closer = Client(old).server
        other = Desk(second, now=old.now)
        worker = Client(other, principal=replace(CLERK, authenticated_at=old.now))
        caller = other.envelope(worker.server._run.current(), "refund_deposit")

        def peer(*args, **kw):
            # The proposal has paid already. It opens just before the other handle commits.
            monkeypatch.setattr(second, "swap_run", swap)
            with pytest.raises(ApprovalRequired):
                other.guard.submit(capability_id="refund_deposit", arguments=REFUND,
                                   idempotency_key="one", delegation=caller)
            return swap(*args, **kw)

        # A superseded pipe cannot close the newer sign-in. Race the live closer.
        closer.close()
        assert first.load_run(closer.run_id)["status"] == "running"
        swap = second.swap_run
        monkeypatch.setattr(second, "swap_run", peer)
        worker.server.close()
        assert first.load_run(closer.run_id)["status"] == "cancelled"
        assert not old.queue()


def test_one_spelling(monkeypatch):
    desk = Desk(MemoryStore())
    client = Client(desk)
    done = client.call("lend_tool", LEND)
    desk.wait(hours=2)
    kind = type(desk.platform.registry.get("lend_tool"))
    original = kind.as_written
    calls = []

    def counted(self, arguments):
        calls.append(self.id)
        return original(self, arguments)

    monkeypatch.setattr(kind, "as_written", counted)
    assert client.call("lend_tool", LEND)["action_id"] == done["action_id"]
    assert calls == ["lend_tool"]
