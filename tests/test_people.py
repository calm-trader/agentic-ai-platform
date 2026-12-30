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
from causeway.contracts.identity import DataClass, Principal
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    ApprovalRequired,
    CausewayError,
    ContractViolation,
    PolicyDenied,
    ReplayDetected,
    StoreUnavailable,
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
    OTHER_CLERK,
    READ,
    REFUND,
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
    desk.wait(minutes=40)
    desk.vote(pause.approval_id, SECOND_LEAD, signed_in=desk.now)
    assert desk.resume(pause).verified is True
    assert desk.library.grants[-1].approvers == ("lead-petra", "lead-yusuf")
    _, votes, _ = desk.store.approval(pause.approval_id)
    assert [vote.approver_id for vote in votes] == ["lead-petra", "lead-yusuf"]
    assert len(desk.events(events.VOTE_CAST)) == 2
    desk.store.verify()


def test_one_person_who_renews_is_still_one_person(store: Any) -> None:
    desk = two_leads(store)
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, LEAD)
    for _ in range(3):
        with pytest.raises(ReplayDetected):  # the last yes still counts
            desk.vote(pause.approval_id, LEAD, signed_in=desk.now)
        with pytest.raises(ApprovalRequired):
            desk.resume(pause)
        desk.wait(minutes=30)
    assert not desk.library.landed


def test_a_renewal_needs_a_new_look_at_the_same_packet(desk: Desk) -> None:
    _, pause = desk.waiting()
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
    assert not desk.store.approval(pause.approval_id)[1]
    again(digest)
    assert desk.resume(pause).verified is True


def test_a_yes_can_become_a_no_and_a_no_stays(desk: Desk) -> None:
    _, pause = desk.approved()
    desk.wait(minutes=31)
    desk.vote(pause.approval_id, LEAD, NO, signed_in=desk.now)
    desk.wait(minutes=31)
    with pytest.raises(ReplayDetected):
        desk.vote(pause.approval_id, LEAD, YES, signed_in=desk.now)
    with pytest.raises(ContractViolation, match="closed"):
        desk.vote(pause.approval_id, SECOND_LEAD, YES, signed_in=desk.now)
    assert desk.refused(lambda: desk.resume(pause)) == "approval_denied"


def test_renewing_does_not_keep_an_approval_open(desk: Desk) -> None:
    _, pause = desk.waiting()
    desk.wait(hours=3, minutes=50)
    desk.vote(pause.approval_id, signed_in=desk.now)
    (vote,) = desk.store.approval(pause.approval_id)[1]
    assert vote.expires_at == NOW + timedelta(hours=4)
    desk.wait(minutes=10)
    with pytest.raises(ContractViolation, match="closed"):
        desk.vote(pause.approval_id, signed_in=desk.now)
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
    """Both reviewers remain excluded for the whole question."""
    _, pause = flooded(desk)
    desk.vote(pause.approval_id, LEAD)
    desk.wait(minutes=31)
    desk.vote(pause.approval_id, SECOND_LEAD, signed_in=desk.now)
    desk.resume(pause)
    review = review_of(desk)
    waiting = desk.queue
    assert [entry.approval_id for entry in waiting()] == [review]
    for who in (LEAD, SECOND_LEAD):
        with pytest.raises(ContractViolation, match="cannot review"):
            desk.vote(review, who, signed_in=desk.now)
    third = replace(LEAD, id="lead-noor")
    desk.vote(review, third, signed_in=desk.now)
    desk.wait(days=2)
    tally = desk.platform.approvals.tally(review, reader=AUDITOR, now=desk.now)
    assert (tally.standing.value, tally.deciders) == ("approved", ("lead-noor",))
    with pytest.raises(ContractViolation, match="answered"):
        desk.vote(review, third, signed_in=desk.now)
    assert waiting() == ()  # answered, so it leaves the queue


def test_nobody_reviews_first_and_approves_second(
    desk: Desk, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A start that failed leaves the review open while the action still waits."""
    _, pause = flooded(desk)
    desk.vote(pause.approval_id, LEAD)

    def interrupt(*args: Any, **kwargs: Any) -> None:
        raise StoreUnavailable("disk full before dispatch")

    with monkeypatch.context() as fault, pytest.raises(PolicyDenied):
        fault.setattr(desk.store, "begin_action", interrupt)
        desk.resume(pause)
    assert desk.status(pause.action_id) is ActionStatus.WAITING
    with pytest.raises(ContractViolation, match="has not run"):
        desk.vote(review_of(desk), SECOND_LEAD)
    desk.wait(minutes=31)
    desk.vote(pause.approval_id, SECOND_LEAD, signed_in=desk.now)
    desk.resume(pause)
    with pytest.raises(ContractViolation, match="cannot review"):
        desk.vote(review_of(desk), SECOND_LEAD, signed_in=desk.now)


def test_a_check_skipped_since_the_approval_makes_it_stale(store: Any) -> None:
    """New rules may let an emergency skip more. The approver was not told about that."""
    strict = replace(RULES[1], id="strict", waivable_facts=frozenset())
    desk = Desk(store, rules=(strict,))
    flood = BreakGlass("the cellar is flooding", CLERK.id, NOW + timedelta(days=1))
    run = desk.run(emergency=flood)
    _, pause = desk.waiting("send_notice", NOTICE, run=run)
    assert desk.store.approval(pause.approval_id)[0].packet.waived_facts == ()
    desk.vote(pause.approval_id)
    pack = desk.platform.spec.domain_packs[0]
    looser = replace(pack, version="2", rules=RULES)
    spec = replace(desk.platform.spec, domain_packs=(looser,))
    desk.platform = type(desk.platform).build(
        spec,
        store=store,
        signer=desk.platform.signer,
        judge=desk.judge,
        credentials=desk.broker,
        clock=lambda: desk.now,
    )
    assert desk.refused(lambda: desk.resume(pause)) == "stale_code"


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
    (event,) = desk.store.events(run_id=run.run_id, after=before)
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


def test_each_kind_asks_a_person() -> None:
    from causeway.contracts.policy import Effect
    from causeway.contracts.risk import RiskTier, Touches
    from causeway.registry.capability import ArgumentBindings, ArgumentSpec, ArgumentType, Text
    from policy_kit import CASE_ID, Case, capability, engine

    tier = RiskTier.R3_CUSTOMER_IMPACT
    for change in (Touches.RIGHT, Touches.CARE, Touches.SYSTEM):
        case = Case(capability=capability(tier, touches=change))
        assert case.decide(engine()).effect is Effect.REVIEW
    note = ArgumentSpec(
        "body", ArgumentType.STRING, "Body", text=Text.FOR_A_PERSON, max_length=120
    )
    for written in ((note,), ()):
        message = capability(
            tier, touches=Touches.MESSAGE,
            arguments=(
                CASE_ID,
                ArgumentSpec("to", ArgumentType.STRING, "Channel", pattern="[a-z]{1,32}"),
                *written,
            ),
            bindings=ArgumentBindings(destination="to", resource="case_id"),
            destinations={"portal"},
        )
        send = Case(capability=message, intent={"destination": "portal"})
        assert send.decide(engine()).effect is Effect.REVIEW
        checked = replace(message, arguments=(replace(CASE_ID, resolves="case.exists"),
                                              *message.arguments[1:]))
        wanted = Effect.REVIEW if written else Effect.ALLOW
        assert Case(capability=checked, intent=send.intent).decide(engine()).effect is wanted


@pytest.mark.parametrize("happened", [True, False])
def test_people_settle_a_payment(store: Any, happened: bool) -> None:
    from causeway.errors import OutcomeUnknown
    from guard_kit import raising

    desk = two_leads(store)
    run, pause = desk.approved()
    desk.vote(pause.approval_id, SECOND_LEAD)
    if happened:
        desk.library.after = raising(TimeoutError())
    else:
        desk.library.before = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    settle = desk.platform.approvals.settle
    action = pause.action_id
    args: dict[str, Any] = dict(action_id=action, happened=happened, now=NOW,
                                reason="Checked the complete signed ledger")
    with pytest.raises(ContractViolation, match="requester"):
        settle(person=replace(CLERK, roles=LEAD.roles), **args)
    with pytest.raises(ContractViolation, match="required authority"):
        settle(person=AUDITOR, **args)
    with pytest.raises(ContractViolation, match="sign in again"):
        settle(person=replace(LEAD, authenticated_at=NOW - timedelta(hours=1)), **args)
    with pytest.raises(ContractViolation, match="four words"):
        settle(person=LEAD, **{**args, "reason": "checked"})
    settle(person=LEAD, **args)
    if happened:
        record = store.action(action)
        assert record.landed_unverified and record.receipt.verified is None
        assert "Landed, unverified, settled by a person" in run.report().text()
        assert desk.guard.reconcile(action).verified is True
        assert desk.library.did("refund_deposit") == 1
    else:
        assert desk.status(action) is ActionStatus.UNKNOWN
        with pytest.raises(ContractViolation, match="another person"):
            settle(person=LEAD, **args)
        settle(person=SECOND_LEAD, **args)
        assert desk.status(action) is ActionStatus.NOT_EXECUTED
        desk.waiting()
    assert "settled by a person" in run.report().text()
    assert any(e.actor == LEAD.id and e.event_type == "human.settlement"
               for e in store.events(run_id=run.run_id))
    store.verify()


def test_denial_closes_in_the_vote(desk: Desk) -> None:
    run, pause = desk.waiting()
    before = desk.store.writes
    desk.vote(pause.approval_id, outcome=NO)
    assert desk.store.writes == before + 2  # opening and voting
    assert desk.status(pause.action_id) is ActionStatus.DENIED
    assert "Not done" in run.report().text()
    assert desk.guard.sweep() == ()


@pytest.mark.parametrize("answer", [None, False])
def test_a_person_leaves_the_verifiers_answer_alone(desk: Desk, answer: Any) -> None:
    from causeway.errors import OutcomeUnknown

    run, pause = desk.approved()
    desk.library.confirms = answer
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    action = pause.action_id
    desk.platform.approvals.settle(action_id=action, person=LEAD, happened=True,
                                   reason="I checked the bank statement", now=desk.now)
    assert desk.store.action(action).receipt.verified is answer
    desk.library.confirms = True
    if answer is None:
        assert desk.guard.reconcile(action).verified is True
        assert run.report().all_done
    else:
        with pytest.raises(OutcomeUnknown, match="landed but unverified"):
            desk.guard.reconcile(action)
    assert desk.library.did("refund_deposit") == 1


def refuse_refund(
    desk: Desk, run: Any, amount: str, reason: str, reviewer: Principal = LEAD,
) -> None:
    _, pause = desk.waiting(arguments={**REFUND, "amount": amount}, run=run, key=amount)
    service = desk.platform.approvals
    item = service.look(pause.approval_id, reader=reviewer, reason="to decide")
    service.vote(approval_id=item.approval_id, approver=reviewer,
                 outcome=NO, now=desk.now, packet_digest=item.packet_digest, rationale=reason)


def test_a_no_survives_a_change_of_key_or_amount_spelling(desk: Desk) -> None:
    from causeway.adapters.tools import dispatch

    run = desk.run()
    refuse_refund(desk, run, "40", "Over the agreed amount")
    for key in ("40", "another", "40"):
        reply = dispatch(run, "refund_deposit", REFUND, key)
        assert reply["code"] == "denied"
        assert reply["next"] == "A person said no. Do not ask again. Tell the person you work for."
    assert not desk.queue()
    assert len(desk.store.actions()) == 1
    _, pause = desk.waiting(arguments={**REFUND, "amount": "39"}, run=run)
    packet = desk.store.approval(pause.approval_id)[0].packet
    assert "Over the agreed amount" in str(packet.facts)
    assert "amount" in str(packet.facts) and "40" in str(packet.facts)


def test_a_new_run_shows_only_recent_noes_in_its_tenant(desk: Desk) -> None:
    reason = "See https://ledger.example/entry for the balance"
    refuse_refund(desk, desk.run(), "40", reason)
    other = desk.run(replace(CLERK, tenant="other-town"))
    _, pause = desk.waiting(run=other)
    assert reason not in str(desk.store.approval(pause.approval_id)[0].packet.facts)
    for days in (29, 2):
        desk.wait(days=days)
        run = desk.run(replace(CLERK, authenticated_at=desk.now))
        with pytest.raises(PolicyDenied, match="denied"):
            run.act("refund_deposit", REFUND, key="40")
        _, pause = desk.waiting(run=run, key=f"review-{days}")
        item = desk.store.approval(pause.approval_id)[0]
        if days == 29:
            facts = str(item.packet.facts)
            assert reason in facts and "1 earlier no" in facts
            assert NOW.date().isoformat() in facts and "same arguments" in facts
            assert "ledger.example" in item.packet.links
            assert reason not in repr(item.packet)
            assert item.packet.digest == item.packet_digest
        else:
            assert reason not in str(item.packet.facts)


def test_a_reason_with_hidden_text_cannot_enter_a_packet(desk: Desk) -> None:
    refuse_refund(desk, desk.run(), "40", "unseen\u202e text")
    _, pause = desk.waiting(key="next")
    facts = str(desk.store.approval(pause.approval_id)[0].packet.facts)
    assert "unseen text" in facts and "\u202e" not in facts


def test_the_fourth_request_waits_until_the_first_no_is_a_day_old(desk: Desk) -> None:
    from causeway.adapters.tools import dispatch

    for amount in ("40", "35", "30"):
        refuse_refund(desk, desk.run(), amount, "Above the daily allowance")
    desk.wait(hours=23, minutes=59)
    run = desk.run(replace(CLERK, authenticated_at=desk.now))
    assert dispatch(run, "refund_deposit", REFUND, "last")["code"] == "limit_reached"
    assert not desk.queue()
    desk.wait(minutes=1)
    _, pause = desk.waiting(run=run, key="last")
    assert "3 earlier noes" in str(desk.store.approval(pause.approval_id)[0].packet.facts)


def test_an_emergency_reaches_a_reviewer_with_all_three_noes(desk: Desk) -> None:
    for amount in ("40", "30", "20"):
        refuse_refund(desk, desk.run(), amount, f"Refused the request for {amount}")
    desk.library.facts["member_in_good_standing"] = False
    flood = BreakGlass("the cellar is flooding", OTHER_CLERK.id, desk.now + timedelta(days=1))
    run = desk.run(OTHER_CLERK, emergency=flood)
    _, pause = desk.waiting(run=run, arguments=dict(REFUND, amount="10"))
    packet = desk.store.approval(pause.approval_id)[0].packet
    assert packet.emergency == flood.reason
    assert "3 earlier noes" in packet.facts[0]
    for amount in ("40", "30", "20"):
        assert f"Refused the request for {amount}" in str(packet.facts)
    # The same requester still gets only one unanswered request.
    another = desk.run(OTHER_CLERK, emergency=flood)
    assert desk.refused(lambda: another.act("refund_deposit", REFUND, key="second")) == (
        "limit_reached"
    )
    assert not desk.library.landed
    desk.vote(pause.approval_id, LEAD)
    assert desk.resume(pause).verified
    assert review_of(desk)


def test_a_review_after_payment_does_not_block_an_ordinary_request(desk: Desk) -> None:
    desk.library.facts["member_in_good_standing"] = False
    flood = BreakGlass("the cellar is flooding", CLERK.id, desk.now + timedelta(days=1))
    for n in range(3):
        run, pause = desk.approved(
            run=desk.run(emergency=flood), key=f"urgent-{n}", arguments=dict(REFUND, amount="10")
        )
        assert desk.resume(pause).verified
        run.end()
        (review,) = desk.queue()
        assert review.after_the_fact
        desk.vote(review.approval_id, SECOND_LEAD, NO)
    desk.library.facts["member_in_good_standing"] = True
    _, ordinary = desk.waiting(run=desk.run(OTHER_CLERK))
    assert desk.library.did("refund_deposit") == 3
    assert "earlier no" not in str(desk.store.approval(ordinary.approval_id)[0].packet.facts)


def test_a_lapse_a_rule_and_a_closed_run_do_not_count_as_noes(desk: Desk) -> None:
    desk.library.facts["address_confirmed"] = False
    assert desk.refused(lambda: desk.waiting()) == "fact_missing:address_confirmed"
    desk.library.facts["address_confirmed"] = True
    run, _ = desk.waiting()
    run.end(reason="the member withdrew the request")
    desk.waiting(key="expired")
    desk.wait(hours=4)
    desk.guard.sweep()
    for amount in ("40", "30", "20"):
        run = desk.run(replace(CLERK, authenticated_at=desk.now))
        refuse_refund(desk, run, amount, "Over the agreed amount",
                      replace(LEAD, authenticated_at=desk.now))
    assert not desk.queue()


def test_noes_follow_the_resource_in_its_other_spelling(store: Any) -> None:
    from causeway.contracts.policy import Obligation
    from causeway.policy.pack import Rule, RuleEffect
    from guard_kit import LEND, TOOL

    ask = Rule("ask", RuleEffect.REQUIRE, capabilities=frozenset({"lend_tool"}),
               obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}))
    tool = replace(TOOL, pattern=r"[Tt]-[0-9]{1,4}")
    desk = Desk(store, rules=(ask,), change=fields_only(
        "lend_tool", lambda c: replace(c, arguments=(c.arguments[0], tool, *c.arguments[2:]))
    ))
    run, pause = desk.waiting("lend_tool", LEND, key="loan")
    desk.vote(pause.approval_id, outcome=NO)
    with pytest.raises(PolicyDenied, match="request differs"):
        run.act("lend_tool", {**LEND, "tool_id": "T-043"}, key="loan")
    for spelling in ("t-42", "T-043"):
        _, again = desk.waiting("lend_tool", {**LEND, "tool_id": spelling}, key=spelling,
                                run=run if spelling == "T-043" else desk.run())
        facts = store.approval(again.approval_id)[0].packet.facts
        assert ("1 earlier no" in str(facts)) == (spelling == "t-42")


def test_unanswered_requests_are_not_noes(desk: Desk) -> None:
    for amount in ("10", "20", "30", "40"):
        _, pause = desk.waiting(arguments={**REFUND, "amount": amount}, key=amount)
        item = desk.store.approval(pause.approval_id)[0]
        assert "earlier no" not in str(item.packet.facts)
    assert len(desk.queue()) == 4


def test_a_later_no_cannot_hide_an_earlier_payment(desk: Desk) -> None:
    run, _ = desk.approved(key="paid")
    paid = run.act("refund_deposit", REFUND, key="paid")
    refuse_refund(desk, run, "40", "The earlier refund already landed")
    again = run.act("refund_deposit", REFUND, key="paid")
    assert again.action_id == paid.action_id
    assert desk.library.did("refund_deposit") == 1


def test_noes_without_a_resource_follow_only_the_subject(desk: Desk) -> None:
    _, pause = desk.waiting("send_notice", NOTICE)
    desk.vote(pause.approval_id, outcome=NO)
    for member in ("M-2002", "M-1001"):
        run = desk.run(subject=member)
        _, again = desk.waiting(
            "send_notice", {**NOTICE, "member_id": member}, run=run, key=member
        )
        facts = desk.store.approval(again.approval_id)[0].packet.facts
        assert ("1 earlier no" in str(facts)) == (member == "M-1001")


def test_a_changed_request_needs_a_fresh_key_after_a_no(desk: Desk) -> None:
    run = desk.run()
    refuse_refund(desk, run, "40", "Above the approved amount")
    changed = {**REFUND, "amount": "30"}
    with pytest.raises(PolicyDenied, match="request differs"):
        run.act("refund_deposit", changed, key="40")
    assert not desk.queue()
    desk.waiting(arguments=changed, run=run, key="30")


def test_a_shared_tool_keeps_each_members_noes_private(store: Any) -> None:
    from causeway.contracts.policy import Obligation
    from causeway.policy.pack import Rule, RuleEffect
    from guard_kit import LEND, OTHER_CLERK

    ask = Rule("ask", RuleEffect.REQUIRE, capabilities=frozenset({"lend_tool"}),
               obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}))
    desk = Desk(store, rules=(ask,))
    for days in (7, 6, 5):
        _, pause = desk.waiting("lend_tool", {**LEND, "days": days}, key=str(days))
        desk.vote(pause.approval_id, outcome=NO)
    for hours in (1, 24):
        desk.wait(hours=hours)
        run = desk.run(replace(OTHER_CLERK, authenticated_at=desk.now), subject="M-2002")
        _, pause = desk.waiting("lend_tool", {**LEND, "member_id": "M-2002"},
                                run=run, key=str(hours))
        assert "earlier no" not in str(store.approval(pause.approval_id)[0].packet.facts)


def test_without_a_record_noes_follow_requester_and_arguments(store: Any) -> None:
    from causeway.registry.capability import ArgumentBindings
    from causeway.sdk.app import NOBODY
    from guard_kit import OTHER_CLERK

    desk = Desk(store, change=fields_only("send_notice", lambda c: replace(
        c, arguments=c.arguments[1:], bindings=ArgumentBindings(destination="channel"),
    )))
    desk.library.letters["L-2"] = "Your drill is due back on Friday."
    for key, who, letter, count in (
        ("first", CLERK, "L-1", 0), ("other", OTHER_CLERK, "L-1", 0),
        ("changed", CLERK, "L-2", 0), ("same", CLERK, "L-1", 1),
    ):
        run = desk.run(who, subject=NOBODY)
        _, pause = desk.waiting("send_notice", {"channel": "letter", "letter_id": letter},
                                run=run, key=key)
        facts = str(store.approval(pause.approval_id)[0].packet.facts)
        assert ("earlier no" in facts) == bool(count)
        desk.vote(pause.approval_id, outcome=NO)


def test_a_reason_is_clean_before_signing(desk: Desk) -> None:
    words = "Re\u0301ponse मीक्षण क्\u200dष می\u200cروم അവന്\u200d 👩🏽\u200d⚕️"
    refuse_refund(desk, desk.run(), "40", f"{words}\r\n\tOne\u200b line\u00ad")
    event, = desk.events(events.VOTE_CAST)
    _, (vote,), _ = desk.store.approval(event.payload["approval_id"])
    expected = f"{words} One line"
    assert vote.rationale == expected
    assert desk.platform.signer.verify("vote", vote.signed_body(), vote.signature, vote.key_id)
    assert desk.store.protected(event.protected_ref, reader=AUDITOR, reason="check")[
        "rationale"
    ] == expected
    _, pause = desk.waiting()
    assert expected in desk.store.approval(pause.approval_id)[0].packet.facts[1]


def test_an_invisible_reason_counts_for_nothing(desk: Desk) -> None:
    with pytest.raises(ContractViolation, match="reason: nothing readable: write a reason"):
        refuse_refund(desk, desk.run(), "40", "\t \r\n\u200b\u202e\ufe0f")
    assert not desk.events(events.VOTE_CAST)
    item, = desk.queue()
    desk.vote(item.approval_id)


def test_an_old_signed_reason_is_cleaned_only_for_display(desk: Desk) -> None:
    from causeway.stores import codec

    # Recreate a vote signed before the change.
    refuse_refund(desk, desk.run(), "40", "Old reason")
    event, = desk.events(events.VOTE_CAST)
    approval = event.payload["approval_id"]
    _, (vote,), _ = desk.store.approval(approval)
    old = replace(vote, rationale="Old\u200b reason\r\nNext line")
    signature, key = desk.platform.signer.sign("vote", old.signed_body())
    old = replace(old, signature=signature, key_id=key)
    with desk.store._transaction() as db:
        db.execute("UPDATE votes SET body = ?", (codec.dumps(old),))
    _, pause = desk.waiting()
    facts = desk.store.approval(pause.approval_id)[0].packet.facts
    assert "Old[hidden character] reason Next line" in str(facts)
    assert desk.store.approval(approval)[1] == (old,)


def test_after_a_no_an_answer_or_expiry_frees_the_requester(desk: Desk) -> None:
    from causeway.adapters.tools import dispatch
    from guard_kit import OTHER_CLERK

    refuse_refund(desk, desk.run(), "40", "Need a receipt")
    _, pause = desk.waiting(key="one")
    assert dispatch(desk.run(), "refund_deposit", REFUND, "two")["code"] == "limit_reached"
    desk.waiting(run=desk.run(OTHER_CLERK), key="other")
    desk.vote(pause.approval_id)
    desk.waiting(key="two")
    desk.wait(hours=4)
    later = desk.run(replace(CLERK, authenticated_at=desk.now))
    _, next_one = desk.waiting(run=later, key="three")
    facts = desk.store.approval(next_one.approval_id)[0].packet.facts
    assert "1 earlier no" in facts[0]


def test_recorded_expiry(desk: Desk) -> None:
    _, pause = desk.waiting("send_notice", NOTICE)
    desk.wait(hours=3, minutes=50)
    desk.vote(pause.approval_id, signed_in=desk.now)
    desk.wait(minutes=11)
    desk.guard.sweep()
    desk.wait(minutes=-3)
    assert desk.status(pause.action_id) is ActionStatus.STALE
    assert not desk.queue()
    tally = desk.platform.approvals.tally(pause.approval_id, reader=AUDITOR, now=desk.now)
    assert (tally.standing.value, tally.deciders) == ("expired", (LEAD.id,))
    assert tally.expired_yes == (LEAD.id,)


@pytest.mark.parametrize("approved", [False, True])
def test_repeat_after_release(desk: Desk, approved: bool) -> None:
    _, pause = desk.waiting("send_notice", NOTICE)
    if approved:
        desk.vote(pause.approval_id)
    app = desk.platform
    desk.platform = type(app).build(replace(app.spec, version="2"), store=desk.store,
                                     signer=app.signer, clock=app.clock)
    entry, = desk.queue()
    assert entry.stale
    assert "The requester should use" in entry.title and "same key" in entry.title
    with pytest.raises(PolicyDenied, match="The requester should use"):
        desk.vote(pause.approval_id, SECOND_LEAD)
    assert desk.refused(lambda: desk.run().act("send_notice", NOTICE, key="k-1")) == "stale_code"
    assert desk.status(pause.action_id) is ActionStatus.STALE
    _, fresh = desk.waiting("send_notice", NOTICE)
    assert fresh.approval_id != pause.approval_id and not desk.library.landed


@pytest.mark.parametrize("policy", [True, False])
def test_stale_votes(desk: Desk, policy: bool) -> None:
    from causeway.adapters.tools import resume

    run, pause = desk.waiting()
    if policy:
        today = desk
        pack, = desk.platform.spec.domain_packs
        spec = replace(desk.platform.spec, domain_packs=(replace(pack, version="2"),))
        today.platform = type(desk.platform).build(
            spec, store=desk.store, signer=desk.platform.signer, judge=desk.judge,
            credentials=desk.broker, clock=lambda: desk.now,
        )
    else:
        change = fields_only("refund_deposit", lambda c: replace(c, summary="Return a deposit"))
        today = Desk(desk.store, change=change)
    again = today.run(run_id=run.run_id)
    entry, = today.queue()
    assert entry.stale and "use the current form" in entry.title
    message = r"needs fresh approval.*use the current form"
    for answer in (YES, NO):
        with pytest.raises(PolicyDenied, match=message) as err:
            today.vote(pause.approval_id, outcome=answer)
        assert err.value.reason_code == "stale_code"
    assert not today.events(events.VOTE_CAST)
    for _ in range(2):
        result = resume(again, pause.action_id)
        assert "Repeat the same request" in result["next"] and "same key" in result["next"]
        assert result["status"] == "refused"
    assert today.status(pause.action_id) is ActionStatus.STALE and not today.library.landed
    _, fresh = today.waiting(run=again, key="new")
    assert not today.queue()[0].stale
    today.vote(fresh.approval_id)
    assert today.resume(fresh).verified


def test_emergency_review_after_release(desk: Desk) -> None:
    _, pause = flooded(desk)
    desk.vote(pause.approval_id, LEAD)
    desk.resume(pause)
    today = Desk(desk.store, change=lambda c: replace(c, summary=c.summary + " Updated"))
    entry, = today.queue()
    assert entry.after_the_fact and not entry.stale
    today.vote(entry.approval_id, SECOND_LEAD)
    assert today.queue() == ()


def test_spent(desk: Desk) -> None:
    _, pause = desk.approved()
    assert desk.resume(pause).verified
    result = desk.platform.approvals.tally(pause.approval_id, reader=AUDITOR, now=desk.now)
    assert result.standing.value == "spent" and result.deciders == (LEAD.id,)


def test_veto_snapshot(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    _, pause = desk.waiting()
    service = desk.platform.approvals
    read = desk.store.approval_snapshot

    def changed(key):
        desk.vote(key, outcome=NO)
        return read(key)

    monkeypatch.setattr(desk.store, "approval_snapshot", changed)
    result = service.tally(pause.approval_id, reader=AUDITOR, now=desk.now)
    assert result.standing.value == "denied" and result.deciders == (LEAD.id,)


def test_elapsed_votes(desk: Desk) -> None:
    from datetime import UTC, datetime
    from unittest.mock import patch
    from zoneinfo import ZoneInfo

    zone = ZoneInfo("America/Los_Angeles")
    desk.now = datetime(2026, 11, 1, 1, 55, tzinfo=zone)
    start = desk.now.astimezone(UTC)
    service = desk.platform.approvals
    with patch.object(service, "prepare", wraps=service.prepare) as prepare:
        _, pause = desk.waiting()
    local = service.prepare(**dict(prepare.call_args.kwargs, now=desk.now))
    assert local.expires_at - start == timedelta(hours=4)
    with pytest.raises(ContractViolation, match="sign in again"):
        desk.vote(pause.approval_id, signed_in=desk.now.replace(fold=1))
    desk.vote(pause.approval_id, signed_in=desk.now)
    item, (vote,), _ = desk.store.approval(pause.approval_id)
    assert item.expires_at - start == timedelta(hours=4)
    assert vote.expires_at == item.expires_at
    later = (start + timedelta(minutes=30)).astimezone(zone)
    result = desk.platform.approvals.tally(pause.approval_id, reader=AUDITOR, now=later)
    assert result.standing.value == "approved"


def test_unknown_vote(desk: Desk) -> None:
    _, pause = desk.waiting()
    with pytest.raises(ContractViolation, match="approves or denies"):
        desk.vote(pause.approval_id, outcome="maybe")
    assert not desk.events(events.VOTE_CAST)


def test_bad_window(desk: Desk) -> None:
    from causeway.errors import ConfigurationError
    from causeway.human import HumanDecisionService

    with pytest.raises(ConfigurationError, match="sign_in_window"):
        HumanDecisionService(store=desk.store, signer=desk.platform.signer,
                             build=desk.platform.code_digest.all, sign_in_window=timedelta(0))
    with pytest.raises(ContractViolation, match=r"approval\.window"):
        replace(AUTHORITY, window=timedelta(0))


def test_packet_reader(desk: Desk) -> None:
    from causeway.human import HumanDecisionService

    _, pause = desk.waiting()
    entry, = desk.queue()
    assert entry.requester_id == CLERK.id and "requester" in type(entry).__doc__
    service = HumanDecisionService(
        store=desk.store, signer=desk.platform.signer, build=desk.platform.code_digest.all,
        can_read_packet=lambda person, queue, tenant: (
            person == AUDITOR and queue == entry.queue and tenant == AUDITOR.tenant
        ),
    )
    assert service.pending(reader=AUDITOR) == (entry,)
    assert service.look(pause.approval_id, reader=AUDITOR, reason="audit").packet
    assert service.pending(reader=CLERK) == ()
    with pytest.raises(ContractViolation, match="reader"):
        service.look(pause.approval_id, reader=CLERK, reason="audit")
    with pytest.raises(ContractViolation, match="reader"):
        service.tally(pause.approval_id, reader=CLERK, now=desk.now)


def test_spent_deciders(store: Any) -> None:
    desk = two_leads(store)
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, LEAD)
    desk.wait(minutes=31)
    desk.vote(pause.approval_id, SECOND_LEAD, signed_in=desk.now)
    desk.vote(pause.approval_id, replace(LEAD, id="lead-third"), signed_in=desk.now)
    assert desk.resume(pause).verified
    desk.wait(hours=5)
    result = desk.platform.approvals.tally(pause.approval_id, reader=AUDITOR, now=desk.now)
    assert result.standing.value == "spent"
    assert result.deciders == (LEAD.id, "lead-third", SECOND_LEAD.id)
