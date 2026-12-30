"""Each obligation, alone, changes what happens.

0.1 declared that it handled every obligation by listing them all, and one of them did
nothing. So each one here is shown twice: the call without it, and the same call once a
rule asks for it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from enum import StrEnum
from typing import Any

import pytest

from causeway.contracts.identity import AuthStrength
from causeway.contracts.labels import LabelScheme
from causeway.contracts.policy import Effect, Obligation, PolicyDecision
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    ApprovalRequired,
    ContractViolation,
    OutcomeUnknown,
    PolicyDenied,
    ProfileViolation,
    ReplayDetected,
)
from causeway.evidence import events
from causeway.policy.engine import PolicyEngine
from causeway.policy.pack import Rule, RuleEffect, TierPosture
from causeway.profiles import Profile, RetentionRule, load_profile
from causeway.registry import Capability, CapabilityResult
from guard_kit import (
    AUDITOR,
    CLERK,
    LEAD,
    LEND,
    MOVE,
    NOTICE,
    OTHER_CLERK,
    READ,
    REFUND,
    SECOND_LEAD,
    WORKLOAD,
    Desk,
    fields_only,
    raising,
)

O = Obligation  # noqa: E741
GENERAL = load_profile("general")


def plain_profile() -> Profile:
    """The general profile, with labels that ask for nothing and a second record class."""
    return replace(
        GENERAL,
        labels=LabelScheme(
            [replace(label, obligations=frozenset()) for label in GENERAL.labels.all()],
            detectors=GENERAL.labels.detectors,
        ),
        retention=(*GENERAL.retention, RetentionRule("loans", "Loans", 2190, "House rule")),
    )


def outcome(call: Callable[[], Any]) -> str:
    try:
        return "ran" if call() is not None else "nothing"
    except ApprovalRequired:
        return "waits"
    except PolicyDenied:
        return "refused"


def plain_lend(desk: Desk, **who: Any) -> str:
    return outcome(lambda: desk.run(**who).act("lend_tool", LEND, key="k"))


def person_decides(desk: Desk) -> str:
    return plain_lend(desk)


def two_people_decide(desk: Desk) -> str:
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, LEAD)
    return outcome(lambda: desk.resume(pause))


def weak_login(desk: Desk) -> str:
    who = replace(CLERK, auth_strength=AuthStrength.MULTI_FACTOR)
    return plain_lend(desk, who=who)


def unknown_workload(desk: Desk) -> str:
    return plain_lend(desk, workload=replace(WORKLOAD, attested=False))


def read_a_member(desk: Desk) -> str:
    return outcome(lambda: desk.run().act("read_member", READ))


def irreversible_notice(desk: Desk) -> str:
    return outcome(lambda: desk.run().act("send_notice", NOTICE, key="k"))


def detail_on_file(desk: Desk) -> str:
    desk.run().act("lend_tool", LEND, key="k")
    (closing,) = desk.events(events.ACTION_SUCCEEDED)
    detail = desk.store.protected(closing.protected_ref or "", reader=AUDITOR, reason="test")
    return "full" if "facts" in detail and "output" in detail else "short"


def what_the_agent_sees(desk: Desk) -> str:
    name = desk.run().act("read_member", READ).output["name"]
    return "clear" if name == "Wilhelmina Ostrander" else "token"


def lend_then_take_back(desk: Desk) -> str:
    """The same clerk does both halves."""
    run = desk.run()
    run.act("take_back", {"member_id": "M-1001", "tool_id": "T-042"}, key="k-0")
    return outcome(lambda: run.act("lend_tool", LEND, key="k"))


def disclosures(desk: Desk) -> str:
    desk.run().act("read_member", READ)
    return str(len(desk.events(events.DISCLOSURE_RECORDED)))


def record_class(desk: Desk) -> str:
    receipt = desk.run().act("lend_tool", LEND, key="k")
    return str(desk.store.action(receipt.action_id).retention_class)


KEY_DUTY = frozenset({O.REQUIRE_IDEMPOTENCY_KEY})

CASES: dict[Obligation, tuple[str, Callable[[Desk], str], str, str]] = {
    O.REQUIRE_HUMAN_APPROVAL: ("lend_tool", person_decides, "ran", "waits"),
    O.REQUIRE_DUAL_CONTROL: ("refund_deposit", two_people_decide, "ran", "waits"),
    O.REQUIRE_STEP_UP_AUTH: ("lend_tool", weak_login, "ran", "refused"),
    O.REQUIRE_ATTESTED_WORKLOAD: ("lend_tool", unknown_workload, "ran", "refused"),
    O.REQUIRE_COMPENSATION_DECLARED: ("send_notice", irreversible_notice, "waits", "refused"),
    O.VERIFY_AFTER_EXECUTE: ("read_member", read_a_member, "ran", "refused"),
    O.EMIT_ENHANCED_EVIDENCE: ("lend_tool", detail_on_file, "short", "full"),
    O.REDACT_PROTECTED_FIELDS: ("read_member", what_the_agent_sees, "clear", "token"),
    O.REQUIRE_SEPARATION_OF_DUTIES: ("lend_tool", lend_then_take_back, "ran", "refused"),
    O.RECORD_DISCLOSURE: ("read_member", disclosures, "0", "1"),
    O.RETAIN_AS_RECORD: ("lend_tool", record_class, "unscheduled", "loans"),
}


def test_every_obligation_has_a_case() -> None:
    # A write always needs a key, and a read may not be asked for one: see below.
    assert set(CASES) == set(Obligation) - {O.REQUIRE_IDEMPOTENCY_KEY}


@pytest.mark.parametrize(
    "reach",
    [
        {"capabilities": frozenset({"read_member"})},
        {"domains": frozenset({"lending"})},
        {"domains": frozenset({"lending"}), "principal_roles": frozenset({"clerk"})},
    ],
)
def test_an_app_that_asks_a_read_for_a_key_does_not_start(store: Any, reach: Any) -> None:
    """It would refuse that read every time. The message says which rule, and what to do."""
    rule = Rule("one-demand", RuleEffect.REQUIRE, obligations=KEY_DUTY, **reach)
    with pytest.raises(ProfileViolation) as caught:
        Desk(store, rules=(rule,))
    said = str(caught.value)
    assert "read_member" in said and "'one-demand'" in said and "risk_tier_at_least 2" in said
    assert "lend_tool" not in said


def test_an_app_that_asks_only_writes_for_a_key_starts(store: Any) -> None:
    rule = Rule(
        "one-demand",
        RuleEffect.REQUIRE,
        obligations=KEY_DUTY,
        domains=frozenset({"lending"}),
        risk_tier_at_least=RiskTier.R2_REVERSIBLE_WRITE,
    )
    desk = Desk(store, rules=(rule,))
    assert desk.run().act("read_member", READ).output
    assert desk.run().act("lend_tool", LEND, key="k").verified


@pytest.mark.parametrize("where", ["tier", "label"])
def test_the_profile_is_held_to_it_too(store: Any, where: str) -> None:
    if where == "label":
        labels = [
            replace(label, obligations=KEY_DUTY) if label.id == "personal" else label
            for label in GENERAL.labels.all()
        ]
        scheme = LabelScheme(labels, detectors=GENERAL.labels.detectors)
        profile = replace(GENERAL, labels=scheme)
    else:
        tiers = {
            **GENERAL.guardrails.tier_posture,
            RiskTier.R1_INTERNAL_READ: TierPosture(obligations=KEY_DUTY),
        }
        profile = replace(GENERAL, guardrails=replace(GENERAL.guardrails, tier_posture=tiers))

    def labelled(item: Any) -> Any:
        return replace(item, labels=frozenset({"personal"}))

    with pytest.raises(ProfileViolation, match="read_member: a read never has"):
        Desk(store, profile=profile, change=fields_only("read_member", labelled))


@pytest.mark.parametrize("obligation", CASES)
def test_an_obligation_changes_what_happens(store: Any, obligation: Obligation) -> None:
    capability, story, without, with_it = CASES[obligation]
    rule = Rule(
        "one-demand",
        RuleEffect.REQUIRE,
        capabilities=frozenset({capability}),
        obligations=frozenset({obligation}),
        retention_class="loans" if obligation is O.RETAIN_AS_RECORD else None,
    )
    if obligation is O.REQUIRE_SEPARATION_OF_DUTIES:
        # Only a capability that names a conflict can be told to separate it, and naming
        # one is itself the demand. So here the declaration is what is added.
        declare = fields_only(
            capability, lambda item: replace(item, conflicts_with=frozenset({"take_back"}))
        )
        asked = {"change": declare}
    else:
        asked = {"rules": (rule,)}
    desk = Desk(store, profile=plain_profile(), agent_model="offline-judge", **asked)
    assert without != with_it
    assert story(desk) == with_it


@pytest.mark.parametrize("obligation", CASES)
def test_without_the_obligation_it_goes_the_other_way(store: Any, obligation: Obligation) -> None:
    _, story, without, _ = CASES[obligation]
    assert story(Desk(store, profile=plain_profile(), agent_model="offline-judge")) == without


@pytest.mark.parametrize(
    ("trouble", "certain"),
    [({}, [True]), ({"confirms": False}, [False]), ({"after": raising(TimeoutError())}, [False])],
)
def test_a_disclosure_says_how_sure_it_is(
    store: Any, trouble: dict[str, Any], certain: list[bool]
) -> None:
    """Only a reported delivery with a field list is certain."""
    def report(cap: Capability) -> Capability:
        write = cap.handler
        assert write is not None
        return replace(cap, handler=lambda i, g: replace(write(i, g), disclosed=("letter_id",)),
                       reconciler=lambda i, k: CapabilityResult(disclosed=("letter_id",)))

    rule = Rule(
        "one-demand",
        RuleEffect.REQUIRE,
        capabilities=frozenset({"send_notice"}),
        obligations=frozenset({O.RECORD_DISCLOSURE}),
    )
    desk = Desk(store, profile=plain_profile(), rules=(rule,),
                change=fields_only("send_notice", report))
    for name, value in trouble.items():
        setattr(desk.library, name, value)
    _, pause = desk.approved("send_notice", NOTICE)

    def entries() -> list[bool]:
        return [e.payload["certain"] for e in desk.events(events.DISCLOSURE_RECORDED)]

    if not trouble:
        desk.resume(pause)
        assert entries() == certain
        return
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    assert entries() == certain
    if trouble.get("confirms") is False:
        with pytest.raises(OutcomeUnknown, match="landed"):
            desk.guard.reconcile(pause.action_id)
    else:
        desk.guard.reconcile(pause.action_id)
    assert entries() == [*certain, True]
    assert store.action(pause.action_id).released == {"letter_id"}


class Invented(StrEnum):
    """An obligation this guard has never heard of."""

    TELEPORT = "teleport_the_reviewer"


class Demanding(PolicyEngine):
    """The real engine, plus one demand it would never make by itself."""

    extra: Any = None

    def evaluate(self, **asked: Any) -> PolicyDecision:
        decision = super().evaluate(**asked)
        if decision.effect is Effect.DENY:
            return decision
        return replace(decision, obligations=decision.obligations | {self.extra})


@pytest.mark.parametrize(
    ("extra", "capability", "arguments", "who", "reason"),
    [
        (Invented.TELEPORT, "lend_tool", LEND, {}, "unenforceable_obligation"),
        (O.REQUIRE_COMPENSATION_DECLARED, "send_notice", NOTICE, {}, "missing_compensation"),
        (O.VERIFY_AFTER_EXECUTE, "read_member", READ, {}, "missing_verifier"),
        (O.REQUIRE_IDEMPOTENCY_KEY, "read_member", READ, {}, "missing_idempotency_key"),
        (O.REQUIRE_SEPARATION_OF_DUTIES, "lend_tool", LEND, {}, "separation_of_duties"),
        (
            O.REQUIRE_STEP_UP_AUTH,
            "lend_tool",
            LEND,
            {"who": replace(CLERK, auth_strength=AuthStrength.MULTI_FACTOR)},
            "step_up_required",
        ),
        (
            O.REQUIRE_ATTESTED_WORKLOAD,
            "lend_tool",
            LEND,
            {"workload": replace(WORKLOAD, attested=False)},
            "workload_not_attested",
        ),
    ],
)
def test_the_guard_enforces_it_even_if_policy_did_not(
    desk: Desk, extra: Any, capability: str, arguments: Any, who: Any, reason: str
) -> None:
    """Policy checks most of these too. The guard does not count on that."""
    desk.guard._policy.__class__ = Demanding
    desk.guard._policy.extra = extra
    run = desk.run(**who)
    assert desk.refused(lambda: run.act(capability, arguments, key="k")) == reason
    assert not desk.library.grants


# -- people ------------------------------------------------------------------------


def test_two_people_means_two_people(store: Any) -> None:
    rule = Rule(
        "large-refunds",
        RuleEffect.REQUIRE,
        capabilities=frozenset({"refund_deposit"}),
        obligations=frozenset({O.REQUIRE_DUAL_CONTROL}),
    )
    desk = Desk(store, rules=(rule,))
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, LEAD)
    with pytest.raises(ReplayDetected):
        desk.vote(pause.approval_id, LEAD)
    with pytest.raises(ApprovalRequired):
        desk.resume(pause)
    desk.vote(pause.approval_id, SECOND_LEAD)
    desk.resume(pause)
    assert desk.library.did("refund_deposit") == 1
    assert desk.library.grants[-1].approvers == ("lead-petra", "lead-yusuf")


@pytest.mark.parametrize(
    "who",
    [
        replace(CLERK, roles=frozenset({"clerk", "lead"})),  # the requester
        replace(LEAD, roles=frozenset({"clerk"})),  # no authority
        replace(LEAD, auth_strength=AuthStrength.SINGLE_FACTOR),
        replace(LEAD, tenant="elsewhere"),
    ],
    ids=["requester", "no-authority", "password-only", "other-tenant"],
)
def test_who_may_not_approve(desk: Desk, who: Any) -> None:
    _, pause = desk.waiting()
    with pytest.raises(ContractViolation):
        desk.vote(pause.approval_id, who)
    with pytest.raises(ApprovalRequired):
        desk.resume(pause)
    assert desk.library.did("refund_deposit") == 0


def test_whoever_moved_the_address_cannot_release_the_money(desk: Desk) -> None:
    move = {**MOVE, "address": "3 Mill Lane"}
    run, pause = desk.waiting("change_address", move, run=desk.run(OTHER_CLERK))
    desk.vote(pause.approval_id, LEAD)
    run.act("change_address", move, key="k-1")

    # The clerk who asked for the change cannot ask for the refund...
    assert desk.refused(lambda: run.act("refund_deposit", REFUND, key="k-2")) == (
        "separation_of_duties"
    )
    # ...and neither that clerk nor the lead who approved it can approve one.
    _, refund = desk.waiting()
    for who in (OTHER_CLERK, LEAD):
        with pytest.raises(ContractViolation):
            desk.vote(refund.approval_id, who)
    desk.vote(refund.approval_id, SECOND_LEAD)
    assert desk.resume(refund).verified is True


def test_a_conflict_that_appears_while_waiting_stops_it(desk: Desk) -> None:
    """The lead approves the refund first, and then approves the change of address."""
    _, refund = desk.approved()
    move = {**MOVE, "address": "3 Mill Lane"}
    run, pause = desk.waiting("change_address", move, run=desk.run(OTHER_CLERK))
    desk.vote(pause.approval_id, LEAD)
    run.act("change_address", move, key="k-1")
    assert desk.refused(lambda: desk.resume(refund)) == "separation_of_duties"


def test_an_approval_expires(desk: Desk) -> None:
    _, pause = desk.approved()
    desk.wait(hours=4)
    assert desk.refused(lambda: desk.resume(pause)) == "approval_expired"


def test_an_approval_outlives_the_envelope(desk: Desk) -> None:
    """An envelope lives ten minutes. People take longer."""
    _, pause = desk.waiting()
    desk.wait(hours=2)
    desk.vote(pause.approval_id, signed_in=desk.now)
    assert desk.resume(pause).verified is True


def test_a_letter_changed_after_it_was_read(desk: Desk) -> None:
    _, pause = desk.approved("send_notice", NOTICE)
    item, _, _ = desk.store.approval(pause.approval_id)
    assert item.packet.preview == {"letter": "Your ladder is due back on Friday."}
    desk.library.letters["L-1"] = "Your membership has ended."
    assert desk.refused(lambda: desk.resume(pause)) == "stale_preview"


def test_a_limit_holds_across_runs_and_counts_what_is_waiting_to_run(desk: Desk) -> None:
    """Three refunds of 40 may all wait. Only two fit under 100."""
    waiting = [desk.approved(run=desk.run(), key=f"k-{n}")[1] for n in range(3)]
    desk.resume(waiting[0])
    desk.resume(waiting[1])
    assert desk.refused(lambda: desk.resume(waiting[2])) == "limit_reached"
    # The next request is turned down before anybody is asked to approve it.
    assert desk.refused(lambda: desk.run().act("refund_deposit", REFUND, key="k-9")) == (
        "limit_reached"
    )
    assert desk.library.did("refund_deposit") == 2


def test_a_limited_action_can_run_once_there_is_room(desk: Desk) -> None:
    """The approval stays good, so the caller has to hear that trying again may help."""
    waiting = [desk.approved(run=desk.run(), key=f"k-{n}") for n in range(3)]
    desk.resume(waiting[0][1])
    desk.resume(waiting[1][1])
    run, pause = waiting[2]
    with pytest.raises(PolicyDenied) as caught:
        run.act("refund_deposit", REFUND, key="k-2")
    assert caught.value.retryable is True
    assert desk.status(pause.action_id) is ActionStatus.WAITING
    assert run.pending is not None and run.pending["action_id"] == pause.action_id
