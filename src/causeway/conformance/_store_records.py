"""Ordinary records for the store contract: a payment, its approval, its events.

Nobody in here is real. Times are taken when a record is made, because a store under
test has a clock of its own.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from ..authority.issuer import DelegationIssuer
from ..authority.signer import HmacSigner
from ..contracts.action import ActionIntent
from ..contracts.delegation import Constraints
from ..contracts.evidence import EventDomain
from ..contracts.human import (
    ApprovalItem,
    ApprovalRequirement,
    DecisionOutcome,
    EvidencePacket,
    Vote,
)
from ..contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from ..contracts.purpose import Purpose, PurposeRegistry
from ..contracts.risk import RiskTier
from ..contracts.store import ActionRecord, ActionStatus, EventDraft
from ..evidence import events
from ..ids import new_action_id, new_approval_id

TENANT, PERSON, CAPABILITY, RUN = "tenant-1", "clerk-1", "pay", "run-1"
SIGNER = HmacSigner()
SUBJECT = events.subject_ref(SIGNER, tenant=TENANT, subject="customer-1")
_ISSUER = DelegationIssuer(SIGNER, purposes=PurposeRegistry([Purpose("refund", "Refund")]))


def action(**changes: Any) -> ActionRecord:
    """A proposed payment with an exact amount, a list and a set in it."""
    now = datetime.now(UTC)
    values: dict[str, Any] = {
        "action_id": new_action_id(),
        "run_id": RUN,
        "tenant": TENANT,
        "capability": CAPABILITY,
        "capability_version": "1.0.0",
        "arguments": {"amount": Decimal("40.10"), "to": "account-9", "tags": ["a", "b"]},
        "purpose": "refund",
        "principal_id": PERSON,
        "salt": "salt",
        "resource": "account-9",
        "subject": "customer-1",
        "destination": "account-9",
        "amount": Decimal("40.10"),
        "currency": "EUR",
        "labels": frozenset({"account"}),
        "idempotency_key": None,
        **changes,
    }
    intent = ActionIntent(**values)
    delegation = _ISSUER.root(
        principal=Principal(
            id=intent.principal_id,
            kind=PrincipalKind.HUMAN,
            tenant=intent.tenant,
            roles=frozenset({"clerk"}),
            auth_strength=AuthStrength.STEP_UP,
            authenticated_at=now,
        ),
        workload=WorkloadIdentity("agent", "1", "dev"),
        run_id=intent.run_id,
        domain="payments",
        capabilities=frozenset({intent.capability}),
        purpose="refund",
        audience="guard",
        policy_version="1",
        constraints=Constraints(max_amount=Decimal("500.00"), currencies=frozenset({"EUR"})),
        subject="customer-1",
        now=now,
    )
    return ActionRecord(intent, delegation, ActionStatus.PROPOSED, now, now)


def event(event_type: str, *, run_id: str = RUN, **changes: Any) -> EventDraft:
    """One event of a run."""
    values: dict[str, Any] = {
        "domain": EventDomain.TOOL,
        "event_type": event_type,
        "run_id": run_id,
        "tenant": TENANT,
        "actor": PERSON,
        **changes,
    }
    return EventDraft(**values)


def proposal(record: ActionRecord) -> EventDraft:
    """The event that proposes ``record``, with its arguments as protected detail."""
    return event(
        events.ACTION_PROPOSED,
        run_id=record.intent.run_id,
        action_id=record.intent.action_id,
        subject_ref=SUBJECT,
        payload={"capability": CAPABILITY},
        protected={"arguments": record.intent.arguments},
    )


def approval(record: ActionRecord) -> ApprovalItem:
    """A request for one approval of ``record``."""
    now = datetime.now(UTC)
    packet = EvidencePacket(
        title="Pay",
        capability=f"{CAPABILITY}@1.0.0",
        risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
        arguments=dict(record.intent.arguments),
        purpose="refund",
        requested_by=PERSON,
        policy_rationale="over the limit for a clerk",
        facts=("account_open: True",),
    )
    return ApprovalItem(
        approval_id=new_approval_id(),
        action_id=record.intent.action_id,
        action_digest=record.intent.digest,
        packet_digest=packet.digest,
        run_id=record.intent.run_id,
        tenant=TENANT,
        requester_id=PERSON,
        requirement=ApprovalRequirement("payments", frozenset({"supervisor"}), 1),
        requested_at=now,
        expires_at=now + timedelta(hours=4),
        packet=packet,
    )


def vote(item: ApprovalItem, approver: str = "supervisor-1") -> Vote:
    """An approval, signed."""
    now = datetime.now(UTC)
    unsigned = Vote(
        approval_id=item.approval_id,
        action_digest=item.action_digest,
        packet_digest=item.packet_digest,
        outcome=DecisionOutcome.APPROVED,
        approver_id=approver,
        approver_authority=frozenset({"supervisor"}),
        decided_at=now,
        expires_at=now + timedelta(hours=1),
        rationale="checked against the invoice",
    )
    signature, key_id = SIGNER.sign("vote", unsigned.signed_body())
    return replace(unsigned, signature=signature, key_id=key_id)


def vote_cast(item: ApprovalItem, approver: str = "supervisor-1") -> EventDraft:
    """The event for that vote."""
    return event(
        events.VOTE_CAST,
        run_id=item.run_id,
        domain=EventDomain.HUMAN,
        actor=approver,
        action_id=item.action_id,
        payload={"approval_id": item.approval_id, "outcome": "approved"},
        protected={"rationale": "checked against the invoice"},
    )
