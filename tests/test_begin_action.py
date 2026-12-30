"""Everything that can change after the decision is read again when the action starts.

Between the guard's last look and the start lies a call to a credential broker. In these
tests somebody does something in that moment, which is where a red team and an outside
review both got through.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from causeway.contracts.human import DecisionOutcome
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    ApprovalRequired,
    CausewayError,
    CredentialUnavailable,
    DelegationExpired,
    FactUnavailable,
    NotExecuted,
    PolicyDenied,
)
from causeway.evidence import events
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import LEND, SECOND_LEAD, Desk
from store_helpers import (
    NOW,
    approval_for,
    begin,
    move,
    proposed,
    record,
    vote_event,
    vote_on,
)

S = ActionStatus
AnyStore = MemoryStore | SqliteStore


def meanwhile(desk: Desk, happens: Callable[[], object]) -> None:
    """Do this once, while the broker is minting the credential."""

    def once() -> None:
        desk.broker.when_asked = lambda: None
        happens()

    desk.broker.when_asked = once


def test_wait_during_mint(desk: Desk) -> None:
    run = desk.run()
    meanwhile(desk, lambda: desk.waiting(run=desk.run(run_id=run.run_id)))
    assert run.act("lend_tool", LEND, key="loan").verified
    assert len(desk.events(events.ACTION_STARTED)) == len(desk.queue()) == 1


def deny(desk: Desk, pause: ApprovalRequired) -> None:
    desk.vote(pause.approval_id, SECOND_LEAD, DecisionOutcome.DENIED)


def switch(scope: str) -> Callable[[Desk, ApprovalRequired], None]:
    return lambda desk, pause: desk.store.set_switch(scope, off=True, by="ops", reason="stop")


LATE: dict[str, tuple[Callable[[Desk, ApprovalRequired], None], str, S]] = {
    "a reviewer says no": (deny, "approval_denied", S.DENIED),
    "everything is switched off": (switch("all"), "kill_switch", S.STALE),
    "the tenant is switched off": (switch("tenant:brook-street"), "kill_switch", S.STALE),
    "the domain is switched off": (switch("domain:lending"), "kill_switch", S.STALE),
    "the capability is switched off": (
        switch("capability:refund_deposit"),
        "kill_switch",
        S.STALE,
    ),
    "the window closes": (lambda desk, pause: desk.wait(hours=4), "approval_expired", S.STALE),
}


@pytest.mark.parametrize("what", LATE)
def test_what_is_on_file_before_the_start_wins(desk: Desk, what: str) -> None:
    happens, reason, status = LATE[what]
    _, pause = desk.approved()
    meanwhile(desk, lambda: happens(desk, pause))
    assert desk.refused(lambda: desk.resume(pause)) == reason
    assert desk.status(pause.action_id) is status
    assert not desk.events(events.ACTION_STARTED) and not desk.library.landed


def test_a_cancelled_run_starts_nothing(desk: Desk) -> None:
    run, pause = desk.approved()
    meanwhile(desk, run.end)
    assert desk.refused(lambda: desk.resume(pause)) == "run_ended"
    assert not desk.events(events.ACTION_STARTED)


def test_a_vote_that_ran_out_is_not_spent(desk: Desk) -> None:
    _, pause = desk.approved()
    item, votes, _ = desk.store.approval(pause.approval_id)
    assert votes[0].expires_at == item.expires_at
    desk.wait(seconds=int((item.expires_at - desk.now).total_seconds()) - 1)
    meanwhile(desk, lambda: desk.wait(seconds=1))
    assert desk.refused(lambda: desk.resume(pause)) == "approval_expired"
    assert desk.status(pause.action_id) is S.STALE and not desk.library.landed


def test_a_credential_that_ran_out_starts_nothing(desk: Desk) -> None:
    _, pause = desk.approved()
    mint = desk.broker.mint

    def slowly(**asked: Any) -> Any:
        grant = mint(**asked)
        desk.wait(minutes=3)
        return grant

    desk.broker.mint = slowly  # type: ignore[method-assign]
    assert desk.refused(lambda: desk.resume(pause)) == "credential_unavailable"
    assert desk.status(pause.action_id) is S.WAITING
    desk.broker.mint = mint  # type: ignore[method-assign]
    assert desk.resume(pause).verified is True


def test_a_credential_that_ran_out_after_the_start_is_not_used(desk: Desk) -> None:
    """The start is on file and nothing was sent. That is certain, so it says so."""
    begins = desk.store.begin_action

    def then_slow(*asked: Any, **how: Any) -> Any:
        done = begins(*asked, **how)
        desk.wait(minutes=3)
        return done

    desk.store.begin_action = then_slow
    with pytest.raises(NotExecuted):
        desk.run().act("lend_tool", LEND, key="k")
    (record_,) = desk.store.actions()
    assert record_.status is S.NOT_EXECUTED and not desk.library.landed
    assert desk.why(record_.intent.action_id) == "credential_unavailable"
    desk.store.begin_action = begins
    assert desk.run().act("lend_tool", LEND, key="k").verified is True


def test_the_start_is_stamped_with_the_time_it_happened(desk: Desk) -> None:
    meanwhile(desk, lambda: desk.wait(seconds=50))
    receipt = desk.run().act("lend_tool", LEND, key="k")
    assert receipt.executed_at == desk.now


# -- the store on its own ----------------------------------------------------------


def put(store: AnyStore, *votes: Callable[[Any], Any], quorum: int = 1) -> tuple[Any, Any]:
    item = record()
    store.create_action(item, proposed(item))
    approval = approval_for(item)
    approval = replace(approval, requirement=replace(approval.requirement, quorum=quorum))
    move(store, item, "human.approval_requested", approval=approval)
    for cast in votes:
        vote = cast(approval)
        store.add_vote(vote, vote_event(approval, vote.approver_id, vote.outcome))
    return item, approval


def refuses(store: AnyStore, item: Any, approval: Any, **how: Any) -> CausewayError:
    """Try to start, and check that nothing at all was written."""
    before = store.head()
    expected = how.pop("status", S.WAITING)
    how |= {"revision": 1, "approval_id": approval.approval_id}
    with pytest.raises(CausewayError) as caught:
        begin(store, item, **how)
    assert store.head() == before
    assert store.action(item.intent.action_id).status is expected
    assert store.approval(approval.approval_id)[2] is False
    return caught.value


def yes(who: str, **changes: Any) -> Callable[[Any], Any]:
    return lambda approval: vote_on(approval, who, **changes)


def test_a_quorum_is_counted_on_votes_that_are_good_now(store: AnyStore) -> None:
    short = yes("s.okafor", expires_at=NOW + timedelta(minutes=1))
    item, approval = put(store, short, yes("t.brandt"), quorum=2)
    later: datetime = NOW + timedelta(minutes=1)
    assert isinstance(refuses(store, item, approval, now=later), ApprovalRequired)
    begin(store, item, revision=1, approval_id=approval.approval_id)


def test_no_vote_and_one_no_start_nothing(store: AnyStore) -> None:
    assert isinstance(refuses(store, *put(store)), ApprovalRequired)
    no = yes("t.brandt", outcome=DecisionOutcome.DENIED)
    refusal = refuses(store, *put(store, yes("s.okafor"), no), status=S.DENIED)
    assert isinstance(refusal, PolicyDenied) and refusal.reason_code == "approval_denied"


@pytest.mark.parametrize(
    ("ends", "error"),
    [("grant_expires_at", CredentialUnavailable), ("facts_expire_at", FactUnavailable)],
)
def test_what_the_decision_rests_on_must_still_be_good(
    store: AnyStore, ends: str, error: type[CausewayError]
) -> None:
    item, approval = put(store, yes("s.okafor"))
    assert isinstance(refuses(store, item, approval, **{ends: NOW}), error)
    ends_later = {ends: NOW + timedelta(microseconds=1)}
    begin(store, item, revision=1, approval_id=approval.approval_id, **ends_later)


def test_an_envelope_must_be_live_unless_an_approval_carries_it(store: AnyStore) -> None:
    item = record(resource="acct-10")
    store.create_action(item, proposed(item))
    late = item.delegation.body.expires_at
    with pytest.raises(DelegationExpired):
        begin(store, item, now=late)
    begin(store, item, now=late - timedelta(microseconds=1))
    waited, approval = put(store, yes("s.okafor"))
    begin(store, waited, revision=1, approval_id=approval.approval_id, now=late)


@pytest.mark.parametrize("who", ["p.moreau", "s.okafor"], ids=["the asker", "the approver"])
def test_a_conflicting_step_taken_meanwhile_counts(store: AnyStore, who: str) -> None:
    item, approval = put(store, yes("s.okafor"))
    other = record(capability="set_up_payee", principal_id=who)
    store.create_action(other, proposed(other))
    refusal = refuses(store, item, approval, conflicts_with=frozenset({"set_up_payee"}))
    assert refusal.reason_code == "separation_of_duties"
    move(store, other, "policy.denied")
    begin(
        store,
        item,
        revision=1,
        approval_id=approval.approval_id,
        conflicts_with=frozenset({"set_up_payee"}),
    )


def test_the_clock_is_read_inside_the_transaction(store: AnyStore) -> None:
    """Another process may hold the lock for a while. A time read before is then old."""
    item = record()
    store.create_action(item, proposed(item))
    inside = []

    def clock() -> datetime:
        inside.append(store._db is not None and store._db.in_transaction)
        return NOW

    begin(store, item, clock=clock)
    assert inside == [True, True]


def test_a_waiver_that_ended_before_the_start(store: AnyStore) -> None:
    item, approval = put(store, yes("s.okafor"))
    refusal = refuses(store, item, approval, waiver_ends_at=NOW)
    assert isinstance(refusal, PolicyDenied) and refusal.reason_code == "waiver_ended"
    assert "ask again" in str(refusal)
    begin(
        store, item, revision=1, approval_id=approval.approval_id,
        waiver_ends_at=NOW + timedelta(microseconds=1),
    )


def test_a_started_payment_blocks_an_alias(desk: Desk) -> None:
    from guard_kit import REFUND
    from test_one_spelling import member

    book = Desk(desk.store, change=member(r"[Mm]-\d+"))
    _, first = book.approved()
    alias = "m-01001"
    _, second = book.approved(run=book.run(subject=alias),
                              arguments=dict(REFUND, member_id=alias), key="new")

    def during() -> None:
        book.library.before = lambda: None
        assert book.refused(lambda: book.resume(second)) == "outcome_open"

    book.library.before = during
    assert book.resume(first).verified
    assert len(book.library.grants) == 1


def test_history_outlasts_the_grant(store: AnyStore) -> None:
    item, approval = put(store, yes("s.okafor"))
    expiry = NOW + timedelta(seconds=1)
    samples = iter([NOW, expiry])
    error = refuses(store, item, approval, clock=lambda: next(samples), grant_expires_at=expiry)
    assert isinstance(error, CredentialUnavailable)
