"""Real records for the store and evidence tests. Fictional people only."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from causeway.authority import DelegationIssuer, HmacSigner
from causeway.contracts.action import ActionIntent, ExecutionReceipt, ResultClass
from causeway.contracts.delegation import BreakGlass, Constraints
from causeway.contracts.evidence import EventDomain
from causeway.contracts.human import (
    ApprovalItem,
    ApprovalRequirement,
    DecisionOutcome,
    EvidencePacket,
    Vote,
)
from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from causeway.contracts.limits import Limit, LimitCheck, LimitScope
from causeway.contracts.purpose import Purpose, PurposeRegistry
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import (
    ActionRecord,
    ActionStatus,
    EventDraft,
    StartConditions,
    recorded_undo,
)
from causeway.evidence import events
from causeway.ids import new_action_id, new_approval_id

NOW = datetime(2026, 3, 1, 12, 0, 0, 123456, tzinfo=UTC)
KEY = bytes(range(32))
SIGNER = HmacSigner({"k1": KEY}, "k1")
PURPOSES = PurposeRegistry(
    [
        Purpose("service", "Service"),
        Purpose("refund", "Refund", "service"),
        Purpose("other", "Other"),
    ]
)
ISSUER = DelegationIssuer(SIGNER, purposes=PURPOSES)
PERSON = Principal(
    id="p.moreau",
    kind=PrincipalKind.HUMAN,
    tenant="northwind",
    roles=frozenset({"agent", "clerk"}),
    auth_strength=AuthStrength.STEP_UP,
    session_risk=0.25,
    authenticated_at=NOW,
)
SUBJECT = events.subject_ref(SIGNER, tenant="northwind", subject="cust-1")


def reader(name: str = "a.diallo", tenant: str = "northwind") -> Principal:
    """Somebody who reads what is on record."""
    return Principal(
        id=name,
        kind=PrincipalKind.HUMAN,
        tenant=tenant,
        auth_strength=AuthStrength.SINGLE_FACTOR,
    )


def record(run_id: str = "run-1", **changes: Any) -> ActionRecord:
    """A proposed payment with every kind of value in it."""
    emergency = changes.pop("break_glass", None)
    values: dict[str, Any] = {
        "action_id": new_action_id(),
        "run_id": run_id,
        "tenant": "northwind",
        "capability": "pay",
        "capability_version": "1.0.0",
        "build": "payments-v1",
        "arguments": {"amount": Decimal("40.10"), "to": "acct-9", "tags": ["a", "b"], "n": 3},
        "purpose": "refund",
        "principal_id": "p.moreau",
        "salt": "salt",
        "resource": "acct-9",
        "subject": "cust-1",
        "destination": "acct-9",
        "amount": Decimal("40.10"),
        "currency": "EUR",
        "requested_fields": frozenset({"x", "y"}),
        "labels": frozenset({"account"}),
        "idempotency_key": None,
        **changes,
    }
    intent = ActionIntent(**values)
    delegation = ISSUER.root(
        principal=PERSON,
        workload=WorkloadIdentity("agent", "1", "dev"),
        run_id=run_id,
        domain="payments",
        capabilities=frozenset({"pay"}),
        purpose="refund",
        audience="guard",
        policy_version="1",
        constraints=Constraints(
            max_amount=Decimal("500.00"),
            currencies=frozenset({"EUR"}),
            max_risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
        ),
        subject="cust-1",
        break_glass=emergency,
        now=NOW,
    )
    return ActionRecord(intent, delegation, NOW, NOW,
                        tier=RiskTier.R3_CUSTOMER_IMPACT)


EMERGENCY = BreakGlass("power cut", "p.moreau", NOW + timedelta(days=1))


def draft(event_type: str, run_id: str = "run-1", **changes: Any) -> EventDraft:
    """One event."""
    values: dict[str, Any] = {
        "domain": EventDomain.TOOL,
        "event_type": event_type,
        "run_id": run_id,
        "tenant": "northwind",
        "actor": "p.moreau",
        **changes,
    }
    return EventDraft(**values)


def started(item: ActionRecord) -> EventDraft:
    """The event that begins ``item``."""
    return draft(
        events.ACTION_STARTED,
        item.intent.run_id,
        tenant=item.intent.tenant,
        action_id=item.intent.action_id,
        subject_ref=SUBJECT,
        payload={"capability": "pay", "decision_id": "d1"},
    )


def proposed(item: ActionRecord) -> list[EventDraft]:
    """The event that proposes ``item``."""
    return [
        draft(
            events.ACTION_PROPOSED,
            item.intent.run_id,
            tenant=item.intent.tenant,
            action_id=item.intent.action_id,
            subject_ref=SUBJECT,
            payload={"capability": "pay"},
            protected={"arguments": item.intent.arguments},
            retention_class="6y",
        )
    ]


def asked(item: ActionRecord) -> list[EventDraft]:
    """The proposal of ``item`` with nothing in it, for a test about something else."""
    return [
        draft(
            events.ACTION_PROPOSED,
            item.intent.run_id,
            tenant=item.intent.tenant,
            action_id=item.intent.action_id,
        )
    ]


def told(
    item: ActionRecord,
    kind: str,
    approval: ApprovalItem | None = None,
    **changes: Any,
) -> EventDraft:
    """The one event that tells this move."""
    payload: dict[str, Any] = {}
    if approval is not None:
        payload["approval_id"] = approval.approval_id
    values: dict[str, Any] = {
        "tenant": item.intent.tenant,
        "action_id": item.intent.action_id,
        "payload": payload,
        **changes,
    }
    return draft(kind, item.intent.run_id, **values)


def move(
    store: Any,
    item: ActionRecord,
    kind: str,
    *,
    payload: dict[str, Any] | None = None,
    approval: ApprovalItem | None = None,
    **changes: Any,
) -> ActionRecord:
    """Move ``item`` with its event, and with the question it is to wait for."""
    event = told(item, kind, approval)
    if payload is not None:
        event = replace(event, payload=payload)
    moved: ActionRecord = store.move_action(
        item.intent.action_id,
        revision=store.action(item.intent.action_id).revision,
        events=[event],
        approval=approval,
        **changes,
    )
    return moved


def review(store: Any, approval: ApprovalItem) -> None:
    """Open a review after the fact, with its event."""
    store.save_review(
        approval,
        draft(
            events.EMERGENCY_REVIEW_OPENED,
            approval.run_id,
            action_id=approval.action_id,
            payload={"approval_id": approval.approval_id},
        ),
    )


def begin(store: Any, item: ActionRecord, **changes: Any) -> ActionRecord:
    """Start ``item`` with sensible defaults."""
    values: dict[str, Any] = {
        "revision": item.revision,
        "approval_id": None,
        "event": started(item),
    }
    now = changes.pop("now", NOW)
    conditions: dict[str, Any] = {
        "clock": lambda: now,
        "switches": (),
        "conflicts_with": frozenset(),
        "limits": (),
        "grant_expires_at": None,
        "facts_expire_at": None,
        "build": item.intent.build,
        "release": None,
        "waiver_ends_at": None,
        "undo_names": recorded_undo,
        "address_undos": frozenset(),
    }
    for name in conditions.keys() & changes.keys():
        conditions[name] = changes.pop(name)
    conditions["limits"] = tuple(conditions["limits"])
    values |= {"conditions": StartConditions(**conditions), **changes}
    result: ActionRecord = store.begin_action(item.intent.action_id, **values)
    return result


def check(item: ActionRecord, scope: LimitScope = LimitScope.PRINCIPAL, **limit: Any) -> LimitCheck:
    """A limit applied to ``item``."""
    key = {
        LimitScope.PRINCIPAL: item.intent.principal_id,
        LimitScope.SUBJECT: item.intent.subject,
        LimitScope.RESOURCE: item.intent.resource,
        LimitScope.TENANT: item.intent.tenant,
    }[scope]
    window = limit.pop("window", timedelta(days=1))
    assert key is not None
    return LimitCheck(
        Limit(scope, window, **limit),
        item.intent.tenant,
        item.intent.capability,
        key,
        item.intent.amount,
        item.intent.currency,
    )


def approval_for(item: ActionRecord, **changes: Any) -> ApprovalItem:
    """An approval item bound to ``item``."""
    packet = EvidencePacket(
        title="Pay",
        capability="pay@1.0.0",
        risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
        arguments=dict(item.intent.arguments),
        purpose="refund",
        requested_by="p.moreau",
        policy_rationale="over the clerk limit",
        facts=("account_open: True",),
    )
    values: dict[str, Any] = {
        "approval_id": new_approval_id(),
        "action_id": item.intent.action_id,
        "action_digest": item.intent.digest,
        "packet_digest": packet.digest,
        "run_id": item.intent.run_id,
        "tenant": "northwind",
        "requester_id": "p.moreau",
        "requirement": ApprovalRequirement("payments", frozenset({"supervisor"}), 1),
        "requested_at": NOW,
        "expires_at": NOW + timedelta(hours=4),
        "packet": packet,
        **changes,
    }
    return ApprovalItem(**values)


def vote_on(item: ApprovalItem, approver: str = "s.okafor", **changes: Any) -> Vote:
    """A signed approval."""
    values: dict[str, Any] = {
        "approval_id": item.approval_id,
        "action_digest": item.action_digest,
        "packet_digest": item.packet_digest,
        "outcome": DecisionOutcome.APPROVED,
        "approver_id": approver,
        "approver_authority": frozenset({"supervisor"}),
        "decided_at": NOW,
        "expires_at": NOW + timedelta(hours=1),
        "rationale": "checked against the invoice",
        **changes,
    }
    vote = Vote(**values)
    signature, key_id = SIGNER.sign("vote", vote.signed_body())
    return replace(vote, signature=signature, key_id=key_id)


def vote_event(
    item: ApprovalItem,
    approver: str = "s.okafor",
    outcome: DecisionOutcome = DecisionOutcome.APPROVED,
) -> EventDraft:
    """The event for a vote. Like the real one, it has no subject reference."""
    return draft(
        events.VOTE_CAST,
        item.run_id,
        domain=EventDomain.HUMAN,
        actor=approver,
        action_id=item.action_id,
        payload={"approval_id": item.approval_id, "outcome": outcome.value},
        protected={"rationale": "checked against the invoice"},
    )


def receipt_for(item: ActionRecord) -> ExecutionReceipt:
    """A receipt with output."""
    begun = item if item.started_at else replace(item, started_at=NOW)
    return replace(
        begun.make_receipt(ResultClass.SUCCESS, True),
        notes=("one",),
        output={"paid": Decimal("40.10"), "at": NOW, "$set": ["looks like a tag"]},
    )


def facts_for(status: ActionStatus):
    """Build a witness for a projection, including deliberately broken store doubles."""
    from causeway.life.action import State, apply
    state = State()
    for word in {
        "proposed": ("propose",), "waiting": ("propose", "ask"),
        "denied": ("propose", "deny"), "started": ("propose", "start"),
        "stale": ("propose", "ask", "expire"),
        "unknown": ("propose", "start", "interrupt"),
        "succeeded": ("propose", "start", "pass"),
        "unverified": ("propose", "start", "unanswered"),
        "not_executed": ("propose", "start", "absent"),
    }[status]:
        state, _ = apply(state, word)
    return state


def checkpoint(store: Any, key: str, facts: dict[str, Any], event: str) -> None:
    assert store.swap_run(key, facts, was=store.load_run(key), event=draft(event, key))
