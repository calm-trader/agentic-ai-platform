"""What two review teams found about people, runs and what a platform starts with.

Each test makes one finding happen, and failed before its fix.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from causeway.authority.ecdsa import EcdsaSigner
from causeway.authority.signer import HmacSigner
from causeway.contracts.delegation import BreakGlass, Constraints
from causeway.contracts.human import ApprovalRequirement, DecisionOutcome
from causeway.contracts.identity import DataClass, Principal, check_id
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    AttenuationViolation,
    ConfigurationError,
    ContractViolation,
    DigestMismatch,
    OutcomeUnknown,
    PolicyDenied,
    ProfileViolation,
    ReplayDetected,
)
from causeway.evidence import events
from causeway.evidence.replay import forensic_package
from causeway.gateway.model_gateway import ModelReply
from causeway.judgment import default_judge
from causeway.knowledge.memory import MemoryScope
from causeway.knowledge.retrieval import Chunk
from causeway.profiles import RetentionRule, load_profile
from causeway.registry.models import ModelCard, ModelCatalog, ModelRefused, Validation
from causeway.runtime.budgets import RunBudget
from causeway.runtime.workflow import RunStatus, Step, StepOutcome, Workflow, WorkflowRunner
from causeway.sdk import Platform
from causeway.sdk.app import AppSpec
from causeway.stores import SqliteStore, codec
from causeway.templates.government.app import build as build_government
from causeway.templates.government.app import staff
from guard_kit import (
    AUDITOR,
    AUTHORITY,
    CLERK,
    KEY,
    LEAD,
    LEND,
    NOTICE,
    NOW,
    READ,
    REFUND,
    SECOND_LEAD,
    SELL,
    WORKLOAD,
    Desk,
    fields_only,
    raising,
)
from test_reported_failures import LibraryBroker

YES, NO = DecisionOutcome.APPROVED, DecisionOutcome.DENIED
OpenStore = Callable[[Path], SqliteStore]


def one_step(step: Any, *capabilities: str) -> WorkflowRunner:
    only = Step("serve", step, capabilities=frozenset(capabilities), terminal=True)
    return WorkflowRunner(Workflow(id="desk", version="1", start="serve", steps=(only,)))


# -- C2: every model in the catalogue is held to the profile --------------------------


GOOD = ModelCard(
    id="judge-7",
    version="1",
    provider="in-house",
    validation=Validation("agency-report", 100, "Review lead", NOW.date(), date.max),
    serves=frozenset({default_judge().model_id}),
    residency="us",
    max_call_tokens=1000,
    agreements=frozenset({"no_training_on_agency_data", "authorized_for_cui"}),
)


def writer(name: str = "writer", **changes: Any) -> ModelCard:
    return replace(GOOD, id=name, serves=frozenset({name}), **changes)


BAD = {
    "is not validated": writer(validation=None),
    "runs in 'elsewhere'": writer(residency="elsewhere"),
    "agreement on file": writer(agreements=frozenset()),
}


class AgencyLogin:
    def verify(self, token: str, *, now: datetime) -> Principal:
        assert token == "staff-ticket"
        return replace(staff("worker-1", "caseworker"), authenticated_at=now)


class RealJudge:
    model_id = "judge-7"

    def ask(self, state: Any, questions: Any) -> Any:
        return default_judge().ask(state, questions)


def in_production(
    path: Path, open_store: OpenStore, *cards: ModelCard, tag_key: bytes = KEY
) -> Platform:
    from test_platform_start import proof_for

    private, _ = EcdsaSigner.generate()
    spec = build_government()
    spec = replace(spec, use_case=replace(spec.use_case, review_by=date.max))
    with Platform.build(spec) as sandbox:
        proof = proof_for(spec, sandbox.registry)
    return Platform.build(
        spec,
        sign_in=AgencyLogin(),
        release=proof,
        environment="production",
        credentials=LibraryBroker(),
        store=open_store(path / "agency.db"),
        signer=EcdsaSigner(active_key_id="k", private_key=private, tag_key=tag_key),
        judge=RealJudge(),
        judge_model_id="judge-7",
        catalog=ModelCatalog([GOOD, *cards]),
    )


@pytest.mark.parametrize("problem", BAD)
def test_production_checks_every_model_in_the_catalogue(
    tmp_path: Path, open_store: OpenStore, problem: str
) -> None:
    with pytest.raises(ProfileViolation, match=f"model writer .*{problem}"):
        in_production(tmp_path, open_store, BAD[problem])


def test_production_starts_with_a_good_second_model_and_a_retired_one(
    tmp_path: Path, open_store: OpenStore
) -> None:
    retired = replace(BAD["agreement on file"], id="old", retired=True)
    in_production(tmp_path, open_store, writer(), retired)


class Client:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> ModelReply:
        self.asked.append(model_id)
        return ModelReply("fine", served_by=model_id)


@pytest.mark.parametrize("problem", BAD)
def test_a_model_registered_after_the_start_is_checked_at_the_call(
    tmp_path: Path, open_store: OpenStore, problem: str
) -> None:
    platform = in_production(tmp_path, open_store)
    with pytest.raises(ConfigurationError, match="in use"):
        platform.models._catalog.register(BAD[problem])
    # Even if one gets in, the call checks its card again.
    platform.models._catalog = ModelCatalog([GOOD, BAD[problem], writer("writer-2")])
    run = platform.begin(
        principal=platform.sign_in("staff-ticket"),
        workload=WORKLOAD,
        purpose="claimant_service",
        capabilities=frozenset({"case.read"}),
        subject="CL-1001",
    )
    client = Client()

    def ask(model_id: str) -> None:
        run.complete(model_id, client, [{"role": "user", "content": "hello"}])

    with pytest.raises(ModelRefused):
        ask("writer")
    assert client.asked == []
    ask("writer-2")
    assert client.asked == ["writer-2"]


def test_a_card_does_not_escape_by_the_name_of_the_stand_in(
    tmp_path: Path, open_store: OpenStore
) -> None:
    card = replace(BAD["agreement on file"], id="offline-judge")
    with pytest.raises(ProfileViolation, match="agreement on file"):
        in_production(tmp_path, open_store, card)


# -- C9: a helper's action in doubt ---------------------------------------------------


@pytest.mark.parametrize("nested", [False, True])
def test_a_workflow_does_not_finish_while_a_helpers_action_is_in_doubt(
    desk: Desk, nested: bool
) -> None:
    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        helper = run.spawn(capabilities=frozenset({"lend_tool"}))
        if nested:
            helper = helper.spawn(capabilities=frozenset({"lend_tool"}))
        with suppress(OutcomeUnknown):
            helper.act("lend_tool", LEND, key="lend-1")
        return StepOutcome.finish(served=True)

    desk.library.after = raising(TimeoutError("no answer"))
    runner, run = one_step(serve, "lend_tool"), desk.run(budget=RunBudget(max_subagents=9))
    state = runner.start(run)
    assert (state.status, state.error) == (RunStatus.BLOCKED, "outcome_unknown")
    desk.library.after = lambda: None
    assert runner.resume(run).status is RunStatus.BLOCKED
    (record,) = desk.store.actions(status=ActionStatus.UNKNOWN)
    desk.guard.reconcile(record.intent.action_id)
    state = runner.resume(run)
    assert (state.status, state.data) == (RunStatus.COMPLETED, {"served": True})
    assert desk.library.did("lend_tool") == 1


def test_an_earlier_steps_helper_counts_too(desk: Desk) -> None:
    def first(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        helper = run.spawn(capabilities=frozenset({"lend_tool"}))
        with suppress(OutcomeUnknown):
            helper.act("lend_tool", LEND, key="lend-1")
        return StepOutcome.go("last")

    desk.library.after = raising(TimeoutError("no answer"))
    steps = (
        Step(
            "first",
            first,
            edges=frozenset({"last"}),
            capabilities=frozenset({"lend_tool"}),
        ),
        Step("last", lambda run, state: StepOutcome.finish(), terminal=True),
    )
    runner = WorkflowRunner(Workflow(id="desk", version="1", start="first", steps=steps))
    run = desk.run()
    assert runner.start(run).status is RunStatus.BLOCKED
    (record,) = desk.store.actions(status=ActionStatus.UNKNOWN)
    desk.guard.reconcile(record.intent.action_id)
    assert runner.resume(run).status is RunStatus.COMPLETED


# -- C10: two workers on one workflow -------------------------------------------------


def test_a_second_worker_takes_over_and_the_first_one_stops(
    tmp_path: Path, open_store: OpenStore
) -> None:
    """The record holds every read, whoever did it, and the late one ends nothing."""
    desks = [Desk(open_store(tmp_path / "s.db"))]
    desks.append(Desk(open_store(tmp_path / "s.db"), library=desks[0].library))
    turn: list[int] = []

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        turn.append(1)
        mine = len(turn)
        run.act("read_member", READ)
        run.act("read_member", READ)
        if mine == 1:
            other = desks[1].platform.rejoin(run.run_id, principal=CLERK, workload=WORKLOAD)
            answers.append(runner.resume(other))
        run.act("read_member", READ)
        return StepOutcome.finish(by=mine)

    answers: list[Any] = []
    runner = one_step(serve, "read_member")
    run = desks[0].run()
    late = runner.start(run)
    (first,) = answers
    assert first.status is RunStatus.COMPLETED and first.data == {"by": 2}
    assert late == first
    raw = desks[0].store.load_run(run.run_id)
    assert raw["budget"]["tool_calls"] == len(desks[0].library.grants) == 5
    assert len(desks[0].events(events.RUN_FINISHED)) == 1
    assert not desks[0].events(events.RUN_FAILED)


def test_the_one_who_was_overtaken_does_not_end_the_run(
    tmp_path: Path, open_store: OpenStore
) -> None:
    """The second worker is still busy when the first one finds out."""
    desks = [Desk(open_store(tmp_path / "s.db"))]
    desks.append(Desk(open_store(tmp_path / "s.db"), library=desks[0].library))
    go = threading.Event()
    begun = threading.Event()
    answers: list[Any] = []
    tried: list[str] = []

    def slow(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        if run is not second:
            thread.start()
            begun.wait(10)
            for _ in range(2):  # also when the step takes no for an answer
                with pytest.raises(PolicyDenied):
                    run.act("read_member", READ)
                tried.append("refused")
            return StepOutcome.finish(by="first")
        begun.set()
        go.wait(10)
        run.act("read_member", READ)
        return StepOutcome.finish(by="second")

    runner = one_step(slow, "read_member")
    run = desks[0].run()
    second = desks[1].run(run_id=run.run_id)
    thread = threading.Thread(target=lambda: answers.append(runner.resume(second)))
    told = runner.start(run)
    assert tried == ["refused", "refused"]
    assert told.status is RunStatus.RUNNING, "it runs, only not here"
    assert "by" not in told.data
    go.set()
    thread.join(10)
    assert [(a.status, a.data) for a in answers] == [(RunStatus.COMPLETED, {"by": "second"})]
    # The first worker's handle stays refused, also outside the step.
    with pytest.raises(PolicyDenied):
        run.act("read_member", READ)


def test_two_starts_of_one_run_do_the_work_once(tmp_path: Path, open_store: OpenStore) -> None:
    desks = [Desk(open_store(tmp_path / "s.db")) for _ in range(2)]
    first = desks[0].run()
    second = desks[1].run(run_id=first.run_id)
    entered: list[str] = []

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        entered.append(run.run_id)
        return StepOutcome.finish()

    runner = one_step(serve)
    load = desks[1].store.load_run

    def looks_free(run_id: str) -> Any:
        """The other start lands right after this one looked."""
        desks[1].store.load_run = load
        found = load(run_id)
        runner.start(first)
        return found

    desks[1].store.load_run = looks_free
    assert runner.start(second).status is RunStatus.COMPLETED
    assert len(entered) == 1


def test_threads_of_one_step_do_not_overtake_each_other(desk: Desk) -> None:
    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        threads = [
            threading.Thread(target=lambda: run.act("read_member", READ)) for _ in range(8)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return StepOutcome.finish()

    run = desk.run()
    state = one_step(serve, "read_member").start(run)
    assert (state.status, state.budget["tool_calls"]) == (RunStatus.COMPLETED, 8)


@pytest.mark.parametrize("which", range(1, 6))
@pytest.mark.parametrize("write", [1, 2], ids=["tool_count", "checkpoint"])
def test_a_checkpoint_that_landed_and_said_it_did_not_is_still_ours(
    desk: Desk, which: int, write: int
) -> None:
    """A dropped connection must not look like another worker."""

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        desk.store.fail_after = desk.store.writes + write
        for _ in range(which):
            with suppress(PolicyDenied):
                run.act("read_member", READ)
        return StepOutcome.finish()

    run = desk.run()
    state = one_step(serve, "read_member").start(run)
    assert (state.status, state.budget["tool_calls"]) == (RunStatus.COMPLETED, which)


def test_ending_a_run_from_elsewhere_keeps_what_it_used(desk: Desk) -> None:
    """A cancel comes from a handle that never counted."""

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("read_member", READ)
        run.act("refund_deposit", REFUND, key="k")
        return StepOutcome.finish()

    runner, run = one_step(serve, "read_member", "refund_deposit"), desk.run()
    assert runner.start(run).status is RunStatus.WAITING
    state = runner.cancel(desk.run(run_id=run.run_id), reason="not needed")
    assert (state.status, state.budget["tool_calls"]) == (RunStatus.CANCELLED, 2)


# -- C11: a run cannot add a recipient --------------------------------------------------


def test_a_run_cannot_open_a_way_out_the_capability_does_not_have(store: Any) -> None:
    desk = Desk(store, change=fields_only("send_notice", lambda c: replace(
        c, destinations={"member-portal"}
    )))
    for bounds in (None, Constraints(destinations=frozenset({"letter"}))):
        run = desk.run(constraints=bounds)
        assert desk.refused(lambda r=run: r.act("send_notice", NOTICE, key="k")) == (  # type: ignore[misc]
            "destination_not_allowed"
        )


# -- C12: who may read an approval packet ------------------------------------------------


def test_nothing_is_read_for_another_tenant(desk: Desk) -> None:
    """The same queue name in two tenants, on one platform."""
    _, pause = desk.waiting()
    stranger = replace(LEAD, id="lead-mallory", tenant="river-street")
    approvals = desk.platform.approvals
    before = desk.store.head().sequence
    assert approvals.pending(reader=stranger) == ()
    (listed,) = desk.events(events.QUEUE_READ)
    assert (listed.actor, listed.tenant) == (stranger.id, stranger.tenant)
    assert dict(listed.payload) == {"returned": 0}
    for call in (
        lambda: approvals.look(pause.approval_id, reader=stranger, reason="curious"),
        lambda: approvals.tally(pause.approval_id, reader=stranger, now=desk.now),
    ):
        with pytest.raises(ContractViolation, match="another tenant"):
            call()
        refusal = desk.store.events()[-1]  # who tried is on record
        assert (refusal.event_type, refusal.actor) == (events.POLICY_DENIED, stranger.id)
    refused = desk.run()
    with pytest.raises(PolicyDenied) as caught:
        refused.act("sell_tool", SELL, key="s")
    detail = [e for e in desk.store.events() if e.protected_ref and e.tenant != stranger.tenant]
    action_id = str(caught.value.action_id)
    for read, run_id in (
        (lambda: desk.platform.why(action_id, reader=stranger, reason="x"), refused.run_id),
        (
            lambda: forensic_package(
                desk.store, pause.run_id, reader=stranger, reason="x", include_protected=True
            ),
            pause.run_id,
        ),
        *(
            (
                lambda ref=str(e.protected_ref): desk.store.protected(
                    ref, reader=stranger, reason="x"
                ),
                e.run_id,
            )
            for e in detail
        ),
    ):
        so_far = desk.store.head().sequence
        with pytest.raises(ContractViolation, match="another tenant"):
            read()
        (refusal,) = desk.store.events()[so_far:]
        assert (refusal.event_type, refusal.actor) == (events.POLICY_DENIED, stranger.id)
        assert (refusal.tenant, refusal.run_id) == (CLERK.tenant, run_id)
    assert desk.why(action_id) == "prohibited_autonomy"  # still the reason of the refusal
    seen = {e.event_type for e in desk.store.events()[before:] if e.actor == stranger.id}
    assert seen == {events.QUEUE_READ, events.POLICY_DENIED}


def test_who_reads_is_on_record_and_needs_no_right_to_approve(desk: Desk) -> None:
    """Auditors and operators need these calls. Which roles get them is for the screen."""
    _, pause = desk.waiting()
    approvals = desk.platform.approvals
    (entry,) = approvals.pending(reader=AUDITOR)
    approvals.look(entry.approval_id, reader=AUDITOR, reason="audit")
    approvals.tally(entry.approval_id, reader=AUDITOR, now=desk.now)
    mine = [e for e in desk.store.events() if e.actor == AUDITOR.id]
    assert [e.event_type for e in mine] == [
        events.QUEUE_READ, events.PACKET_OPENED, events.QUEUE_READ
    ]
    assert {e.tenant for e in mine} == {AUDITOR.tenant}
    assert mine[-1].payload == {"approval_id": pause.approval_id}


def test_a_tally_holds_nothing_from_the_packet_or_the_votes(desk: Desk) -> None:
    _, pause = desk.waiting()
    item = desk.platform.approvals.look(pause.approval_id, reader=LEAD, reason="to decide")
    desk.platform.approvals.vote(
        approval_id=pause.approval_id,
        approver=LEAD,
        outcome=YES,
        packet_digest=item.packet_digest,
        now=desk.now,
        rationale="their rent is late",
    )
    tally = desk.platform.approvals.tally(pause.approval_id, reader=AUDITOR, now=desk.now)
    assert (tally.standing.value, tally.quorum, tally.deciders) == ("approved", 1, (LEAD.id,))
    for hidden in ("M-1001", "40.00", "rent"):
        assert hidden not in repr(tally)


# -- C13: a permission is for one app in one environment ----------------------------------


def test_another_app_with_the_same_key_refuses_the_envelope(desk: Desk) -> None:
    def other(**changes: Any) -> Platform:
        environment = changes.pop("environment", "sandbox")
        spec: AppSpec = replace(desk.platform.spec, **changes)
        platform = Platform.build(
            spec,
            store=desk.store,  # where the run is on file
            shares_store_with=frozenset({desk.platform.spec.name}),
            signer=HmacSigner({"k1": KEY}, "k1"),
            clock=lambda: desk.now,
        )
        assert environment == platform.environment
        return platform

    def refused(platform: Platform) -> bool:
        try:
            platform.guard.submit(
                capability_id="lend_tool",
                arguments=LEND,
                delegation=desk.envelope(desk.run(), "lend_tool"),
                idempotency_key="k",
            )
        except PolicyDenied:
            return True
        return False

    assert not refused(other())
    assert refused(other(name="another_library"))
    assert "sandbox" in desk.platform.audience and "production" not in desk.platform.audience


# -- C14, C15: a review after an emergency -------------------------------------------------


def in_an_emergency(store: Any, *, quorum: int = 2) -> tuple[Desk, str, Any]:
    """An action that ran in an emergency, and the review of it."""
    desk = Desk(
        store,
        change=fields_only(
            "lend_tool", lambda c: replace(c, approval=replace(AUTHORITY, quorum=quorum))
        ),
    )
    desk.library.facts["member_in_good_standing"] = False
    flood = BreakGlass("the cellar is flooding", CLERK.id, NOW + timedelta(days=1))
    run = desk.run(emergency=flood)
    receipt = run.act("lend_tool", LEND, key="k")
    run.end()
    (entry,) = desk.queue()
    assert entry.after_the_fact and entry.quorum == quorum
    return desk, entry.approval_id, receipt


def dispose(desk: Desk) -> int:
    kind = desk.store.actions()[0].retention_class
    done: int = desk.store.dispose(
        before=NOW + timedelta(days=36500), retention_class=kind, authority="schedule-3"
    )
    return done


@pytest.fixture
def no_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests dispose at once. A limit's window and the shortest time of a class forbid it."""
    monkeypatch.setattr("causeway.stores._sql.SqlStore._note_windows", lambda *_: None)
    monkeypatch.setattr("causeway.stores._rules.check_kept_long_enough", lambda *_, **__: None)


@pytest.mark.parametrize("first", [YES, NO])
def test_a_review_for_two_is_kept_until_it_is_answered(
    store: Any, no_window: None, first: DecisionOutcome
) -> None:
    desk, review, receipt = in_an_emergency(store)
    dispose(desk)
    assert not desk.store.action(receipt.action_id).redacted
    desk.vote(review, LEAD, first)
    dispose(desk)
    # One no answers it. One yes of two does not.
    assert desk.store.action(receipt.action_id).redacted is (first is NO)
    if first is YES:
        desk.vote(review, SECOND_LEAD)
        dispose(desk)
        assert desk.store.action(receipt.action_id).redacted
    desk.store.verify()


@pytest.mark.parametrize(("answer", "later"), [(YES, NO), (NO, YES)])
def test_an_answered_review_stays_answered(
    store: Any, answer: DecisionOutcome, later: DecisionOutcome
) -> None:
    desk, review, _ = in_an_emergency(store, quorum=1)
    desk.vote(review, LEAD, answer)
    with pytest.raises(ContractViolation, match="answered"):
        desk.vote(review, SECOND_LEAD, later)
    tally = desk.platform.approvals.tally(review, reader=AUDITOR, now=desk.now)
    assert tally.standing.value == answer.value


def test_the_store_holds_an_answer_when_two_come_at_once(store: Any) -> None:
    """Both reviewers saw an open review. The transaction decides which one was first."""
    desk, review, _ = in_an_emergency(store, quorum=1)
    add = desk.store.add_vote

    def slow(vote: Any, **given: Any) -> None:
        desk.store.add_vote = add
        desk.vote(review, SECOND_LEAD, YES)
        add(vote, **given)

    desk.store.add_vote = slow
    with pytest.raises(ContractViolation):
        desk.vote(review, LEAD, NO)
    tally = desk.platform.approvals.tally(review, reader=AUDITOR, now=desk.now)
    assert tally.standing.value == "approved"


# -- C17: an ended run, after its records are gone ------------------------------------------


def test_a_run_stays_ended_after_its_records_are_disposed_of(store: Any, no_window: None) -> None:
    desk = Desk(store)

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("read_member", READ)
        return StepOutcome.finish(note="something private")

    runner, run = one_step(serve, "read_member"), desk.run()
    assert runner.start(run).status is RunStatus.COMPLETED
    assert dispose(desk) and not dispose(desk), "a second disposal finds nothing"
    raw = desk.store.load_run(run.run_id)
    assert raw == {"status": "completed"}

    again = desk.run(run_id=run.run_id)
    count = len(desk.library.grants)
    for start in (runner.start, runner.resume):
        with pytest.raises(ContractViolation):
            start(again)
    with pytest.raises(ContractViolation):
        desk.store.save_run(run.run_id, {"status": "running"})
    with pytest.raises(ContractViolation, match="ended"):
        desk.platform.rejoin(run.run_id, principal=CLERK, workload=WORKLOAD)
    assert desk.refused(lambda: again.act("read_member", READ)) == "run_ended"
    again.keep_budget()
    assert desk.refused(lambda: again.act("read_member", READ)) == "run_ended"
    assert again.end().status is RunStatus.COMPLETED
    assert len(desk.library.grants) == count
    desk.store.verify()


# -- C20: a start that was refused changes nothing -------------------------------------------


def test_a_refused_start_leaves_the_default_retention(store: Any) -> None:
    desk = Desk(store)
    before = desk.store.append(events_draft(desk)).retention_class
    profile = load_profile("general")
    other = "three_years"
    more = RetentionRule(other, "Three years", 1095, "our own")
    changed = replace(
        desk.platform.spec,
        profile=replace(profile, default_retention=other, retention=(*profile.retention, more)),
    )
    pack = replace(changed.domain_packs[0], description="other rules, same version")
    signer = HmacSigner({"k1": KEY}, "k1")
    with pytest.raises(ConfigurationError, match="new version"):
        Platform.build(replace(changed, domain_packs=(pack,)), store=store, signer=signer)
    assert desk.store.append(events_draft(desk)).retention_class == before
    Platform.build(changed, store=store, signer=signer)
    start = desk.events(events.PLATFORM_STARTED)[-1]
    assert start.retention_class == other
    assert desk.store.append(events_draft(desk)).retention_class == other


def events_draft(desk: Desk) -> Any:
    from causeway.contracts.evidence import EventDomain
    from causeway.contracts.store import EventDraft

    return EventDraft(EventDomain.AGENT, "app.note", "r", "brook-street", "somebody")


# -- C35: a child does not start before its parent -------------------------------------------


def test_a_helpers_envelope_starts_no_earlier_than_its_parents(desk: Desk) -> None:
    """Two servers' clocks differ, or somebody asks for an earlier moment."""
    parent = desk.run().delegation
    child = desk.platform.issuer.attenuate(
        parent, capabilities=frozenset({"lend_tool"}), now=NOW - timedelta(minutes=5)
    )
    assert child.body.issued_at == parent.body.issued_at
    assert not child.body.is_live(now=NOW - timedelta(minutes=1))


# -- C36: a bound comes back letter for letter -------------------------------------------------


def test_a_bound_with_an_accent_survives_a_restart(desk: Desk) -> None:
    split, joined = "cafe\u0301", "caf\u00e9"  # look the same, and are two ids
    bounds = Constraints(
        resources=frozenset({split}),
        destinations=frozenset({split, "b"}),
        max_risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
    )

    run = desk.run(constraints=bounds)
    run.keep_budget()
    run.budget.charge_tool_call()
    again = desk.platform.rejoin(run.run_id, principal=CLERK, workload=WORKLOAD)
    assert again.delegation.body.constraints == bounds
    assert again.identity() == run.identity()
    assert joined not in (again.delegation.body.constraints.resources or ())


# -- C37: one history is about one person --------------------------------------------------------


def test_two_people_never_share_a_reference(desk: Desk) -> None:
    signer = desk.platform.signer
    pairs = [
        ("a|b", "c"),
        ("a", "b|c"),
        ("a|", "b|c"),
        ("a||", "bc"),
        ("a", "||bc"),
        ('["a', 'b","c"]'),
        ("", '|["a|b","c"]'),
        ("a", "bc"),
    ]
    made = {events.subject_ref(signer, tenant=t, subject=s) for t, s in pairs}
    assert len(made) == len(pairs)
    # What is on file under an ordinary id is still found.
    assert events.subject_ref(signer, tenant="t", subject="s") == signer.tag("subject", "t|s")


# -- A helper never reaches what the run could not --------------------------------------------

WISHES = (
    Constraints(data_classes=frozenset({"restricted"})),
    Constraints(resources=frozenset({"case-7"})),
    Constraints(destinations=frozenset({"letter"})),
    Constraints(max_amount=None, currencies=frozenset({"EUR"})),
    Constraints(resources=frozenset()),
    Constraints(),
)


def reached(desk: Desk, run: Any) -> set[str]:
    """What one run gets by reading documents, by recalling a case and by acting."""
    found = {f"doc:{chunk.id}" for chunk in run.retrieve("ladder supplier memo").chunks}
    with suppress(PolicyDenied):
        run.recall("finding", scope=MemoryScope.CASE, case_id="case-7")
        found.add("case")
    with suppress(PolicyDenied):
        run.act("read_member", READ)
        found.add("member")
    return found


@pytest.mark.parametrize("held", WISHES)
@pytest.mark.parametrize("wish", WISHES)
def test_a_helper_reaches_no_more_than_the_run(
    desk: Desk, held: Constraints, wish: Constraints
) -> None:
    for name, label in (("open", DataClass.INTERNAL), ("board", DataClass.RESTRICTED)):
        desk.platform.retrieval.ingest(
            Chunk(name, "Memo: the ladder supplier is dropped.", "files", "1", "Head of lending",
                  label, NOW, tenant="brook-street")
        )
    parent = desk.run(constraints=held)
    allowed = reached(desk, parent)
    met = held.meet(wish)
    assert met.narrows(held)
    signed = desk.platform.issuer.attenuate
    with suppress(AttenuationViolation):
        signed(parent.delegation, constraints=wish)
        assert wish.narrows(held)
    try:
        helper = parent.spawn(capabilities=frozenset({"read_member"}), constraints=wish)
    except AttenuationViolation:
        assert not wish.narrows(held)
        return
    assert reached(desk, helper) <= allowed


def test_a_run_that_names_its_cases_can_hand_one_on(desk: Desk) -> None:
    run = desk.run(constraints=Constraints(resources=frozenset({"case-7", "case-8"})))
    one = Constraints(resources=frozenset({"case-7"}))
    helper = run.spawn(capabilities=frozenset({"read_member"}), constraints=one)
    assert helper.delegation.body.constraints.resources == {"case-7"}
    with pytest.raises(AttenuationViolation, match="name them in begin"):
        desk.run().spawn(capabilities=frozenset({"read_member"}), constraints=one)


# -- One person has one id ---------------------------------------------------------------------

ODD = (
    "", " ", "clerk-ines ", "\tclerk-ines", "clerk\u200b-ines", "clerk-\u202eines", "jose\u0301",
    "clerk\u00a0ines", "clerk\nines", "clerk\u3164ines", "clerk\ufe0fines", "clerk\u00adines",
)


@pytest.mark.parametrize("odd", ODD)
def test_an_id_that_can_pass_for_another_is_refused(desk: Desk, odd: str) -> None:
    _, pause = desk.waiting()
    item = desk.platform.approvals.look(pause.approval_id, reader=LEAD, reason="to decide")
    for change in ({"id": odd}, {"tenant": odd}, {"roles": LEAD.roles | {odd}}):
        who = replace(LEAD, **change)
        for call in (
            lambda who=who: desk.run(who),
            lambda who=who: desk.platform.approvals.pending(reader=who),
            lambda who=who: desk.platform.approvals.look(
                pause.approval_id, reader=who, reason="to decide"
            ),
            lambda who=who: desk.platform.approvals.vote(
                approval_id=pause.approval_id, approver=who, outcome=YES,
                packet_digest=item.packet_digest, now=desk.now,
            ),
        ):
            with pytest.raises(ContractViolation, match="permanent id"):
                call()


@pytest.mark.parametrize(
    "good",
    ["jos\u00e9", "Clerk-Ines", "\u5f20\u4f1f", "Ana Ruiz", "a|b", "\u0905\u0928\u093f"],
)
def test_ordinary_ids_of_any_script_are_taken(good: str) -> None:
    check_id("an id", good)


def test_nobody_signs_in_as_the_platforms_own_tenant(desk: Desk) -> None:
    with pytest.raises(ContractViolation, match="kept for the platform"):
        desk.run(replace(CLERK, tenant=events.PLATFORM))


# -- An emergency nobody reviewed holds the next one back ----------------------------------------


def test_an_overdue_review_comes_before_the_next_emergency(desk: Desk) -> None:
    def emergency(who: Any = CLERK, run_id: str | None = None) -> Any:
        flood = BreakGlass("the cellar is flooding", who.id, desk.now + timedelta(days=1))
        return desk.run(who, emergency=flood, run_id=run_id)

    run, pause = desk.waiting("send_notice", NOTICE, run=emergency())
    desk.vote(pause.approval_id, LEAD)
    desk.resume(pause)
    review = desk.events(events.EMERGENCY_REVIEW_OPENED)[-1].payload["approval_id"]
    emergency()  # not overdue yet
    desk.wait(days=1)
    before = run.report()
    retry = desk.platform.run_id_for("next", principal=CLERK, subject="M-1001")
    for requested in (None, retry):
        with pytest.raises(ContractViolation, match=f"review {review} in queue .* was due by"):
            emergency(run_id=requested)
    denials = desk.events(events.POLICY_DENIED)
    assert all(event.actor == CLERK.id for event in denials)
    assert len({event.run_id for event in denials}) == 2
    assert run.report() == before
    desk.run()  # ordinary work goes on
    emergency(replace(CLERK, id="clerk-omar"))  # and a colleague can still help
    desk.vote(review, SECOND_LEAD)
    emergency(run_id=retry)


def test_an_action_that_never_ran_holds_nobody_back(desk: Desk) -> None:
    """Its review is open and nobody can answer it."""
    flood = BreakGlass("the cellar is flooding", CLERK.id, NOW + timedelta(hours=1))
    _, pause = desk.waiting("send_notice", NOTICE, run=desk.run(emergency=flood))
    desk.vote(pause.approval_id, LEAD)
    desk.store.fail_before = desk.store.writes + 2
    with pytest.raises(PolicyDenied):
        desk.resume(pause)
    desk.store.heal()
    assert desk.status(pause.action_id) is ActionStatus.WAITING
    desk.wait(hours=2)
    later = replace(flood, review_by=desk.now + timedelta(hours=1))
    desk.run(emergency=later)


# -- A yes can be taken back ------------------------------------------------------------------


def test_an_approver_takes_a_yes_back_while_the_action_waits(desk: Desk) -> None:
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, LEAD)
    desk.wait(minutes=1)
    with pytest.raises(ReplayDetected, match="already decided"):
        desk.vote(pause.approval_id, LEAD, YES)
    desk.vote(pause.approval_id, LEAD, NO)
    for outcome in (YES, NO):
        with pytest.raises(ReplayDetected, match="already decided"):
            desk.vote(pause.approval_id, LEAD, outcome)
    with pytest.raises(ContractViolation, match="closed"):
        desk.vote(pause.approval_id, SECOND_LEAD)
    assert desk.refused(lambda: desk.resume(pause)) == "approval_denied"
    assert not desk.library.landed


def test_a_yes_cannot_be_taken_back_once_the_action_ran(desk: Desk) -> None:
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, LEAD)
    desk.resume(pause)
    with pytest.raises(ContractViolation, match="closed"):
        desk.vote(pause.approval_id, LEAD, NO)


# -- What somebody who can write to the store gets ---------------------------------------------


def edit(desk: Desk, table: str, old: str, new: str) -> None:
    with desk.store._transaction() as db:
        rows = db.execute(f"SELECT rowid, body FROM {table}").fetchall()
        changed = [(body.replace(old, new), n) for n, body in rows if old in body]
        assert changed
        db.executemany(f"UPDATE {table} SET body = ? WHERE rowid = ?", changed)


def test_nobody_can_be_the_number_of_people_needed(desk: Desk) -> None:
    with pytest.raises(ContractViolation, match="at least one"):
        ApprovalRequirement(queue="q", quorum=0)
    _, pause = desk.waiting()
    edit(desk, "approvals", '"quorum":1', '"quorum":0')
    with pytest.raises((ContractViolation, PolicyDenied)):
        desk.resume(pause)
    assert not desk.library.landed


def test_a_no_written_as_text_does_not_disappear(desk: Desk) -> None:
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, LEAD)
    desk.vote(pause.approval_id, SECOND_LEAD, NO)
    edit(desk, "votes", '{"$enum":["DecisionOutcome","DENIED"]}', '"denied"')
    with pytest.raises((ContractViolation, PolicyDenied)):
        desk.resume(pause)
    assert not desk.library.landed


def test_an_action_changed_on_file_does_not_start(desk: Desk) -> None:
    """Changed after the guard's last look, so only the store can notice."""
    begin = desk.store.begin_action

    def late(*args: Any, **given: Any) -> Any:
        edit(desk, "actions", "T-042", "T-043")
        return begin(*args, **given)

    desk.store.begin_action = late
    with suppress(PolicyDenied, DigestMismatch):
        desk.run().act("lend_tool", LEND, key="k")
    assert not desk.library.landed


def test_every_record_type_can_be_read_back_with_its_enums() -> None:
    for kind in codec.STORABLE.values():
        if hasattr(kind, "__dataclass_fields__"):
            codec._enum_hints(kind)


# -- A tag key anybody can guess ---------------------------------------------------------------


@pytest.mark.parametrize("weak", [b"k" * 32, b"ab" * 16, b"\0" * 64])
def test_production_refuses_a_tag_key_that_is_not_random(
    tmp_path: Path, open_store: OpenStore, weak: bytes
) -> None:
    with pytest.raises(ProfileViolation, match="token_bytes"):
        in_production(tmp_path, open_store, tag_key=weak)
    with pytest.raises(ConfigurationError, match="at least 32"):
        in_production(tmp_path, open_store, tag_key=b"short")


@pytest.mark.parametrize("address", [False, True])
def test_disposed_original(store: Any, no_window: None, address: bool) -> None:
    from test_returns import payment, reversible_return

    desk = Desk(store, change=reversible_return)
    run = desk.run()
    args = dict(LEND, remark="4 Mill Lane") if address else LEND
    first = run.act("lend_tool", args, key="initial")
    run.end()
    dispose(desk)
    assert store.action(first.action_id).redacted
    back = desk.run().act("take_back", SELL, key="back")
    last = desk.run().act("sell_tool", SELL, key="again")
    assert payment(desk).address_changes == (last.action_id, back.action_id) + (
        (first.action_id,) if address else ()
    )
    assert store.action(last.action_id).can_restore_address


def test_disposal_keeps_the_address_warning_without_the_address(
    store: Any, no_window: None,
) -> None:
    from guard_kit import NOTICE
    from test_guard_last_moment import address_book

    desk = Desk(store, change=address_book)
    run = desk.run()
    receipt = run.act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="move")
    run.end()
    dispose(desk)
    blank = store.action(receipt.action_id)
    assert blank.redacted and not blank.intent.arguments
    _, pause = desk.waiting("send_notice", NOTICE)
    item = store.approval(pause.approval_id)[0]
    assert "address on file" in item.packet.facts[0]
    assert "4 Mill Lane" not in str(item.packet.facts)
