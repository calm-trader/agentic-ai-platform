"""A small app for testing the guard: a neighbourhood library that lends tools.

It has one capability for each path through the guard, and it is wired to a real
platform. What can be made to fail is what fails in life: the library's own systems,
the credential broker, the judge and the store. The guard is never replaced.

    lend_tool       R2  runs by itself, reversible, at most three a day per member
    take_back       R2  undoes a loan
    read_member     R1  a governed read with protected fields
    refund_deposit  R3  waits for a person, amount bounded, cumulative limit
    change_address  R3  writes a fact, so it waits for a person
    send_notice     R3  leaves the building, so it waits; the reviewer reads the text
    sell_tool       R5  never runs
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from causeway.authority import HmacSigner
from causeway.contracts.action import ActionIntent, CredentialGrant, ExecutionReceipt
from causeway.contracts.delegation import SignedDelegation
from causeway.contracts.evidence import EvidenceEvent
from causeway.contracts.facts import Fact, FactCondition, FactRequest
from causeway.contracts.human import ApprovalRequirement, DecisionOutcome
from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from causeway.contracts.judgment import JudgmentResult, Question, State, SystemOne
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.purpose import Purpose
from causeway.contracts.risk import RiskTier, Touches
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    ApprovalRequired,
    CausewayError,
    NotExecuted,
    PolicyDenied,
    StoreUnavailable,
)
from causeway.gateway.credentials import LocalCredentialBroker
from causeway.gateway.facts import answer
from causeway.human.decisions import QueueEntry
from causeway.judgment import default_judge
from causeway.policy.pack import NoPerson, PackKind, PolicyPack, Rule, RuleEffect
from causeway.profiles import Profile, load_profile
from causeway.registry.capability import (
    INSIDE,
    OPEN,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
    Text,
)
from causeway.sdk import AgentRun, Platform
from causeway.sdk.app import AppSpec, UseCase
from causeway.stores import MemoryStore, SqliteStore

NOW = datetime(2026, 5, 4, 9, 0, tzinfo=UTC)
KEY = bytes(range(32))
"""Fixed, so that a second process can verify what the first one signed."""


def person(name: str, *roles: str, **changes: Any) -> Principal:
    values: dict[str, Any] = {
        "kind": PrincipalKind.HUMAN,
        "tenant": "brook-street",
        "auth_strength": AuthStrength.STEP_UP,
        "authenticated_at": NOW,
        **changes,
    }
    return Principal(id=name, roles=frozenset(roles), **values)


CLERK = person("clerk-ines", "clerk")
OTHER_CLERK = person("clerk-omar", "clerk", "lead")
LEAD = person("lead-petra", "lead")
AUDITOR = person("auditor", "auditor")
SECOND_LEAD = person("lead-yusuf", "lead")
OPERATOR = person("op-é", "lead", "platform-approver")
WORKLOAD = WorkloadIdentity("library-agent", "1", "test", "sha256:x", attested=True)


@dataclass(slots=True)
class ToolLibrary:
    """The library's own systems. With a ``path``, what landed survives the process."""

    path: Path | None = None
    landed: list[dict[str, Any]] = field(default_factory=list)
    facts: dict[str, bool] = field(
        default_factory=lambda: {"member_in_good_standing": True, "address_confirmed": True}
    )
    facts_down: bool = False
    fact_calls: int = 0
    letters: dict[str, str] = field(
        default_factory=lambda: {"L-1": "Your ladder is due back on Friday."}
    )
    before: Callable[[], None] = lambda: None
    """Runs in every handler before anything lands."""
    after: Callable[[], None] = lambda: None
    """Runs in every handler after the effect has landed."""
    confirms: bool = True
    """What a verifier sees."""
    remembers: Callable[[bool], bool | None] = lambda there: there
    """What a reconciler answers, given the truth."""
    grants: list[CredentialGrant] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.path is not None and self.path.exists():
            self.landed = [json.loads(line) for line in self.path.read_text().splitlines()]

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self.facts)

    def fetch(self, request: FactRequest) -> Fact | None:
        self.fact_calls += 1
        if self.facts_down:
            raise ConnectionError("the members system does not answer")
        return answer(request, holds=self.facts[request.name], source="members", ref="M-REC-1")

    def write(self, intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        self.grants.append(grant)
        self.before()
        entry = {
            "what": intent.capability,
            "key": grant.idempotency_key,
            "action": intent.action_id,
            "arguments": {name: str(value) for name, value in intent.arguments.items()},
        }
        if self.path is not None:
            with self.path.open("a") as out:
                out.write(json.dumps(entry) + "\n")
                out.flush()
                os.fsync(out.fileno())
        self.landed.append(entry)
        self.after()
        return CapabilityResult({"reference": "REF-1", "secret": "x"}, external_ref="REF-1")

    def did(self, what: str) -> int:
        """How many effects of one kind there are in the world."""
        return sum(1 for entry in self.landed if entry["what"] == what)


MEMBER = ArgumentSpec("member_id", ArgumentType.STRING, "Member", pattern=r"M-[0-9]{4}")
TOOL = ArgumentSpec("tool_id", ArgumentType.STRING, "Tool", pattern=r"T-[0-9]{3}")
AUTHORITY = ApprovalRequirement("desk-leads", frozenset({"lead"}))
CHANNELS = ("letter", "member-portal")

LEND = {"member_id": "M-1001", "tool_id": "T-042", "days": 7}
READ = {"member_id": "M-1001"}
REFUND = {"member_id": "M-1001", "amount": "40.00"}
MOVE = {"member_id": "M-1001", "address": "[set in tests]"}
NOTICE = {"member_id": "M-1001", "channel": "letter", "letter_id": "L-1"}
SELL = {"member_id": "M-1001", "tool_id": "T-042"}


def tool_capabilities(library: ToolLibrary) -> tuple[Capability, ...]:
    def read(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        library.grants.append(grant)
        record = {
            "name": "Wilhelmina Ostrander",
            "email": "wil@example.org",
            "tools_out": 2,
            "staff_remark": "never declared, never released",
        }
        return CapabilityResult(record, subject="M-1001", tenant="brook-street")

    def reconcile(intent: ActionIntent, key: str | None) -> bool | None:
        return library.remembers(any(entry["key"] == key for entry in library.landed))

    def make(name: str, tier: RiskTier, *arguments: ArgumentSpec, **changes: Any) -> Capability:
        values: dict[str, Any] = {
            "version": "1",
            "owner": "Head of lending",
            "domain": "lending",
            "summary": name.replace("_", " ").capitalize(),
            "handler": library.write,
            "outputs": (OutputSpec("reference", OPEN),),
            "verifier": lambda intent, result: library.confirms,
            "reconciler": reconcile,
            "approval": AUTHORITY,
            **changes,
        }
        if tier is RiskTier.R5_PROHIBITED:
            values["handler"] = None
        return Capability(id=name, risk_tier=tier, arguments=arguments, **values)

    about = {"subject": "member_id"}
    return (
        make(
            "lend_tool",
            RiskTier.R2_REVERSIBLE_WRITE,
            MEMBER,
            TOOL,
            ArgumentSpec("days", ArgumentType.INTEGER, "Days", minimum=1, maximum=365),
            ArgumentSpec(
                "remark", ArgumentType.STRING, "Remark", required=False,
                text=Text.FOR_A_PERSON, max_length=1000,
            ),
            touches=Touches.RECORD, destinations=INSIDE,
            bindings=ArgumentBindings(**about, resource="tool_id"),
            compensation_capability="take_back",
            limits=(Limit(LimitScope.SUBJECT, timedelta(days=1), max_count=3),),
        ),
        make(
            "take_back",
            RiskTier.R2_REVERSIBLE_WRITE,
            MEMBER,
            TOOL,
            touches=Touches.RECORD,
            bindings=ArgumentBindings(**about, resource="tool_id"),
            compensation_capability="lend_tool",
        ),
        make(
            "read_member",
            RiskTier.R1_INTERNAL_READ,
            MEMBER,
            ArgumentSpec(
                "fields",
                ArgumentType.STRING_LIST,
                "Fields",
                required=False,
                choices=("name", "email", "tools_out"),
            ),
            touches=Touches.NOTHING,
            bindings=ArgumentBindings(**about, fields="fields"),
            handler=read,
            outputs=(
                OutputSpec("name", "personal"),
                OutputSpec("email", "personal"),
                OutputSpec("tools_out", OPEN),
            ),
            verifier=None,
            reconciler=None,
        ),
        make(
            "refund_deposit",
            RiskTier.R3_CUSTOMER_IMPACT,
            MEMBER,
            ArgumentSpec("amount", ArgumentType.DECIMAL, "Amount"),
            touches=Touches.MONEY,
            bindings=ArgumentBindings(
                **about, resource="member_id", amount="amount", fixed_currency="EUR"
            ),
            irreversible=True,
            max_amount=Decimal("60"),
            conflicts_with=frozenset({"change_address"}),
            limits=(
                Limit(LimitScope.SUBJECT, timedelta(days=1), max_amount=Decimal("100")),
                Limit(LimitScope.RESOURCE, timedelta(days=365), max_amount=Decimal("1000")),
            ),
        ),
        make(
            "change_address",
            RiskTier.R3_CUSTOMER_IMPACT,
            MEMBER,
            ArgumentSpec(
                "address",
                ArgumentType.STRING,
                "New address",
                accepts_labels=frozenset({"personal"}),
                text=Text.FOR_A_PERSON,
                max_length=1000,
            ),
            touches=Touches.RECORD,
            bindings=ArgumentBindings(**about, resource="member_id"),
            irreversible=True,
            destinations=INSIDE,
            writes_facts=frozenset({"address_confirmed"}),
        ),
        make(
            "send_notice",
            RiskTier.R3_CUSTOMER_IMPACT,
            MEMBER,
            ArgumentSpec("channel", ArgumentType.ENUM, "Channel", choices=CHANNELS),
            ArgumentSpec("letter_id", ArgumentType.STRING, "Letter", pattern=r"L-[0-9]"),
            touches=Touches.MESSAGE,
            bindings=ArgumentBindings(**about, destination="channel"),
            irreversible=True,
            destinations=frozenset(CHANNELS),
            preview=lambda intent: {"letter": library.letters[intent.arguments["letter_id"]]},
        ),
        make(
            "sell_tool",
            RiskTier.R5_PROHIBITED,
            MEMBER,
            TOOL,
            touches=Touches.RECORD,
            bindings=ArgumentBindings(**about, resource="tool_id"),
            irreversible=True,
        ),
    )


EVERYTHING = frozenset(
    {
        "lend_tool",
        "take_back",
        "read_member",
        "refund_deposit",
        "change_address",
        "send_notice",
        "sell_tool",
    }
)

RULES = (
    Rule(
        "clerks-serve-members",
        RuleEffect.ALLOW,
        capabilities=EVERYTHING,
        principal_roles=frozenset({"clerk"}),
        domains=frozenset({"lending"}),
        purposes=frozenset({"lending"}),
    ),
    Rule(
        "members-in-good-standing",
        RuleEffect.REQUIRE,
        capabilities=EVERYTHING - {"read_member"},
        facts=(FactCondition("member_in_good_standing", timedelta(minutes=5)),),
        waivable_facts=frozenset({"member_in_good_standing"}),
    ),
    Rule(
        "refund-to-a-confirmed-address",
        RuleEffect.REQUIRE,
        capabilities=frozenset({"refund_deposit"}),
        facts=(FactCondition("address_confirmed"),),
    ),
)


@dataclass(slots=True)
class Judge:
    """The offline judge, with a count and something to do when it is asked."""

    calls: int = 0
    when_asked: Callable[[], None] = lambda: None
    inner: SystemOne = field(default_factory=default_judge)

    @property
    def model_id(self) -> str:
        return self.inner.model_id

    def ask(self, state: State, questions: dict[str, Question]) -> JudgmentResult:
        self.calls += 1
        self.when_asked()
        return self.inner.ask(state, questions)


class Broker(LocalCredentialBroker):
    """The sandbox broker, with an outage."""

    down = False
    minted = 0
    when_asked: Callable[[], object] = staticmethod(lambda: None)

    def mint(self, **asked: Any) -> CredentialGrant:
        self.when_asked()
        if self.down:
            raise ConnectionError("the broker does not answer")
        self.minted += 1
        return super().mint(**asked)


# -- stores that fail, and that say what they did ---------------------------------


class Watched:
    """Mixed into a real store. Counts write transactions and can break one of them.

    ``fail_before`` stops a write before it happens. ``fail_after`` commits it and then
    reports a failure, which is what a dropped connection looks like. ``stay_down``
    keeps the store broken from then on, until ``heal``.
    """

    writes = 0
    fail_before: int | None = None
    fail_after: int | None = None
    stay_down = False
    broken = False

    def heal(self) -> None:
        self.fail_before = self.fail_after = None
        self.broken = False

    @contextmanager
    def _transaction(self, mode: str = "IMMEDIATE") -> Iterator[Any]:
        if self.broken:
            raise StoreUnavailable("disk full, volume /srv/ledger")
        if mode != "IMMEDIATE":
            with super()._transaction(mode) as db:  # type: ignore[misc]
                yield db
            return
        self.writes += 1
        turn = self.writes
        if turn == self.fail_before:
            self.broken = self.stay_down
            raise StoreUnavailable("disk full, volume /srv/ledger")
        with super()._transaction(mode) as db:  # type: ignore[misc]
            yield db
        if turn == self.fail_after:
            self.broken = self.stay_down
            raise StoreUnavailable("connection lost, volume /srv/ledger")


class WatchedMemory(Watched, MemoryStore):
    """``MemoryStore``, watched."""


class WatchedSqlite(Watched, SqliteStore):
    """``SqliteStore``, watched."""


CRASHED = "run_" + "0" * 25 + "C"
"""The run of ``guard_crash_child``. An id as the platform makes them."""


# -- the whole thing, wired --------------------------------------------------------


@dataclass(slots=True)
class Desk:
    """A platform over a tool library, and a clock that a test can move."""

    store: Any
    library: ToolLibrary = field(default_factory=ToolLibrary)
    rules: tuple[Rule, ...] = ()
    """Added to the ordinary rules."""
    change: Callable[[Capability], Capability] = lambda capability: capability
    """Applied to every capability before registration."""
    now: datetime = NOW
    judge: Judge = field(default_factory=Judge)
    broker: Broker = field(default_factory=Broker)
    agent_model: str | None = None
    profile: Profile = field(default_factory=lambda: load_profile("general"))
    waivers: tuple[NoPerson, ...] = ()
    tenants: frozenset[str] = frozenset({CLERK.tenant, "other-town"})
    code_roots: tuple[Path, ...] = ()
    platform: Platform = field(init=False)
    _asking: dict[str, AgentRun] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self.platform = Platform.build(
            AppSpec(
                name="tool_library",
                custody_role="auditor",
                version="1.0.0",
                profile=self.profile,
                tenants=self.tenants,
                code_roots=self.code_roots,
                use_case=UseCase("tools", "Lend tools", "Head of lending", "standard", date.max),
                capabilities=tuple(self.change(c) for c in tool_capabilities(self.library)),
                domain_packs=(
                    PolicyPack(
                        "lending",
                        "1",
                        PackKind.DOMAIN,
                        rules=(*RULES, *self.rules),
                        no_person=self.waivers,
                        owns_domains=frozenset({"lending"}),
                    ),
                ),
                fact_providers=(self.library,),
                purposes=(
                    Purpose("lending", "Lend tools", "customer_service"),
                    Purpose("lending_phone", "Lend by phone", "lending"),
                ),
                agent_model=self.agent_model,
            ),
            store=self.store,
            signer=HmacSigner({"k1": KEY}, "k1"),
            judge=self.judge,
            credentials=self.broker,
            clock=lambda: self.now,
        )

    @property
    def guard(self) -> Any:
        return self.platform.guard

    def without(self, *steps: str) -> Desk:
        """The same desk with steps taken out of the guard."""
        for name in ("entry_steps", "commit_steps"):
            kept = tuple(step for step in getattr(self.guard, name) if step not in steps)
            setattr(self.guard, name, kept)
        return self

    def wait(self, **time: int) -> None:
        self.now += timedelta(**time)

    def run(self, who: Principal = CLERK, **changes: Any) -> AgentRun:
        values: dict[str, Any] = {
            "workload": WORKLOAD,
            "capabilities": EVERYTHING,
            "purpose": "lending",
            "subject": "M-1001",
            **changes,
        }
        return self.platform.begin(principal=who, **values)

    def envelope(self, run: AgentRun, capability: str) -> SignedDelegation:
        """What ``run.act`` would hand to the guard, for a test that calls it directly."""
        return self.platform.issuer.attenuate(
            run.delegation, capabilities=frozenset({capability}), now=self.now
        )

    def vote(
        self,
        approval_id: str,
        who: Principal = LEAD,
        outcome: DecisionOutcome = DecisionOutcome.APPROVED,
        *,
        signed_in: datetime | None = None,
    ) -> None:
        """Use the sign-in supplied by the test."""
        item = self.platform.approvals.look(approval_id, reader=who, reason="to decide")
        self.platform.approvals.vote(
            approval_id=approval_id,
            approver=who if signed_in is None else replace(who, authenticated_at=signed_in),
            outcome=outcome,
            packet_digest=item.packet_digest,
            now=self.now,
        )

    def waiting(
        self, capability: str = "refund_deposit", arguments: Mapping[str, Any] = REFUND, **how: Any
    ) -> tuple[AgentRun, ApprovalRequired]:
        """Propose something that must wait, and check that it does."""
        run = how.pop("run", None) or self.run()
        try:
            run.act(capability, arguments, key=how.pop("key", "k-1"), **how)
        except ApprovalRequired as pause:
            assert self.status(pause.action_id) is ActionStatus.WAITING
            self._asking[pause.action_id] = run
            return run, pause
        raise AssertionError(f"{capability} did not wait")

    def approved(
        self, *args: Any, signed_in: datetime | None = None, **how: Any
    ) -> tuple[AgentRun, ApprovalRequired]:
        """The same, with one lead's yes on file."""
        run, pause = self.waiting(*args, **how)
        self.vote(pause.approval_id, signed_in=signed_in)
        return run, pause

    def resume(self, pause: ApprovalRequired) -> ExecutionReceipt:
        run = self._asking.get(pause.action_id)
        caller = run.delegation if run else self.store.action(pause.action_id).delegation
        receipt: ExecutionReceipt = self.guard.resume(
            pause.action_id, run_id=pause.run_id, caller=caller
        )
        return receipt

    def status(self, action_id: str) -> ActionStatus:
        status: ActionStatus = self.store.action(action_id).status
        return status

    def why(self, action_id: str | None) -> str:
        assert action_id is not None
        tenant = next(e.tenant for e in self.store.events() if e.action_id == action_id)
        reason = self.platform.why(action_id, reader=replace(AUDITOR, tenant=tenant), reason="test")
        return reason.partition(": ")[0]

    def queue(self) -> tuple[QueueEntry, ...]:
        return self.platform.approvals.pending(reader=AUDITOR)

    def events(self, kind: str) -> list[EvidenceEvent]:
        return [event for event in self.store.events() if event.event_type == kind]

    def refused(self, call: Callable[[], object]) -> str:
        """Make a call that must be refused before any effect. Gives the exact reason."""
        before = len(self.library.landed)
        try:
            call()
        except PolicyDenied as refusal:
            assert len(self.library.landed) == before, "refused, and yet something happened"
            assert_says_little(refusal)
            if refusal.action_id is None and refusal.reason_code == "stale_code":
                # begin_run can refuse a replaced release before there is an action.
                return refusal.reason_code
            return self.why(refusal.action_id)
        raise AssertionError("this was not refused")


def assert_says_little(error: CausewayError) -> None:
    """The caller learns a public code only: not from the text, the code or a chained error."""
    assert str(error) in {
        "denied",
        "not_permitted",
        "needs_approval",
        "invalid_request",
        "limit_reached",
        "unavailable",
        "outcome_unknown",
        "this action is still in progress",
        "The request differs. Check the original request with a person.",
    }, str(error)
    assert error.__cause__ is None
    assert error.__context__ is None or error.__suppress_context__


def raising(error: BaseException) -> Callable[[], None]:
    """Something that always fails with ``error``."""

    def fail() -> None:
        raise error

    return fail


def nothing_ran() -> NotExecuted:
    return NotExecuted("the shelf was empty")


def fields_only(capability: str, change: Callable[[Capability], Capability]) -> Any:
    """Apply ``change`` to one capability and leave the others alone."""
    return lambda item: change(item) if item.id == capability else item
