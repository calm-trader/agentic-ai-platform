"""What a caller can learn about a request already on file."""

from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.adapters import resume
from causeway.errors import ContractViolation, OutcomeUnknown, PolicyDenied
from causeway.profiles import load_profile
from causeway.runtime import RunBudget
from causeway.sdk import Platform, StepOutcome, WorkflowRunner
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import CLERK, LEAD, LEND, NOW, READ, REFUND, WORKLOAD, Desk, raising
from test_guard_run import workflow
from test_repeats import READS_WAIT, Client

PAY = ("refund_deposit", REFUND, "payment-é")
LEND_ONLY = frozenset({"lend_tool"})


def test_outage(desk):
    first = Client(desk).call(*PAY)
    desk.vote(desk.queue()[0].approval_id)
    later = Client(desk, id="second")
    desk.library.facts_down = True
    failed = later.call(*PAY)
    assert failed["status"] == "refused" and failed["code"] == "unavailable"
    assert failed["action_id"] == first["action_id"]
    assert failed["next"] == (
        "Nothing started. When service returns, retry the same request and key."
    )
    assert not desk.library.landed
    desk.library.facts_down = False
    assert later.call(*PAY)["status"] == "done"
    assert len(desk.library.landed) == 1


def test_foreign_id(desk):
    _, pause = desk.approved()
    other = desk.run()
    reply = resume(other, pause.action_id)
    assert reply["status"] == "refused" and "action_id" not in reply
    with pytest.raises(ContractViolation):
        desk.guard.resume(pause.action_id, run_id=other.run_id, caller=other.delegation)
    assert not desk.library.landed


def test_switch(desk):
    old = Client(desk)
    first = old.call(*PAY)
    desk.vote(desk.queue()[0].approval_id)
    app = desk.platform
    desk.platform = Platform.build(replace(app.spec, version="2"), store=desk.store,
                                   signer=app.signer, clock=app.clock)
    fresh = Client(desk, id="next")
    for client in (old, fresh):
        result = client.call(*PAY)
        assert result["status"] == "refused"
        assert "Repeat the same request" in result["next"] and "same key" in result["next"]
        assert result["action_id"] == first["action_id"]
    assert not desk.library.landed


@pytest.mark.parametrize("same", [True, False])
def test_more(desk, same):
    clerk = replace(CLERK, entitlements=CLERK.entitlements | {"parking"})
    run, pause = desk.approved()
    if same:
        result = resume(desk.run(clerk, run_id=run.run_id), pause.action_id)
        assert result["status"] == "done" and result["action_id"] == pause.action_id
    else:
        assert desk.run(clerk).act(*PAY[:2], key="k-1").action_id == pause.action_id
    assert len(desk.library.landed) == 1


def move(client):
    name = client.call("read_member", READ)["output"]["name"]
    return "change_address", dict(READ, address=f"c/o {name}, 4 Mill Lane"), "move"


def test_token(desk):
    first = Client(desk)
    request = move(first)
    waiting = first.call(*request)
    desk.wait(minutes=11)
    desk.vote(desk.queue()[0].approval_id, signed_in=desk.now)
    other = Client(desk, id="later", principal=replace(CLERK, authenticated_at=desk.now),
                   capabilities=frozenset({"change_address"}))
    answer = other.call(*request)
    assert answer["status"] == "done" and answer["action_id"] == waiting["action_id"]
    assert answer["output"] == {}
    assert other.call(*request[:2], "another")["code"] == "token_expired"
    assert len(desk.library.landed) == 1


@pytest.mark.parametrize("sqlite", [False, True])
def test_disposed(sqlite, tmp_path):
    now = [NOW]
    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=30)
    store = (SqliteStore(tmp_path / "desk.db", clock=lambda: now[0]) if sqlite
             else MemoryStore(clock=lambda: now[0]))
    with store:
        desk = Desk(store, profile=replace(profile, retention=(schedule,)))
        first = Client(desk)
        request = move(first)
        waiting = first.call(*request)
        desk.vote(desk.queue()[0].approval_id)
        assert first.call(*request)["status"] == "done"
        first.server.close()
        desk.wait(days=45)
        now[0] = desk.now
        store.dispose(before=NOW + timedelta(days=1), retention_class=schedule.id, authority="desk")
        assert store.action(waiting["action_id"]).redacted
        later = Client(desk, id="later", principal=replace(CLERK, authenticated_at=desk.now))
        for minutes in (0, 90):
            desk.wait(minutes=minutes)
            reply = later.call(*request)
            assert reply.get("code") == "duplicate" and reply["output"] == {}
            assert reply["action_id"] == waiting["action_id"]
        assert len(desk.library.landed) == 1


def test_spent(desk):
    first = desk.run().act("lend_tool", LEND, key="book")
    other = desk.run(capabilities=LEND_ONLY, budget=RunBudget(max_tool_calls=0))
    reply = other.act("lend_tool", LEND, key="book")
    assert reply.action_id == first.action_id and not reply.output and not reply.external_ref
    assert len(desk.library.landed) == 1


def refund(run, state):
    run.act("refund_deposit", REFUND, part="refund")
    return StepOutcome.finish()


def delayed(desk, peer):
    run = desk.run(until=desk.now + timedelta(minutes=2))
    runner = WorkflowRunner(workflow(refund, "refund_deposit"))
    state = runner.start(run, initial={"case": "A"})
    desk.vote(state.pending_approval_id)
    if peer:
        assert resume(desk.run(run_id=run.run_id), state.pending_action_id)["status"] == "done"
    desk.wait(minutes=11)
    with pytest.raises(PolicyDenied) as denied:
        runner.resume(run)
    assert denied.value.reason_code == "sign_in_required"
    assert denied.value.action_id == state.pending_action_id
    again = desk.platform.rejoin(run.run_id, principal=replace(CLERK, authenticated_at=desk.now),
                                 workload=WORKLOAD)
    assert runner.resume(again).status == "completed" and len(desk.library.landed) == 1
    return str(denied.value)


def test_peer(desk):
    answer = delayed(desk, True)
    assert "succeeded" in answer and "still waits" not in answer


def test_wait(desk):
    assert "still waits" in delayed(desk, False)


def test_live(desk):
    run, pause = desk.approved()
    assert resume(run, pause.action_id)["output"] == {"reference": "REF-1"}
    assert resume(run, pause.action_id)["output"] == {"reference": "REF-1"}
    assert len(desk.library.landed) == 1


@pytest.mark.parametrize("end", [True, False])
def test_output(desk, end):
    run = desk.run(budget=RunBudget(max_tool_calls=4 if end else 2))
    _, pause = desk.approved(run=run)
    assert resume(run, pause.action_id)["output"]
    if end:
        run.end()
    answer = resume(run, pause.action_id)
    assert answer["code"] == "duplicate" and answer["output"] == {}
    assert answer["action_id"] == pause.action_id
    receipt = desk.guard.resume(pause.action_id, run_id=run.run_id, caller=run.delegation)
    assert not receipt.output and receipt.external_ref is None
    assert len(desk.library.landed) == 1


def packet(store, other):
    desk = Desk(store, rules=(READS_WAIT,))
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("lend_tool", LEND, key="lost")
    if other:
        app = desk.platform
        desk.platform = Platform.build(replace(app.spec, name="branch"), store=store,
                                       signer=app.signer, clock=app.clock,
                                       shares_store_with=frozenset({app.spec.name}))
    _, pause = desk.waiting("read_member", READ)
    item = desk.platform.approvals.look(pause.approval_id, reader=LEAD, reason="review the read")
    return lost.value.action_id, str(item.packet.facts)


def test_packet(store):
    action, facts = packet(store, True)
    assert action not in facts and "lend_tool" not in facts


def test_here(store):
    action, facts = packet(store, False)
    assert action in facts and "lend_tool" in facts


def branch(desk):
    app = desk.platform
    desk.platform = Platform.build(replace(app.spec, name="branch"), store=desk.store,
                                   signer=app.signer, clock=app.clock,
                                   shares_store_with=frozenset({app.spec.name}))


def test_no(desk):
    from test_people import refuse_refund

    refuse_refund(desk, desk.run(), "30", "Read restricted file A-111 first")
    branch(desk)
    _, pause = desk.waiting()
    item = desk.platform.approvals.look(pause.approval_id, reader=LEAD, reason="review")
    assert "A-111" not in str(item.packet.facts) and "30 EUR" not in str(item.packet.facts)


def test_new_token(desk):
    first = Client(desk)
    waiting = first.call(*move(first))
    desk.vote(desk.queue()[0].approval_id)
    later = Client(desk, id="later")
    request = move(later)
    desk.library.facts_down = True
    answer = later.call(*request)
    assert answer["code"] == "unavailable" and answer["action_id"] == waiting["action_id"]
    desk.library.facts_down = False
    assert later.call(*request)["status"] == "done"
    assert len(desk.library.landed) == 1


def test_ref(desk):
    _, pause = desk.approved()
    other = desk.run()
    for _ in range(2):
        reply = other.act("refund_deposit", REFUND, key="k-1")
        assert reply.action_id == pause.action_id
        assert not reply.output and reply.external_ref is None
    assert len(desk.library.landed) == 1


def test_ended(desk):
    from causeway.adapters import dispatch

    run = desk.run(until=desk.now + timedelta(minutes=45))
    done = dispatch(run, "lend_tool", LEND, "loan")
    run.end()
    again = dispatch(run, "lend_tool", LEND, "loan")
    assert again["code"] == "duplicate" and again["action_id"] == done["action_id"]
    desk.wait(minutes=11)
    assert resume(run, done["action_id"])["code"] == "duplicate"
    assert len(desk.library.landed) == 1


def test_empty(desk):
    from causeway.errors import BudgetExhausted

    run, pause = desk.waiting(run=desk.run(budget=RunBudget(max_tool_calls=1)))
    with pytest.raises(BudgetExhausted) as repeat:
        desk.guard.submit(delegation=desk.envelope(run, "refund_deposit"),
                          capability_id="refund_deposit", arguments=REFUND, idempotency_key="k-1")
    assert repeat.value.action_id == pause.action_id
    with pytest.raises(BudgetExhausted) as resume_error:
        desk.guard.resume(pause.action_id, run_id=run.run_id, caller=run.delegation)
    assert resume_error.value.action_id == pause.action_id
    assert not desk.library.landed


def test_address(store):
    from guard_kit import LEND, OTHER_CLERK, Desk
    from test_guard_last_moment import address_book

    desk = Desk(store, change=address_book)
    loan = desk.run(OTHER_CLERK).act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="move")
    branch(desk)
    _, pause = desk.waiting()
    item = desk.platform.approvals.look(pause.approval_id, reader=LEAD, reason="review")
    assert loan.action_id not in str(item) and OTHER_CLERK.id not in str(item)
    assert item.packet.digest == item.packet_digest
    desk.vote(pause.approval_id)
    assert desk.resume(pause).verified
    store.verify()
