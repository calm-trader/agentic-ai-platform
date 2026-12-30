"""Controls for a single effect. No ordered binding or progress fixture is needed."""

from dataclasses import replace
from datetime import timedelta

import pytest

import conform_kit
from causeway.conformance import _data, _people, run_store_contract
from causeway.conformance.bench import Bench, Case, Failed
from causeway.contracts.store import ActionStatus
from causeway.errors import ContractViolation, EvidenceChainBroken, NotExecuted, OutcomeUnknown
from causeway.evidence import events, reconstruct
from causeway.gateway.transaction_guard import TransactionGuard
from causeway.profiles import load_profile
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import LEAD, LEND, NOW, Desk, fields_only, raising


def check(opener):
    result, = run_store_contract(opener, only=["CW-STO-23"]).results
    return result


@pytest.mark.parametrize("kind", [MemoryStore, SqliteStore])
def test_store(kind, tmp_path):
    result = check(lambda name: kind() if kind is MemoryStore else kind(tmp_path / name))
    assert result.status == "pass", result


@pytest.mark.parametrize("method", ["observe", "settle_action"])
def test_broken_store(method):
    class Broken(MemoryStore):
        def observe(self, record, **kwargs):
            if method == "observe" and kwargs.get("given_ref") == 0:
                return record
            return super().observe(record, **kwargs)

        def settle_action(self, record, *args):
            if method == "settle_action" and record.given_ref == 0:
                return
            return super().settle_action(record, *args)

    result = check(lambda name: Broken())
    assert result.status == "fail" and method in result.detail


def test_dispatch(desk):
    desk.library.before = raising(NotExecuted("the loan desk refused"))
    run = desk.run()
    with pytest.raises(NotExecuted):
        run.act("lend_tool", LEND, key="loan")
    assert not desk.library.landed
    assert desk.store.actions()[0].status is ActionStatus.NOT_EXECUTED
    desk.library.before = lambda: None
    assert run.act("lend_tool", LEND, key="loan").verified
    assert desk.library.did("lend_tool") == 1


def pending(store):
    def change(cap):
        return replace(cap, handler=lambda i, g: replace(cap.handler(i, g), external_ref=0),
                       verifier=lambda i, r: None)

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=1)
    desk = Desk(store, change=fields_only("lend_tool", change),
                profile=replace(profile, retention=(schedule,)))
    store._clock = lambda: desk.now
    run = desk.run()
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", LEND, key="loan")
    row = store.action(lost.value.action_id)
    assert row.given_ref == 0 and row.verification_pending
    return desk, run, row


def test_same_reference(store):
    _, _, row = pending(store)
    saved = store.observe(row, checking=None, given_ref=0)
    assert saved == store.action(row.intent.action_id) and saved.given_ref == 0


@pytest.mark.parametrize("ref", ["0", "é\n零", None])
def test_changed_reference(store, ref):
    _, _, row = pending(store)
    head = store.head()
    with pytest.raises(ContractViolation, match="already known"):
        store.observe(row, checking=None, given_ref=ref)
    assert store.action(row.intent.action_id) == row and store.head() == head


@pytest.mark.parametrize("late", [False, True])
def test_conflict(store, late):
    desk, _, row = pending(store)
    key = row.intent.action_id
    yes = store.observe(row, checking=None, landed=True)
    no = desk.guard._event(row.intent, events.REPLY_OBSERVED, {}, protected={"landed": False})
    if late:
        with pytest.raises(ContractViolation, match="check changed"):
            store.observe(row, checking=None, event=no, landed=False)
    else:
        store.observe(yes, checking=None, event=no, landed=False)
    saved = store.action(key)
    assert saved.reason_code == "conflicting_reply" and saved.delivery is None
    assert saved.status is ActionStatus.UNVERIFIED and saved.given_ref == 0
    assert len(desk.events(events.REPLY_OBSERVED)) >= 1
    store.verify()


def dispose(store):
    desk, run, row = pending(store)
    key = row.intent.action_id
    desk.platform.approvals.settle(action_id=key, person=LEAD, happened=True,
                                   reason="the loan is on file", now=desk.now)
    run.end()
    assert store.action(key).verification_pending
    desk.now = NOW + timedelta(days=3)
    assert store.dispose(before=desk.now - timedelta(days=1),
                         retention_class=desk.profile.retention[0].id, authority="records")
    return run.run_id, key


def test_dispose(store):
    run_id, key = dispose(store)
    saved = store.action(key)
    assert saved.redacted and saved.given_ref is None and not saved.verification_pending
    assert saved.receipt.verified is None
    story = reconstruct(store, run_id)
    assert not story.to_reconcile
    assert story.actions[key]["delivery"] == "1 delivered, verification unanswered"


def test_reopen(tmp_path):
    path = tmp_path / "loan"
    with SqliteStore(path) as store:
        _, key = dispose(store)
        with store._transaction() as db:
            db.execute("UPDATE actions SET verification_pending = 1 WHERE action_id = ?", (key,))
    with SqliteStore(path) as store:
        assert not store.overview({store.action(key).status})[0].verification_pending
        # The public view stays closed. Verification must still detect the changed bit.
        with pytest.raises(EvidenceChainBroken, match="working records"):
            store.verify()


def case(name="account.change", guard=TransactionGuard):
    spec = conform_kit.build()
    result = Case(spec, next(c for c in spec.capabilities if c.id == name),
                  next(s for s in spec.samples if s.capability == name), guard)
    result.prove()
    return result


def test_approved():
    assert "number" in _data.real_values(case())


def test_packet(monkeypatch):
    item = Bench.item

    def missing(bench, waiting):
        original = item(bench, waiting)
        args = dict(original.packet.arguments)
        del args["member"]
        return replace(original, packet=replace(original.packet, arguments=args))

    monkeypatch.setattr(Bench, "item", missing)
    with pytest.raises(Failed, match="show all normalised arguments"):
        _data.real_values(case())


def test_handler():
    class WrongAccount(TransactionGuard):
        def _run_handler(self, attempt):
            args = {**attempt.act.arguments, "number": "12345678"}
            attempt.intent = replace(attempt.act, arguments=args)
            super()._run_handler(attempt)

    with pytest.raises(Failed, match="handler got different arguments"):
        _data.real_values(case(guard=WrongAccount))


def test_emergency(monkeypatch):
    mandatory = case("refund.pay")
    assert "skipped none" in _people.emergency(mandatory)
    original = Bench.why

    def wrong(bench, outcome):
        reason = original(bench, outcome)
        return "wrong_reason" if "refund.due" in reason else reason

    monkeypatch.setattr(Bench, "why", wrong)
    with pytest.raises(Failed, match=r"refund\.due"):
        _people.emergency(mandatory)


def test_waiver():
    assert "skipped only consent.on_file" in _people.emergency(case("contact.share"))
