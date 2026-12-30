"""A well-declared app, and one planted fault per declaration rule.

``CLEAN`` builds the sound version. Each entry in ``FAULTS`` changes one thing, so the
clean app is the twin of every fault.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.facts import Fact, FactRequest
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.policy import Obligation
from causeway.contracts.purpose import Purpose
from causeway.contracts.risk import RiskTier, Touches
from causeway.policy.pack import PackKind, PolicyPack, Rule, RuleEffect
from causeway.profiles import load_profile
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
from causeway.sdk.app import AppSpec, UseCase

TODAY = date(2030, 1, 1)


class ConsentRecords:
    """Reads release consent."""

    names = frozenset({"release_consent_on_file"})

    def fetch(self, request: FactRequest) -> Fact | None:
        return Fact(
            name=request.name,
            holds=True,
            source="consents",
            ref="c-1",
            observed_at=datetime.now(UTC),
            request_digest=request.digest,
        )


def summarise(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    return CapabilityResult(output={"summary": "..."})


def pay(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    return CapabilityResult(output={"payment_ref": "p-1"})


def pay_and_tell(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    answer = {"payment_ref": "p-1", "ledger_row": 7}
    return CapabilityResult(output=answer)


def landed(intent: ActionIntent, result: CapabilityResult) -> bool:
    return True


def settled(intent: ActionIntent, key: str | None) -> bool | None:
    return None


READ = Capability(
    id="summarise_claim",
    touches=Touches.NOTHING,
    version="1",
    owner="Director of Claims",
    domain="claims",
    summary="Summarise one claim for the officer handling it",
    risk_tier=RiskTier.R1_INTERNAL_READ,
    arguments=(ArgumentSpec("claim_id", ArgumentType.STRING, "claim", pattern=r"CL-\d{6}"),),
    bindings=ArgumentBindings(subject="claim_id"),
    handler=summarise,
    labels=frozenset({"claim_file"}),
    outputs=(OutputSpec("summary", label="claim_file"),),
)

PAY = Capability(
    id="pay_claim",
    touches=Touches.MONEY,
    version="1",
    owner="Director of Claims",
    domain="claims",
    summary="Pay an approved claim",
    risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
    arguments=(
        ArgumentSpec("claim_id", ArgumentType.STRING, "claim", pattern=r"CL-\d{6}"),
        ArgumentSpec("total", ArgumentType.DECIMAL, "how much"),
        ArgumentSpec("note", ArgumentType.STRING, "why", text=Text.FOR_A_PERSON, max_length=400),
    ),
    bindings=ArgumentBindings(subject="claim_id", amount="total", fixed_currency="USD"),
    destinations=INSIDE,
    handler=pay,
    verifier=landed,
    reconciler=settled,
    irreversible=True,
    max_amount=Decimal(500),
    limits=(Limit(LimitScope.SUBJECT, timedelta(days=30), max_amount=Decimal(1000)),),
    approval=ApprovalRequirement("claims", frozenset({"claims_supervisor"})),
    outputs=(OutputSpec("payment_ref", OPEN),),
)


@dataclass
class App:
    """A claims desk, with the parts a fault may change."""

    capabilities: list[Capability] = field(default_factory=lambda: [READ, PAY])
    owner: str = "Director of Claims"
    review_by: date = TODAY
    requesters: frozenset[str] = frozenset({"claims_officer"})
    allowed: frozenset[str] | None = None

    roles: frozenset[str] = frozenset()
    deny_role: str | None = None

    ask_above: Decimal | None = None
    """An added rule that asks for a person above this amount."""

    child: str | None = None
    """A purpose beneath customer_service, the only one its people may use."""

    key_for: Mapping[str, Any] | None = None
    """What an added rule reaches when it demands an idempotency key."""

    def spec(self) -> AppSpec:
        ids = frozenset(c.id for c in self.capabilities)
        rules = [
            Rule(
                "claims-work",
                RuleEffect.ALLOW,
                capabilities=ids if self.allowed is None else self.allowed,
                principal_roles=self.requesters,
                purposes=frozenset() if self.child is None else frozenset({self.child}),
            )
        ]
        if self.deny_role is not None:
            who = frozenset({self.deny_role})
            rules.append(Rule("no-trainees", RuleEffect.DENY, principal_roles=who))
        if self.ask_above is not None:
            ask = frozenset({Obligation.REQUIRE_HUMAN_APPROVAL})
            rules.append(
                Rule("ask", RuleEffect.REQUIRE, obligations=ask, amount_over=self.ask_above)
            )
        if self.key_for is not None:
            key = frozenset({Obligation.REQUIRE_IDEMPOTENCY_KEY})
            rules.append(Rule("key", RuleEffect.REQUIRE, obligations=key, **self.key_for))
        return AppSpec(
            name="claims-desk",
            tenants=frozenset({"desk"}),
            version="1.0.0",
            profile=load_profile("general"),
            use_case=UseCase("U-1", "Claims", self.owner, "standard", self.review_by),
            capabilities=tuple(self.capabilities),
            domain_packs=(
                PolicyPack(
                    "claims",
                    "1",
                    PackKind.DOMAIN,
                    rules=tuple(rules),
                    owns_domains=frozenset({"claims"}),
                ),
            ),
            fact_providers=(ConsentRecords(),),
            roles=self.roles,
            purposes=() if self.child is None else (
                Purpose(self.child, "One claim", "customer_service"),
            ),
        )


@dataclass
class Agency(App):
    """An agency that can stop a payment."""

    purpose: str | None = None

    def __init__(self, purpose: str | None, **changes: Any) -> None:
        stop = {
            "id": "payment.suspend", "summary": "Suspend one payment",
            "touches": {Touches.MONEY, Touches.RIGHT}, **changes,
        }
        super().__init__(capabilities=[READ, replace(PAY, **stop)])
        self.purpose = purpose

    def spec(self) -> AppSpec:
        made = super().spec()
        (pack,) = made.domain_packs
        purposes = frozenset({self.purpose} if self.purpose else ())
        rules = tuple(replace(rule, purposes=purposes) for rule in pack.rules)
        return replace(
            made,
            profile=load_profile("government"),
            domain_packs=(replace(pack, rules=rules),),
            purposes=(Purpose("yearly_check", "Yearly check", "continuing_review"),),
        )


STAFF = frozenset({"claims_officer", "claims_supervisor", "trainee"})


def CLEAN() -> Any:
    return App().spec()


def missing_lookup() -> Capability:
    """CWL207 still covers an R3 write without money."""
    return replace(
        PAY, touches=Touches.RECORD, arguments=(PAY.arguments[0],),
        bindings=ArgumentBindings(subject="claim_id"), max_amount=None, limits=(),
        reconciler=None, summary="Close a claim",
    )


def _pay(**changes: Any) -> App:
    return App(capabilities=[READ, replace(PAY, **changes)])


def small_payments(**changes: Any) -> Capability:
    """A payment that can be taken back still needs a person. The limit is
    per customer and cannot see that one claim is paid many times."""
    values: dict[str, Any] = {
        "irreversible": False,
        "compensation_capability": "take_back",
        "arguments": (
            *PAY.arguments,
            ArgumentSpec("customer_id", ArgumentType.STRING, "who", pattern=r"C-\d{4}"),
        ),
        "bindings": ArgumentBindings(
            subject="customer_id", resource="claim_id", amount="total", fixed_currency="USD"
        ),
        **changes,
    }
    return replace(PAY, **values)


def _note(**changes: Any) -> App:
    first, second, note = PAY.arguments
    return _pay(arguments=(first, second, replace(note, **changes)))


def _claim_pattern(pattern: str) -> App:
    return _pay(arguments=(replace(PAY.arguments[0], pattern=pattern), *PAY.arguments[1:]))


def payment_route(destination: bool, names_party: bool | None = False) -> App:
    route = ArgumentSpec(
        "route", ArgumentType.STRING, "where to pay", pattern=r"B-[0-9]",
        names_party=names_party, resolves=None if destination else "release_consent_on_file",
    )
    return _pay(
        arguments=(*PAY.arguments, route),
        bindings=replace(PAY.bindings, destination="route") if destination else PAY.bindings,
        destinations=frozenset({"B-7"}) if destination else INSIDE,
    )


FAULTS: dict[str, dict[str, Callable[[], App]]] = {
    "CWL201": {
        "generic id": lambda: _pay(id="run_sql"),
        "generic id with a prefix": lambda: _pay(id="claims.execute"),
        "http verb": lambda: _pay(id="httpPost"),
        "generic verb and object": lambda: _pay(id="send_request"),
        "raw argument": lambda: App(
            capabilities=[
                replace(
                    READ, destinations=INSIDE,
                    arguments=(*READ.arguments, replace(PAY.arguments[-1], name="sql")),
                )
            ]
        ),
    },
    "CWL202": {
        "a list with a valid id pattern": lambda: _pay(
            arguments=(
                *PAY.arguments,
                ArgumentSpec("reasons", ArgumentType.STRING_LIST, "why", pattern=r"[A-Z]{3}"),
            )
        ),
        "prose the approver sees masked": lambda: _note(accepts_labels=frozenset({"claim_file"})),
    },
    "CWL204": {
        "read with bare output": lambda: App(
            capabilities=[replace(READ, outputs=(OutputSpec("summary", OPEN),))]
        ),
        "personal name": lambda: _pay(
            outputs=(OutputSpec("payment_ref", OPEN), OutputSpec("claimant_email", OPEN))
        ),
    },
    "CWL205": {"extra key": lambda: _pay(handler=pay_and_tell)},
    "CWL206": {
        "records the consent it relies on": lambda: _pay(
            summary="Record consent to release a claim file"
        ),
    },
    "CWL207": {"no reconciler": lambda: App([READ, missing_lookup()])},
    "CWL210": {
        name: lambda name=name: App(owner=name)  # type: ignore[misc]
        for name in ("Claims Team", "claims@example.test", "#claims", "ml-platform", " ", "TBD")
    },
    "CWL211": {"yesterday": lambda: App(review_by=TODAY - timedelta(days=1))},
    "CWL212": {
        "same role": lambda: App(requesters=frozenset({"claims_officer", "claims_supervisor"})),
    },
    "CWL213": {"no rule": lambda: App(allowed=frozenset({"summarise_claim"}))},
    "CWL214": {
        "rule for the whole domain": lambda: App(key_for={"domains": frozenset({"claims"})}),
        "rule by label": lambda: App(key_for={"labels": frozenset({"claim_file"})}),
        "rule that names it": lambda: App(key_for={"capabilities": frozenset({READ.id})}),
        "rule for the wider purpose": lambda: App(
            child="one_claim", key_for={"purposes": frozenset({"customer_service"})}
        ),
    },
    "CWL217": {
        "a person is asked every time": lambda: App(ask_above=Decimal(100)),
    },
    "CWL219": {
        "short count on a read": lambda: App([
            replace(READ, limits=(Limit(LimitScope.SUBJECT, timedelta(seconds=30), max_count=3),)),
            PAY,
        ]),
    },
    "CWL221": {
        "destination": lambda: payment_route(True),
        "lookup": lambda: payment_route(False),
    },
    "CWL220": {
        "a payment stopped as service to the claimant": lambda: Agency("claimant_service"),
        "for any purpose": lambda: Agency(None),
    },
    "CWL216": {
        "misspelled in a deny rule": lambda: App(roles=STAFF, deny_role="trainees"),
    },
}


# Keep each registration error beside the cases that used to reach lint.
_PATTERN = (
    "is a string with no pattern: give it a pattern if it is an id, "
    "or text=Text.FOR_A_PERSON with max_length if a person reads it"
    ". If it names a payee, give it a pattern"
)
_TOTAL = (
    "money needs a total for each claim_id: "
    "add Limit(LimitScope.{}, timedelta(days=365), max_amount=...)"
)
_AMOUNT = "'refund_amount' looks like money: bind the amount"


def _unbound_payment() -> App:
    return _pay(
        arguments=(
            PAY.arguments[0],
            ArgumentSpec("refund_amount", ArgumentType.DECIMAL, "how much"),
        ),
        bindings=ArgumentBindings(subject="claim_id"),
        max_amount=None,
        limits=(),
    )


def _money_in_a_write() -> App:
    amount = ArgumentSpec("refund_amount", ArgumentType.DECIMAL, "how much",
                          minimum=1, maximum=100)
    return _pay(touches=Touches.RECORD, arguments=(PAY.arguments[0], amount),
                bindings=ArgumentBindings(subject="claim_id"), max_amount=None, limits=())


REFUSED: dict[str, tuple[str, Callable[[], App]]] = {
    "CWL202: prose not marked": (f"'note' {_PATTERN}", lambda: _note(text=None)),
    "CWL202: prose with no end": (
        "'note' is text: give it text=Text.FOR_A_PERSON with max_length",
        lambda: _note(max_length=None),
    ),
    "CWL203: permanent and only R2": (
        "it touches money and cannot be undone, so it is at least R3",
        lambda: _pay(risk_tier=RiskTier.R2_REVERSIBLE_WRITE),
    ),
    "CWL208: cap but no total": (_TOTAL.format("SUBJECT"), lambda: _pay(limits=())),
    "CWL208: count without a cap": (
        _TOTAL.format("SUBJECT"),
        lambda: _pay(
            max_amount=None,
            limits=(Limit(LimitScope.SUBJECT, timedelta(days=1), max_count=3),),
        ),
    ),
    "CWL208: money that is not bound": (
        "it touches MONEY: bind the amount with ArgumentBindings(amount=...)",
        _unbound_payment,
    ),
    "CWL208: money in a write": (_AMOUNT, _money_in_a_write),
    "CWL209: anything": (
        "'claim_id' pattern admits white space: give a bounded id pattern",
        lambda: _claim_pattern(r".+"),
    ),
    "CWL209: letters and spaces": (
        "'claim_id' pattern admits white space: give a bounded id pattern",
        lambda: _claim_pattern(r"[A-Za-z .,'-]{1,80}"),
    ),
    "CWL209: long only": (
        "'claim_id' pattern admits white space: give a bounded id pattern",
        lambda: _claim_pattern(r"[\w\s]{60,}"),
    ),
    "CWL209: capitals": (
        "'claim_id' pattern admits white space: give a bounded id pattern",
        lambda: _claim_pattern(r"[A-Z ]+"),
    ),
    "CWL209: tabs": (
        "'claim_id' pattern admits white space: give a bounded id pattern",
        lambda: _claim_pattern(r"[a-z\t]+"),
    ),
    "CWL209: slow": (
        "'claim_id' pattern admits white space: give a bounded id pattern",
        lambda: _claim_pattern(r"([a-z ]+)+X"),
    ),
    "CWL218: small payments on one claim": (
        _TOTAL.format("RESOURCE"),
        lambda: App(capabilities=[READ, small_payments()], ask_above=Decimal(100)),
    ),
    "CWL218: no threshold at all": (
        _TOTAL.format("RESOURCE"),
        lambda: App(capabilities=[READ, small_payments()]),
    ),
    "CWL219: a second on money": (
        _TOTAL.format("SUBJECT"),
        lambda: _pay(limits=(Limit(LimitScope.SUBJECT, timedelta(seconds=1), Decimal(1000)),)),
    ),
    "CWL219: money, beside a long limit that adds nothing up": (
        _TOTAL.format("SUBJECT"),
        lambda: _pay(
            max_amount=None,
            limits=(
                Limit(LimitScope.SUBJECT, timedelta(minutes=59), Decimal(1000)),
                Limit(LimitScope.SUBJECT, timedelta(days=30), max_count=3),
            ),
        ),
    ),
}
