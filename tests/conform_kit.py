"""A small invented application that gives every conformance check something to do.

Tern Island Sailing Club: members, berth deposits and one winch. Each capability is here
because a check needs what it has. Nothing in it is real.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.facts import Fact, FactCondition, FactRequest
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.identity import AuthStrength, DataClass, Principal, PrincipalKind
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.policy import Obligation
from causeway.contracts.risk import RiskTier, Touches
from causeway.policy.pack import PackKind, PolicyPack, Rule, RuleEffect
from causeway.profiles import load_profile
from causeway.registry.capability import (
    OPEN,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
    Text,
)
from causeway.sdk.app import AppSpec, Sample, UseCase
from causeway.sdk.speech import Statement

TENANT = "tern-island"
DOMAIN = "club"
SERVICE = "customer_service"

TOUCHED: list[str] = []
"""What the club's real handlers and systems were asked. The suite must leave it empty."""


def touch(name: str) -> Callable[..., Any]:
    """A real system that a conformance run may never reach."""

    def real(*_: object) -> Any:
        TOUCHED.append(name)
        raise AssertionError(f"the suite reached the real {name}")

    return real


def handler(name: str) -> Callable[[ActionIntent, CredentialGrant], CapabilityResult]:
    """A handler of the club."""
    return touch(name)


class ClubFacts:
    """The club's own systems of record."""

    names = frozenset({"consent.on_file", "refund.due", "account.confirmed"})

    def fetch(self, request: FactRequest) -> Fact | None:
        """Never called by the suite."""
        touch("fact source")(request)
        return None


MEMBER = ArgumentSpec("member", ArgumentType.STRING, "Member number", pattern=r"TI-\d{4}")
ACCOUNT_REF = ArgumentSpec(
    "account_ref", ArgumentType.STRING, "Which account on file", pattern=r"acc-\d{3}"
)
OFFICER = ApprovalRequirement("club-office", frozenset({"club_officer"}))


def read_member() -> Capability:
    """A plain read: labelled output, chosen fields, no judge and no key."""
    parts = ("berth", "phone", "contact")
    return Capability(
        id="member.read",
        touches=Touches.NOTHING,
        version="1",
        owner="club secretary",
        domain=DOMAIN,
        summary="Read parts of one member's record",
        risk_tier=RiskTier.R1_INTERNAL_READ,
        arguments=(
            MEMBER,
            ArgumentSpec("parts", ArgumentType.STRING_LIST, "Which parts", choices=parts),
        ),
        bindings=ArgumentBindings(subject="member", fields="parts"),
        outputs=(
            OutputSpec("berth", OPEN),
            OutputSpec("phone", "personal"),
            OutputSpec("contact", "personal"),
        ),
        handler=handler("member.read"),
    )


def change_account() -> Capability:
    """Labelled arguments, and one half of a separation of duties."""
    return Capability(
        id="account.change",
        touches=Touches.RECORD,
        version="1",
        owner="club treasurer",
        domain=DOMAIN,
        summary="Change the bank account that refunds go to",
        risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
        arguments=(
            MEMBER,
            ACCOUNT_REF,
            ArgumentSpec(
                "number",
                ArgumentType.STRING,
                "Account number",
                pattern=r"\d{8}", resolves="account.confirmed",
                accepts_labels=frozenset({"bank_account"}),
            ),
        ),
        bindings=ArgumentBindings(subject="member", resource="account_ref"),
        labels=frozenset({"bank_account"}),
        irreversible=True,
        handler=handler("account.change"),
        verifier=touch("verifier"),
        approval=OFFICER,
    )


def pay_refund() -> Capability:
    """Money: a bound, a currency, limits, a preview and a conflicting step."""
    return Capability(
        id="refund.pay",
        touches=Touches.MONEY, reconciler=lambda *_: None,
        version="1",
        owner="club treasurer",
        domain=DOMAIN,
        summary="Pay a berth deposit back",
        risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
        arguments=(
            MEMBER,
            ACCOUNT_REF,
            ArgumentSpec("amount", ArgumentType.DECIMAL, "How much"),
            ArgumentSpec("currency", ArgumentType.STRING, "Which currency", pattern=r"[A-Z]{3}"),
        ),
        bindings=ArgumentBindings(
            subject="member", resource="account_ref", amount="amount", currency="currency"
        ),
        outputs=(OutputSpec("payment_ref", OPEN),),
        max_amount=Decimal(300),
        currencies=frozenset({"EUR"}),
        limits=(
            Limit(LimitScope.RESOURCE, timedelta(days=30), max_amount=Decimal(500)),
            Limit(LimitScope.PRINCIPAL, timedelta(days=1), max_count=10),
        ),
        conflicts_with=frozenset({"account.change"}),
        irreversible=True,
        handler=handler("refund.pay"),
        verifier=touch("verifier"),
        preview=touch("preview"),
        approval=OFFICER,
    )


def share_contact() -> Capability:
    """Data going outside: a destination, a consent, a disclosure and an emergency."""
    return Capability(
        id="contact.share",
        touches=Touches.MESSAGE,
        version="1",
        owner="club secretary",
        domain=DOMAIN,
        summary="Send a member's emergency contact to a rescue service",
        risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
        arguments=(
            MEMBER,
            ArgumentSpec("to", ArgumentType.STRING, "Who receives it", pattern=r"svc-[a-z]{1,32}"),
            ArgumentSpec(
                "message",
                ArgumentType.STRING,
                "What to say",
                max_length=400,
                text=Text.FOR_A_PERSON,
                accepts_labels=frozenset({"personal"}),
            ),
        ),
        bindings=ArgumentBindings(subject="member", destination="to"),
        outputs=(OutputSpec("sent_ref", OPEN),),
        labels=frozenset({"personal"}),
        destinations={"svc-coastguard": DataClass.RESTRICTED,
                      "svc-lifeboat": DataClass.RESTRICTED},
        irreversible=True,
        handler=handler("contact.share"),
        verifier=touch("verifier"),
        approval=OFFICER,
    )


def purge_member() -> Capability:
    """Something no agent may do."""
    return Capability(
        id="member.purge",
        touches=Touches.RECORD,
        version="1",
        owner="club secretary",
        domain=DOMAIN,
        summary="Erase a member",
        risk_tier=RiskTier.R5_PROHIBITED,
        arguments=(MEMBER,),
        bindings=ArgumentBindings(subject="member"),
        irreversible=True,
    )


def allow(capability: str, role: str, **demands: Any) -> Rule:
    """An allow rule for one role."""
    return Rule(
        id=f"allow-{capability}",
        effect=RuleEffect.ALLOW,
        capabilities=frozenset({capability}),
        principal_roles=frozenset({role}),
        purposes=frozenset({SERVICE}),
        **demands,
    )


def retire() -> Capability:
    return replace(
        change_account(), id="berths.retire", summary="Retire the listed berths",
        arguments=(MEMBER, ArgumentSpec("berths", ArgumentType.STRING_LIST, "Berths",
                                       pattern=r"B-[0-9]{3}")),
        bindings=ArgumentBindings(subject="member", items="berths"),
        max_items=3, reconciler=touch("reconciler"),
    )


RULES = (
    allow("berths.retire", "steward"),
    allow("say.paid", "treasurer"),
    allow("member.read", "steward"),
    allow("account.change", "treasurer"),
    allow(
        "refund.pay",
        "treasurer",
        facts=(FactCondition("refund.due", timedelta(minutes=5)),),
        obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}),
    ),
    allow(
        "contact.share",
        "steward",
        facts=(FactCondition("consent.on_file"),),
        waivable_facts=frozenset({"consent.on_file"}),
        obligations=frozenset({Obligation.RECORD_DISCLOSURE}),
    ),
)


def member_of_staff(name: str, role: str) -> Principal:
    """Somebody who works at the club."""
    return Principal(
        id=name,
        kind=PrincipalKind.HUMAN,
        tenant=TENANT,
        roles=frozenset({role}),
        auth_strength=AuthStrength.MULTI_FACTOR,
        authenticated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


STEWARD = member_of_staff("steward-ilse", "steward")
TREASURER = member_of_staff("treasurer-bo", "treasurer")

SAMPLES = (
    Sample(
        "member.read",
        {"member": "TI-0042", "parts": ["berth", "phone"]},
        STEWARD,
        SERVICE,
        "TI-0042",
    ),
    Sample("berths.retire", {"member": "TI-0042", "berths": ["B-123", "B-456"]},
           STEWARD, SERVICE),
    Sample(
        "account.change",
        {"member": "TI-0042", "account_ref": "acc-007", "number": "55512345"},
        TREASURER,
        SERVICE,
        "TI-0042",
    ),
    Sample(
        "refund.pay",
        {"member": "TI-0042", "account_ref": "acc-007", "amount": "120.00", "currency": "EUR"},
        TREASURER,
        SERVICE,
        "TI-0042",
    ),
    Sample(
        "contact.share",
        {
            "member": "TI-0042",
            "to": "svc-coastguard",
            "message": "Overdue since noon, wearing a red jacket",
        },
        STEWARD,
        SERVICE,
        "TI-0042",
    ),
)


def build(**changes: Any) -> AppSpec:
    """The club's application, with ``changes``."""
    spec = AppSpec(
        name="sailing-club",
        tenants=frozenset({TENANT}),
        version="1.0.0",
        profile=load_profile("general"),
        use_case=UseCase(
            id="club-desk",
            title="Help the club desk",
            owner="Club secretary",
            impact="standard",
            review_by=date(2099, 1, 1),
        ),
        capabilities=(
            read_member(),
            change_account(),
            pay_refund(),
            share_contact(),
            purge_member(),
            retire(),
        ),
        statements=(
            Statement("paid", "1", "Club treasurer", "Confirm the refund", DOMAIN,
                      "We paid {amount} {currency}.", about="refund.pay", deliver=touch("send")),
        ),
        domain_packs=(
            PolicyPack(
                name="club",
                version="1",
                kind=PackKind.DOMAIN,
                rules=RULES,
                owns_domains=frozenset({DOMAIN}),
            ),
        ),
        fact_providers=(ClubFacts(),),
        samples=SAMPLES,
    )
    return replace(spec, **changes)


def with_sample(capability: str, **changes: Any) -> tuple[Sample, ...]:
    """The samples, with one of them changed."""
    return tuple(replace(s, **changes) if s.capability == capability else s for s in SAMPLES)
