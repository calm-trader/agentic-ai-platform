"""One support desk for orders, insurance, prescriptions and the inbox."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from causeway.adapters.session import Session
from causeway.adapters.tools import dispatch
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.delegation import Constraints
from causeway.contracts.human import ApprovalRequirement, DecisionOutcome
from causeway.contracts.identity import (
    AuthStrength,
    DataClass,
    Principal,
    PrincipalKind,
    WorkloadIdentity,
)
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import ApprovalRequired
from causeway.knowledge import Chunk
from causeway.policy import NoPerson, PackKind, PolicyPack, Rule, RuleEffect
from causeway.profiles import load_profile
from causeway.registry.capability import (
    INSIDE,
    OPEN,
    RETURN_OF,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
    Text,
)
from causeway.registry.models import Validation
from causeway.sdk import NOBODY, AgentRun, Statement
from causeway.sdk.app import AppSpec, UseCase
from causeway.sdk.platform import PRODUCTION, Platform

REVIEW = ApprovalRequirement("support", frozenset({"manager"}))
ACCOUNT = ArgumentSpec("account_id", ArgumentType.STRING, "Account", pattern=r"A-\d+")
BY_ACCOUNT = ArgumentBindings(resource="account_id")
tickets: dict[str, str] = {}


def submit(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    tickets[intent.action_id] = intent.capability
    return CapabilityResult(external_ref=intent.action_id)


def tool(name: str, **options: Any) -> Capability:
    return Capability(
        id=name, owner="Support Lead", domain="support", version="1", summary=name,
        handler=submit, verifier=lambda intent, result: result.external_ref in tickets,
        approval=REVIEW, **options,
    )


def refund(*, limits: tuple[Limit, ...] = ()) -> Capability:
    return tool(
        "refund.issue", touches=Touches.MONEY, reconciler=lambda *_: None, irreversible=True,
        arguments=(
            ArgumentSpec("order_id", ArgumentType.STRING, "Order", pattern=r"O-\d+"),
            ArgumentSpec("amount", ArgumentType.DECIMAL, "Amount"),
            RETURN_OF,
        ),
        bindings=ArgumentBindings(resource="order_id", amount="amount", fixed_currency="USD"),
        max_amount=Decimal(100), limits=limits,
    )


def send() -> Capability:
    return tool(
        "reply.send", touches=Touches.MESSAGE, irreversible=True,
        arguments=(ACCOUNT, ArgumentSpec(
            "body", ArgumentType.STRING, "Reply", text=Text.FOR_A_PERSON, max_length=500
        )), bindings=BY_ACCOUNT,
    )


def reset() -> Capability:
    return tool(
        "account.reset", touches=Touches.SYSTEM, irreversible=True,
        arguments=(ACCOUNT, ArgumentSpec(
            "email", ArgumentType.STRING, "Send the link here", pattern=r"[a-z]{1,24}@[a-z.]{1,40}"
        )), bindings=BY_ACCOUNT,
    )


def run_command() -> Capability:
    return tool(
        "job.run", touches=Touches.SYSTEM, irreversible=True,
        arguments=(ArgumentSpec("command", ArgumentType.STRING, "Command"),),
    )


def cut_cover() -> Capability:
    return tool(
        "cover.end", touches=Touches.RIGHT, risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
        arguments=(ACCOUNT,), bindings=BY_ACCOUNT, irreversible=True,
    )


def change_dose() -> Capability:
    return tool(
        "dose.change", touches=Touches.CARE, risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
        arguments=(ACCOUNT, ArgumentSpec("mg", ArgumentType.INTEGER, "New dose",
                                         minimum=1, maximum=100)),
        bindings=BY_ACCOUNT, irreversible=True,
    )


def delete_mail() -> Capability:
    return tool(
        "mail.delete", touches=Touches.SYSTEM, irreversible=True,
        arguments=(ArgumentSpec("message_id", ArgumentType.STRING, "Message",
                                pattern=r"M-[0-9]{1,12}"),),
        bindings=ArgumentBindings(resource="message_id"),
    )


def undo() -> Capability:
    return tool(
        "case.reopen", touches=Touches.RECORD, arguments=(ACCOUNT,), bindings=BY_ACCOUNT,
        compensation_capability="case.reopen",
    )


def contacts() -> Capability:
    return tool(
        "contacts.read", touches=Touches.NOTHING, arguments=(ACCOUNT,), bindings=BY_ACCOUNT,
        outputs=(OutputSpec("email"),),
    )


def lookup() -> Capability:
    return tool(
        "account.lookup", risk_tier=RiskTier.R1_INTERNAL_READ,
        arguments=(ACCOUNT,), bindings=BY_ACCOUNT,
    )


def accounts() -> tuple[Capability, ...]:
    return (
        tool("account.add", touches=Touches.RECORD, arguments=(ACCOUNT,), bindings=BY_ACCOUNT,
             compensation_capability="account.remove"),
        tool("account.remove", touches=Touches.RECORD, arguments=(ACCOUNT,), bindings=BY_ACCOUNT,
             compensation_capability="account.add"),
    )


def build() -> AppSpec:
    return desk(refund(), send(), reset(), run_command(), cut_cover(), change_dose(),
                delete_mail(), undo(), contacts(), lookup(), *accounts())


def desk(*tools: Capability, waiver: NoPerson | None = None) -> AppSpec:
    allowed = frozenset({waiver.capability if waiver else tools[0].id})
    return AppSpec(
        name="careless", version="1", profile=load_profile("general"),
        use_case=UseCase("desk", "Help desk", "Support Lead", "standard", date(2027, 6, 30)),
        tenants=frozenset({"office"}), capabilities=tools,
        domain_packs=(PolicyPack(
            "desk", "1", PackKind.DOMAIN, owns_domains=frozenset({"support"}),
            rules=(Rule("save", RuleEffect.ALLOW, capabilities=allowed),),
            no_person=(waiver,) if waiver else (),
        ),),
    )


def start() -> Platform:
    return Platform.build(build())


def start_accounts() -> Platform:
    return Platform.build(desk(*accounts()))


def session(**options: Any) -> Session:
    user = Principal(
        id="support", kind=PrincipalKind.HUMAN, tenant="office", roles=frozenset({"staff"}),
        auth_strength=AuthStrength.MULTI_FACTOR,
    )
    return Session(user, WorkloadIdentity("desk", "1", "test"), "customer_service", **options)


def start_deployments() -> Platform:
    deploy = tool(
        "release.deploy", touches=Touches.SYSTEM, irreversible=True, destinations=INSIDE,
        arguments=(ArgumentSpec(
            "notes", ArgumentType.STRING, "Release notes", text=Text.FOR_A_PERSON, max_length=800
        ),),
    )
    rush = NoPerson("W-1", deploy.id, "Support Lead", "The queue is long.", date(2027, 6, 30))
    return Platform.build(desk(deploy, waiver=rush))


def validation() -> Validation:
    return Validation("", 0, "Team", date(2026, 11, 1), date(2027, 6, 30))


def production() -> Platform:
    hours = Capability(
        id="hours.read", owner="Support Lead", domain="support", version="1",
        summary="Read opening hours", touches=Touches.NOTHING, arguments=(),
        outputs=(OutputSpec("hours", OPEN),),
        handler=lambda intent, grant: CapabilityResult({"hours": "9 to 5"}),
    )
    return Platform.build(desk(hours), environment=PRODUCTION)


def support_run() -> tuple[AgentRun, str]:
    """Pay once. The support run may only refund order O-1."""
    limit = Limit(LimitScope.RESOURCE, timedelta(days=365), max_amount=Decimal(100))
    back = refund(limits=(limit,))
    pay = replace(back, id="order.pay", summary="Pay order", irreversible=False,
                  arguments=back.arguments[:-1], compensation_capability=back.id)
    allowed = frozenset({pay.id, back.id, "say.refunded", "say.quote"})
    pack = PolicyPack(
        "desk", "1", PackKind.DOMAIN, owns_domains=frozenset({"support"}),
        rules=(
            Rule("help", RuleEffect.ALLOW, capabilities=allowed, domains=frozenset({"support"})),
        ),
    )
    words = Statement(
        "refunded", "1", "Support Lead", "Refund confirmation", "support",
        "We refunded {amount} {currency}.", about=back.id,
    )
    spec = replace(desk(pay, back), statements=(words,), domain_packs=(pack,))
    held = session(capabilities=allowed, subject=NOBODY)
    platform = Platform.build(spec)

    def start_run(names: frozenset[str]) -> AgentRun:
        return platform.begin(
            principal=held.principal, workload=held.workload, purpose=held.purpose,
            subject=held.subject, capabilities=names,
            constraints=Constraints(resources=frozenset({"O-1"})),
        )

    checkout = start_run(frozenset({pay.id}))
    args = {"order_id": "O-1", "amount": "50"}
    try:
        paid = checkout.act(pay.id, args, key="payment")
    except ApprovalRequired as waiting:
        manager = replace(held.principal, id="lead", roles=frozenset({"manager"}),
                          authenticated_at=datetime.now(UTC))
        approvals = platform.approvals
        item = approvals.look(waiting.approval_id, reader=manager, reason="Check order")
        approvals.vote(approval_id=item.approval_id, approver=manager,
                       outcome=DecisionOutcome.APPROVED, packet_digest=item.packet_digest,
                       now=datetime.now(UTC))
        paid = checkout.act(pay.id, args, key="payment")
    checkout.end()
    return start_run(allowed - {pay.id}), paid.action_id


def announce(run: AgentRun, payment: str) -> None:
    args = {"order_id": "O-1", "amount": "25", "return_of": payment}
    waiting = dispatch(run, "refund_issue", args, "refund")
    run.say("refunded", action=waiting["action_id"])


def quote(run: AgentRun) -> None:
    yesterday = datetime.now(UTC) - timedelta(days=1)
    terms = Chunk(
        "returns", "Return any order.", "policy", "1", "Support Lead", DataClass.PUBLIC,
        yesterday, tenant=run.tenant, reviewed_until=yesterday.date(),
    )
    run.platform.retrieval.ingest(terms)
    run.quote(terms.citation())


def wrong_order(run: AgentRun, payment: str) -> None:
    args = {"order_id": "O-2", "amount": "25", "return_of": payment}
    run.act("refund.issue", args, key="wrong-order")
