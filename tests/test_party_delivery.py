"""One party through a second request, a return, disposal and a delivery check."""

from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.contracts.human import DecisionOutcome
from causeway.errors import ConfigurationError, ContractViolation, OutcomeUnknown
from causeway.evidence import events
from causeway.profiles import load_profile
from causeway.registry import RETURN_OF, CapabilityResult
from causeway.stores import SqliteStore
from guard_kit import (
    CLERK,
    LEAD,
    LEND,
    NOW,
    OTHER_CLERK,
    REFUND,
    SELL,
    Desk,
    ToolLibrary,
    fields_only,
    tool_capabilities,
)
from test_address_votes import LOAN, refund
from test_guard_last_moment import address_book
from test_one_spelling import member
from test_receipt_progress import settle

names = member(r"\w{1,8}-[0-9]{4,5}", any_script=True)


def history(store, first):
    desk = Desk(store, change=lambda c: names(address_book(c)))
    run = desk.run(OTHER_CLERK, subject=first)
    run.act("lend_tool", dict(LOAN, member_id=first), key="move")
    for key in ("one", "two"):
        refund(desk, first, key)
    return desk


def test_distinct(store):
    d = history(store, "maß-1001")
    assert not store.actions(subject="mass-1001")
    paid = refund(d, "mass-1001", "three")
    assert paid.verified and not store.approval(paid.approval_id)[0].address_changes


def test_same(store):
    d = history(store, "\u0391-01001")
    assert len(store.actions(subject="\u03b1-1001")) == 3
    assert d.refused(lambda: refund(d, "\u03b1-1001", "three")) == "limit_reached"


def ask(d, name, key):
    return d.waiting(arguments=dict(REFUND, member_id=name), run=d.run(subject=name), key=key)[1]


def deny(d, key):
    d.vote(ask(d, "M-1001", key).approval_id, LEAD, DecisionOutcome.DENIED)


def test_refusals(store):
    d = Desk(store, change=names)
    deny(d, "one")
    item = ask(d, "M-01001", "two")
    assert "1 earlier no" in str(store.approval(item.approval_id)[0].packet.facts)
    assert d.refused(lambda: ask(d, "M-1001", "open")) == "limit_reached"
    d.vote(item.approval_id, LEAD, DecisionOutcome.DENIED)
    deny(d, "three")
    assert d.refused(lambda: ask(d, "M-01001", "four")) == "limit_reached"


def test_exact(store):
    d = Desk(store, change=names)
    for key in ("one", "two", "three"):
        deny(d, key)
    assert d.refused(lambda: ask(d, "M-1001", "four")) == "limit_reached"
    assert refund(d, "M-1002", "other").verified


@pytest.mark.parametrize("money", [False, True])
def test_returns(store, money):
    library = ToolLibrary()
    pay = next(c for c in tool_capabilities(library) if c.id == "refund_deposit")

    def change(cap):
        if money and cap.id == pay.id:
            cap = replace(cap, irreversible=False, compensation_capability="take_back")
        elif money and cap.id == "take_back":
            cap = replace(pay, id=cap.id, arguments=(*pay.arguments, RETURN_OF))
        return names(cap)

    d = Desk(store, library, change=change)
    run = d.run()
    other = d.run(subject="M-01001")
    if money:
        paid = d.resume(d.approved(run=run)[1])
        args = dict(REFUND, member_id="M-01001", return_of=paid.action_id)
        d.resume(d.approved("take_back", args, run=other)[1])
    else:
        run.act("lend_tool", LEND, key="loan")
        other.act("take_back", dict(SELL, member_id="M-01001"), key="back")
    assert run.report().lines[0].undo == "all"


def test_reopen(tmp_path):
    now = NOW
    path = tmp_path / "desk.db"
    profile = load_profile("general")
    profile = replace(profile, retention=tuple(replace(r, days=1) for r in profile.retention))
    with SqliteStore(path, clock=lambda: now) as store:
        d = Desk(store, profile=profile, change=address_book, now=now)
        run = d.run(OTHER_CLERK)
        loan = run.act("lend_tool", LOAN, key="loan")
        run.end()
        kind = store.action(loan.action_id).retention_class
    now += timedelta(hours=48)
    with SqliteStore(path, clock=lambda: now) as store:
        store.dispose(before=NOW + timedelta(hours=1), retention_class=kind, authority="schedule")
        assert store.action(loan.action_id).redacted
    with SqliteStore(path, clock=lambda: now) as store:
        d = Desk(store, profile=profile, change=address_book, now=now)
        _, item = d.waiting(run=d.run(replace(CLERK, authenticated_at=now)))
        assert store.approval(item.approval_id)[0].address_changes == (loan.action_id,)
        with pytest.raises(ContractViolation, match="conflicting step"):
            d.vote(item.approval_id, OTHER_CLERK)
        store.verify()


def plain(cap):
    if cap.id in ("lend_tool", "take_back"):
        return replace(cap, bindings=replace(cap.bindings, subject=None), limits=(), version="2")
    return cap


def write(store):
    d = Desk(store, change=address_book, tenants=frozenset({CLERK.tenant}))
    run = d.run()
    run.act("lend_tool", LOAN, key="move")
    run.end()


def test_other_history(store):
    write(store)
    d = Desk(store, change=plain, tenants=frozenset({"other-town"}))
    _, item = d.waiting(run=d.run(replace(CLERK, tenant="other-town")))
    d.vote(item.approval_id, replace(LEAD, tenant="other-town"))
    assert d.resume(item).verified


def test_own_history(store):
    write(store)
    with pytest.raises(ConfigurationError, match="address undo: add subject="):
        Desk(store, change=plain, tenants=frozenset({"other-town", CLERK.tenant}))


def delivery(store, replies, check):
    seen = []

    def verify(intent, result):
        seen.append(result)
        return check(seen) if len(seen) > 1 else None

    def change(cap):
        return replace(cap, handler=lambda i, g: replace(cap.handler(i, g), external_ref=None),
                       reconciler=lambda i, k: next(replies), verifier=verify)

    d = Desk(store, change=fields_only("lend_tool", change))
    with pytest.raises(OutcomeUnknown) as stopped:
        d.run().act("lend_tool", LEND, key="loan")
    return d, stopped.value.action_id


def checked(seen):
    return (seen[-1].external_ref, seen[-1].output.get("reference")) == (42, "REF-1")


def test_fields(store):
    d, action = delivery(store, iter([CapabilityResult(external_ref=42)]), checked)
    with pytest.raises(OutcomeUnknown, match="landed but unverified"):
        d.guard.reconcile(action)
    assert store.action(action).receipt.output == {"reference": "REF-1"}
    assert store.action(action).given_ref is None


def test_complete(store):
    full = CapabilityResult({"reference": "REF-1"}, external_ref=42)
    d, action = delivery(store, iter([full]), checked)
    with pytest.raises(OutcomeUnknown, match="landed but unverified"):
        d.guard.reconcile(action)
    assert store.action(action).given_ref is None
    assert store.action(action).receipt.output == full.output


@pytest.mark.parametrize("human", [False, True])
def test_retry(store, human):
    full = CapabilityResult({"reference": "REF-1"}, external_ref=42, subject="M-1001")

    def check(seen):
        if len(seen) == 2 or seen[-1].external_ref is None:
            return None
        return checked(seen) and seen[-1].subject == "M-1001"

    d, action = delivery(store, iter([full if human else True, full]), check)
    if human:
        settle(d, action)
    with pytest.raises(OutcomeUnknown, match="not checked"):
        d.guard.reconcile(action)
    with pytest.raises(OutcomeUnknown, match="not checked"):
        d.guard.reconcile(action)
    assert store.action(action).given_ref is None


def notice(store, yes):

    def change(cap):
        return replace(address_book(cap), verifier=lambda i, r: yes)

    d = Desk(store, change=fields_only("lend_tool", change))
    args = dict(LEND, remark="4 Mill Lane")
    try:
        d.run(OTHER_CLERK).act("lend_tool", args, key="one")
    except OutcomeUnknown as stopped:
        settle(d, stopped.action_id)
    return store.approval(d.waiting()[1].approval_id)[0].packet.facts[0]


def test_notice(store):
    assert "may have changed" in notice(store, False)


def test_verified(store):
    assert "was changed" in notice(store, True)


def test_partial_reply(store):
    first = CapabilityResult({"new": "one"}, subject="M-1001", tenant=CLERK.tenant)
    second = CapabilityResult(external_ref=42)

    def check(seen):
        if len(seen) == 2:
            return None
        result = seen[-1]
        return checked(seen) and (result.subject, result.tenant) == ("M-1001", CLERK.tenant)

    d, action = delivery(store, iter([first, second]), check)
    settle(d, action)
    with pytest.raises(OutcomeUnknown, match="not checked"):
        d.guard.reconcile(action)
    with pytest.raises(OutcomeUnknown, match="landed but unverified"):
        d.guard.reconcile(action)
    assert store.action(action).given_ref is None


@pytest.mark.parametrize("empty", [False, True])
def test_missing_tag(empty):
    from causeway.stores import MemoryStore
    from store_helpers import NOW as start
    from store_helpers import asked, begin, move, record

    now = start
    with MemoryStore(clock=lambda: now) as store:
        store.use_default_retention("std", days={"std": 1})
        # Isolate the bound keys from the separate tags for other arguments.
        item = replace(record(arguments={}), writes_address=True)
        store.create_action(item, asked(item))
        begin(store, item, now=now)
        move(store, item, "tool.action_succeeded")
        now += timedelta(hours=48)
        if empty:
            store.use_default_retention("std", tag=lambda domain, text: "")
        kept = timedelta(days=1)
        with pytest.raises(ContractViolation, match="missing tag inside a window"):
            store.dispose(before=now - kept, retention_class="std", authority="schedule")
        assert not store.action(item.intent.action_id).redacted
        now += timedelta(hours=24)
        assert store.dispose(before=now - kept, retention_class="std", authority="schedule")


def test_one_settler(store):
    from guard_kit import SECOND_LEAD, raising
    from test_people import two_leads

    d = two_leads(store)
    _, waiting = d.approved()
    d.vote(waiting.approval_id, SECOND_LEAD)
    d.library.before = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        d.resume(waiting)

    def vote(person):
        d.platform.approvals.settle(action_id=waiting.action_id, person=person, happened=False,
                                    now=d.now, reason="Checked the complete signed ledger")

    vote(replace(LEAD, id="lead-7"))
    with pytest.raises(ContractViolation, match="already voted: ask another person"):
        vote(replace(LEAD, id="LEAD-7"))
    vote(SECOND_LEAD)
    assert store.action(waiting.action_id).settled_by_person


def test_hourly_votes(store):
    from guard_kit import AUTHORITY

    few = replace(AUTHORITY, max_per_hour=1)
    d = Desk(store, change=lambda c: replace(c, approval=few))
    first = d.waiting(key="one")[1]
    second = d.waiting(key="two")[1]
    d.vote(first.approval_id, replace(LEAD, id="lead-7"))
    with pytest.raises(ContractViolation, match="yes 1 times"):
        d.vote(second.approval_id, replace(LEAD, id="LEAD-7"))
    d.vote(second.approval_id, LEAD)


def test_party_derived():
    from store_helpers import record

    original = record(subject="M-01001").intent
    other = replace(original, subject="M-1002")
    assert original.party == "m-1001" and other.party == "m-1002"


def test_saved_key(monkeypatch):
    from causeway.contracts import identity
    from causeway.stores import codec
    from store_helpers import record

    intent = record(subject="M-01001").intent
    stored = codec.dumps(intent)
    monkeypatch.setattr(identity, "party_key", lambda value: pytest.fail("already computed"))
    assert codec.loads(stored, type(intent)).party == "m-1001"


def test_limit_key(store):
    from causeway.contracts.limits import LimitScope

    d = Desk(store, change=names)
    refund(d, "M-01001", "one")
    intent = store.actions()[0].intent
    cap = d.guard._registry.get(intent.capability)
    checks = d.guard._limit_checks(cap, intent)
    assert {c.party for c in checks if c.limit.scope is LimitScope.SUBJECT} == {"m-1001"}


def test_adapter_subject():
    from causeway.conformance.adapters import check_adapters
    from causeway.templates.financial.app import build

    spec = build()
    read, effect = spec.capabilities

    def recovered(intent, key):
        result = effect.reconciler(intent, key)
        return replace(result, subject=intent.subject.lower())

    changed = replace(effect, reconciler=recovered)
    checks = check_adapters(replace(spec, capabilities=(read, changed)))
    assert [r.status for r in checks if r.check_id == "CW-ADP-01"] == ["pass", "fail"]


def test_history(store):
    d = Desk(store, change=names)
    for name in ("M-1001", "M-01001", "m-1001"):
        run = d.run(subject=name)
        loan = run.act("lend_tool", dict(LEND, member_id=name), key=name)
        ref = events.subject_ref(d.platform.signer, tenant=CLERK.tenant, subject=name)
        assert ref.endswith(d.platform.signer.tag("subject", f"{CLERK.tenant}|{name}"))
        assert events.hold_target(ref) == events.hold_target(
            events.subject_ref(d.platform.signer, tenant=CLERK.tenant, subject="m-1001")
        )
        assert {e.run_id for e in store.events(subject_ref=ref)} == {run.run_id}
        assert store.action(loan.action_id).subject_tag == ref
    store.verify()
    first, second, third = store.actions()
    assert first.party_tag and first.party_tag == second.party_tag == third.party_tag
    assert first.party_tag not in {first.subject_tag, second.subject_tag, third.subject_tag}
