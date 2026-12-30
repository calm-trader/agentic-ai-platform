"""The ``Store`` contract, run over both stores. A third store must pass this file."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import DataClass
from causeway.contracts.limits import LimitScope
from causeway.contracts.store import ActionStatus, ChainHead, Store
from causeway.errors import (
    ContractViolation,
    DigestMismatch,
    EvidenceChainBroken,
    KeyConflict,
    LimitReached,
    ReplayDetected,
    StoreUnavailable,
)
from causeway.evidence import events
from causeway.life.action import TABLE
from causeway.stores import MemoryStore, SqliteStore
from store_helpers import (
    NOW,
    SIGNER,
    SUBJECT,
    approval_for,
    asked,
    begin,
    check,
    draft,
    facts_for,
    move,
    proposed,
    reader,
    receipt_for,
    record,
    review,
    started,
    vote_event,
    vote_on,
)

AnyStore = MemoryStore | SqliteStore


class Clock:
    """A clock the test moves."""

    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> Any:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path, clock: Clock) -> Iterator[AnyStore]:
    made: AnyStore = (
        MemoryStore(clock=clock)
        if request.param == "memory"
        else SqliteStore(tmp_path / "s.db", clock=clock)
    )
    with made:
        yield made


def unchanged(store: AnyStore, action: Callable[[], Any], error: type[Exception]) -> None:
    """``action`` is refused, and no table is different afterwards."""

    def dump() -> list[str]:
        with store._reading() as db:
            return list(db.iterdump())

    before = dump()
    with pytest.raises(error):
        action()
    assert dump() == before


def waiting(store: AnyStore) -> tuple[Any, Any]:
    """An action waiting for one approval."""
    item = record()
    store.create_action(item, proposed(item))
    approval = approval_for(item)
    move(store, item, "human.approval_requested", approval=approval)
    return item, approval


# -- actions ------------------------------------------------------------------


def test_both_stores_satisfy_the_protocol(store: AnyStore) -> None:
    assert isinstance(store, Store)
    assert store.durable is isinstance(store, SqliteStore)


def test_an_action_comes_back_equal_and_still_verifies(store: AnyStore) -> None:
    item = record()
    store.create_action(item, proposed(item))
    back = store.action(item.intent.action_id)
    assert back == item
    assert back.intent.digest == item.intent.digest
    assert isinstance(back.intent.arguments["amount"], Decimal)
    signed = back.delegation
    assert SIGNER.verify("delegation", signed.body, signed.signature, signed.key_id)


def test_a_nonce_buys_one_action(store: AnyStore) -> None:
    first = record()
    store.create_action(first, proposed(first))
    second = replace(record(), delegation=first.delegation)
    unchanged(store, lambda: store.create_action(second, proposed(second)), ReplayDetected)


def test_a_bad_event_undoes_the_action_it_came_with(store: AnyStore) -> None:
    item = record()
    bad = [*proposed(item), draft(events.ACTION_PROPOSED, payload={"amount": "40.10"})]
    unchanged(store, lambda: store.create_action(item, bad), ContractViolation)
    store.create_action(item, proposed(item))  # the nonce was not spent either


def test_a_new_action_must_be_new(store: AnyStore) -> None:
    item = replace(record(), facts=facts_for(ActionStatus.SUCCEEDED))
    unchanged(store, lambda: store.create_action(item, asked(item)), ContractViolation)


@pytest.mark.parametrize("tag", ["", " ", None], ids=["empty", "blank", "absent"])
def test_missing_request_tag(store: AnyStore, tag: Any) -> None:
    def payment(amount: int) -> Any:
        return replace(record(idempotency_key="k", amount=Decimal(amount),
                              arguments={"amount": amount}), request_tag=tag)

    first, changed = payment(40), payment(50)
    store.create_action(first, asked(first))
    move(store, first, "policy.denied")
    unchanged(store, lambda: store.create_action(changed, asked(changed)), KeyConflict)


@pytest.mark.parametrize("freed_by", [ActionStatus.DENIED, ActionStatus.NOT_EXECUTED])
def test_a_key_is_held_until_it_is_certain_nothing_happened(
    store: AnyStore, freed_by: ActionStatus
) -> None:
    first = replace(record(idempotency_key="k"), request_tag="payment")
    store.create_action(first, asked(first))
    find = lambda: store.action_by_key(  # noqa: E731
        tenant="northwind", capability="pay", principal_id="p.moreau", key="k"
    )
    rival = replace(record(idempotency_key="k"), request_tag="payment")

    def blocked() -> None:
        unchanged(store, lambda: store.create_action(rival, asked(rival)), ContractViolation)

    blocked()
    if freed_by is ActionStatus.DENIED:
        move(store, first, "policy.denied")
    else:
        begin(store, first)
        blocked()
        move(store, first, "tool.action_unknown")
        blocked()
        assert find() == store.action(first.intent.action_id)
        move(store, first, "tool.action_reconciled", payload={"landed": False})
    assert find() is None
    store.create_action(rival, asked(rival))
    assert find() == rival


@pytest.mark.parametrize("other", [{"tenant": "southwind"}, {"principal_id": "q.adeyemi"}])
def test_nobody_can_sit_on_someone_elses_key(store: AnyStore, other: dict[str, str]) -> None:
    theirs = record(idempotency_key="k", **other)
    store.create_action(theirs, asked(theirs))
    mine = record(idempotency_key="k")
    store.create_action(mine, asked(mine))
    found = store.action_by_key(
        tenant="northwind", capability="pay", principal_id="p.moreau", key="k"
    )
    assert found == mine


def test_only_listed_transitions_are_possible(store: AnyStore) -> None:
    for source in ActionStatus:
        allowed = {row.target for row in TABLE if source in row.sources.split()
                   and row.event != "conflict"}
        for target in ActionStatus:
            if target in allowed and target is not ActionStatus.STARTED:
                continue
            item = record()
            store.create_action(item, asked(item))
            with store._transaction() as db:
                store._save_action(db, replace(item, facts=facts_for(source)))

            def go(item: Any = item) -> None:
                current = store.action(item.intent.action_id)
                store.move_action(item.intent.action_id, revision=current.revision, events=[])

            unchanged(store, go, ContractViolation)


def test_what_was_judged_cannot_be_changed(store: AnyStore) -> None:
    item = record()
    store.create_action(item, asked(item))
    for name in ("intent", "delegation", "agent_note", "created_at", "approval_id"):

        def change(name: str = name) -> None:
            move(store, item, "policy.denied", **{name: None})

        unchanged(store, change, ContractViolation)


def test_a_receipt_survives(store: AnyStore) -> None:
    item = record()
    store.create_action(item, asked(item))
    item = begin(store, item, decision_id="d1", obligations=frozenset({"x"}), signals={"p": 0.125})
    receipt = replace(receipt_for(item), build=item.intent.build)
    move(store, item, "tool.action_succeeded", receipt=receipt)
    back = store.action(item.intent.action_id)
    assert back.receipt == receipt
    assert (back.decision_id, back.obligations, back.signals) == ("d1", {"x"}, {"p": 0.125})


def test_actions_are_filtered_and_oldest_first(store: AnyStore) -> None:
    items = [record(resource=r) for r in ("a", "b", "a")]
    for item in items:
        store.create_action(item, asked(item))
    begin(store, items[2])
    ids = lambda **f: [r.intent.action_id for r in store.actions(**f)]  # noqa: E731
    assert ids() == [i.intent.action_id for i in items]
    assert ids(resource="a", tenant="northwind") == [
        items[0].intent.action_id,
        items[2].intent.action_id,
    ]
    assert ids(status=ActionStatus.STARTED) == [items[2].intent.action_id]
    assert ids(tenant="southwind") == []


# -- begin_action -------------------------------------------------------------


def test_begin_writes_the_start_before_anything_runs(store: AnyStore) -> None:
    item = record()
    store.create_action(item, proposed(item))
    assert begin(store, item).status is ActionStatus.STARTED
    assert store.events()[-1].event_type == events.ACTION_STARTED
    unchanged(store, lambda: begin(store, item), ReplayDetected)


def test_begin_accepts_only_its_own_start_event(store: AnyStore) -> None:
    item, other = record(), record()
    store.create_action(item, asked(item))
    for event in (started(other), draft(events.ACTION_PROPOSED)):
        unchanged(store, lambda event=event: begin(store, item, event=event), ContractViolation)


def test_an_approval_is_spent_once(store: AnyStore) -> None:
    item, approval = waiting(store)
    use = {"revision": 1, "approval_id": approval.approval_id}
    store.add_vote(vote_on(approval), vote_event(approval))
    assert store.approvals(queue="payments") == (approval,)
    begin(store, item, **use)
    assert store.approval(approval.approval_id)[2] is True
    assert store.approvals() == ()
    unchanged(store, lambda: begin(store, item, **use), ReplayDetected)
    unchanged(
        store,
        lambda: store.add_vote(vote_on(approval, "t.brandt"), vote_event(approval)),
        ReplayDetected,
    )


def test_a_waiting_action_cannot_start_without_its_approval(store: AnyStore) -> None:
    item, _ = waiting(store)
    unchanged(store, lambda: begin(store, item, revision=1), ContractViolation)


def test_an_approval_does_not_fit_another_action(store: AnyStore) -> None:
    _, approval = waiting(store)
    other = record()
    store.create_action(other, asked(other))
    unchanged(
        store, lambda: begin(store, other, approval_id=approval.approval_id), DigestMismatch
    )


def test_a_review_after_the_fact_authorises_nothing(store: AnyStore) -> None:
    item = record()
    store.create_action(item, asked(item))
    later = approval_for(item, after_the_fact=True)
    review(store, later)
    unchanged(
        store, lambda: begin(store, item, approval_id=later.approval_id), ContractViolation
    )


# -- limits -------------------------------------------------------------------


def started_payment(store: AnyStore, amount: str, **changes: Any) -> Any:
    now = changes.pop("now", NOW)
    changes.setdefault("resource", f"payment-{changes.get('principal_id', '')}-{amount}")
    item = record(amount=Decimal(amount), **changes)
    store.create_action(item, asked(item))
    begin(store, item, now=now)
    return item


def attempt(store: AnyStore, amount: str, now: Any = NOW, **limit: Any) -> None:
    scope = limit.pop("scope", LimitScope.PRINCIPAL)
    changes = limit.pop("changes", {})
    item = record(amount=Decimal(amount), **changes)
    store.create_action(item, asked(item))
    begin(store, item, limits=[check(item, scope, **limit)], now=now)


def test_an_amount_limit_adds_up_exactly(store: AnyStore) -> None:
    started_payment(store, "0.1")
    started_payment(store, "0.2")
    with pytest.raises(LimitReached):
        attempt(store, "0.71", max_amount=Decimal("1.0"))
    attempt(store, "0.70", max_amount=Decimal("1.0"))  # floats would refuse this


def test_the_action_itself_counts(store: AnyStore) -> None:
    with pytest.raises(LimitReached):
        attempt(store, "101", max_amount=Decimal(100))
    with pytest.raises(LimitReached):
        attempt(store, "1", max_amount=Decimal("0.5"))


def test_an_unknown_outcome_counts_and_a_certain_no_does_not(store: AnyStore) -> None:
    item = started_payment(store, "90")
    move(store, item, "tool.action_unknown")
    with pytest.raises(LimitReached):
        attempt(store, "20", max_amount=Decimal(100))
    move(store, item, "tool.action_reconciled", payload={"landed": False})
    attempt(store, "20", max_amount=Decimal(100))


def test_the_window_slides_from_the_start_time(store: AnyStore) -> None:
    started_payment(store, "90", now=NOW - timedelta(days=1))
    with pytest.raises(LimitReached):
        attempt(store, "20", now=NOW - timedelta(seconds=1), max_amount=Decimal(100))
    attempt(store, "20", max_amount=Decimal(100))


def test_a_payment_from_a_fast_clock_still_counts(store: AnyStore) -> None:
    started_payment(store, "90", now=NOW + timedelta(minutes=5))
    with pytest.raises(LimitReached):
        attempt(store, "20", max_amount=Decimal(100))


@pytest.mark.parametrize(
    ("scope", "field"),
    [
        (LimitScope.PRINCIPAL, "principal_id"),
        (LimitScope.SUBJECT, "subject"),
        (LimitScope.RESOURCE, "resource"),
        (LimitScope.TENANT, "tenant"),
    ],
)
def test_each_scope_adds_up_only_its_own(store: AnyStore, scope: LimitScope, field: str) -> None:
    for extra in ({field: "someone-else"}, {"capability": "other"}):
        item = started_payment(store, "90", **{"resource": "acct-9", **extra})
        move(store, item, "tool.action_succeeded")
    attempt(store, "20", scope=scope, max_amount=Decimal(100))
    move(store, store.actions()[-1], "tool.action_succeeded")
    with pytest.raises(LimitReached):
        attempt(store, "90", scope=scope, max_amount=Decimal(100))


def test_amounts_are_per_currency_and_counts_are_not(store: AnyStore) -> None:
    started_payment(store, "90", currency="USD")
    attempt(store, "20", max_amount=Decimal(100))
    with pytest.raises(LimitReached):
        attempt(store, "1", changes={"currency": "GBP"}, max_count=2)


def test_a_negative_amount_makes_no_headroom(store: AnyStore) -> None:
    started_payment(store, "90")
    started_payment(store, "-500")
    with pytest.raises(LimitReached):
        attempt(store, "20", max_amount=Decimal(100))
    with pytest.raises(ContractViolation):
        attempt(store, "-20", max_amount=Decimal(100))


def test_the_checked_amount_must_be_the_real_one(store: AnyStore) -> None:
    item = record(amount=Decimal(900))
    store.create_action(item, asked(item))
    honest = check(item, max_amount=Decimal(100))
    for lie in ({"amount": Decimal(1)}, {"key": "nobody"}, {"tenant": "x"}, {"currency": "USD"}):
        false = replace(honest, **lie)
        unchanged(
            store, lambda false=false: begin(store, item, limits=[false]), ContractViolation
        )


def test_a_missing_amount_cannot_pass_an_amount_limit(store: AnyStore) -> None:
    item = record(amount=None, currency=None)
    store.create_action(item, asked(item))
    unchanged(
        store,
        lambda: begin(store, item, limits=[check(item, max_amount=Decimal(100))]),
        ContractViolation,
    )


def test_a_reached_limit_leaves_the_approval_usable(store: AnyStore) -> None:
    item, approval = waiting(store)
    use = {"revision": 1, "approval_id": approval.approval_id}
    store.add_vote(vote_on(approval), vote_event(approval))
    unchanged(
        store,
        lambda: begin(store, item, limits=[check(item, max_amount=Decimal(1))], **use),
        LimitReached,
    )
    begin(store, item, **use)


def test_spend_reports_and_changes_nothing(store: AnyStore) -> None:
    item = started_payment(store, "90")
    day = check(item, max_amount=Decimal(1))
    assert store.spend([day], now=NOW) == {"p.moreau": (Decimal(90), 1)}
    assert store.spend([day], now=NOW + timedelta(days=2)) == {"p.moreau": (Decimal(0), 0)}


# -- approvals ----------------------------------------------------------------


def test_votes_come_back_signed_and_one_per_person(store: AnyStore) -> None:
    _, approval = waiting(store)
    first, second = vote_on(approval), vote_on(approval, "t.lindqvist")
    store.add_vote(first, vote_event(approval))
    unchanged(store, lambda: store.add_vote(first, vote_event(approval)), ContractViolation)
    store.add_vote(second, vote_event(approval, "t.lindqvist"))
    item, votes, spent = store.approval(approval.approval_id)
    assert (item, votes, spent) == (approval, (first, second), False)
    assert item.packet.digest == approval.packet_digest
    for vote in votes:
        assert SIGNER.verify("vote", vote.signed_body(), vote.signature, vote.key_id)


def test_only_a_yes_that_lapsed_can_be_renewed(store: AnyStore) -> None:
    """Judged by the time on the new vote, in the transaction that adds it."""
    _, approval = waiting(store)
    first = vote_on(approval)
    store.add_vote(first, vote_event(approval))
    early = vote_on(approval, decided_at=first.expires_at - timedelta(microseconds=1))
    unchanged(store, lambda: store.add_vote(early, vote_event(approval)), ContractViolation)
    later = {"decided_at": first.expires_at, "expires_at": first.expires_at + timedelta(hours=1)}
    second = vote_on(approval, **later)
    store.add_vote(second, vote_event(approval))
    assert store.approval(approval.approval_id)[1] == (first, second)
    # The renewed one stands now, and the lapsed one does not open the door again.
    unchanged(store, lambda: store.add_vote(second, vote_event(approval)), ContractViolation)


@pytest.mark.parametrize("afterwards", [False, True])
def test_a_no_and_the_answer_to_a_review_are_final(store: AnyStore, afterwards: bool) -> None:
    item, approval = waiting(store)
    if afterwards:
        approval = approval_for(item, after_the_fact=True)
        review(store, approval)
    said = DecisionOutcome.APPROVED if afterwards else DecisionOutcome.DENIED
    store.add_vote(vote_on(approval, outcome=said), vote_event(approval, outcome=said))
    much_later = {"decided_at": NOW + timedelta(days=9), "expires_at": NOW + timedelta(days=10)}
    for outcome in (DecisionOutcome.APPROVED, DecisionOutcome.DENIED):
        vote = vote_on(approval, outcome=outcome, **much_later)
        unchanged(
            store,
            lambda vote=vote: store.add_vote(vote, vote_event(approval, outcome=vote.outcome)),
            ContractViolation,
        )


def test_a_vote_about_something_else_is_refused(store: AnyStore) -> None:
    _, approval = waiting(store)
    for name in ("action_digest", "packet_digest"):
        vote = vote_on(approval, **{name: "sha256:0"})
        unchanged(
            store, lambda vote=vote: store.add_vote(vote, vote_event(approval)), DigestMismatch
        )


def test_an_approval_needs_the_action_it_describes(store: AnyStore) -> None:
    item = record()
    wait = events.APPROVAL_REQUESTED
    alone = approval_for(item)
    unchanged(store, lambda: move(store, item, wait, approval=alone), ContractViolation)
    store.create_action(item, asked(item))
    wrong = approval_for(item, action_digest="sha256:0")
    unchanged(store, lambda: move(store, item, wait, approval=wrong), DigestMismatch)


def test_unknown_ids_are_errors_not_none(store: AnyStore) -> None:
    for call in (store.action, store.approval):
        with pytest.raises(ContractViolation):
            call("nope")
    assert store.load_run("nope") is None


# -- evidence -----------------------------------------------------------------


def test_events_chain_and_filter(store: AnyStore) -> None:
    assert store.head() == ChainHead(0, None)
    first = store.append(draft(events.RUN_STARTED, payload={"workflow": "w"}))
    second = store.append(draft(events.RUN_STARTED, "run-2", subject_ref=SUBJECT))
    assert store.events() == (first, second)
    assert store.events(run_id="run-2") == store.events(subject_ref=SUBJECT) == (second,)
    assert second.prev_hash == first.event_hash
    assert store.head() == ChainHead(2, second.event_hash)
    store.verify()


def test_a_short_protected_value_cannot_be_guessed_from_its_digest(store: AnyStore) -> None:
    first, second = (
        store.append(draft(events.MODEL_CALLED, protected={"pin": "pin-1234"})) for _ in range(2)
    )
    assert first.protected_digest != second.protected_digest
    assert "pin-1234" not in repr(store.events())


def test_a_protected_read_is_recorded(store: AnyStore) -> None:
    event = store.append(
        draft(events.MODEL_CALLED, protected={"pin": "1234"}, subject_ref=SUBJECT)
    )
    assert event.protected_ref is not None
    ref = event.protected_ref
    unchanged(store, lambda: store.protected(ref, reader=reader(), reason=" "), ContractViolation)
    for tenant in ("southwind", events.PLATFORM):
        with pytest.raises(ContractViolation, match="another tenant"):
            store.protected(ref, reader=reader(tenant=tenant), reason="audit")
        tried = store.events()[-1]
        assert (tried.event_type, tried.tenant) == (events.POLICY_DENIED, event.tenant)
    assert store.protected(ref, reader=reader(), reason="case 7 review") == {"pin": "1234"}
    read = store.events()[-1]
    assert (read.event_type, read.actor, read.subject_ref) == (
        events.PROTECTED_READ,
        "a.diallo",
        SUBJECT,
    )
    assert "case 7" not in repr(read)


def test_disposal_leaves_the_chain_whole(store: AnyStore, clock: Clock) -> None:
    def add(run_id: str, kind: str | None) -> str:
        ref = store.append(
            draft(events.MODEL_CALLED, run_id, protected={"x": kind}, retention_class=kind)
        ).protected_ref
        assert ref is not None
        return ref

    forever = add("r1", None)
    store.use_default_retention("1y", days={"1y": 365})
    old, held, other = add("r1", "1y"), add("r2", "1y"), add("r1", "7y")
    clock.now += timedelta(days=400)
    recent = add("r1", "1y")
    store.set_hold(run_id="r2", hold_id="h1", active=True, authority="counsel")
    store.set_hold(run_id="r2", hold_id="h2", active=True, authority="counsel")

    def dispose() -> int:
        return store.dispose(
            before=clock.now - timedelta(days=365), retention_class="1y", authority="schedule-3"
        )

    def readable(ref: str) -> bool:
        try:
            store.protected(ref, reader=reader(), reason="test")
        except ContractViolation:
            return False
        return True

    assert dispose() == 1
    assert [readable(r) for r in (old, held, other, forever, recent)] == [False, *[True] * 4]
    store.verify()
    # Every hold has to go, not only one of them.
    store.set_hold(run_id="r2", hold_id="h1", active=False, authority="counsel")
    assert dispose() == 0
    store.set_hold(run_id="r2", hold_id="h2", active=False, authority="counsel")
    assert dispose() == 1
    assert not readable(held)
    store.verify()
    with pytest.raises(ContractViolation):
        store.set_hold(run_id="r2", hold_id="h2", active=False, authority="counsel")


def test_a_large_disposal_is_recorded_in_full(store: AnyStore, clock: Clock) -> None:
    store.use_default_retention("1y", days={"1y": 365})
    for _ in range(501):
        store.append(draft(events.MODEL_CALLED, protected={}, retention_class="1y"))
    clock.now += timedelta(days=366)
    cutoff = clock.now - timedelta(days=365)
    assert store.dispose(before=cutoff, retention_class="1y", authority="s") == 501
    setup, *batches = store.events(run_id=events.PLATFORM)
    assert setup.event_type == events.CHECKPOINT and setup.run_rows
    assert [e.payload["count"] for e in batches
            if e.event_type == events.PROTECTED_DISPOSED] == [500, 1]
    store.verify()


# -- tampering ----------------------------------------------------------------


def three_events(store: AnyStore) -> None:
    for number in range(3):
        store.append(
            draft(events.RUN_FINISHED, payload={"steps": number}, protected={"n": number})
        )
    store.verify()


@pytest.mark.parametrize("sequence", [1, 2, 3])
@pytest.mark.parametrize(
    "change",
    [
        "payload = '{\"steps\":99}'",
        "actor = 'someone-else'",
        "recorded_at = '2020-01-01T00:00:00.000000Z'",
        "subject_ref = NULL, retention_class = 'x'",
        "protected_digest = 'sha256:0'",
        "event_hash = 'sha256:0'",
    ],
)
def test_editing_any_event_is_detected(store: AnyStore, sequence: int, change: str) -> None:
    three_events(store)
    with store._transaction() as db:
        db.execute("DROP TRIGGER events_no_update")
        db.execute(f"UPDATE events SET {change} WHERE sequence = ?", (sequence,))
    with pytest.raises(EvidenceChainBroken):
        store.verify()


@pytest.mark.parametrize("sequence", [1, 2])
def test_removing_an_event_is_detected(store: AnyStore, sequence: int) -> None:
    three_events(store)
    with store._transaction() as db:
        db.execute("DROP TRIGGER events_no_delete")
        db.execute("DELETE FROM protected")
        db.execute("DELETE FROM events WHERE sequence = ?", (sequence,))
    with pytest.raises(EvidenceChainBroken, match="missing"):
        store.verify()


@pytest.mark.parametrize(
    "change",
    ["DELETE FROM protected WHERE rowid = 2", "UPDATE protected SET payload = '{\"n\":7}'"],
)
def test_protected_detail_cannot_be_changed_or_quietly_removed(
    store: AnyStore, change: str
) -> None:
    three_events(store)
    with store._transaction() as db:
        db.execute(change)
    with pytest.raises(EvidenceChainBroken, match="protected detail"):
        store.verify()


def test_a_disposal_cannot_be_forged_through_the_api(store: AnyStore) -> None:
    for kind in sorted(events.STORE_ONLY):
        unchanged(store, lambda kind=kind: store.append(draft(kind)), ContractViolation)


def test_ordinary_code_cannot_rewrite_evidence(store: AnyStore) -> None:
    three_events(store)
    for statement in ("UPDATE events SET actor = 'x'", "DELETE FROM events WHERE sequence = 3"):

        def run(statement: str = statement) -> None:
            with store._transaction() as db:
                db.execute(statement)

        unchanged(store, run, StoreUnavailable)


# -- runs, labels, switches ---------------------------------------------------


def test_a_checkpoint_keeps_its_types(store: AnyStore) -> None:
    state = {"total": Decimal("1.10"), "at": NOW, "receipt": receipt_for(record()), "t": (1, "a")}
    store.swap_run("run-1", state, was=None)
    assert store.load_run("run-1") == state
    store.swap_run("run-1", {"done": True}, was=state)
    assert store.load_run("run-1") == {"done": True}


def test_run_labels_only_grow(store: AnyStore) -> None:
    assert store.add_run_labels("run-1", frozenset({"a"})) == {"a"}
    assert store.add_run_labels("run-1", frozenset({"b"})) == {"a", "b"}
    assert store.add_run_labels("run-1", frozenset()) == {"a", "b"}
    assert store.add_run_labels("run-2", frozenset()) == frozenset()


def test_the_class_a_run_has_read_only_grows(store: AnyStore) -> None:
    assert store.raise_run_class("run-1") is DataClass.PUBLIC
    assert store.raise_run_class("run-1", DataClass.RESTRICTED) is DataClass.RESTRICTED
    assert store.raise_run_class("run-1", DataClass.INTERNAL) is DataClass.RESTRICTED
    assert store.raise_run_class("run-1") is DataClass.RESTRICTED
    assert store.raise_run_class("run-2") is DataClass.PUBLIC


def test_switches(store: AnyStore) -> None:
    scopes = ["all", "tenant:northwind", "capability:pay"]
    assert store.switched_off(scopes) is None
    store.set_switch("capability:pay", off=True, by="ops", reason="odd payments seen")
    store.set_switch("tenant:northwind", off=True, by="ops", reason="same")
    assert store.switched_off(scopes) == "tenant:northwind"
    store.set_switch("tenant:northwind", off=False, by="ops", reason="cleared")
    assert store.switched_off(scopes) == "capability:pay"
    assert "odd payments" not in repr(store.events())
    unchanged(
        store,
        lambda: store.set_switch("capabilty:pay", off=True, by="ops", reason="typo"),
        ContractViolation,
    )


# -- threads, closing ---------------------------------------------------------


def test_threads_race_for_the_last_headroom(store: AnyStore) -> None:
    items = [record(amount=Decimal(40), resource=f"payment-{n}") for n in range(12)]
    for item in items:
        store.create_action(item, asked(item))
    outcomes: list[str] = []
    barrier = threading.Barrier(len(items))

    def run(item: Any) -> None:
        barrier.wait()
        try:
            begin(store, item, limits=[check(item, max_amount=Decimal(100))])
            outcomes.append("won")
        except LimitReached:
            outcomes.append("lost")

    threads = [threading.Thread(target=run, args=(item,)) for item in items]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["lost"] * 10 + ["won"] * 2
    store.verify()


def test_a_closed_store_refuses(store: AnyStore) -> None:
    store.close()
    with pytest.raises(StoreUnavailable):
        store.append(draft(events.RUN_STARTED))


def test_an_interrupt_in_a_transaction_undoes_it(store: AnyStore) -> None:
    with pytest.raises(KeyboardInterrupt), store._transaction() as db:
        db.execute("INSERT INTO switches VALUES ('all')")
        raise KeyboardInterrupt
    assert store.switched_off(["all"]) is None


def test_a_full_disk_stops_the_action_and_leaves_nothing(store: AnyStore) -> None:
    item = record()
    store.create_action(item, asked(item))
    huge = {"signals": {f"s{n}": 0.5 for n in range(20000)}}
    pages = store._db.execute("PRAGMA page_count").fetchone()[0]  # type: ignore[union-attr]
    store._db.execute(f"PRAGMA max_page_count = {pages}")  # type: ignore[union-attr]
    unchanged(store, lambda: begin(store, item, **huge), StoreUnavailable)
    store._db.execute("PRAGMA max_page_count = 1000000")  # type: ignore[union-attr]
    begin(store, item, **huge)


def test_the_database_itself_refuses_a_second_live_key(store: AnyStore) -> None:
    """Even code that skipped the store's own check could not do it."""
    first = record(idempotency_key="k")
    store.create_action(first, asked(first))
    with store._transaction() as db, pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        db.execute(
            "INSERT INTO actions (action_id, action_digest, run_id, tenant, capability,"
            " principal_id, idempotency_key, status, body) VALUES"
            " ('z', 'd', 'r', 'northwind', 'pay', 'p.moreau', 'k', 'proposed', '{}')"
        )


def test_the_store_counts_the_argument_it_checked(store: AnyStore) -> None:
    item = record(amount=None, currency=None)
    store.create_action(item, asked(item))
    limit = replace(check(item, of="n", max_total=5), amount=Decimal(3))
    lie = replace(limit, amount=Decimal(1))
    unchanged(store, lambda: begin(store, item, limits=[lie]), ContractViolation)
    begin(store, item, limits=[limit])
    assert store.spend([limit], now=NOW)[limit.key] == (Decimal(3), 1)
    another = record(amount=None, currency=None)
    store.create_action(another, asked(another))
    unchanged(store, lambda: begin(store, another, limits=[limit]), LimitReached)


def test_unrelated_actions_do_not_lengthen_store_lookups() -> None:
    """Counting decoded records alone would miss a scan inside SQLite."""
    store = MemoryStore()
    store.use_default_retention("short", tag=SIGNER.tag)
    mine = replace(record(), subject_tag=SUBJECT)
    store.create_action(mine, proposed(mine))
    limit = check(mine, LimitScope.SUBJECT, max_count=2)
    db = store._db
    assert db is not None

    def steps() -> int:
        calls = 0

        def count() -> int:
            nonlocal calls
            calls += 1
            return 0

        # SQLite carries a partial interval across cached calls. Count each step
        # so rounding on several short statements cannot look like an extra scan.
        db.set_progress_handler(count, 1)
        try:
            store.people_behind(mine.intent.action_id, frozenset({"pay"}))
            store.refusal(mine.intent, "tag")
            store.denials(mine.intent)
            store.spend([limit], now=NOW)
            store.check_payment(mine.intent)
            store.marks_since(mine.intent.tenant, mine.intent.principal_id, SUBJECT, NOW)
        finally:
            db.set_progress_handler(None, 0)
        return calls

    steps()  # Prepare the same statements for both measurements.
    before = steps()
    for n in range(100):
        tag = f"{n:064x}"
        store.append(draft(events.DELEGATION_MINTED, run_id=f"run-{n}", subject_ref=tag))
        other = replace(
            record("elsewhere", subject="other", resource=f"other-{n}"), subject_tag=tag
        )
        store.create_action(other, [replace(proposed(other)[0], subject_ref=tag)])
        begin(store, other, event=replace(started(other), subject_ref=tag))
    assert steps() <= before + 200
