"""Keep the links between people, runs, votes and signatures.

Each test makes one finding happen, and failed before its fix.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from causeway.authority.signer import HmacSigner
from causeway.contracts.action import CredentialGrant
from causeway.contracts.delegation import BreakGlass, Constraints
from causeway.contracts.human import ApprovalRequirement, DecisionOutcome
from causeway.contracts.identity import AuthStrength
from causeway.contracts.policy import Obligation
from causeway.contracts.risk import RiskTier, Touches
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    AttenuationViolation,
    BudgetExhausted,
    CausewayError,
    ConfigurationError,
    ContractViolation,
    KeyConflict,
    NotExecuted,
    PolicyDenied,
    ProfileViolation,
    StoreUnavailable,
)
from causeway.evidence import events
from causeway.human.decisions import overdue_reviews
from causeway.policy.pack import Rule, RuleEffect, RuleQuery
from causeway.registry.capability import CapabilityResult
from causeway.runtime.budgets import RunBudget
from causeway.runtime.workflow import RunStatus, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.sdk import NOBODY, Platform
from causeway.stores import SqliteStore
from guard_kit import (
    AUDITOR,
    CLERK,
    KEY,
    LEAD,
    LEND,
    NOTICE,
    NOW,
    READ,
    SELL,
    WORKLOAD,
    Desk,
    WatchedMemory,
    fields_only,
)

YES, NO = DecisionOutcome.APPROVED, DecisionOutcome.DENIED
SPLIT, JOINED = "cafe\u0301", "caf\u00e9"  # look the same, and are two texts
OpenStore = Callable[[Path], SqliteStore]


# -- D1: whoever reads has signed in ----------------------------------------------------


def test_nobody_reads_without_signing_in(desk: Desk) -> None:
    _, pause = desk.waiting()
    with pytest.raises(PolicyDenied) as caught:
        desk.run().act("sell_tool", SELL, key="s")
    ref = next(e.protected_ref for e in desk.store.events() if e.protected_ref)
    nobody = replace(LEAD, auth_strength=AuthStrength.UNAUTHENTICATED)
    approvals, before = desk.platform.approvals, desk.store.head()
    for read in (
        lambda who: approvals.pending(reader=who),
        lambda who: approvals.look(pause.approval_id, reader=who, reason="r"),
        lambda who: approvals.tally(pause.approval_id, reader=who, now=desk.now),
        lambda who: desk.platform.why(str(caught.value.action_id), reader=who, reason="r"),
        lambda who: desk.platform.why("act_unknown", reader=who, reason="r"),
        lambda who: desk.store.protected(ref, reader=who, reason="r"),
    ):
        with pytest.raises(ContractViolation, match="sign in"):
            read(nobody)
    assert desk.store.head() == before
    for strength in (AuthStrength.SINGLE_FACTOR, AuthStrength.STEP_UP):
        assert approvals.pending(reader=replace(LEAD, auth_strength=strength))


# -- D2: no packet without a record -----------------------------------------------------


def test_the_service_hands_out_no_packet_unrecorded(desk: Desk) -> None:
    approvals = desk.platform.approvals
    assert not {"count", "overdue_reviews"} & set(dir(approvals))


# -- D3: a disclosure names what came back ----------------------------------------------


TELL = Rule(
    "tell",
    RuleEffect.REQUIRE,
    capabilities=frozenset({"read_member"}),
    obligations=frozenset({Obligation.RECORD_DISCLOSURE}),
)


@pytest.mark.parametrize("asked", [None, ["name", "email"]], ids=["all", "two fields"])
@pytest.mark.parametrize("came", [{"name": "Wil"}, {}], ids=["one came", "none came"])
def test_a_disclosure_names_only_what_came_back(
    store: Any, asked: list[str] | None, came: dict[str, str]
) -> None:
    def short(intent: Any, grant: CredentialGrant) -> CapabilityResult:
        return CapabilityResult(dict(came), subject="M-1001", tenant=CLERK.tenant)

    desk = Desk(
        store,
        rules=(TELL,),
        change=fields_only("read_member", lambda c: replace(c, handler=short)),
    )
    desk.run().act("read_member", {**READ, **({"fields": asked} if asked else {})})
    (event,) = desk.events(events.DISCLOSURE_RECORDED)
    detail = desk.store.protected(event.protected_ref or "", reader=AUDITOR, reason="t")
    assert (event.payload["certain"], detail["what"]) == (True, sorted(came))


# -- D4, D15: what was called off is over -----------------------------------------------


def emergency(desk: Desk) -> BreakGlass:
    return BreakGlass("the cellar is flooding", CLERK.id, desk.now + timedelta(days=1))


def test_an_emergency_that_never_started_leaves_no_review(store: Any) -> None:
    desk = Desk(store)
    desk.library.facts["member_in_good_standing"] = False
    for number in range(3):  # the day's limit
        desk.run(emergency=emergency(desk)).act("lend_tool", LEND, key=f"k{number}")
    ran = {entry.approval_id for entry in desk.queue()}
    for review in ran:
        desk.vote(review)
    assert len(ran) == 3 and not desk.queue()
    with pytest.raises(PolicyDenied):
        desk.run(emergency=emergency(desk)).act("lend_tool", LEND, key="k-late")
    (event,) = [e for e in desk.events(events.EMERGENCY_REVIEW_OPENED)][3:]
    review = str(event.payload["approval_id"])
    assert not desk.queue()
    with pytest.raises(ContractViolation, match="closed"):
        desk.vote(review)
    tally = desk.platform.approvals.tally(review, reader=AUDITOR, now=desk.now)
    assert tally.standing.value == "closed"
    desk.wait(days=30)
    assert not overdue_reviews(desk.store, desk.platform.signer, CLERK, now=desk.now)
    desk.run(emergency=emergency(desk)).act("lend_tool", LEND, key="k-month")


def test_an_emergency_whose_handler_was_called_keeps_its_review(store: Any) -> None:
    desk = Desk(store)
    desk.library.facts["member_in_good_standing"] = False

    def refuse() -> None:
        raise NotExecuted("the shelf is empty")

    desk.library.before = refuse
    with pytest.raises(NotExecuted):
        desk.run(emergency=emergency(desk)).act("lend_tool", LEND, key="k")
    assert len(desk.queue()) == 1
    desk.wait(days=30)
    with pytest.raises(ContractViolation, match="overdue"):
        desk.run(emergency=emergency(desk))


def test_a_tally_says_that_the_run_was_cancelled(desk: Desk) -> None:
    run, pause = desk.approved()
    run.end(reason="the member called")
    tally = desk.platform.approvals.tally(pause.approval_id, reader=AUDITOR, now=desk.now)
    assert (tally.standing.value, tally.deciders) == ("closed", (LEAD.id,))


@pytest.mark.parametrize("answer", [NO, None], ids=["denied", "expired"])
def test_a_tally_still_gives_the_answer_that_closed_it(
    desk: Desk, answer: DecisionOutcome | None
) -> None:
    _, pause = desk.waiting()
    if answer:
        desk.vote(pause.approval_id, outcome=answer)
    desk.wait(hours=5)
    desk.guard.sweep()
    assert desk.status(pause.action_id) in (ActionStatus.DENIED, ActionStatus.STALE)
    tally = desk.platform.approvals.tally(pause.approval_id, reader=AUDITOR, now=desk.now)
    assert tally.standing.value == (answer.value if answer else "expired")


# -- D5: a helper is about nobody its parent was not about ------------------------------


def test_a_helper_is_not_given_a_person(desk: Desk) -> None:
    only = frozenset({"read_member"})
    free = desk.run(capabilities=only, subject=NOBODY).delegation
    held = desk.run(capabilities=only, subject="M-1001").delegation
    attenuate = desk.platform.issuer.attenuate
    for parent, subject in ((free, "M-1001"), (held, "M-2002"), (held, "")):
        with pytest.raises(AttenuationViolation, match="different subject"):
            attenuate(parent, capabilities=only, subject=subject, now=NOW)
    assert attenuate(held, capabilities=only, subject="M-1001", now=NOW).body.subject == "M-1001"
    assert attenuate(free, capabilities=only, now=NOW).body.subject is None


# -- D6: one signature is for one text --------------------------------------------------


def test_a_signature_does_not_fit_another_spelling(desk: Desk) -> None:
    signed = desk.run(constraints=Constraints(resources=frozenset({JOINED}))).delegation
    bounds = replace(signed.body.constraints, resources=frozenset({SPLIT}))
    moved = replace(signed.body, constraints=bounds)
    assert moved.body_digest != signed.body_digest
    signer = desk.platform.signer
    assert signer.verify("delegation", signed.body, signed.signature, signed.key_id)
    assert not signer.verify("delegation", moved, signed.signature, signed.key_id)


def test_text_in_either_spelling_is_kept_as_it_came(desk: Desk) -> None:
    note = events.EventDraft(
        events.EventDomain.AGENT, "app.note", "r", CLERK.tenant, "x", protected={"n": SPLIT}
    )
    event = desk.store.append(note)
    held = desk.store.protected(event.protected_ref, reader=AUDITOR, reason="t")
    assert held["n"] == SPLIT
    desk.library.letters["L-1"] = f"Meet us at the {SPLIT}."
    _, pause = desk.approved("send_notice", NOTICE)
    desk.resume(pause)
    (grant,) = desk.library.grants
    assert (grant.preview or {})["letter"] == f"Meet us at the {SPLIT}."
    desk.store.verify()


def test_an_approved_text_in_another_spelling_is_another_text(desk: Desk) -> None:
    desk.library.letters["L-1"] = f"Meet us at the {SPLIT}."
    _, pause = desk.approved("send_notice", NOTICE)
    desk.library.letters["L-1"] = f"Meet us at the {JOINED}."
    assert desk.refused(lambda: desk.resume(pause)) == "stale_preview"


def test_one_key_in_two_spellings_acts_once(desk: Desk) -> None:
    run = desk.run()
    run.act("lend_tool", LEND, key=SPLIT)
    run.act("lend_tool", LEND, key=JOINED)
    assert desk.library.did("lend_tool") == 1
    signer = desk.platform.signer
    one, two = (events.subject_ref(signer, tenant="t", subject=s) for s in (SPLIT, JOINED))
    assert one == two


# -- D7: a weak key that comes later ----------------------------------------------------


def test_a_good_signer_takes_no_weak_key_later() -> None:
    good = HmacSigner({"k1": bytes(range(32))}, "k1")
    with pytest.raises(ConfigurationError, match="not random"):
        good.add_key("k2", b"x" * 32)
    with pytest.raises(ConfigurationError, match="unknown"):
        good.rotate_to("k2")
    good.add_key("k3", bytes(range(1, 33)))
    good.rotate_to("k3")
    assert not good.weak_key
    # A test signer that is weak already may stay so.
    weak = HmacSigner({"k1": b"x" * 32}, "k1")
    weak.add_key("k2", b"y" * 32)
    assert weak.weak_key


# -- D16: a helper that was refused is on record ----------------------------------------


def test_a_refused_helper_is_on_record(desk: Desk) -> None:
    wider = Constraints(resources=frozenset({"T-042"}))
    with pytest.raises(AttenuationViolation):
        desk.run().spawn(capabilities=frozenset({"lend_tool"}), constraints=wider)
    (event,) = desk.events(events.DELEGATION_REJECTED)
    detail = desk.store.protected(event.protected_ref or "", reader=AUDITOR, reason="t")
    assert "names no resources" in detail["detail"] and detail["capabilities"] == ["lend_tool"]


def test_one_helper_too_many_is_said_once(desk: Desk) -> None:
    run = desk.run(budget=RunBudget(max_subagents=0))
    for _ in range(5):
        with pytest.raises(BudgetExhausted):
            run.spawn(capabilities=frozenset({"lend_tool"}))
    assert len(desk.events(events.DELEGATION_REJECTED)) == 1


# -- D18: a start is on record with all it changed --------------------------------------


def test_a_start_that_fails_halfway_is_not_on_record() -> None:
    watched = WatchedMemory(clock=lambda: NOW)
    desk = Desk(watched)
    head, before = watched.head(), watched.writes
    signer = HmacSigner({"k1": KEY}, "k1")
    Platform.build(desk.platform.spec, store=watched, signer=signer)
    needed = watched.writes - before
    assert watched.head().sequence == head.sequence + 1
    for turn in range(1, needed + 1):
        started = len(desk.events(events.PLATFORM_STARTED))
        watched.fail_before = watched.writes + turn
        with pytest.raises(StoreUnavailable):
            Platform.build(desk.platform.spec, store=watched, signer=signer)
        watched.heal()
        assert len(desk.events(events.PLATFORM_STARTED)) == started


# -- D19: a key that keeps changing hands -----------------------------------------------


@pytest.mark.parametrize("clashes", [2, 99])
def test_a_second_clash_over_a_key_is_no_invalid_request(desk: Desk, clashes: int) -> None:
    create, left = desk.store.create_action, [clashes]

    def taken(record: Any, drafts: Any) -> None:
        if left[0]:
            left[0] -= 1
            raise KeyConflict("another live action holds this idempotency key")
        create(record, drafts)

    desk.store.create_action = taken
    if clashes == 2:
        assert desk.run().act("lend_tool", LEND, key="k").verified
        return
    with pytest.raises(PolicyDenied) as caught:
        desk.run().act("lend_tool", LEND, key="k")
    assert (str(caught.value), caught.value.retryable) == ("unavailable", True)
    assert left[0] > 80 and not desk.library.landed


# -- D23: one opening, one vote ---------------------------------------------------------


def test_two_votes_at_once_need_two_openings(desk: Desk) -> None:
    """The same person says yes and no at once, having opened the packet one time."""
    _, pause = desk.waiting()
    approvals = desk.platform.approvals
    item = approvals.look(pause.approval_id, reader=LEAD, reason="to decide")

    def cast(outcome: DecisionOutcome) -> None:
        approvals.vote(
            approval_id=pause.approval_id,
            approver=LEAD,
            outcome=outcome,
            packet_digest=item.packet_digest,
            now=desk.now,
        )

    add = desk.store.add_vote

    def slow(*args: Any, **more: Any) -> None:
        desk.store.add_vote = add
        cast(YES)
        add(*args, **more)

    desk.store.add_vote = slow
    with pytest.raises(CausewayError):
        cast(NO)
    assert len(desk.store.approval(pause.approval_id)[1]) == 1
    desk.vote(pause.approval_id, outcome=NO)  # opened again, so it counts
    assert len(desk.store.approval(pause.approval_id)[1]) == 2


# -- D24: a run ends once ---------------------------------------------------------------


def test_two_that_end_a_run_leave_one_end_with_its_reason(
    tmp_path: Path, open_store: OpenStore
) -> None:
    """The second one comes just when the first has put the end on file."""
    first = Desk(open_store(tmp_path / "s.db"))
    second = Desk(open_store(tmp_path / "s.db"), library=first.library)
    run = first.run()
    run.keep_budget()
    run.budget.charge_tool_call()
    other = second.platform.rejoin(run.run_id, principal=CLERK, workload=WORKLOAD)
    swap = first.store.swap_run

    def then_the_other(*args: Any, **more: Any) -> bool:
        first.store.swap_run = swap
        done = bool(swap(*args, **more))
        other.end(reason="second")
        return done

    first.store.swap_run = then_the_other
    run.end(reason="first")
    (event,) = first.events(events.RUN_FINISHED)
    detail = first.store.protected(event.protected_ref or "", reader=AUDITOR, reason="t")
    assert detail["detail"] == "first"


def test_a_workflow_and_a_cancel_at_once_leave_one_end(
    tmp_path: Path, open_store: OpenStore
) -> None:
    first = Desk(open_store(tmp_path / "s.db"))
    second = Desk(open_store(tmp_path / "s.db"), library=first.library)
    ready = threading.Barrier(2)

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        ready.wait(10)
        return StepOutcome.finish()

    runner = WorkflowRunner(
        Workflow("desk", "1", "serve", (Step("serve", serve, terminal=True),))
    )
    for _ in range(8):
        run = first.run()
        said: list[Any] = []
        worker = threading.Thread(target=lambda r=run, to=said: to.append(runner.start(r)))
        worker.start()
        ready.wait(10)
        other = second.platform.rejoin(run.run_id, principal=CLERK, workload=WORKLOAD)
        try:
            runner.cancel(other, reason="called off")
        except PolicyDenied as refused:
            assert "another worker holds" in str(refused)
        worker.join(20)
        ends = [
            e
            for e in first.store.events(run_id=run.run_id)
            if e.event_type in (events.RUN_FINISHED, events.RUN_FAILED)
        ]
        stored = (first.store.load_run(run.run_id) or {})["status"]
        assert [e.payload["status"] for e in ends] == [stored]
        assert said[0].status in (RunStatus.COMPLETED, RunStatus.CANCELLED)
        assert said[0].status.value == stored


# -- E5: rules look at what the run has read --------------------------------------------


PERSONAL = frozenset({"personal"})
SAID = LEND | {"remark": "Wants it for the attic, and moved house last week."}


def label_rule(effect: RuleEffect, **more: Any) -> Rule:
    return Rule("told-again", effect, labels=PERSONAL, **more)


def test_a_rule_on_a_label_sees_what_the_run_read_in_clear(
    open_store: OpenStore, tmp_path: Path
) -> None:
    rules = (label_rule(RuleEffect.DENY, reason_code="told_again"),)
    first = Desk(open_store(tmp_path / "s.db"), rules=rules)
    run = first.run()
    first.store._clock = lambda: first.now
    first.store.add_run_labels(run.run_id, PERSONAL)
    # In any process: the mark is in the store, and the words are in nobody's memory.
    for desk in (first, Desk(open_store(tmp_path / "s.db"), rules=rules)):
        again = desk.run(run_id=run.run_id)
        assert desk.refused(lambda again=again: again.act("lend_tool", SAID, key="a")) == (
            "told_again"
        )
        told = desk.guard.simulate(
            capability_id="lend_tool",
            arguments=SAID,
            delegation=desk.envelope(again, "lend_tool"),
        )
        assert told.reason_code == "told_again"
    # Without a text of its own there is nothing it could say again.
    assert again.act("lend_tool", LEND, key="b").verified
    assert again.act("take_back", SELL, key="c").verified
    assert first.refused(lambda: first.run().act("lend_tool", SAID, key="d")) == "told_again"
    first.wait(hours=25)
    assert first.run().act("lend_tool", SAID, key="d").verified


def test_a_demand_on_a_label_sees_it_too_and_later_reads_change_nothing(store: Any) -> None:
    asks = label_rule(
        RuleEffect.REQUIRE, obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL})
    )
    never = Rule("no-secrets", RuleEffect.DENY, labels=frozenset({"secret"}))
    desk = Desk(store, rules=(asks, never))
    run = desk.run()
    desk.store.add_run_labels(run.run_id, PERSONAL)
    _, pause = desk.approved("lend_tool", SAID, run=run)
    # Read after the text was written, so it cannot be in it.
    desk.store.add_run_labels(run.run_id, frozenset({"secret"}))
    assert desk.resume(pause).verified
    later = desk.run(run_id=run.run_id)
    why = desk.refused(lambda: later.act("lend_tool", SAID, key="new"))
    assert why == "denied_by_rule:no-secrets"


def test_what_the_run_read_never_makes_an_allow_rule_match() -> None:
    allow = label_rule(RuleEffect.ALLOW, capabilities=frozenset({"lend_tool"}))
    asked: dict[str, Any] = {
        "capability": "lend_tool",
        "domain": "lending",
        "roles": frozenset({"clerk"}),
        "purpose": "lending",
        "purpose_line": frozenset({"lending"}),
        "amount": None,
        "risk_tier": RiskTier.R2_REVERSIBLE_WRITE,
        "touches": frozenset({Touches.RECORD}),
    }
    for labels, retold, matches in (
        (frozenset(), PERSONAL, False),
        (PERSONAL, frozenset(), True),
        (PERSONAL, PERSONAL, True),
        (PERSONAL, frozenset({"secret"}), False),
    ):
        assert allow.matches(RuleQuery(labels=labels, retold=retold, **asked)) is matches


# -- E2: a review that somebody can answer ----------------------------------------------


def lending(roles: frozenset[str], approval: ApprovalRequirement | None, **rule: Any) -> Any:
    """The library, whose good-standing check an emergency may skip for ``take_back``."""
    desk = Desk(WatchedMemory())
    spec = desk.platform.spec
    items = tuple(
        replace(item, approval=approval) if item.id == "take_back" else item
        for item in spec.capabilities
    )
    (pack,) = spec.domain_packs
    rules = tuple(
        replace(item, **rule) if item.id == "members-in-good-standing" else item
        for item in pack.rules
    )
    if "purposes" in rule or "labels" in rule:
        # The narrower review rule leaves other loans needing their own record.
        rules += (replace(pack.rules[1], id="on-file", waivable_facts=frozenset()),)
    return replace(
        spec, capabilities=items, roles=roles, custody_role=None,
        domain_packs=(replace(pack, rules=rules),)
    )


LEADS = ApprovalRequirement("desk-leads", frozenset({"lead"}))
STAFF = frozenset({"clerk", "lead"})


@pytest.mark.parametrize(
    ("roles", "approval"),
    [
        (frozenset(), None),
        (STAFF, None),
        (STAFF, ApprovalRequirement("desk-leads", frozenset({"laed"}))),
    ],
    ids=["nobody named", "roles listed", "misspelled"],
)
def test_no_start_when_nobody_could_review_an_emergency(
    roles: frozenset[str], approval: ApprovalRequirement | None
) -> None:
    spec = lending(roles, approval)
    with pytest.raises(ProfileViolation, match="take_back: an emergency can skip a check"):
        Platform.build(spec, store=WatchedMemory())


@pytest.mark.parametrize(
    ("roles", "approval", "rule"),
    [
        (frozenset(), LEADS, {}),
        (STAFF, LEADS, {}),
        (STAFF | {"platform-approver"}, None, {}),
        (STAFF, None, {"waivable_facts": frozenset()}),
        (STAFF, None, {"purposes": frozenset({"research"})}),
        (STAFF, None, {"labels": PERSONAL, "capabilities": frozenset()}),
    ],
    ids=["named", "listed", "fallback listed", "none to skip", "other purpose", "other label"],
)
def test_an_app_whose_reviews_have_a_reader_starts(
    roles: frozenset[str], approval: ApprovalRequirement | None, rule: Mapping[str, Any]
) -> None:
    Platform.build(lending(roles, approval, **rule), store=WatchedMemory())
