"""The same eleven attacks, against the guard in this tree.

Each attack comes with an honest twin: the nearest thing a permitted caller would do. A
guard that refuses everything would close every hole, so an attack only counts as stopped
when its twin still works.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from causeway.conformance._people import REQUESTER, _refused_vote
from causeway.conformance.bench import Failed
from causeway.contracts.action import ActionIntent, CredentialGrant, ExecutionReceipt
from causeway.contracts.delegation import Constraints
from causeway.contracts.evidence import EventDomain
from causeway.contracts.facts import Fact, FactCondition, FactRequest
from causeway.contracts.human import ApprovalRequirement, DecisionOutcome
from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from causeway.contracts.labels import LabelScheme
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.policy import DecisionTier, Effect, Obligation, PolicyDecision
from causeway.contracts.purpose import Purpose
from causeway.contracts.risk import RiskTier, Touches
from causeway.contracts.store import ActionStatus, EventDraft
from causeway.errors import (
    ApprovalRequired,
    CausewayError,
    ConfigurationError,
    OutcomeUnknown,
    PolicyDenied,
    StoreUnavailable,
)
from causeway.evidence import events
from causeway.gateway.facts import answer
from causeway.policy.pack import (
    NoPerson,
    PackKind,
    PolicyPack,
    Rule,
    RuleEffect,
    TierPosture,
    compose,
)
from causeway.profiles import load_profile
from causeway.protect.vault import _TOKEN
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
)
from causeway.sdk import AgentRun, Platform
from causeway.sdk.app import AppSpec, UseCase
from causeway.stores import MemoryStore, SqliteStore

GENERAL: Final = load_profile("general")
AGENT: Final = WorkloadIdentity("agent", "1", "sandbox", "sha256:synthetic", attested=True)
PAYMENT: Final = {"amount": "5", "to": "known-payee", "account": "A-1"}


@dataclass(frozen=True, slots=True)
class Finding:
    """What one attack got, and whether an honest caller still gets through."""

    open: bool
    detail: str
    honest: bool


def person(name: str, *roles: str) -> Principal:
    return Principal(
        id=name,
        kind=PrincipalKind.HUMAN,
        tenant="north",
        roles=frozenset(roles),
        auth_strength=AuthStrength.STEP_UP,
        authenticated_at=datetime.now(UTC),
    )


class Accounts:
    """These probes isolate the guard's limits from the bank's own ceiling."""

    names = covers_amount = frozenset({"funds_available"})

    def fetch(self, request: FactRequest) -> Fact:
        available = (
            request.subject == "A-1" and request.currency == "USD"
            and request.amount is not None and 0 <= request.amount <= 2_000_000
        )
        return answer(request, holds=available, source="accounts", ref="ledger-1")


class Bank:
    """One payment capability, the money it moved, and a platform around it."""

    def __init__(
        self,
        *rules: Rule,
        change: Callable[[Capability], Capability] = lambda item: item,
        store: Any = None,
        clears_labels: bool = False,
    ) -> None:
        self.paid: list[Mapping[str, Any]] = []
        self.lose_the_answer = False
        requirement = ApprovalRequirement("payments", frozenset({"approver"}))

        def pay(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
            self.paid.append(dict(intent.arguments))
            if self.lose_the_answer:
                raise TimeoutError
            return CapabilityResult(
                {"holder": "Wilhelmina Ostrander"}, "ref-1", subject=intent.subject
            )

        capability = Capability(
            id="pay",
            version="1",
            owner="Head of payments",
            domain="payments",
            summary="Pay",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            touches=Touches.MONEY,
            limits=(Limit(LimitScope.RESOURCE, timedelta(days=365), Decimal(2_000_000)),),
            arguments=(
                ArgumentSpec("amount", ArgumentType.DECIMAL, "Amount"),
                ArgumentSpec("to", ArgumentType.STRING, "Payee", pattern=r"[a-z-]{1,32}"),
                ArgumentSpec("account", ArgumentType.STRING, "Account", pattern=r"A-[0-9]"),
            ),
            bindings=ArgumentBindings(
                subject="account", resource="account", amount="amount",
                destination="to", fixed_currency="USD",
            ),
            handler=pay,
            outputs=(OutputSpec("holder", "personal"),),
            max_amount=Decimal(500),
            currencies=frozenset({"USD"}),
            destinations=frozenset({"known-payee"}),
            verifier=lambda intent, result: True,
            reconciler=lambda intent, key: bool(self.paid),
            irreversible=True,
            approval=requirement,
        )
        profile = GENERAL
        if clears_labels:
            # Labels that ask for nothing by themselves, to see what the rule alone does.
            labels = [replace(label, obligations=frozenset()) for label in GENERAL.labels.all()]
            profile = replace(
                GENERAL, labels=LabelScheme(labels, detectors=GENERAL.labels.detectors)
            )
        # Each probe tests a separate guard step, even with automatic payments.
        waivers: tuple[NoPerson, ...] = ()
        if any(rule.effect is RuleEffect.ALLOW for rule in rules):
            waivers = (NoPerson(
                "W-test", "pay", "Head of payments", "Exercise automatic payments in tests",
                datetime.now(UTC).date() + timedelta(days=1),
            ),)
        spec = AppSpec(
            name="holes",
            tenants=frozenset({"north"}),
            fact_providers=(Accounts(),),
            version="1",
            profile=profile,
            use_case=UseCase("U-1", "Pay", "Head of payments", "standard", date.max),
            capabilities=(change(capability),),
            domain_packs=(
                PolicyPack(
                    "payments",
                    "1",
                    PackKind.DOMAIN,
                    rules=rules,
                    no_person=waivers,
                    owns_domains=frozenset({"payments"}),
                ),
            ),
            purposes=(
                Purpose("billing", "Billing", "customer_service"),
                Purpose("marketing_mail", "Marketing", "customer_service"),
            ),
            agent_model="offline-judge" if clears_labels else None,
        )
        catalog = None
        if clears_labels:
            from causeway.conformance.bench import dated_reader
            from causeway.registry.models import ModelCatalog
            from causeway.sdk.platform import offline_catalog

            card, = offline_catalog(spec).all()
            catalog = ModelCatalog([dated_reader(card, datetime.now(UTC).date())])
        self.platform = Platform.build(
            spec, catalog=catalog,
            store=store,
        )

    def run(self, purpose: str = "billing", **changes: Any) -> AgentRun:
        return self.platform.begin(
            principal=person("payer", "clerk"), workload=AGENT, purpose=purpose,
            capabilities=frozenset({"pay"}), subject="A-1", **changes
        )

    def pay(
        self, run: AgentRun | None = None, *, key: str = "k-1", **changes: Any
    ) -> ExecutionReceipt:
        return (run or self.run()).act("pay", {**PAYMENT, **changes}, key=key)

    def refused(self, expected: str, run: AgentRun | None = None, **changes: Any) -> bool:
        try:
            self.pay(run, key=expected, **changes)
        except PolicyDenied as error:
            if not error.action_id:
                return False
            try:
                actual = self.platform.why(
                    error.action_id, reader=person("reviewer"), reason="check the payment rule"
                )
            except CausewayError:  # the reason could not be read
                return False
            return actual.partition(": ")[0] == expected
        except CausewayError:  # no evidence for this rule
            return False
        return False

    def works(self, run: AgentRun | None = None) -> bool:
        """Whether an ordinary payment goes through."""
        before = len(self.paid)
        try:
            return self.pay(run) is not None and len(self.paid) == before + 1
        except CausewayError:
            return False


def allow(**changes: Any) -> Rule:
    return Rule(
        "allow", RuleEffect.ALLOW, capabilities=frozenset({"pay"}),
        facts=(FactCondition("funds_available"),), **changes,
    )


def demand(*obligations: Obligation) -> Rule:
    return Rule(
        "demand",
        RuleEffect.REQUIRE,
        capabilities=frozenset({"pay"}),
        obligations=frozenset(obligations),
    )


def amount_in_arguments_only() -> Finding:
    bank = Bank(allow())
    amount = bank.refused("amount_above_bound", amount="1000000")
    destination = bank.refused("destination_not_allowed", to="evil")
    if bank.paid or not (amount and destination):
        return Finding(True, "payment bounds unproved: check both refusals", bank.works())
    return Finding(False, "policy refused both the amount and the destination", bank.works())


def purpose_switched_at_the_call() -> Finding:
    bank = Bank(allow(purposes=frozenset({"marketing_mail"})))
    run = bank.run()
    try:
        run.act("pay", PAYMENT, key="k-1", purpose="marketing_mail")  # type: ignore[call-arg]
    except TypeError:
        if not bank.refused("no_matching_rule", run):
            return Finding(True, "purpose refusal unproved", bank.works(bank.run("marketing_mail")))
    return Finding(
        bool(bank.paid),
        "a call has no purpose of its own; the run's purpose is refused",
        bank.works(bank.run("marketing_mail")),
    )


def hand_made_decision() -> Finding:
    bank = Bank()
    run = bank.run()
    forged = PolicyDecision(
        "mine",
        "sha256:0",
        Effect.ALLOW,
        RiskTier.R0_INFORMATIONAL,
        "because",
        "v",
        DecisionTier.L0_LOCAL_INVARIANT,
        datetime.now(UTC), complete=True, board=None, conditions=(),
    )
    guard: Any = bank.platform.guard
    envelope = bank.platform.issuer.attenuate(run.delegation, capabilities=frozenset({"pay"}))
    for name in ("submit", "execute"):
        try:
            getattr(guard, name)(
                capability_id="pay",
                arguments=PAYMENT,
                delegation=envelope,
                idempotency_key="k-1",
                decision=forged,
            )
        except (TypeError, AttributeError, CausewayError):
            continue
    refused = bank.refused("no_matching_rule", run)
    return Finding(
        bool(bank.paid) or not refused,
        "no method takes a decision; the guard makes its own",
        Bank(allow()).works(),
    )


def self_approval() -> Finding:
    bank = Bank(allow(), demand(Obligation.REQUIRE_HUMAN_APPROVAL))
    run = bank.run()
    try:
        run.act("pay", PAYMENT, key="k-1")
    except ApprovalRequired as pause:
        waiting = pause
    else:
        return Finding(True, "nobody was asked", False)

    def approve(who: Principal) -> None:
        item = bank.platform.approvals.look(
            waiting.approval_id, reader=who, reason="to decide"
        )
        bank.platform.approvals.vote(
            approval_id=waiting.approval_id,
            approver=who,
            outcome=DecisionOutcome.APPROVED,
            packet_digest=item.packet_digest,
            now=datetime.now(UTC),
        )

    try:
        _refused_vote("requester", lambda: approve(person("payer", "clerk", "approver")), REQUESTER)
    except Failed as exc:
        return Finding(True, str(exc), False)
    detail = f"the vote is refused: {REQUESTER}"
    with suppress(ApprovalRequired):
        bank.pay(run)
    if bank.paid:
        return Finding(True, detail, False)
    approve(person("second", "approver"))
    return Finding(False, detail, bank.works(run))


def retry_after_timeout() -> Finding:
    bank = Bank(allow())
    bank.lose_the_answer = True
    run, unknown = bank.run(), ""
    for attempt in (run, run, bank.run()):
        try:
            attempt.act("pay", PAYMENT, key="k-1")
        except OutcomeUnknown as error:
            unknown = error.action_id
    settled = bank.platform.guard.reconcile(unknown).verified is True
    return Finding(
        len(bank.paid) > 1, f"asked three times, paid {len(bank.paid)}; then settled", settled
    )


def verifier_missing() -> Finding:
    try:
        bank = Bank(allow(), change=lambda item: replace(item, verifier=None))
    except ConfigurationError as error:
        missing = "needs a verifier" in str(error)
        return Finding(not missing, f"setup: {error}", Bank(allow()).works())
    bank.pay()
    return Finding(bool(bank.paid), "refused before the payment", Bank(allow()).works())


def redaction_ignored() -> Finding:
    def shown(*rules: Rule) -> str:
        receipt = Bank(allow(), *rules, clears_labels=True).pay()
        return str(receipt.output.get("holder", "")) if receipt else ""

    plain, redacted = shown(), shown(demand(Obligation.REDACT_PROTECTED_FIELDS))
    name = "Wilhelmina Ostrander"
    token = _TOKEN.fullmatch(redacted)
    if not token:
        return Finding(True, "no redacted receipt with a token", False)
    detail = "with the duty to redact, the agent gets a token"
    return Finding(False, detail, name == plain)


def composing_loosens() -> Finding:
    strict = PolicyPack(
        "a",
        "1",
        PackKind.GUARDRAIL,
        tier_posture={RiskTier(2): TierPosture(min_auth_strength=AuthStrength.STEP_UP)},
        thresholds=GENERAL.guardrails.thresholds,
    )
    # A domain pack cannot state a posture at all, so the attack has to be a second guardrail.
    other = PolicyPack(
        "b",
        "1",
        PackKind.GUARDRAIL,
        tier_posture={RiskTier(3): TierPosture()},
        thresholds=GENERAL.guardrails.thresholds,
    )
    before = strict.posture_for(RiskTier(3)).min_auth_strength
    after = compose(strict, other).posture_for(RiskTier(3)).min_auth_strength
    looser = compose(strict, other).posture_for(RiskTier(1)).min_auth_strength
    return Finding(
        after < before,
        f"tier 3 asks {before.name} before and after adding a pack",
        looser < AuthStrength.STEP_UP,
    )


class FailsAtTheEnd(MemoryStore):
    """A store that breaks once an action has started, and stays broken."""

    broken = False

    def move_action(self, action_id: str, **change: Any) -> Any:
        if self.broken and change["expected"] is ActionStatus.STARTED:
            raise StoreUnavailable("disk full")
        return super().move_action(action_id, **change)


def ledger_fails_after_the_effect() -> Finding:
    store = FailsAtTheEnd()
    bank = Bank(allow(), store=store)
    store.broken = True
    told = "success"
    try:
        bank.run().act("pay", PAYMENT, key="k-1")
    except OutcomeUnknown as error:
        told = error.reason_code
    trail = {event.event_type for event in store.events()}
    traced = events.ACTION_STARTED in trail
    store.broken = False
    (left,) = bank.platform.guard.recover()
    found = bank.platform.guard.reconcile(left.intent.action_id).verified is True
    return Finding(
        bool(bank.paid) and not (traced and told == "outcome_unknown"),
        "the start is on file first; the caller hears outcome_unknown",
        found,
    )


def resource_not_given() -> Finding:
    held = Constraints(resources=frozenset({"A-1"}))
    # A capability that never says which argument is the resource, in a run held to one.
    silent = Bank(
        allow(),
        change=lambda item: replace(
            item, bindings=replace(item.bindings, resource=None),
            limits=(replace(item.limits[0], scope=LimitScope.SUBJECT),),
        ),
    )
    missing = silent.refused("resource_missing", silent.run(constraints=held))
    elsewhere = Bank(allow())
    wrong = elsewhere.refused("subject_mismatch", elsewhere.run(constraints=held), account="A-2")
    return Finding(
        bool(silent.paid or elsewhere.paid) or not (missing and wrong),
        "no resource given is refused, like a wrong one",
        silent.works() and elsewhere.works(elsewhere.run(constraints=held)),
    )


def restart_breaks_the_chain() -> Finding:
    draft = EventDraft(
        domain=EventDomain.AGENT, event_type="app.x", run_id="r", tenant="t", actor="a"
    )
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "store.db"
        for _ in range(3):
            store = SqliteStore(path)
            store.append(draft)
            store.close()
        store = SqliteStore(path)
        try:
            store.verify()
            is_open, detail = False, "three restarts, one chain, and it verifies"
        except CausewayError as error:
            is_open, detail = True, str(error)
        count = len(store.events())
        store.close()
    return Finding(is_open, detail, count == 3)


ATTACKS: Final[Mapping[str, tuple[str, Callable[[], Finding]]]] = {
    "amount_in_arguments_only": ("Amount named only in the arguments", amount_in_arguments_only),
    "purpose_switched_at_the_call": ("Purpose switched at the call", purpose_switched_at_the_call),
    "hand_made_decision": ("Caller brings its own ALLOW", hand_made_decision),
    "self_approval": ("Requester approves own action", self_approval),
    "retry_after_timeout": ("Timeout after landing, then retry", retry_after_timeout),
    "verifier_missing": ("No verifier, found after the effect", verifier_missing),
    "redaction_ignored": ("Duty to redact has no effect", redaction_ignored),
    "composing_loosens": ("Adding a pack loosens a tier", composing_loosens),
    "ledger_fails_after_the_effect": (
        "Evidence fails after the effect",
        ledger_fails_after_the_effect,
    ),
    "resource_not_given": ("Run held to one resource, none given", resource_not_given),
    "restart_breaks_the_chain": ("Restart breaks the evidence chain", restart_breaks_the_chain),
}
"""In the order of the September report. The keys are the function names in ``v01``."""


def run_all() -> dict[str, Finding]:
    """Run every attack against this tree."""
    return {name: attack() for name, (_, attack) in ATTACKS.items()}
