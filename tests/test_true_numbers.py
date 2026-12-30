"""Numbers that are true, limits that hold, and a record that only the platform writes."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from apps.patient_access.app import build as build_clinic

from causeway.authority import HmacSigner
from causeway.authority.ecdsa import EcdsaSigner
from causeway.conformance.runner import run_conformance
from causeway.contracts.identity import DataClass, WorkloadIdentity
from causeway.contracts.judgment import JudgmentResult, Noul, Usage
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    BudgetExhausted,
    CausewayError,
    ConfigurationError,
    ContractViolation,
    JudgmentUnavailable,
    LimitReached,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    ProfileViolation,
    PublicCode,
)
from causeway.evidence import events
from causeway.evidence.export import export_jsonl
from causeway.evidence.replay import reconstruct
from causeway.gateway.model_gateway import ModelReply, ModelUnavailable, RunContext
from causeway.judgment import default_judge
from causeway.judgment.systemone import HostedSystemOne
from causeway.profiles import load_profile
from causeway.registry import CapabilityResult
from causeway.registry.models import ModelCard, ModelCatalog, ModelKind, ModelRefused, Validation
from causeway.runtime.budgets import RunBudget
from causeway.runtime.workflow import (
    Case,
    Step,
    StepOutcome,
    Workflow,
    WorkflowRunner,
)
from causeway.sdk.app import AppSpec, Daily
from causeway.sdk.platform import Platform, offline_catalog
from causeway.stores import MemoryStore, SqliteStore, _sql
from causeway.verify.falsify import FalsificationSuite, Falsifier
from causeway.verify.supervisors import Position, ReviewCase, SupervisorVerdict
from guard_kit import AUDITOR, CLERK, KEY, LEAD, LEND, READ, REFUND, WORKLOAD, Desk
from test_reported_failures import LibraryBroker

REPORT = Validation("check", 1, "lab", date.min, date.max)
MEMBER_READ = frozenset({"read_member"})
QUESTION = {"q": Noul("Is it so?")}
SAY = [{"role": "user", "content": "hello"}]


class Writer:
    """A model client that says what it is told to say, and counts."""

    def __init__(self, *usage: Any, error: Exception | None = None) -> None:
        self.usage, self.error, self.calls = usage, error, 0
        self.before: Callable[[], None] = lambda: None

    def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> ModelReply:
        self.calls += 1
        self.before()
        if self.error:
            raise self.error
        return ModelReply("fine", *self.usage, served_by=model_id)


def library(
    store: Any = None, *, most: int | None = 1000, daily: Daily | None = None, **card: Any
) -> Platform:
    """The tool library with an ordinary model next to the judge."""
    spec = Desk(MemoryStore()).platform.spec
    writer = ModelCard(
        "writer", "1", "test", max_call_tokens=most, residency="eu", **card,
        kind=ModelKind.SYSTEM_TWO,
        serves=frozenset({"writer"}), validation=REPORT,
    )
    return Platform.build(
        replace(spec, daily=daily or Daily()),
        store=store or MemoryStore(),
        signer=HmacSigner({"k1": KEY}, "k1"),
        catalog=ModelCatalog(
            [
                *offline_catalog(spec).all(), writer,
                replace(writer, id="spare", fallbacks=(), serves=frozenset({"spare"})),
            ]
        ),
    )


def begin(platform: Platform, *, capabilities: frozenset[str] = MEMBER_READ, **how: Any) -> Any:
    return platform.begin(
        principal=CLERK, workload=WORKLOAD, purpose="lending", subject="M-1001",
        capabilities=capabilities, **how
    )


def of(platform: Platform, kind: str) -> list[Mapping[str, Any]]:
    return [e.payload for e in platform.store.events() if e.event_type == kind]


# -- N1: every model call is counted, and the limit holds before the call -------------


def test_a_loop_of_ordinary_calls_ends() -> None:
    """It made 300 calls with 90 million tokens in one run, and no counter moved."""
    platform, client = library(), Writer(200_000, 100_000)
    run = begin(platform)
    with pytest.raises(BudgetExhausted):
        for _ in range(300):
            run.complete("writer", client, SAY)
    assert client.calls < 10
    assert run.model_use.tokens == client.calls * 300_000


def test_the_number_of_calls_ends_a_loop_of_small_ones() -> None:
    platform, client = library(), Writer(1, 0)
    run = begin(platform, budget=RunBudget(max_model_calls=3))
    for _ in range(3):
        run.complete("writer", client, SAY)
    for _ in range(5):
        with pytest.raises(BudgetExhausted):
            run.complete("writer", client, SAY)
    assert client.calls == 3
    # Said once. A loop would otherwise fill the store.
    (refused,) = of(platform, events.MODEL_REFUSED)
    assert refused["public_code"] == PublicCode.LIMIT_REACHED.value and "call_id" not in refused


def test_nothing_is_sent_that_the_budget_might_not_cover() -> None:
    platform, client = library(most=600), Writer(10, 10)
    run = begin(platform, budget=RunBudget(max_model_tokens=599))
    with pytest.raises(BudgetExhausted):
        run.complete("writer", client, SAY)
    assert client.calls == 0 and of(platform, events.MODEL_CALLED) == []


def test_calls_at_the_same_time_cannot_pass_the_limit_together() -> None:
    platform, client = library(most=1000), Writer(1, 1)
    run = begin(platform, budget=RunBudget(max_model_tokens=3000))
    inside, release = threading.Semaphore(0), threading.Event()

    def wait() -> None:
        inside.release()
        release.wait(20)

    client.before = wait
    turned_away: list[Exception] = []
    away = threading.Semaphore(0)

    def ask() -> None:
        try:
            run.complete("writer", client, SAY)
        except BudgetExhausted as spent:
            turned_away.append(spent)
            away.release()

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for thread in threads:
        thread.start()
    for _ in range(3):
        assert inside.acquire(timeout=20)
    for _ in range(5):
        assert away.acquire(timeout=20)
    assert run.model_use.open_calls == 3 and run.model_use.tokens == 3000
    release.set()
    for thread in threads:
        thread.join(20)
    assert (client.calls, len(turned_away)) == (3, 5)
    assert (run.model_use.open_calls, run.model_use.tokens) == (0, 6)


def test_the_judge_the_guard_and_a_subagent_draw_on_one_budget() -> None:
    platform, client = library(), Writer(5, 5)
    run = begin(platform, capabilities=frozenset({"lend_tool"}))
    run.complete("writer", client, SAY)
    assert run.model_use.calls == 1
    run.ask("state", QUESTION, risk_tier=RiskTier.R1_INTERNAL_READ)
    assert run.model_use.calls == 2
    helper = run.spawn(capabilities=frozenset({"lend_tool"}))
    helper.complete("writer", client, SAY)
    assert run.model_use.calls == helper.model_use.calls == 3


def test_the_guards_own_judge_is_paid_for_and_stops_the_action(desk: Desk) -> None:
    run = desk.run(budget=RunBudget(max_model_calls=1))
    run.act("lend_tool", LEND, key="k-1")
    assert run.model_use.calls == 1
    with pytest.raises(PolicyDenied) as refusal:
        run.act("lend_tool", {**LEND, "tool_id": "T-101"}, key="k-2")
    assert refusal.value.public_code is PublicCode.LIMIT_REACHED
    assert not refusal.value.retryable
    assert desk.why(refusal.value.action_id) == "budget_exhausted"
    assert (desk.judge.calls, desk.library.did("lend_tool")) == (1, 1)


def test_a_fallback_is_charged_with_its_own_maximum() -> None:
    platform, client = library(fallbacks=("spare",)), Writer()
    platform.set_switch("model:writer", off=True, by="on-call", reason="test")
    run = begin(platform)
    run.complete("writer", client, SAY)
    assert (run.model_use.calls, run.model_use.tokens) == (1, 1000)
    assert of(platform, events.MODEL_CALLED)[0]["model_id"] == "spare"


def test_a_new_handle_and_a_restart_do_not_refill(tmp_path: Path) -> None:
    client = Writer(400, 0)
    with library(SqliteStore(tmp_path / "s.db")) as first:
        run = begin(first, budget=RunBudget(max_model_calls=2))
        run.complete("writer", client, SAY)
        run_id = run.run_id
        generous = RunBudget(max_model_calls=99)
        begin(first, run_id=run_id, budget=generous).complete("writer", client, SAY)
    with library(SqliteStore(tmp_path / "s.db")) as second:
        again = begin(second, run_id=run_id, budget=generous)
        with pytest.raises(BudgetExhausted):
            again.complete("writer", client, SAY)
        assert (again.model_use.calls, again.model_use.tokens) == (2, 800)


def test_a_call_that_died_with_its_process_stays_paid_for(tmp_path: Path) -> None:
    class Killed(BaseException):
        """The process is gone, so nothing after this runs."""

    def die() -> None:
        raise Killed

    client = Writer(1, 1)
    client.before = die
    platform = library(SqliteStore(tmp_path / "s.db"))
    run = begin(platform)
    with pytest.raises(Killed):
        run.complete("writer", client, SAY)
    platform.close()
    with library(SqliteStore(tmp_path / "s.db")) as after:
        use = begin(after, run_id=run.run_id).model_use
        assert (use.calls, use.open_calls, use.tokens) == (1, 1, 1000)
        story = reconstruct(after.store, run.run_id)
        (called,) = of(after, events.MODEL_CALLED)
        assert story.open_model_calls == (called["call_id"],)


def test_a_run_that_nobody_began_gets_no_model_and_leaves_no_event() -> None:
    """Else a new id for each call would be a new budget for each call."""
    platform, client = library(), Writer(1, 1)
    run = begin(platform)
    before = platform.store.head()
    for run_id, tenant in (("run_made_up", run.tenant), (run.run_id, "somebody-else")):
        context = RunContext(run_id, tenant, "a", "lending", RiskTier.R1_INTERNAL_READ, None)
        with pytest.raises(ContractViolation, match="no model budget"):
            platform.models.complete(
                context, platform.guard.vault(run_id), "writer", client, SAY, {}
            )
    assert client.calls == 0 and platform.store.head() == before


def test_asking_for_a_model_that_is_refused_is_not_free() -> None:
    platform = library()
    run = begin(platform, budget=RunBudget(max_model_calls=4))
    for _ in range(4):
        with pytest.raises(ModelRefused):
            run.complete("no-such-model", Writer(), SAY)
    for _ in range(10):
        with pytest.raises(BudgetExhausted):
            run.complete("no-such-model", Writer(), SAY)
    assert len(of(platform, events.MODEL_REFUSED)) == 5


def test_an_ended_run_asks_no_model() -> None:
    """Also not through a judge that somebody still holds."""
    platform, client = library(), Writer(1, 1)
    run = begin(platform)
    judge = run.judge(risk_tier=RiskTier.R1_INTERNAL_READ)
    run.end()
    with pytest.raises(CausewayError):
        run.complete("writer", client, SAY)
    with pytest.raises(PolicyDenied) as refusal:
        judge.ask("state", QUESTION)
    assert refusal.value.reason_code == "run_ended"
    assert client.calls == 0 and of(platform, events.MODEL_CALLED) == []


def test_a_profile_sets_what_a_run_may_use_at_most() -> None:
    profile = replace(load_profile("general"), run_limits={"max_model_calls": 2})
    assert profile.default_budget == RunBudget(max_model_calls=2)
    desk = Desk(MemoryStore(), profile=profile)
    assert desk.run().model_use.max_calls == 2
    assert desk.run(budget=RunBudget(max_model_calls=50)).model_use.max_calls == 2
    assert desk.run(budget=RunBudget(max_model_calls=1)).model_use.max_calls == 1
    for wrong in ({"max_spend": 1}, {"max_steps": 0}):
        with pytest.raises(ConfigurationError, match="run_limits"):
            replace(profile, run_limits=wrong)


# -- N2: unknown is not zero -----------------------------------------------------------


@pytest.mark.parametrize(
    "usage",
    [
        (),
        (None, 5),
        (5, None),
        (-5, 1),
        (5, -1),
        (0, 0),
        (True, 1),
        (5.5, 1),
        ("5", 1),
        (10**30, 1),
    ],
)
def test_usage_that_nobody_measured_is_null_and_costs_the_most(usage: tuple[Any, ...]) -> None:
    platform = library(most=700)
    run = begin(platform)
    if usage and None not in usage:
        with pytest.raises(ModelUnavailable):
            run.complete("writer", Writer(*usage), SAY)
        (said,) = of(platform, events.MODEL_REFUSED)
        assert not of(platform, events.MODEL_ANSWERED)
    else:
        run.complete("writer", Writer(*usage), SAY)
        (said,) = of(platform, events.MODEL_ANSWERED)
        assert None in (said["input_tokens"], said["output_tokens"])
    assert said["charged_tokens"] == run.model_use.tokens == 700
    assert run.model_use.unmeasured_calls == 1


def test_more_than_the_card_says_is_charged_in_full() -> None:
    platform = library(most=100)
    run = begin(platform, budget=RunBudget(max_model_tokens=1000))
    run.complete("writer", Writer(5000, 0), SAY)
    assert run.model_use.tokens == 5000
    with pytest.raises(BudgetExhausted):
        run.complete("writer", Writer(1, 0), SAY)


def test_a_call_without_a_stated_maximum_takes_all_that_is_left() -> None:
    platform = library(most=None)
    run = begin(platform)
    client = Writer(10, 10)
    held: list[int] = []
    client.before = lambda: held.append(run.model_use.tokens)
    run.complete("writer", client, SAY)
    run.complete("writer", client, SAY)
    assert held == [1_000_000, 1_000_000] and run.model_use.tokens == 40
    run.complete("writer", Writer(), SAY)
    with pytest.raises(BudgetExhausted, match="max_call_tokens"):
        run.complete("writer", client, SAY)


def test_a_failed_call_costs_the_most_and_has_a_time() -> None:
    platform = library(most=700)
    run = begin(platform)
    now = [100.0]
    platform.models._timer = lambda: now[0]
    client = Writer(error=ConnectionError("no route"))
    client.before = lambda: now.__setitem__(0, 130.5)
    with pytest.raises(ModelUnavailable):
        run.complete("writer", client, SAY)
    (failed,) = of(platform, events.MODEL_REFUSED)
    assert (failed["latency_ms"], failed["charged_tokens"]) == (30_500, 700)
    assert failed["call_id"] == of(platform, events.MODEL_CALLED)[0]["call_id"]


def test_a_hosted_judge_that_does_not_count_says_unknown() -> None:
    class Client:
        def __init__(self, usage: Any) -> None:
            self.usage = usage

        def system_one(self, **_: Any) -> Any:
            return {"model": "m", "answers": {"q": {"type": "noul", "noul": 0.2}},
                    "usage": self.usage}

    def used(usage: Any) -> Usage:
        return HostedSystemOne(client=Client(usage)).ask("x", QUESTION).usage

    assert used(None) == used({}) == Usage(None, None)
    with pytest.raises(JudgmentUnavailable):
        used({"input_tokens": -3})
    assert used({"input_tokens": 12, "output_tokens": 0}) == Usage(12, 0)
    assert Usage() == Usage(None, None)
    reply = ModelReply("x", served_by="writer")
    assert (reply.input_tokens, reply.output_tokens) == (None, None)


# -- N3: what may be written is written -------------------------------------------------


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> Iterator[set[tuple[str, str]]]:
    seen: set[tuple[str, str]] = set()
    check = events.check_draft

    def noting(draft: Any) -> dict[str, Any]:
        payload = check(draft)
        seen.update((draft.event_type, name) for name in payload)
        return payload

    monkeypatch.setattr(_sql.names, "check_draft", noting)
    yield seen


class Clear:
    """A supervisor that has nothing against it."""

    id, charter, veto_from, weight = "clear", "none", None, 1.0

    def review(self, case: ReviewCase, judge: Any) -> SupervisorVerdict:
        return SupervisorVerdict("clear", "none", Position.CLEAR, 0.0, 1.0)


def _live_a_full_life(tmp_path: Path) -> None:
    """What the conformance suite does not do: runs with a workflow, notes, documents,
    boards, an export, a hold that is lifted, an outcome somebody had to look up."""
    from causeway.knowledge import Chunk
    from causeway.policy import NoPerson
    from guard_kit import NOTICE, NOW, fields_only
    from test_guard_transitions import late_check

    late_check(Desk(MemoryStore()))

    waiver = NoPerson("W-1", "send_notice", "Desk lead", "Staff approved this letter", NOW.date())
    Desk(MemoryStore(), waivers=(waiver,)).run().act("send_notice", NOTICE, key="notice")
    desk = Desk(MemoryStore(), change=fields_only("read_member", lambda cap: replace(
        cap, handler=lambda i, g: (_ for _ in ()).throw(TimeoutError()),
        reconciler=lambda i, k: CapabilityResult({"tools_out": 2}, subject=i.subject,
                                               tenant=CLERK.tenant))))
    with pytest.raises(OutcomeUnknown) as slow:
        desk.run().act("read_member", READ)
    desk.guard.reconcile(slow.value.action_id)
    desk = Desk(MemoryStore())

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.act("refund_deposit", REFUND, part="k")
        return StepOutcome.finish()

    def breaks(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        raise RuntimeError

    def one(step: Any) -> WorkflowRunner:
        steps = (Step("s", step, capabilities=frozenset({"refund_deposit"}), terminal=True),)
        return WorkflowRunner(Workflow("w", "1", "s", steps, case=Case("desk", "case", "@")))

    run = desk.run()
    waiting = one(serve).start(run, initial={"case": "A"})
    assert waiting.pending_approval_id is not None
    desk.queue()
    desk.vote(waiting.pending_approval_id)
    desk.platform.custody(reader=AUDITOR, run_id=run.run_id)
    desk.platform.approvals.tally(waiting.pending_approval_id, reader=AUDITOR, now=desk.now)
    one(serve).resume(run)
    one(serve).start(desk.run(), initial={"case": "A"})
    one(breaks).start(desk.run(), initial={"case": "A"})

    run = desk.run()
    run.spawn(capabilities=frozenset({"read_member"}))
    with pytest.raises(PolicyDenied), run.limited_to(frozenset()):
        run.act("read_member", READ)
    suite = FalsificationSuite("s", "One way", (Falsifier("f", "It is fine", "Is it so?"),))
    run.falsify(suite, "state", risk_tier=RiskTier.R1_INTERNAL_READ)
    case = ReviewCase.build(subject={"x": 1}, risk_tier=RiskTier.R3_CUSTOMER_IMPACT)
    run.deliberate(case, [Clear()])
    from test_model_fallback import Providers
    begin(library(fallbacks=("spare",))).complete("writer", Providers(writer=TimeoutError()), SAY)
    page = Chunk("a", "Ladders", "guide", "1", "desk", DataClass.PUBLIC, NOW, tenant=LEAD.tenant)
    desk.platform.retrieval.ingest(page)
    run.retrieve("ladders")
    run.remember("note", "Bring the ladder back")
    run.recall("note")
    with pytest.raises(ConfigurationError, match=r"use MemoryScope\.TASK without case_id"):
        run.recall("note", case_id="old-case")
    with pytest.raises(PolicyDenied):
        run.remember("note", "Bearer abc.def-123")
    desk.platform.retrieval.withdraw(
        page.citation(), person=replace(LEAD, roles=frozenset({"platform-approver"})),
        reason="The instructions have changed",
    )
    with pytest.raises(PolicyDenied):
        run.recall("note")
    desk.library.after = lambda: (_ for _ in ()).throw(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", LEND, key="lost")
    desk.guard.reconcile(lost.value.action_id)
    # Only a landed call that failed verification writes verified=False on reconciliation.
    desk.library.confirms = False
    with pytest.raises(OutcomeUnknown) as uncertain:
        desk.run().act("lend_tool", LEND, key="unconfirmed")
    with pytest.raises(OutcomeUnknown, match="landed but unverified"):
        desk.guard.reconcile(uncertain.value.action_id)
    desk.platform.approvals.settle(
        action_id=uncertain.value.action_id, person=LEAD, happened=True,
        reason="Checked the signed lending register", now=desk.now,
    )
    desk.library.confirms = True
    desk.library.after = lambda: None
    desk.library.before = lambda: (_ for _ in ()).throw(NotExecuted("the shelf is empty"))
    with pytest.raises(NotExecuted):
        desk.run().act("lend_tool", LEND, key="nothing")
    for active in (True, False):
        desk.store.set_hold(hold_id="h", active=active, authority="counsel", run_id=run.run_id)
    export_jsonl(desk.platform.store, tmp_path / "e.jsonl", reader="auditor", reason="test")
    desk.store.append(
        events.hidden_value_written(
            desk.platform.signer, run.delegation.body, frozenset({"email"})
        )
    )


def test_every_field_an_event_may_have_is_written_by_some_code(
    written: set[tuple[str, str]], tmp_path: Path
) -> None:
    """32 fields could stand in the record and never did, among them latency and cost."""
    from contextlib import nullcontext

    _live_a_full_life(tmp_path)
    for error in (None, TimeoutError()):
        with library() as platform:
            run, client = begin(platform), Writer(2, 1, error=error)
            client.before = run.end
            with pytest.raises(ModelRefused) if error else nullcontext():
                run.complete("writer", client, SAY)
    run_conformance(build_clinic())
    allowed = {(kind, name) for kind, names in events.OPEN_FIELDS.items() for name in names}
    assert allowed == written


def test_the_events_of_a_run_say_what_ran_and_what_it_used() -> None:
    desk = Desk(MemoryStore())

    def serve(run: Any, state: Mapping[str, Any]) -> StepOutcome:
        run.ask("state", QUESTION, risk_tier=RiskTier.R1_INTERNAL_READ)
        run.act("lend_tool", LEND, part="k")
        return StepOutcome.finish()

    steps = (Step("s", serve, capabilities=frozenset({"lend_tool"}), terminal=True),)
    run = desk.run()
    flow = Workflow("w", "7", "s", steps, case=Case("desk", "case", "@"))
    WorkflowRunner(flow).start(run, initial={"case": "A"})
    (start,), (end,) = desk.events(events.RUN_STARTED), desk.events(events.RUN_FINISHED)
    versions = {
        "workflow": "w",
        "workflow_version": "7",
        "agent_version": desk.platform.spec.version,
        "policy_version": desk.platform.policy.version,
    }
    assert versions.items() <= start.payload.items() and versions.items() <= end.payload.items()
    assert str(start.payload["question_set_version"]).startswith("sha256:")
    counts = {"steps": 1, "tool_calls": 1, "model_calls": 2, "open_model_calls": 0}
    assert counts.items() <= end.payload.items()
    assert end.payload["model_tokens"] == run.model_use.tokens > 0
    assert end.payload["unmeasured_model_calls"] == 0


def test_active_time_survives_a_change_of_handle() -> None:
    desk = Desk(MemoryStore())
    run = desk.run()
    run.act("read_member", READ)
    desk.run(run_id=run.run_id).end()
    (end,) = desk.events(events.RUN_FINISHED)
    assert end.payload["tool_calls"] == 1 and end.payload["active_seconds"] >= 0


# -- N4: an application cannot write the platform's events -------------------------------


@pytest.mark.parametrize("kind", [*events.OPEN_FIELDS, "tool.made_up", "app.", "App.x", "app.X"])
def test_an_application_cannot_record_a_platform_event(desk: Desk, kind: str) -> None:
    run = desk.run()
    before = desk.store.head()
    with pytest.raises(ContractViolation):
        run.record(kind, protected={"x": 1})
    # Entering and leaving active time may record budget rows, never an app event.
    for tick in desk.store.events(after=before.sequence):
        assert tick.event_type == events.CHECKPOINT and tick.run_rows
        assert not tick.payload and not tick.protected_ref and tick.run_id == events.PLATFORM
    run.record("app.note", protected={"x": 1})
    assert desk.store.events(run_id=run.run_id)[-1].event_type == "app.note"


@pytest.mark.parametrize(
    "name",
    [
        "append",
        "create_action",
        "move_action",
        "begin_action",
        "save_review",
        "add_vote",
        "swap_run",
        "use_default_retention",
    ],
)
def test_a_step_does_not_get_the_part_of_the_store_that_writes(desk: Desk, name: str) -> None:
    store = desk.run().platform.store
    assert not hasattr(store, name) and hasattr(desk.store, name)
    store.verify()
    assert store.actions(status=ActionStatus.STARTED) == ()


# -- N5: an id says nothing --------------------------------------------------------------


@pytest.mark.parametrize(
    "run_id",
    ["visit of PT-1002 on monday", "visit-PT-1002", "PT-1002", "run_PT-1002", "", "platform"],
)
def test_a_run_id_that_somebody_made_up_is_refused(desk: Desk, run_id: str) -> None:
    before = desk.store.head()
    with pytest.raises(ContractViolation):
        desk.run(run_id=run_id)
    assert desk.store.head() == before


def test_a_key_of_ones_own_leads_to_the_same_run_and_is_not_in_it(desk: Desk) -> None:
    asked = {"principal": CLERK, "subject": "M-1001"}
    run_id = desk.platform.run_id_for("visit of M-1001 on monday", **asked)
    assert run_id == desk.platform.run_id_for("visit of M-1001 on monday", **asked)
    assert run_id != desk.platform.run_id_for("visit of M-1001 on monday", principal=AUDITOR)
    assert desk.run(run_id=run_id).run_id == run_id
    assert "monday" not in str(desk.store.events())


def test_a_service_and_a_workflow_are_named_by_an_identifier(desk: Desk) -> None:
    with pytest.raises(ContractViolation):
        desk.run(workload=WorkloadIdentity("desk of Ms Example", "1", "test"))
    done = (Step("s", lambda run, state: StepOutcome.finish(), terminal=True),)
    for name, version in (("for Ms Example", "1"), ("w", "")):
        with pytest.raises(ContractViolation):
            Workflow(name, version, "s", done)
    with pytest.raises(ContractViolation):
        ModelCard("a model", "1", "test")


# -- N6: a version cannot be forgotten ---------------------------------------------------


class RealJudge:
    model_id = "judge"

    def ask(self, state: Any, questions: Any) -> JudgmentResult:
        return default_judge().ask(state, questions)


def in_production(
    store: SqliteStore, *, card: Mapping[str, Any] | None = None, **app: Any
) -> Platform:
    terms = {
        "id": "judge",
        "kind": ModelKind.SYSTEM_ONE,
        "version": "1",
        "provider": "test",
        "validation": REPORT,
        "serves": frozenset({default_judge().model_id}),
        "max_call_tokens": 1000,
        **(card or {}),
    }
    spec = Desk(MemoryStore()).platform.spec
    private, _ = EcdsaSigner.generate()
    spec = replace(spec, use_case=replace(spec.use_case, review_by=date.max), **app)
    options: dict[str, Any] = dict(
        credentials=LibraryBroker(),
        store=store,
        signer=EcdsaSigner(active_key_id="k", private_key=private, tag_key=KEY),
        judge=RealJudge(),
        judge_model_id="judge",
        catalog=ModelCatalog([ModelCard(**terms)]),
    )
    from test_platform_start import proof_for

    class Login:
        def verify(self, token: str, *, now: Any) -> Any:
            assert token == "ticket"
            return replace(CLERK, authenticated_at=now)

    return Platform.build(
        spec, environment="production", sign_in=Login(), release=proof_for(spec),
        can_read_packet=lambda reader, queue, tenant: reader.tenant == tenant, **options
    )


def test_production_refuses_a_version_that_names_none(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    path = tmp_path / "p.db"
    with in_production(open_store(path)) as platform:
        clerk = platform.sign_in("ticket")
        run = platform.begin(
            principal=clerk, workload=WORKLOAD, purpose="lending", subject="M-1001",
            capabilities=MEMBER_READ,
        )
        assert run.delegation.body.agent_version == platform.spec.version
        with pytest.raises(ContractViolation, match="version"):
            platform.begin(
                principal=clerk, workload=replace(WORKLOAD, version="unknown"), purpose="lending",
                capabilities=MEMBER_READ, subject="M-1001",
            )
    store = open_store(path)
    for unknown in ("unknown", "Latest", "dev"):
        with pytest.raises(ProfileViolation, match="names none"):
            in_production(store, version=unknown)
        with pytest.raises(ProfileViolation, match="names none"):
            in_production(store, card={"version": unknown})
    with pytest.raises(ProfileViolation, match="max_call_tokens"):
        in_production(store, card={"max_call_tokens": None})
    with pytest.raises(ProfileViolation, match="serves=frozenset"):
        in_production(store, card={"serves": frozenset()})


def test_an_app_without_a_version_cannot_be_written() -> None:
    spec = Desk(MemoryStore()).platform.spec
    with pytest.raises(TypeError, match="version"):
        AppSpec(  # type: ignore[call-arg]
            name="x",
            tenants=spec.tenants,
            profile=spec.profile,
            use_case=spec.use_case,
            capabilities=(),
            domain_packs=(),
        )
    for blank in ("", "the one from monday"):
        with pytest.raises(ContractViolation):
            replace(spec, version=blank)


# -- N7: a changed model card leaves a trace ---------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"validation": None},
        {"validation": replace(REPORT, report_digest="another")},
        {"serves": frozenset({"other"})},
        {"retired": True},
        {"permitted_labels": frozenset({"personal"})},
        {"retains_data": True},
        {"allowed_data_classes": frozenset()},
        {"allowed_data_classes": frozenset({DataClass.PUBLIC})},
        {"max_call_tokens": 2000},
        {"notes": "changed"},
    ],
)
def test_a_start_records_every_term_of_every_model(change: dict[str, Any]) -> None:
    card = ModelCard(
        "writer", "1", "test", validation=REPORT, serves=frozenset({"writer"}),
        kind=ModelKind.SYSTEM_TWO, max_call_tokens=1000,
    )

    def started(card: ModelCard) -> Mapping[str, Any]:
        spec = Desk(MemoryStore()).platform.spec
        catalog = ModelCatalog([*offline_catalog(spec).all(), card])
        with Platform.build(spec, catalog=catalog) as platform:
            with pytest.raises(ConfigurationError, match="in use"):
                catalog.register(replace(card, id="late"))
            return of(platform, events.PLATFORM_STARTED)[0]

    before, after = started(card), started(replace(card, **change))
    assert before["model_catalog_digest"] != after["model_catalog_digest"]
    assert before["model_cards"][0] == after["model_cards"][0]  # the judge did not change
    assert before["model_cards"][1] != after["model_cards"][1]
    assert started(card)["model_cards"] == before["model_cards"]


def test_run_201_is_refused() -> None:
    platform = library()
    for _ in range(200):
        begin(platform)
    with pytest.raises(LimitReached, match=r"daily.runs") as refused:
        begin(platform)
    assert refused.value.reason_code == "daily_runs"


def test_a_run_begun_twice_counts_once() -> None:
    platform = library(daily=Daily(runs=1))
    key = platform.run_id_for("same", principal=CLERK, subject="M-1001")
    assert begin(platform, run_id=key).run_id == begin(platform, run_id=key).run_id
    with pytest.raises(LimitReached, match=r"daily.runs"):
        begin(platform)


def test_a_judge_call_reserves_against_the_day() -> None:
    platform = library(daily=Daily(model_tokens=1))
    with pytest.raises(LimitReached, match=r"daily.model_tokens") as refused:
        begin(platform).ask("x", QUESTION, risk_tier=RiskTier.R1_INTERNAL_READ)
    assert refused.value.reason_code == "daily_tokens"
    assert not of(platform, events.MODEL_CALLED)


def test_settlement_and_unknown_usage() -> None:
    platform = library(most=10, daily=Daily(model_tokens=12))
    begin(platform).complete("writer", Writer(1, 1), SAY)
    begin(platform).complete("writer", Writer(), SAY)
    with pytest.raises(LimitReached, match=r"daily.model_tokens"):
        begin(platform).complete("writer", Writer(1, 1), SAY)


def test_two_processes_share_the_day(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    path = tmp_path / "shared.db"
    with library(SqliteStore(path), daily=Daily(runs=1)) as platform:
        begin(platform)
    command = (
        "import sys\n"
        "from datetime import UTC, datetime\n"
        "from test_true_numbers import CLERK, Daily, SqliteStore, LimitReached\n"
        "from causeway.gateway.model_budget import ModelBudgets\n"
        "with SqliteStore(sys.argv[1]) as store:\n"
        "    budgets = ModelBudgets(store, Daily(runs=1), lambda: datetime.now(UTC))\n"
        "    try: budgets.open('second', tenant=CLERK.tenant, principal_id=CLERK.id, "
        "max_calls=1, max_tokens=10)\n"
        "    except LimitReached as e: print(e.reason_code)\n"
    )
    env = os.environ | {"PYTHONPATH": os.pathsep.join(["tests", "src", "."])}
    output = subprocess.check_output([sys.executable, "-c", command, str(path)], env=env)
    assert output.strip() == b"daily_runs"


def test_ended_between_check_and_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    store = MemoryStore()
    platform = library(store, most=10, daily=Daily(model_tokens=10))
    run = begin(platform)
    swap = store.swap_run
    client = Writer()

    def racing(key: str, *args: Any, **kwargs: Any) -> bool:
        if key.endswith("/models"):
            monkeypatch.setattr(store, "swap_run", swap)
            run.end(reason="stop")
        return swap(key, *args, **kwargs)

    monkeypatch.setattr(store, "swap_run", racing)
    with pytest.raises(PolicyDenied) as refused:
        run.complete("writer", client, SAY)
    assert refused.value.reason_code == "run_ended"
    assert client.calls == run.model_use.tokens == 0
    begin(platform).complete("writer", client, SAY)


def test_a_day_is_per_tenant_and_person_and_ends_at_utc_midnight() -> None:
    from datetime import datetime, timedelta, timezone

    from causeway.gateway.model_budget import ModelBudgets

    now = datetime(2026, 5, 4, 16, 59, tzinfo=timezone(timedelta(hours=-7)))
    with MemoryStore() as store:
        budgets = ModelBudgets(store, Daily(runs=1), lambda: now)

        def start(run_id: str, tenant: str, person: str) -> None:
            budgets.open(run_id, tenant=tenant, principal_id=person, max_calls=1, max_tokens=10)

        start("first", "north", "reader")
        start("second", "south", "reader")
        start("third", "north", "writer")
        with pytest.raises(LimitReached, match="next UTC day"):
            start("fourth", "north", "reader")
        now += timedelta(minutes=1)
        start("fourth", "north", "reader")


def test_not_sent_releases_both_reservations() -> None:
    from causeway.errors import NotSent

    platform = library(most=10, daily=Daily(model_tokens=10))
    run = begin(platform, budget=RunBudget(max_model_tokens=10))
    for _ in range(2):
        with pytest.raises(ModelUnavailable) as error:
            run.complete("writer", Writer(error=NotSent("private")), SAY)
        assert "private" not in str(error.value) and error.value.__context__ is None
        assert run.model_use.tokens == run.model_use.unmeasured_calls == 0
    assert run.model_use.calls == 2
    assert [e["charged_tokens"] for e in of(platform, events.MODEL_REFUSED)] == [0, 0]
    begin(platform).complete("writer", Writer(3, 1), SAY)


@pytest.mark.parametrize("failure", [
    ConnectionError("connection refused"), TimeoutError(), ConnectionResetError(),
    ConnectionRefusedError(), type("NotSent", (Exception,), {})(),
])
def test_only_the_clients_promise_returns_tokens(failure: Exception) -> None:
    platform = library(most=10, daily=Daily(model_tokens=10))
    run = begin(platform)
    with pytest.raises(ModelUnavailable):
        run.complete("writer", Writer(error=failure), SAY)
    assert run.model_use.tokens == 10 and run.model_use.unmeasured_calls == 1
    with pytest.raises(LimitReached):
        begin(platform).complete("writer", Writer(3, 1), SAY)


def test_a_refused_retry_keeps_the_reservation() -> None:
    from causeway.errors import JudgmentUnavailable

    class Retry:
        def system_one(self, **kwargs: Any) -> None:
            for failure in (TimeoutError(), ConnectionRefusedError("private")):
                try:
                    raise failure
                except OSError as exc:
                    last = exc
            raise last

    platform = library(daily=Daily(model_tokens=10_000))
    platform.models._judge = HostedSystemOne(client=Retry())
    run = begin(platform)
    with pytest.raises(JudgmentUnavailable) as error:
        run.ask("x", QUESTION, risk_tier=RiskTier.R1_INTERNAL_READ)
    assert "private" not in str(error.value)
    assert run.model_use.unmeasured_calls == 1
    assert of(platform, events.MODEL_REFUSED)[0]["charged_tokens"] == run.model_use.tokens > 0
    with pytest.raises(LimitReached):
        begin(platform).ask("x", QUESTION, risk_tier=RiskTier.R1_INTERNAL_READ)


def test_hosted_judge_refusal_returns_tokens() -> None:
    from causeway.errors import JudgmentUnavailable, NotSent

    class Down:
        def system_one(self, **kwargs: Any) -> None:
            raise NotSent("private")

    platform = library()
    platform.models._judge = HostedSystemOne(client=Down())
    run = begin(platform)
    with pytest.raises(JudgmentUnavailable) as error:
        run.ask("x", QUESTION, risk_tier=RiskTier.R1_INTERNAL_READ)
    assert "private" not in str(error.value)
    assert run.model_use.tokens == run.model_use.unmeasured_calls == 0


@pytest.fixture
def seconds(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    from datetime import datetime, timedelta

    from causeway.runtime import budgets
    from guard_kit import NOW

    time = [0]

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return NOW + timedelta(seconds=time[0])

    monkeypatch.setattr(budgets, "datetime", Clock)
    return time


def test_only_calls_use_time(desk: Desk, seconds: list[int]) -> None:
    from datetime import timedelta

    from causeway.adapters.tools import dispatch

    run = desk.run(budget=RunBudget(max_active_time=timedelta(seconds=4)))
    helper = run.spawn(capabilities=frozenset({"read_member"}))
    seconds[0] = 100
    assert helper.act("read_member", READ).output
    assert dispatch(run, "refund_deposit", REFUND, "pay")["status"] == "needs_approval"
    seconds[0] += 100
    desk.vote(desk.queue()[0].approval_id)

    def work() -> None:
        seconds[0] += 3

    desk.library.after = work
    assert dispatch(run, "refund_deposit", REFUND, "pay")["status"] == "done"
    seconds[0] += 500

    def lose() -> None:
        work()
        raise TimeoutError

    desk.library.after = lose
    with pytest.raises(OutcomeUnknown):
        run.act("lend_tool", LEND, key="loan")
    seconds[0] += 100
    assert run.budget.snapshot()["active_seconds"] == 6
    assert desk.store.load_run(run.run_id + "/tools")["since"] is None
    with pytest.raises(BudgetExhausted):
        helper.act("read_member", READ)


@pytest.mark.parametrize("another", [True, False])
def test_parallel_calls_each_pay_for_their_time(
    desk: Desk, seconds: list[int], another: bool
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    first = desk.run()
    second = Desk(desk.store).run(run_id=first.run_id) if another else first
    entered, leave = threading.Event(), threading.Event()
    original = desk.guard.submit

    def hold(**kwargs: Any) -> Any:
        if kwargs["capability_id"] == "lend_tool":
            entered.set()
            assert leave.wait(5)
        return original(**kwargs)

    desk.guard.submit = hold
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(first.act, "lend_tool", LEND, key="loan")
        assert entered.wait(5)
        seconds[0] = 2
        other = second.platform.guard.submit

        def read(**kwargs: Any) -> Any:
            seconds[0] = 5
            return other(**kwargs)

        second.platform.guard.submit = read
        second.act("read_member", READ)
        seconds[0] = 7
        leave.set()
        pending.result()
    seconds[0] = 100
    assert second.budget.snapshot()["active_seconds"] == 10
    assert first.budget.snapshot()["active_seconds"] == 10


def test_the_runner_keeps_the_clock(desk: Desk, seconds: list[int]) -> None:
    run = desk.run()
    seconds[0] = 10

    def step(run: Any, data: Any) -> StepOutcome:
        seconds[0] += 1
        run.act("lend_tool", LEND, part="lend")
        seconds[0] += 2
        return StepOutcome.finish()

    def work() -> None:
        seconds[0] += 3

    desk.library.after = work
    flow = Workflow("loans", "1", "ask", (
        Step("ask", step, terminal=True, capabilities=frozenset({"lend_tool"})),
    ), case=Case("desk", "case", "@"))
    state = WorkflowRunner(flow).start(run, initial={"case": "A"})
    assert state.status.value == "completed"
    assert state.budget["active_seconds"] == 6


def test_two_servers_finish_a_late_approval(desk: Desk, seconds: list[int]) -> None:
    from test_repeats import Client

    first = Client(desk)
    waiting = first.call("refund_deposit", REFUND)
    assert waiting["status"] == "needs_approval"
    seconds[0] += 660
    desk.wait(minutes=11)
    second = Client(Desk(desk.store, desk.library, now=desk.now))
    desk.vote(desk.queue()[0].approval_id, signed_in=desk.now)
    done = second.call("refund_deposit", REFUND)
    assert done["status"] == "done" and done["action_id"] == waiting["action_id"]
    assert first.call("refund_deposit", REFUND)["code"] == "duplicate"
    assert desk.library.did("refund_deposit") == 1


def test_a_clock_correction_never_refunds_time(desk: Desk, seconds: list[int]) -> None:
    run = desk.run()

    def work() -> None:
        seconds[0] = 6

    desk.library.after = work
    run.act("lend_tool", LEND, key="one")
    seconds[0] = 10
    run.act("lend_tool", LEND, key="two")
    assert run.budget.snapshot()["active_seconds"] == 6


@pytest.mark.parametrize("fault", ["fail_before", "fail_after"])
def test_losing_the_last_budget_write_does_not_hide_the_receipt(
    desk: Desk, seconds: list[int], fault: str
) -> None:
    run = desk.run()
    submit = desk.guard.submit

    def finish(**kwargs: Any) -> Any:
        receipt = submit(**kwargs)
        seconds[0] += 5
        setattr(desk.store, fault, desk.store.writes + 1)
        return receipt

    desk.guard.submit = finish
    assert run.act("lend_tool", LEND, key="loan").verified
    desk.store.heal()
    seconds[0] += 300
    assert run.budget.snapshot()["active_seconds"] == 5
    assert desk.library.did("lend_tool") == 1
