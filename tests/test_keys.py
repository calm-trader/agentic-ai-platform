"""KEYS. Exercise the request as the client writes it, including a new conversation."""

import threading
from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.adapters import dispatch
from causeway.contracts.store import ActionStatus
from causeway.errors import PolicyDenied
from causeway.evidence import events
from causeway.profiles import load_profile
from causeway.sdk import Platform
from causeway.stores import SqliteStore
from guard_kit import (
    CLERK,
    LEND,
    NOW,
    OTHER_CLERK,
    REFUND,
    Desk,
    ToolLibrary,
    raising,
)
from test_guard_crash import crash
from test_people import NO
from test_repeats import Client, approve_all

LOAN = ("lend_tool", LEND, "one")
PAY = ("refund_deposit", REFUND, "invoice")
OVER = "This run's time is over. Begin again."
DIFFERS = "The request differs. Check the original request with a person."


def fresh(desk, **options):
    who = replace(CLERK, authenticated_at=desk.now, **options)
    return Client(desk, id="second", principal=who)


def duplicate(first, again):
    assert again.get("code") == "duplicate"
    assert first["action_id"] == again["action_id"]
    assert again["output"] == {}


def test_sign_in(desk):
    client = Client(desk)
    first = client.call(*LOAN)
    assert first["output"]
    desk.wait(hours=2)
    duplicate(first, client.call(*LOAN))
    second = fresh(desk)
    duplicate(first, second.call(*LOAN))
    assert desk.library.did("lend_tool") == 1
    assert second.call("lend_tool", LEND, "two")["status"] == "done"
    assert desk.library.did("lend_tool") == 2


def test_local(desk):
    for session in ("first", "second"):
        client = Client(desk, id=session)
        assert client.call("refund_deposit", REFUND)["status"] == "needs_approval"
        assert dispatch(desk.run(), "refund_deposit", REFUND, "1")["status"] == "needs_approval"
    assert len(desk.queue()) == 4


def test_subject(desk):
    first = desk.run().act(*LOAN[:2], key="one")
    second = desk.run(subject="M-1002").act(
        "lend_tool", dict(LEND, member_id="M-1002"), key="one"
    )
    assert first.idempotency_key != second.idempotency_key
    assert desk.library.did("lend_tool") == 2


@pytest.mark.parametrize("who", [OTHER_CLERK, replace(CLERK, tenant="other-town")])
def test_other(desk, who):
    first = Client(desk).call(*LOAN)
    other = Client(desk, principal=who).call(*LOAN)
    assert other["status"] == "done" and "code" not in other
    assert first["action_id"] != other["action_id"]
    assert desk.library.did("lend_tool") == 2


def test_waiting(desk):
    first = Client(desk)
    waiting = first.call(*PAY)
    desk.wait(hours=2)
    approve_all(desk, signed_in=desk.now)
    assert "sign in again" in first.call(*PAY)["next"].lower()
    assert fresh(desk, roles=frozenset()).call(*PAY)["status"] == "refused"
    assert not desk.library.landed
    again = fresh(desk, roles=CLERK.roles | {"extra"})
    paid = again.call("refund_deposit", dict(REFUND, amount="40"), "invoice")
    assert paid["status"] == "done" and paid["action_id"] == waiting["action_id"]
    assert len(desk.store.actions()) == 1 and not desk.queue()
    duplicate(paid, first.call(*PAY))
    duplicate(paid, fresh(desk, roles=frozenset()).call(*PAY))
    assert desk.library.did("refund_deposit") == 1


def test_changed(desk):
    first = Client(desk)
    waiting = first.call("refund_deposit", REFUND, "café")
    desk.wait(hours=2)
    for client in (fresh(desk), first):
        answer = client.call("refund_deposit", dict(REFUND, amount="39"), "cafe\u0301")
        assert answer["status"] == "refused" and answer["next"] == DIFFERS
        assert answer.get("action_id") != waiting["action_id"]
    assert len(desk.queue()) == 1 and not desk.library.landed


def test_no(desk):
    first = Client(desk).call(*PAY)
    desk.vote(desk.queue()[0].approval_id, outcome=NO)
    answer = fresh(desk).call(*PAY)
    assert answer["code"] == "denied" and answer["action_id"] == first["action_id"]
    assert not desk.queue() and not desk.library.landed


@pytest.mark.parametrize("lost", [False, True])
def test_uncertain(desk, lost):
    if lost:
        desk.library.after = raising(TimeoutError())
    else:
        desk.library.confirms = False
    first = Client(desk).call(*LOAN)
    assert first["status"] == "unknown"
    again = fresh(desk).call(*LOAN)
    assert again["status"] == "unknown" and again["action_id"] == first["action_id"]
    assert desk.library.did("lend_tool") == 1


def test_restart(tmp_path):
    path = tmp_path / "loans.db"
    with SqliteStore(path) as store:
        desk = Desk(store)
        waiting = Client(desk).call(*PAY)
    with SqliteStore(path) as store:
        later = Desk(store, desk.library, now=NOW + timedelta(hours=1))
        approve_all(later, signed_in=later.now)
        paid = fresh(later).call(*PAY)
        assert paid["status"] == "done" and paid["action_id"] == waiting["action_id"]
        assert later.library.did("refund_deposit") == 1
        store.verify()


def test_release(desk):
    first = Client(desk).call(*LOAN)
    desk.platform = Platform.build(replace(desk.platform.spec, version="2"), store=desk.store,
                                   signer=desk.platform.signer, clock=lambda: desk.now)
    duplicate(first, fresh(desk).call(*LOAN))
    assert desk.library.did("lend_tool") == 1


def test_disposed(store):
    store._clock = lambda: NOW
    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=30)
    desk = Desk(store, profile=replace(profile, retention=(schedule,)))
    client = Client(desk)
    first = client.call(*LOAN)
    client.server.close()
    desk.wait(days=45)
    store._clock = lambda: desk.now
    store.dispose(before=NOW + timedelta(days=1), retention_class=schedule.id, authority="desk")
    assert store.action(first["action_id"]).redacted
    duplicate(first, fresh(desk).call(*LOAN))
    assert fresh(desk).call("lend_tool", dict(LEND, days=5), "one")["next"] == DIFFERS


@pytest.mark.parametrize("reverse", [False, True])
def test_workers(tmp_path, reverse):
    path = tmp_path / "loans.db"
    library = ToolLibrary()
    with SqliteStore(path) as left, SqliteStore(path) as right:
        desk = Desk(left, library)
        clients = [Client(desk), fresh(Desk(right, library))]
        waiting = clients[0].call(*PAY)
        approve_all(desk)
        if reverse:
            clients.reverse()
        gate = threading.Barrier(2, timeout=10)
        library.before = lambda: (gate.wait(), gate.wait())
        replies = []
        worker = threading.Thread(target=lambda: replies.append(clients[0].call(*PAY)))
        worker.start()
        gate.wait()
        during = clients[1].call(*PAY)
        gate.wait()
        worker.join(10)
        assert during["status"] == "unknown" and during["action_id"] == waiting["action_id"]
        assert replies[0]["status"] == "done"
        assert clients[1].call(*PAY)["code"] == "duplicate"
        assert library.did("refund_deposit") == 1
        left.verify()


@pytest.mark.parametrize("moment", ["judging", "waiting", "before the effect", "after the effect"])
def test_killed(tmp_path, open_store, moment):
    journey = "lend" if moment == "judging" else "refund"
    desk = crash(tmp_path, moment, journey, open_store)
    record, = desk.store.actions()
    call = LOAN if journey == "lend" else PAY
    reply = fresh(desk).call(*call[:2], "k-1")
    assert reply["action_id"] == record.intent.action_id
    assert reply["status"] == ("done" if moment == "waiting" else "unknown")
    assert desk.library.did(call[0]) == int(moment in ("waiting", "after the effect"))
    desk.store.verify()


def test_over(desk):
    run = desk.run()
    desk.wait(minutes=10)
    assert dispatch(run, *LOAN)["next"] == OVER
    with pytest.raises(PolicyDenied, match=OVER):
        run.act("read_member", {"member_id": "M-1001"})
    assert not desk.library.landed


def test_begin_again(desk):
    run = desk.run()
    desk.wait(minutes=9)
    assert dispatch(run, *LOAN)["status"] == "done"
    desk.wait(minutes=1)
    assert dispatch(desk.run(), *LOAN)["status"] == "done"


def test_local_collision(desk):
    from causeway.canonical import digest

    first = Client(desk)
    implicit = first.call("lend_tool", LEND)
    typed = f'{first.server.run_id}:action:{digest(["lend_tool", LEND])}'
    second = fresh(desk).call("lend_tool", LEND, typed)
    assert implicit["action_id"] != second["action_id"]
    assert desk.library.did("lend_tool") == 2


def test_narrow_status(desk):
    first = Client(desk).call(*LOAN)
    later = Client(desk, id="second", capabilities=frozenset({"lend_tool"}))
    duplicate(first, later.call(*LOAN))
    desk.wait(hours=2)
    duplicate(first, later.call(*LOAN))


def test_late_no(desk):
    first = Client(desk).call(*PAY)
    desk.vote(desk.queue()[0].approval_id, outcome=NO)
    later = fresh(desk)
    assert later.call(*PAY)["code"] == "denied"
    desk.wait(hours=2)
    no = later.call(*PAY)
    assert no["action_id"] == first["action_id"] and no["code"] == "denied"


def test_close_during_mint(desk):
    first = Client(desk)
    waiting = first.call(*PAY)
    approve_all(desk)
    later = fresh(desk)
    desk.broker.when_asked = later.server.close
    assert later.call(*PAY)["status"] == "refused"
    assert not desk.library.landed
    assert desk.status(waiting["action_id"]) is ActionStatus.WAITING
    desk.broker.when_asked = lambda: None
    assert first.call(*PAY)["status"] == "done"


def test_old_tags(store, monkeypatch):
    from causeway.errors import ConfigurationError

    with monkeypatch.context() as patch:
        patch.setattr(events, "tag_key_check", lambda tag: tag("idempotency", "causeway/tag-key"))
        first = Desk(store)
        Client(first).call(*LOAN)
    with pytest.raises(ConfigurationError, match="would not recognise a repeat"):
        Desk(store)


def test_before_vote(desk):
    waiting = Client(desk).call(*PAY)
    again = fresh(desk).call(*PAY)
    assert again["status"] == "needs_approval" and again["action_id"] == waiting["action_id"]
    assert len(desk.queue()) == 1 and not desk.library.landed


@pytest.mark.parametrize("status", [ActionStatus.STALE, ActionStatus.NOT_EXECUTED])
def test_no_effect(desk, status):
    from guard_kit import nothing_ran

    first = Client(desk)
    waiting = first.call(*PAY)
    later = fresh(desk)
    if status is ActionStatus.STALE:
        first.server.close()
    else:
        approve_all(desk)
        desk.library.before = raising(nothing_ran())
        assert first.call(*PAY)["status"] == "refused"
    assert desk.status(waiting["action_id"]) is status
    desk.wait(hours=2)
    reported = later.call(*PAY)
    assert reported["status"] == "refused" and reported["action_id"] == waiting["action_id"]
    new = Client(desk, id="third", principal=replace(CLERK, authenticated_at=desk.now)).call(*PAY)
    assert new["status"] == "needs_approval" and new["action_id"] != waiting["action_id"]
    assert not desk.library.landed


def test_written(desk):
    first = Client(desk)
    member = {"member_id": "M-1001"}
    token = first.call("read_member", member)["output"]["name"]
    move = ("change_address", dict(member, address=f"c/o {token}, 4 Mill Lane"), "move")
    waiting = first.call(*move)
    approve_all(desk)
    again = fresh(desk)
    done = again.call(*move)
    assert done["status"] == "done" and done["action_id"] == waiting["action_id"]
    assert again.call(*move[:2], "different")["code"] == "token_expired"
    assert desk.library.did("change_address") == 1


def test_pending(desk):
    from causeway.errors import ApprovalRequired, ContractViolation

    run = desk.run()
    with pytest.raises(ApprovalRequired):
        run.act("refund_deposit", REFUND, key="invoice")
    with pytest.raises(ContractViolation, match="request differs"):
        run.act("refund_deposit", dict(REFUND, amount="39"), key="invoice")
    approve_all(desk)
    run.act("refund_deposit", REFUND, key="invoice")
    assert desk.library.did("refund_deposit") == 1


def test_local_spelling(desk):
    run = desk.run()
    first = dispatch(run, "lend_tool", LEND, "café")
    again = dispatch(run, "lend_tool", LEND, "cafe\u0301")
    assert again["action_id"] == first["action_id"] and again["code"] == "duplicate"
    assert desk.library.did("lend_tool") == 1


def test_new_token(desk):
    def move(client):
        member = {"member_id": "M-1001"}
        token = client.call("read_member", member)["output"]["name"]
        return "change_address", dict(member, address=f"c/o {token}, 4 Mill Lane"), "move"

    first = Client(desk)
    before = move(first)
    waiting = first.call(*before)
    later = fresh(desk)
    after = move(later)
    assert before != after
    assert later.call(*after)["action_id"] == waiting["action_id"]
    desk.vote(desk.queue()[0].approval_id, outcome=NO)
    assert later.call(*before)["code"] == "denied"
    desk.wait(hours=2)
    assert later.call(*before)["code"] == "denied"
    # The second token no longer has a vault. Its meaning cannot be checked.
    assert later.call(*after)["status"] == "unknown"


def test_pending_spelling(desk):
    from causeway.errors import ApprovalRequired

    run, waiting = desk.waiting(key="café")
    with pytest.raises(ApprovalRequired) as again:
        run.act("refund_deposit", REFUND, key="cafe\u0301")
    assert again.value.action_id == waiting.action_id


@pytest.mark.parametrize("repeat_first", [False, True])
def test_last_call(tmp_path, monkeypatch, repeat_first):
    from causeway.sdk.run import AgentRun

    path = tmp_path / "last.db"
    with SqliteStore(path) as left, SqliteStore(path) as right:
        desk = Desk(left)
        first = Client(desk)
        loan = first.call(*LOAN)
        waiting = first.call(*PAY)
        approve_all(desk)
        a = Client(desk, id="next", max_tool_calls=1)
        b = Client(Desk(right, desk.library), id="next", max_tool_calls=1)
        gate = threading.Barrier(2, timeout=10)
        charge = AgentRun._charge_tool_call

        def pause(run):
            charge(run)
            gate.wait()
            gate.wait()

        monkeypatch.setattr(AgentRun, "_charge_tool_call", pause)
        replies = []
        worker = threading.Thread(
            target=lambda: replies.append(a.call(*(LOAN if repeat_first else PAY)))
        )
        worker.start()
        gate.wait()
        peer = b.call(*(PAY if repeat_first else LOAN))
        gate.wait()
        worker.join(10)
        duplicate(loan, replies[0] if repeat_first else peer)
        if repeat_first:
            assert peer["code"] == "limit_reached"
            assert desk.status(waiting["action_id"]) is ActionStatus.WAITING
        else:
            assert replies[0]["action_id"] == waiting["action_id"]
        assert desk.library.did("refund_deposit") == int(not repeat_first)
        assert desk.library.did("lend_tool") == 1


def test_retry_token(desk):
    client = Client(desk)
    member = {"member_id": "M-1001"}
    token = client.call("read_member", member)["output"]["name"]
    request = ("change_address", dict(member, address=f"c/o {token}, 4 Mill Lane"), "move")
    desk.library.facts_down = True
    assert client.call(*request)["code"] == "unavailable"
    desk.library.facts_down = False
    assert client.call(*request)["status"] == "needs_approval"
    assert len(desk.queue()) == 1 and not desk.library.landed


@pytest.mark.parametrize("status", [ActionStatus.STALE, ActionStatus.NOT_EXECUTED])
def test_changed_after_release(desk, status):
    from guard_kit import nothing_ran

    client = Client(desk)
    waiting = client.call(*PAY)
    if status is ActionStatus.STALE:
        client.server.close()
    else:
        approve_all(desk)
        desk.library.before = raising(nothing_ran())
        client.call(*PAY)
    assert desk.status(waiting["action_id"]) is status
    other = fresh(desk)
    assert other.call("refund_deposit", dict(REFUND, amount="39"), "invoice")["next"] == DIFFERS
    assert not desk.queue() and not desk.library.landed
