"""People who decide: how long a yes lasts, what an emergency shows, and who reviews it.

And the switches, which must stop what an agent reads as well as what it does.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from causeway.contracts.delegation import BreakGlass
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import DataClass
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    ApprovalRequired,
    CausewayError,
    ContractViolation,
    PolicyDenied,
    ReplayDetected,
)
from causeway.evidence import events
from causeway.knowledge.retrieval import Chunk
from guard_kit import (
    AUDITOR,
    AUTHORITY,
    CLERK,
    LEAD,
    NOTICE,
    NOW,
    READ,
    RULES,
    SECOND_LEAD,
    Desk,
    fields_only,
)

YES, NO = DecisionOutcome.APPROVED, DecisionOutcome.DENIED


def two_leads(store: Any) -> Desk:
    asks_two = fields_only(
        "refund_deposit", lambda c: replace(c, approval=replace(AUTHORITY, quorum=2))
    )
    return Desk(store, change=asks_two)


# -- a yes that ran out --------------------------------------------------------


def test_two_leads_half_an_hour_apart_can_release_an_action(store: Any) -> None:
    desk = two_leads(store)
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, LEAD)
    desk.wait(minutes=31)
    desk.vote(pause.approval_id, SECOND_LEAD)
    with pytest.raises(ApprovalRequired):
        desk.resume(pause)
    desk.vote(pause.approval_id, LEAD)
    assert desk.resume(pause).verified is True
    assert desk.library.grants[-1].approvers == ("lead-petra", "lead-yusuf")
    _, votes, _ = desk.store.approval(pause.approval_id)
    assert [vote.approver_id for vote in votes] == ["lead-petra", "lead-yusuf", "lead-petra"]
    assert len(desk.events(events.VOTE_CAST)) == 3
    desk.store.verify()


def test_one_person_who_renews_is_still_one_person(store: Any) -> None:
    desk = two_leads(store)
    _, pause = desk.waiting()
    for _ in range(3):
        desk.vote(pause.approval_id, LEAD)
        with pytest.raises(ReplayDetected):  # the last yes still counts
            desk.vote(pause.approval_id, LEAD)
        with pytest.raises(ApprovalRequired):
            desk.resume(pause)
        desk.wait(minutes=30)
    assert not desk.library.landed


def test_a_renewal_needs_a_new_look_at_the_same_packet(desk: Desk) -> None:
    _, pause = desk.approved()
    desk.wait(minutes=31)
    service = desk.platform.approvals
    digest = desk.store.approval(pause.approval_id)[0].packet_digest

    def again(shown: str) -> None:
        service.vote(
            approval_id=pause.approval_id,
            approver=replace(LEAD, authenticated_at=desk.now),
            outcome=YES,
            packet_digest=shown,
            now=desk.now,
        )

    with pytest.raises(ContractViolation, match="call look first"):
        again(digest)
    service.look(pause.approval_id, reader=SECOND_LEAD, reason="not the voter")
    with pytest.raises(ContractViolation, match="call look first"):
        again(digest)
    service.look(pause.approval_id, reader=LEAD, reason="to renew it")
    with pytest.raises(ContractViolation, match="different packet"):
        again("sha256:0")
    assert len(desk.store.approval(pause.approval_id)[1]) == 1
    again(digest)
    assert desk.resume(pause).verified is True


def test_a_yes_can_become_a_no_and_a_no_stays(desk: Desk) -> None:
    _, pause = desk.approved()
    desk.wait(minutes=31)
    desk.vote(pause.approval_id, LEAD, NO)
    desk.wait(minutes=31)
    with pytest.raises(ReplayDetected):
        desk.vote(pause.approval_id, LEAD, YES)
    desk.vote(pause.approval_id, SECOND_LEAD, YES)
    assert desk.refused(lambda: desk.resume(pause)) == "approval_denied"


def test_renewing_does_not_keep_an_approval_open(desk: Desk) -> None:
    _, pause = desk.waiting()
    desk.wait(hours=3, minutes=50)
    desk.vote(pause.approval_id)
    (vote,) = desk.store.approval(pause.approval_id)[1]
    assert vote.expires_at == NOW + timedelta(hours=4)
    desk.wait(minutes=10)
    with pytest.raises(ContractViolation, match="closed"):
        desk.vote(pause.approval_id)
    assert desk.refused(lambda: desk.resume(pause)) == "approval_expired"


# -- emergencies ---------------------------------------------------------------


def flooded(desk: Desk) -> tuple[Any, ApprovalRequired]:
    desk.library.facts["member_in_good_standing"] = False
    flood = BreakGlass("the cellar is flooding", CLERK.id, NOW + timedelta(days=1))
    return desk.waiting("send_notice", NOTICE, run=desk.run(emergency=flood), note="please")


def review_of(desk: Desk) -> str:
    (review,) = [i.approval_id for i in desk.store.approvals() if i.after_the_fact]
    return review


def test_the_packet_names_the_emergency_and_what_was_skipped(desk: Desk) -> None:
    _, pause = flooded(desk)
    item, _, _ = desk.store.approval(pause.approval_id)
    assert item.packet.waived_facts == ("member_in_good_standing",)
    assert item.packet.emergency == "the cellar is flooding"
    assert item.packet.digest == item.packet_digest
    for change in ({"waived_facts": ()}, {"emergency": None}):
        assert replace(item.packet, **change).digest != item.packet_digest
    desk.vote(pause.approval_id)
    desk.resume(pause)
    review, _, _ = desk.store.approval(review_of(desk))
    assert review.packet.waived_facts == item.packet.waived_facts
    assert review.packet.emergency == "the cellar is flooding"
    assert review.packet.agent_note == "please"  # the reason is not the agent's word


def test_an_ordinary_packet_names_no_emergency(desk: Desk) -> None:
    _, pause = desk.waiting()
    packet = desk.store.approval(pause.approval_id)[0].packet
    assert (packet.waived_facts, packet.emergency) == ((), None)


def test_whoever_approved_an_emergency_does_not_review_it(desk: Desk) -> None:
    """Also when their yes had lapsed, and somebody else's was the one that counted."""
    _, pause = flooded(desk)
    desk.vote(pause.approval_id, LEAD)
    desk.wait(minutes=31)
    desk.vote(pause.approval_id, SECOND_LEAD)
    desk.resume(pause)
    review = review_of(desk)
    waiting = desk.queue
    assert [entry.approval_id for entry in waiting()] == [review]
    for who in (LEAD, SECOND_LEAD):
        with pytest.raises(ContractViolation, match="cannot review"):
            desk.vote(review, who)
    third = replace(LEAD, id="lead-noor")
    desk.vote(review, third)
    desk.wait(days=2)
    tally = desk.platform.approvals.tally(review, reader=AUDITOR, now=desk.now)
    assert (tally.standing.value, tally.deciders) == ("approved", ("lead-noor",))
    with pytest.raises(ContractViolation, match="answered"):
        desk.vote(review, third)
    assert waiting() == ()  # answered, so it leaves the queue


def test_nobody_reviews_first_and_approves_second(desk: Desk) -> None:
    """A start that failed leaves the review open while the action still waits."""
    _, pause = flooded(desk)
    desk.vote(pause.approval_id, LEAD)
    desk.store.fail_before = desk.store.writes + 3
    with pytest.raises(PolicyDenied):
        desk.resume(pause)
    desk.store.heal()
    assert desk.status(pause.action_id) is ActionStatus.WAITING
    with pytest.raises(ContractViolation, match="has not run"):
        desk.vote(review_of(desk), SECOND_LEAD)
    desk.wait(minutes=31)
    desk.vote(pause.approval_id, SECOND_LEAD)
    desk.resume(pause)
    with pytest.raises(ContractViolation, match="cannot review"):
        desk.vote(review_of(desk), SECOND_LEAD)


def test_a_check_skipped_since_the_approval_makes_it_stale(store: Any) -> None:
    """New rules may let an emergency skip more. The approver was not told about that."""
    strict = replace(RULES[1], id="strict", waivable_facts=frozenset())
    desk = Desk(store, rules=(strict,))
    flood = BreakGlass("the cellar is flooding", CLERK.id, NOW + timedelta(days=1))
    run = desk.run(emergency=flood)
    _, pause = desk.waiting("send_notice", NOTICE, run=run)
    assert desk.store.approval(pause.approval_id)[0].packet.waived_facts == ()
    desk.vote(pause.approval_id)
    later = Desk.__new__(Desk)
    for name in ("library", "judge", "broker", "agent_model", "profile", "change", "now"):
        setattr(later, name, getattr(desk, name))
    later.store, later.rules = store, ()
    pack = desk.platform.spec.domain_packs[0]
    looser = replace(pack, version="2", rules=RULES)
    spec = replace(desk.platform.spec, domain_packs=(looser,))
    later.platform = type(desk.platform).build(
        spec,
        store=store,
        signer=desk.platform.signer,
        judge=desk.judge,
        credentials=desk.broker,
        clock=lambda: desk.now,
    )
    assert later.refused(lambda: later.resume(pause)) == "stale_decision"


# -- switches ------------------------------------------------------------------


@pytest.mark.parametrize("scope", ["all", "tenant:brook-street"])
@pytest.mark.parametrize(
    ("name", "read"),
    [
        ("retrieve", lambda run: run.retrieve("ladder")),
        ("remember", lambda run: run.remember("k", "changed")),
        ("recall", lambda run: run.recall("k")),
    ],
)
def test_the_switches_stop_documents_and_notes(
    desk: Desk, scope: str, name: str, read: Callable[[Any], Any]
) -> None:
    desk.platform.retrieval.ingest(
        Chunk(
            "c1",
            "The ladder is due back.",
            "files",
            "1",
            "Head of lending",
            DataClass.INTERNAL,
            NOW,
            tenant="brook-street",
        )
    )
    run = desk.run()
    run.remember("k", "v")
    assert len(run.retrieve("ladder").chunks) == 1
    desk.store.set_switch(scope, off=True, by="ops", reason="incident")
    before = len(desk.store.events())
    with pytest.raises(PolicyDenied) as refusal:
        read(run)
    assert refusal.value.reason_code == "kill_switch"
    (event,) = desk.store.events()[before:]
    assert (event.event_type, event.run_id) == (events.POLICY_DENIED, run.run_id)
    detail = desk.store.protected(event.protected_ref or "", reader=AUDITOR, reason="test")
    assert (detail["reason_code"], detail["asked"]) == ("kill_switch", name)
    desk.store.set_switch(scope, off=False, by="ops", reason="over")
    assert run.recall("k").value == "v"  # type: ignore[union-attr]
    assert len(run.retrieve("ladder").chunks) == 1


def test_another_tenants_switch_and_a_narrow_one_leave_them_alone(desk: Desk) -> None:
    run = desk.run()
    for scope in ("tenant:elsewhere", "domain:lending", "capability:read_member"):
        desk.store.set_switch(scope, off=True, by="ops", reason="incident")
    run.remember("k", "v")
    assert run.recall("k") is not None
    with pytest.raises(CausewayError):
        run.act("read_member", READ)
