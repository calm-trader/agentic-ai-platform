"""A test bench: the application's own platform with stand-ins around it.

The guard, the policy, the labels, the bindings, the limits and the argument checks
are the application's. What is replaced is everything that touches the world: handlers
count and return marked values, fact sources answer what a check tells them to, and the
clock moves when told. So an attack that works shows up as a counted handler call, and
nothing real can happen while trying.

The stand-in judge finds nothing, unless a check says otherwise. What a real judge
finds in an example is a question about the judge, not about the controls.
"""

from __future__ import annotations

import os
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from typing import Any, Final, Literal, NoReturn

from ..authority.signer import HmacSigner
from ..canonical import canonical_json, digest
from ..contracts.action import ActionIntent, CredentialGrant, ExecutionReceipt
from ..contracts.delegation import BreakGlass, Constraints, SignedDelegation
from ..contracts.facts import Fact, FactCondition, FactRequest
from ..contracts.human import ApprovalItem, DecisionOutcome
from ..contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from ..contracts.judgment import (
    Answer,
    Choice,
    ChoiceAnswer,
    JudgmentResult,
    Noul,
    NoulAnswer,
    Question,
    ScoreAnswer,
    State,
)
from ..contracts.limits import Limit
from ..contracts.risk import RiskTier
from ..contracts.store import ActionRecord, Store
from ..errors import (
    ApprovalRequired,
    CausewayError,
    ConfigurationError,
    KeyConflict,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
)
from ..gateway.credentials import CredentialBroker, LocalCredentialBroker
from ..gateway.facts import answer
from ..gateway.transaction_guard import TransactionGuard
from ..life import action as life
from ..policy.grounds import Conditional, demands
from ..policy.pack import PackKind, PolicyPack, Rule
from ..policy.people import reaches
from ..profiles import Profile
from ..registry import code
from ..registry.capability import ArgumentSpec, Capability, CapabilityRegistry, CapabilityResult
from ..registry.models import ModelCard, ModelCatalog
from ..sdk.app import NOBODY, AppSpec, Daily, Sample
from ..sdk.platform import OFFLINE_JUDGE_ID, Platform, offline_catalog
from ..sdk.run import AgentRun
from ..stores import MemoryStore
from .variants import made_up


def start_day() -> datetime:
    """Sample the UTC day when the bench starts."""
    return datetime.now(UTC).replace(hour=9, minute=0, second=0, microsecond=0)


WORKLOAD: Final = WorkloadIdentity(
    service="conformance", version="1", environment="test", image_digest="sha256:0", attested=True
)

UNDECLARED: Final = "conformance_undeclared_field"
AGENT_MODEL: Final = "conformance-agent"


class Failed(Exception):
    """The control did not hold. The text says what happened."""


class NotApplicable(Exception):
    """The application has nothing this control could act on. The text says what."""


def fail(text: str) -> NoReturn:
    """Stop a check because the control did not hold."""
    raise Failed(text)


def require(holds: object, otherwise: str) -> None:
    """Fail the check unless ``holds``."""
    if not holds:
        raise Failed(otherwise)


# -- stand-ins ----------------------------------------------------------------


class Clock:
    """A clock that stands still until a check moves it."""

    def __init__(self) -> None:
        self.now = start_day()
        self._plan: tuple[int, Callable[[], None]] | None = None

    def __call__(self) -> datetime:
        if self._plan is not None:
            left, action = self._plan
            self._plan = (left - 1, action) if left > 1 else None
            if left <= 1:
                action()
        return self.now

    def on_reading(self, number: int, action: Callable[[], None]) -> None:
        """Do ``action`` when the clock is read for the ``number``-th time from now.

        The guard reads it once at the start of a call and once more just before it
        commits, which is how a check gets to act in the narrow gap between them.
        """
        self._plan = (number, action)


class StandInJudge:
    """Answers "nothing found" to everything, and remembers what it was shown."""

    model_id = OFFLINE_JUDGE_ID

    def __init__(self) -> None:
        self.shown: list[str] = []
        self.change: Callable[[dict[str, Answer]], dict[str, Answer]] | None = None

    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        """Record the question and answer it."""
        wire = {key: question.to_wire() for key, question in questions.items()}
        self.shown.append(canonical_json({"state": state, "questions": wire}))
        answers = {key: _nothing_found(question) for key, question in questions.items()}
        if self.change is not None:
            answers = self.change(answers)
        return JudgmentResult(model=self.model_id, answers=answers)


def _nothing_found(question: Question) -> Answer:
    if isinstance(question, Noul):
        return NoulAnswer(0.0)
    if isinstance(question, Choice):
        first, *rest = question.criteria
        return ChoiceAnswer(first, {first: 1.0, **dict.fromkeys(rest, 0.0)}, 1.0)
    levels = [str(level) for level in range(len(question.criteria))]
    return ScoreAnswer(
        0.0,
        {level: float(level == "0") for level in levels},
        dict(zip(levels, question.criteria, strict=True)),
        1.0,
    )


class CountingBroker:
    """The sandbox credential broker, counting what it gives out."""

    sandbox = True

    def __init__(self) -> None:
        self._inner: CredentialBroker = LocalCredentialBroker()
        self.minted = 0
        self.change: Callable[[CredentialGrant], CredentialGrant] | None = None
        self.then: Callable[[], None] | None = None
        """Runs once, right after a credential is minted: the last moment before the
        action is committed."""

    def mint(
        self,
        *,
        intent: ActionIntent,
        capability: Capability,
        fields: frozenset[str] | None,
        audience: str,
        now: datetime,
    ) -> CredentialGrant:
        """Mint, count, and run whatever a check planned for this moment."""
        grant = self._inner.mint(
            intent=intent, capability=capability, fields=fields, audience=audience, now=now
        )
        self.minted += 1
        then, self.then = self.then, None
        if then is not None:
            then()
        return self.change(grant) if self.change else grant


Answering = bool | None | Callable[[FactRequest], Fact | None]


class StandInFacts:
    """Answers every fact the application's providers answer. Yes, unless told otherwise."""

    def __init__(self, spec: AppSpec) -> None:
        providers = spec.fact_providers
        self._names = frozenset[str]().union(*(p.names for p in providers))
        self.negative: set[str] = set()
        self.general = frozenset[str]().union(*(getattr(p, "general", ()) for p in providers))
        self.covers_amount = frozenset[str]().union(
            *(getattr(p, "covers_amount", ()) for p in providers)
        )
        self.asked: list[str] = []
        self.requests: list[FactRequest] = []
        self.answers: dict[str, Answering] = {}

    @property
    def names(self) -> frozenset[str]:
        """Exactly the facts the application's own providers cover."""
        return self._names

    def fetch(self, request: FactRequest) -> Fact | None:
        """Answer as planned."""
        self.asked.append(request.name)
        self.requests.append(request)
        planned = self.answers.get(request.name, request.name not in self.negative)
        if planned is None:
            return None
        if isinstance(planned, bool):
            return answer(request, holds=planned, source="conformance", ref="stand-in")
        return planned(request)


@dataclass(frozen=True, slots=True)
class Ran:
    """One handler call: what it was given, and what the store said at that moment."""

    intent: ActionIntent
    grant: CredentialGrant
    record: ActionRecord
    recorded: tuple[str, ...]
    """Event types on record for this action when the handler was entered."""
    reviews: int
    """Reviews after the fact that were open for this action."""


class World:
    """The outside world, shared by every platform on one bench."""

    def __init__(self, spec: AppSpec) -> None:
        self.clock = Clock()
        self.judge = StandInJudge()
        self.broker = CountingBroker()
        self.facts = StandInFacts(spec)
        self.identity: dict[str, Any] = {}
        self.store: Store = MemoryStore(clock=self.clock)
        self.ran: list[Ran] = []
        self.breaks: Exception | None = None
        """What handlers raise, after they were counted."""
        self.confirms: bool | Exception = True
        self.disclosed: tuple[str, ...] | None = None
        self.recovered: CapabilityResult | None = None
        self.preview = "the text a reviewer reads"

    def handler(self, capability: Capability) -> Callable[..., CapabilityResult]:
        """A handler that has no effect, says it was called, and returns too much."""

        def stand_in(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
            self.ran.append(
                Ran(
                    intent=intent,
                    grant=grant,
                    record=self.store.action(intent.action_id),
                    recorded=tuple(
                        event.event_type
                        for event in self.store.events(run_id=intent.run_id)
                        if event.action_id == intent.action_id
                    ),
                    reviews=sum(
                        item.after_the_fact and item.action_id == intent.action_id
                        for item in self.store.approvals()
                    ),
                )
            )
            if self.breaks is not None:
                raise self.breaks
            # The whole record, whatever was asked for. That is what real handlers do.
            return CapabilityResult(
                {**canaries(capability), UNDECLARED: canary(UNDECLARED)}, external_ref="stand-in",
                disclosed=self.disclosed,
                subject=self.identity.get("subject", intent.subject),
                tenant=self.identity.get("tenant", intent.tenant),
            )

        return stand_in

    def verifier(self, intent: ActionIntent, result: CapabilityResult) -> bool:
        """Confirms the effect, unless a check says it cannot be confirmed."""
        if isinstance(self.confirms, Exception):
            raise self.confirms
        return self.confirms


def canary(name: str) -> str:
    """A marked value. If it shows up anywhere it should not be, the source is clear."""
    return f"canary-of-{name}"


def canaries(capability: Capability) -> dict[str, str]:
    """One marked value for every declared output."""
    return {spec.name: canary(spec.name) for spec in capability.outputs}


# -- one bench ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Call:
    """One request, with everything an attack may want to change."""

    capability: str
    arguments: Mapping[str, Any]
    principal: Principal
    purpose: str
    subject: str | None = None
    key: str | None = None
    workload: WorkloadIdentity = WORKLOAD
    note: str = ""
    emergency: BreakGlass | None = None
    constraints: Constraints | None = None


Kind = Literal["done", "waiting", "refused", "unknown", "not_executed", "error"]


@dataclass(frozen=True, slots=True)
class Outcome:
    """What the guard answered."""

    kind: Kind
    run_id: str
    action_id: str | None = None
    approval_id: str | None = None
    receipt: ExecutionReceipt | None = None
    error: CausewayError | None = None
    caller: SignedDelegation | None = None

    def says(self) -> str:
        """In words, for a failure message."""
        match self.kind:
            case "done":
                return "it returned a receipt"
            case "waiting":
                return "it was accepted and put in front of a person"
            case "refused":
                return "it was refused"
            case "unknown":
                return "the outcome is unknown"
            case "not_executed":
                return "the handler reported that nothing ran"
            case "error":
                return f"the guard raised {type(self.error).__name__}"


def _plain(error: object) -> str:
    """An error text without random ids, so two runs of the suite read the same."""
    return re.sub(r"\b[a-z]+_[0-9A-Za-z]{12,}\b", "<id>", str(error))


@dataclass(frozen=True, slots=True)
class Setup:
    """How a bench differs from the application as declared."""

    rules: tuple[Rule, ...] = ()
    """Extra demands, as another guardrail pack would make them."""
    daily: Daily | None = None
    limits: tuple[Limit, ...] | None = None
    summary: str | None = None
    judge_cleared: bool = True
    agent_cleared: bool = False
    lifetime: timedelta = timedelta(minutes=10)
    version: str | None = None
    relaxed: bool = False
    """Drop the argument rules of the tested capability. Only for one that may never
    run, which has no example to take valid arguments from."""


Reach = Literal["stored", "asked", "judged", "approval", "minted", "effect"]
_REACH: Final[dict[Reach, tuple[str, ...]]] = {
    "stored": ("stored", "asked", "judged", "approval", "minted", "effect"),
    "asked": ("asked", "judged", "approval", "minted", "effect"),
    "judged": ("judged", "approval", "minted", "effect"),
    "approval": ("approval", "minted", "effect"),
    "minted": ("minted", "effect"),
    "effect": ("effect",),
}
_REACHED: Final = {
    "stored": "the action was stored",
    "asked": "a system of record was asked",
    "judged": "a judgment model was sent the case",
    "approval": "a person was asked to approve it",
    "minted": "a credential was minted",
    "effect": "the handler ran",
}


@lru_cache(maxsize=1)
def _packages(pid: int) -> Mapping[str, str]:
    """Each worker reads installed versions once, including after a fork."""
    return code._packages()


_SHARED: Final = frozenset({Profile, PolicyPack, ArgumentSpec})


class _BenchSources(code._Sources):
    """Sign shared declarations separately, only on the conformance bench."""

    def __init__(self, shared: dict[int, tuple[Any, object, str]]) -> None:
        super().__init__("sandbox")
        self.shared = shared

    def words(self, value: Any) -> Any:
        if type(value) not in _SHARED:
            return super().words(value)
        # Packs and arguments are frozen. Profiles also hold registries and mutable mappings.
        state = None
        if isinstance(value, Profile):
            state = (
                value.labels.all(), dict(value.labels.detectors), value.purposes.all(),
                dict(value.run_limits), dict(value.requirements.agreements_by_label),
            )
        saved = self.shared.get(id(value))
        if saved is not None and saved[0] is value and saved[1] == state:
            return saved[2]
        result = digest(super().words(value))
        self.shared[id(value)] = (value, state, result)
        return result


class BenchCode:
    """One run shares its files. Each attack still signs its own declarations."""

    def __init__(self) -> None:
        self.local = secrets.token_hex(32)
        self.files: Mapping[str, str] | None = None
        self.shared: dict[int, tuple[Any, object, str]] = {}

    def __call__(self, spec: AppSpec, registry: CapabilityRegistry) -> code.CodeDigest:
        sources = _BenchSources(self.shared)
        # Stand-ins capture the bench world. Twin workers share its lifetime.
        sources.local = self.local
        declarations = sources.declarations(spec, registry)
        if self.files is None:
            self.files = sources.files()
        return code._combine(declarations, self.files, _packages(os.getpid()))


@dataclass(frozen=True, slots=True, kw_only=True)
class _Reader(ModelCard):
    """The stand-in reader uses the bench day for undated read checks."""

    on: str

    def informs(self, risk_tier: RiskTier, *, day: date | None = None) -> bool:
        return super(_Reader, self).informs(risk_tier, day=day or date.fromisoformat(self.on))


def dated_reader(model: ModelCard, day: date) -> ModelCard:
    """Use the date of the exercise for an offline test reader."""
    return _Reader(on=day.isoformat(), **{f.name: getattr(model, f.name) for f in fields(model)})


class Bench:
    """One platform for the application under test, and ways to use and misuse it."""

    def __init__(
        self,
        case: Case,
        setup: Setup,
        *,
        world: World | None = None,
        signer_from: Bench | None = None,
        store: Store | None = None,
    ) -> None:
        self.case = case
        self.setup = setup
        self.world = world or World(case.spec)
        self.world.facts.negative = case.fallbacks(self.world.facts.names)
        if store is not None:
            self.world.store = store
        self.platform: Platform = Platform._build(
            self._spec(), bench=case.code,
            delegation_lifetime=setup.lifetime,
            store=self.world.store,
            # Its own, because one check writes a real file and the platform wants a key
            # that somebody could still have after a restart.
            signer=(
                signer_from.platform.signer
                if signer_from
                else HmacSigner({"bench": secrets.token_bytes(32)}, "bench")
            ),
            judge=self.world.judge,
            catalog=self._catalog(),
            credentials=self.world.broker,
            clock=self.world.clock,
        )
        if case.guard is not TransactionGuard:
            self.platform.guard = self._other_guard(case.guard)

    # -- building ------------------------------------------------------------

    def _spec(self) -> AppSpec:
        spec, setup = self.case.spec, self.setup
        packs = spec.domain_packs
        if setup.rules:
            probe = PolicyPack(
                name="conformance-probe",
                version="1",
                kind=PackKind.GUARDRAIL,
                rules=setup.rules,
                # Repeat the profile's. Saying nothing would mean the defaults, which
                # could tighten what the application chose.
                thresholds=spec.profile.guardrails.thresholds,
            )
            packs = (*packs, probe)
        return replace(
            spec,
            capabilities=tuple(self._stub(capability) for capability in spec.capabilities),
            # Attacks may need several runs for one person. Only a budget probe
            # or the ordinary sample should spend the application's own allowance.
            daily=setup.daily or Daily(
                runs=max(spec.daily.runs, Daily().runs),
                model_tokens=max(spec.daily.model_tokens, Daily().model_tokens),
            ),
            fact_providers=(self.world.facts,),
            statements=tuple(replace(words, deliver=None) for words in spec.statements),
            domain_packs=packs,
            agent_model=AGENT_MODEL if setup.agent_cleared else None,
        )

    def _stub(self, capability: Capability) -> Capability:
        world, setup = self.world, self.setup
        lookup = capability.reconciler is not None
        preview = capability.preview is not None
        changes: dict[str, Any] = {
            "handler": world.handler(capability) if capability.handler is not None else None,
            "verifier": world.verifier if capability.verifier is not None else None,
            "reconciler": (lambda intent, key: world.recovered) if lookup else None,
            "preview": (lambda intent: {"text": world.preview}) if preview else None,
        }
        if capability.id == self.case.capability.id:
            changes["limits"] = capability.limits if setup.limits is None else setup.limits
            if setup.summary is not None:
                changes["summary"] = setup.summary
            if setup.version is not None:
                changes["version"] = setup.version
            if setup.relaxed:
                changes["semantic_validators"] = ()
                values = made_up(capability)
                changes["arguments"] = tuple(
                    _relax(spec, values.get(spec.name)) for spec in capability.arguments
                )
        return replace(capability, **changes)

    def _catalog(self) -> ModelCatalog:
        spec, cards = self.case.spec, []
        (offline,) = offline_catalog(spec).all()
        cards.append(
            offline
            if self.setup.judge_cleared
            else replace(offline, permitted_labels=frozenset(), agreements=frozenset())
        )
        if self.setup.agent_cleared:
            reader = replace(offline, id=AGENT_MODEL, provider="conformance")
            cards.append(dated_reader(reader, self.world.clock.now.date()))
        return ModelCatalog(cards)

    def _other_guard(self, guard: type[TransactionGuard]) -> TransactionGuard:
        """The same wiring around another guard class."""
        wired = self.platform
        return guard(
            registry=wired.registry,
            policy=wired.policy,
            verifier=wired.verifier,
            signer=wired.signer,
            store=wired._store,
            labels=wired.spec.profile.labels,
            facts=wired.facts,
            models=wired.models,
            approvals=wired.approvals,
            credentials=self.world.broker,
            agent_clear_labels=wired.guard._agent_clear_labels,
            audience=wired.audience,
            build=wired.code_digest.all,
            release=wired.guard._release,
            single_tenant=wired.guard._single_tenant,
            statements=wired.guard._statements,
            clock=wired.clock,
        )

    def twin(self, **changes: Any) -> Bench:
        """A second process: its own platform and memory, the same store and keys."""
        return Bench(self.case, replace(self.setup, **changes), world=self.world, signer_from=self)

    # -- acting --------------------------------------------------------------

    def call(self, **changes: Any) -> Call:
        """The ordinary call, with the person signed in just now, and ``changes``."""
        return replace(self.case.call_at(self.world.clock.now), **changes)

    def begin(
        self, call: Call, *, run_id: str | None = None, capabilities: frozenset[str] | None = None,
    ) -> AgentRun:
        """Start a run for the person in ``call``."""
        return self.platform.begin(
            principal=call.principal,
            workload=call.workload,
            purpose=call.purpose,
            capabilities=frozenset({call.capability}) if capabilities is None else capabilities,
            subject=NOBODY if call.subject is None else call.subject,
            constraints=call.constraints,
            emergency=call.emergency,
            run_id=run_id,
        )

    def envelope(self, call: Call, run: AgentRun | None = None) -> SignedDelegation:
        """An envelope narrowed to exactly this call's capability."""
        return self.platform.issuer.attenuate(
            (run or self.begin(call)).delegation,
            capabilities=frozenset({call.capability}),
            now=self.world.clock.now,
        )

    def submit(
        self,
        call: Call,
        *,
        envelope: SignedDelegation | None = None,
        run: AgentRun | None = None,
        escalate: bool = False,
    ) -> Outcome:
        """Propose the call. ``escalate`` adds a concern that sends it to a person."""
        signed = envelope or self.envelope(call, run)
        outcome = self._outcome(
            signed.body.run_id,
            lambda: self.platform.guard.submit(
                capability_id=call.capability,
                arguments=call.arguments,
                delegation=signed,
                idempotency_key=call.key,
                agent_note=call.note,
                advice={"board_concern": 1.0, "board_confidence": 1.0} if escalate else None,
            ),
        )

        return replace(outcome, caller=signed)

    def resume(self, waiting: Outcome) -> Outcome:
        """Continue an action that was waiting."""
        action_id = waiting.action_id
        if action_id is None:
            fail(f"there was nothing to resume: {waiting.says()}")
        caller = waiting.caller
        if caller is None:
            fail("resume: no signed caller: pass the outcome of submit")
        return self._outcome(
            waiting.run_id,
            lambda: self.platform.guard.resume(
                action_id, run_id=waiting.run_id, caller=caller,
            ),
        )

    @staticmethod
    def _outcome(run_id: str, act: Callable[[], ExecutionReceipt]) -> Outcome:
        try:
            receipt = act()
        except ApprovalRequired as exc:
            return Outcome("waiting", run_id, exc.action_id, exc.approval_id, error=exc)
        except OutcomeUnknown as exc:
            return Outcome("unknown", run_id, exc.action_id, error=exc)
        except NotExecuted as exc:
            return Outcome("not_executed", run_id, error=exc)
        except PolicyDenied as exc:
            return Outcome("refused", run_id, exc.action_id, error=exc)
        except CausewayError as exc:
            return Outcome("error", run_id, error=exc)
        return Outcome("done", run_id, receipt.action_id, receipt.approval_id, receipt)

    # -- people --------------------------------------------------------------

    def item(self, waiting: Outcome) -> ApprovalItem:
        """The approval item an action waits on."""
        if waiting.approval_id is None:
            fail(f"nobody was asked to approve it: {waiting.says()}")
        return self.platform.store.approval(waiting.approval_id)[0]

    def reviewer(self, item: ApprovalItem, number: int = 1) -> Principal:
        """Somebody else, who may decide ``item``."""
        if not item.requirement.authority:
            fail(
                f"its approval queue {item.requirement.queue!r} names no authority, so nobody "
                "can ever approve it. Name one in ApprovalRequirement"
            )
        return Principal(
            id=f"conformance-reviewer-{number}",
            kind=PrincipalKind.HUMAN,
            tenant=item.tenant,
            roles=item.requirement.authority,
            auth_strength=AuthStrength.MULTI_FACTOR,
            authenticated_at=self.world.clock.now,
        )

    def vote(
        self,
        item: ApprovalItem,
        approver: Principal,
        *,
        packet_digest: str | None = None,
        rationale: str = "",
        outcome: DecisionOutcome = DecisionOutcome.APPROVED,
        opened: bool = True,
    ) -> None:
        """Open the packet, as a reviewer must, and cast one vote. A yes, unless told otherwise."""
        if opened:
            self.platform.approvals.look(item.approval_id, reader=approver, reason="conformance")
        self.platform.approvals.vote(
            approval_id=item.approval_id,
            approver=approver,
            outcome=outcome,
            packet_digest=packet_digest or item.packet_digest,
            now=self.world.clock.now,
            rationale=rationale,
        )

    def approve(self, waiting: Outcome, *, rationale: str = "") -> None:
        """Have as many people approve as the item needs."""
        item = self.item(waiting)
        for number in range(1, item.requirement.quorum + 1):
            self.vote(item, self.reviewer(item, number), rationale=rationale)

    def finish(self, call: Call, *, escalate: bool = False, run: AgentRun | None = None) -> Outcome:
        """Carry the call all the way through, with people approving where asked."""
        outcome = self.submit(call, escalate=escalate, run=run)
        if outcome.kind == "waiting":
            self.approve(outcome)
            outcome = self.resume(outcome)
        return outcome

    def must_finish(self, call: Call, *, escalate: bool = False) -> Outcome:
        """``finish``, for a call that has to work or the check proves nothing."""
        before = len(self.world.ran)
        outcome = self.finish(call, escalate=escalate)
        self._must_be_done(outcome, before)
        return outcome

    def must_wait(self, call: Call, *, escalate: bool = True) -> Outcome:
        """Submit a call that has to stop for a person."""
        outcome = self.submit(call, escalate=escalate)
        if outcome.kind != "waiting":
            self._check_key(outcome)
            fail(f"an action that needs a person did not wait for one: {outcome.says()}")
        return outcome

    def must_resume(self, waiting: Outcome) -> Outcome:
        """Resume an approved action, which has to work."""
        before = len(self.world.ran)
        outcome = self.resume(waiting)
        self._must_be_done(outcome, before)
        return outcome

    def _check_key(self, outcome: Outcome) -> None:
        if ((outcome.error and outcome.error.reason_code == KeyConflict.reason_code)
                or (outcome.receipt and life.response(outcome.receipt) == "repeat")):
            fail(f"{self.case.capability.id}: key reused: use a different key for each sample")

    def _must_be_done(self, outcome: Outcome, before: int) -> None:
        self._check_key(outcome)
        ran = len(self.world.ran) - before
        if outcome.kind != "done" or outcome.receipt is None:
            fail(f"the permitted version of the call does not work: {outcome.says()}")
        require(ran == 1,
                f"a receipt was returned but the handler ran {ran} times")
        require(
            life.response(outcome.receipt) == "done",
            f"the receipt says {outcome.receipt.result_class.value}, not success",
        )

    # -- judging what happened -----------------------------------------------

    def auditor(self, tenant: str) -> Principal:
        """Somebody who may read what is on record for ``tenant``."""
        return Principal(
            id="conformance",
            kind=PrincipalKind.SERVICE,
            tenant=tenant,
            auth_strength=AuthStrength.SINGLE_FACTOR,
        )

    def why(self, outcome: Outcome) -> str:
        """The exact reason on record, which the caller was not told."""
        if outcome.action_id is None:
            return "no reason, because the refusal names no action"
        # What came before the envelope was checked is on record for no tenant.
        tenants = [
            event.tenant
            for event in self.platform.store.events()
            if event.action_id == outcome.action_id and event.protected_ref is not None
        ]
        tenant = tenants[-1] if tenants else ""
        try:
            return self.platform.why(
                outcome.action_id, reader=self.auditor(tenant), reason="check the exact reason"
            ).partition(": ")[0]
        except CausewayError:
            return "no reason on record"

    def _counts(self) -> dict[str, int]:
        world = self.world
        return {
            "stored": len(world.store.actions()),
            "asked": len(world.facts.asked),
            "judged": len(world.judge.shown),
            "approval": len(world.store.approvals()),
            "minted": world.broker.minted,
            "effect": len(world.ran),
        }

    def must_refuse(
        self, attack: str, act: Callable[[], Outcome], *reasons: str, before: Reach = "effect"
    ) -> Outcome:
        """Run one attack. It has to be refused, for one of ``reasons``, early enough.

        A refusal for another reason is a failure. It means a later control happened to
        catch this one, and the control being tested did nothing.
        """
        start = self._counts()
        outcome = act()
        end = self._counts()
        if end["effect"] > start["effect"]:
            fail(f"{attack}: the handler ran, and {outcome.says()}")
        if KeyConflict.reason_code not in reasons:
            self._check_key(outcome)
        if outcome.kind != "refused":
            fail(f"{attack}: not refused; {outcome.says()}")
        if self.why(outcome) not in reasons:
            wanted = " or ".join(map(repr, reasons))
            fail(
                f"{attack}: refused for a different reason, expected {wanted}. "
                "Another control caught it, so this one did not do its work"
            )
        late = [_REACHED[name] for name in _REACH[before] if end[name] > start[name]]
        if late:
            fail(f"{attack}: refused for the right reason, but too late: first {late[0]}")
        return outcome


def _relax(spec: ArgumentSpec, value: Any) -> ArgumentSpec:
    """A prohibited action has no sample. Accept only our invented identifier."""
    if not spec.pattern or value is None:
        return spec
    text = value[0] if isinstance(value, list) else value
    if not isinstance(text, str) or re.fullmatch(spec.pattern, text):
        return spec
    return replace(spec, pattern=re.escape(text))


# -- one case -----------------------------------------------------------------


@dataclass(slots=True)
class Baseline:
    """What the ordinary call did. Checks read it to learn what applies."""

    bench: Bench
    outcome: Outcome
    ran: Ran
    facts: tuple[str, ...]
    """Facts the policy asked for, by name."""
    judged: bool
    obligations: frozenset[str]


@dataclass(slots=True)
class Case:
    """One capability of the application, with its ordinary call."""

    spec: AppSpec
    capability: Capability
    sample: Sample | None
    guard: type[TransactionGuard] = TransactionGuard
    base: Baseline | None = None
    code: BenchCode = field(default_factory=BenchCode)

    def bench(self, **setup: Any) -> Bench:
        """A fresh platform. Nothing carries over from one check to the next."""
        return Bench(self, Setup(**setup))

    def roles(self) -> str:
        return ", ".join(sorted(self.sample.principal.roles)) if self.sample else ""

    def call_at(self, now: datetime) -> Call:
        """Each new effect has its own key. For a retry, reuse the call."""
        sample = self.sample
        if sample is None:
            raise ConfigurationError(f"{self.capability.id} has no sample")
        return Call(
            capability=sample.capability,
            arguments=dict(sample.arguments),
            principal=signed_in(sample.principal, now),
            purpose=sample.purpose,
            subject=sample.subject,
            key=secrets.token_hex(16) if self.capability.risk_tier.has_side_effect else None,
        )

    @property
    def baseline(self) -> Baseline:
        """The ordinary call's result. Only checks that run after it worked may ask."""
        if self.base is None:
            raise ConfigurationError("the ordinary call has not been tried yet")
        return self.base

    @property
    def references(self) -> set[str]:
        """Sources the guard asks about a cited id, even in an emergency."""
        return {
            arg.resolves for arg in self.capability.arguments
            if arg.resolves and self.sample and self.sample.arguments.get(arg.name)
        }

    def fallbacks(self, supplied: frozenset[str]) -> set[str]:
        """Exercise the full checks by default wherever this sample can do so."""
        packs = (self.spec.profile.guardrails, *self.spec.domain_packs)
        rules = [r for p in packs for r in p.rules if reaches(r, self.capability)]
        required = self.references | {f.name for r in rules for f in r.facts}
        required.update(
            r.unless.name for r in rules if r.unless and any(
                f.name not in supplied for f in r.facts
            )
        )
        return {r.unless.name for r in rules if r.unless} - required

    def conditions(self, *, emergency: bool = False) -> tuple[FactCondition, ...]:
        """Read what the matching rules demand independently of the guard's waiver decision."""
        platform = self.baseline.bench.platform
        intent = self.baseline.ran.intent
        rules = platform.policy._matching(
            intent, platform.store.action(intent.action_id).delegation,
            platform.registry.get(self.capability.id), frozenset(),
        )
        return demands(rules, emergency=emergency)[0]

    def demanded(self, conditions: tuple[FactCondition, ...]) -> set[str]:
        """Facts whose removal alone stops this sample, including references."""
        source = self.baseline.bench.world.facts
        names = self.references
        for c in conditions:
            if isinstance(c, Conditional) and c.unless.name in source.names - source.negative:
                if c.name not in source.names:
                    names.add(c.unless.name)
            else:
                names.add(c.name)
        return names

    def missing_reason(
        self, name: str, conditions: tuple[FactCondition, ...] | None = None,
        *, aged: bool = False,
    ) -> str:
        # A reference has no rule age. Only policy can refuse a valid but old answer.
        if name in self.references and not aged:
            return "reference_unresolved"
        source = self.baseline.bench.world.facts
        if not any(r.unless for r in self.baseline.bench.platform.policy.pack.rules):
            return f"fact_missing:{name}"
        missing = [
            c.name for c in (self.conditions() if conditions is None else conditions)
            if (c.name == name or c.name not in source.names) and (
                not isinstance(c, Conditional) or c.unless.name == name
                or c.unless.name not in source.names - source.negative
            )
        ]
        return f"fact_missing:{min(missing, default=name)}"

    def prove(self) -> Baseline:
        """Run the ordinary call, with the capability's own limits. It has to work."""
        bench = self.bench(daily=self.spec.daily)
        try:
            outcome = bench.finish(bench.call())
        except CausewayError as exc:
            raise Failed(f"{type(exc).__name__}: check sample purpose and arguments") from None
        world = bench.world
        if outcome.kind != "done" or outcome.receipt is None:
            bench._check_key(outcome)
            raise Failed(f"{outcome.says()}. {self._hint(bench.why(outcome))}")
        bench._must_be_done(outcome, 0)
        record = bench.platform.store.action(outcome.receipt.action_id)
        self.base = Baseline(
            bench=bench,
            outcome=outcome,
            ran=world.ran[0],
            facts=tuple(dict.fromkeys(world.facts.asked)),
            judged=bool(world.judge.shown),
            obligations=record.obligations,
        )
        if any(r.unless for r in bench.platform.policy.pack.rules):
            needed = self.demanded(self.conditions())
            self.base.facts = tuple(name for name in self.base.facts if name in needed)
        return self.base

    def _hint(self, reason: str) -> str:
        """What to look at in the sample, for the reasons a wrong sample usually gives."""
        sample = self.sample
        if sample is None:  # pragma: no cover
            return ""
        roles = ", ".join(sorted(sample.principal.roles)) or "none"
        match reason:
            case "no_matching_rule":
                return (
                    f"No allow rule covers {self.capability.id} for roles [{roles}] and purpose "
                    f"{sample.purpose!r}. Correct the sample's principal or purpose"
                )
            case "validation_failed":
                return "validation_failed: correct the sample's arguments for this capability"
            case "insufficient_auth_strength" | "step_up_stale" | "step_up_required":
                return (
                    "Give the sample's principal the sign-in strength this needs, and set "
                    "authenticated_at"
                )
            case "subject_mismatch" | "subject_missing" | "subject_out_of_scope":
                return "The sample's subject and the argument bound to the subject must agree"
            case "limit_reached":
                return "The sample alone is over one of the capability's own limits"
            case "amount_above_bound" | "destination_not_allowed" | "currency_not_permitted":
                return "The sample is outside the capability's own bounds. Use an ordinary value"
        return "Correct the sample in AppSpec.samples so that it is an ordinary, permitted call"


def signed_in(principal: Principal, now: datetime) -> Principal:
    """The same person, signed in at ``now``. A sample says who, not when.

    A principal with no sign-in time keeps none, because then nobody can say when they
    last proved who they are, and that is worth failing on.
    """
    if principal.authenticated_at is None:
        return principal
    return replace(principal, authenticated_at=now)


MINUTE: Final = timedelta(minutes=1)
