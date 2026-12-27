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
from ..contracts.action import ActionIntent, resource_key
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
from ..contracts.limits import Limit, LimitCheck, LimitScope
from ..contracts.purpose import Purpose, PurposeRegistry
from ..contracts.risk import RiskTier
from ..contracts.store import (
    TOLD_BY,
    ActionRecord,
    ActionStatus,
    EventDraft,
    StartConditions,
    Store,
    recorded_undo,
)
from ..evidence import events
from ..ids import new_action_id, new_approval_id

TENANT, PERSON, CAPABILITY, RUN = "tenant-1", "clerk-1", "pay", "run-1"
SIGNER = HmacSigner()
SUBJECT = events.subject_ref(SIGNER, tenant=TENANT, subject="customer-1")
AUDITOR = Principal(
    id="auditor-1",
    kind=PrincipalKind.HUMAN,
    tenant=TENANT,
    auth_strength=AuthStrength.SINGLE_FACTOR,
)
_ISSUER = DelegationIssuer(SIGNER, purposes=PurposeRegistry([Purpose("refund", "Refund")]))


def now() -> datetime:
    """The time, in the way every record here has it."""
    return datetime.now(UTC)


def action(**changes: Any) -> ActionRecord:
    """A proposed payment with an exact amount, a list and a set in it."""
    created = now()
    values: dict[str, Any] = {
        "action_id": new_action_id(),
        "run_id": RUN,
        "tenant": TENANT,
        "capability": CAPABILITY,
        "capability_version": "1.0.0",
        "build": "test-build",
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
            authenticated_at=created,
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
        now=created,
    )
    return ActionRecord(
        intent,
        delegation,
        ActionStatus.PROPOSED,
        created,
        created,
        request_tag="request-tag",
        resource_tag=(
            SIGNER.tag("subject", resource_key(intent.resource)) if intent.resource else ""
        ),
        written={"amount": Decimal("40.10"), "to": "[ACCOUNT:synthetic]", "tags": ["a", "b"]},
    )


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


def proposal(record: ActionRecord, *, subject_ref: str = SUBJECT) -> EventDraft:
    """The event that proposes ``record``, with its arguments as protected detail."""
    return event(
        events.ACTION_PROPOSED,
        run_id=record.intent.run_id,
        tenant=record.intent.tenant,
        action_id=record.intent.action_id,
        subject_ref=subject_ref,
        payload={"capability": CAPABILITY},
        protected={"arguments": record.intent.arguments},
    )


def started(record: ActionRecord, **changes: Any) -> EventDraft:
    """The event that ``begin_action`` writes for ``record``."""
    values: dict[str, Any] = {
        "run_id": record.intent.run_id,
        "tenant": record.intent.tenant,
        "action_id": record.intent.action_id,
        "subject_ref": SUBJECT,
        "payload": {"capability": record.intent.capability, "decision_id": "decision-1"},
        **changes,
    }
    return event(events.ACTION_STARTED, **values)


def approval(record: ActionRecord, *, quorum: int = 1, **changes: Any) -> ApprovalItem:
    """A request for approval of ``record``."""
    asked = now()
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
    values: dict[str, Any] = {
        "approval_id": new_approval_id(),
        "action_id": record.intent.action_id,
        "action_digest": record.intent.digest,
        "packet_digest": packet.digest,
        "run_id": record.intent.run_id,
        "tenant": record.intent.tenant,
        "requester_id": PERSON,
        "requirement": ApprovalRequirement("payments", frozenset({"supervisor"}), quorum),
        "requested_at": asked,
        "expires_at": asked + timedelta(hours=4),
        "packet": packet,
        **changes,
    }
    return ApprovalItem(**values)


def vote(item: ApprovalItem, approver: str = "supervisor-1", **changes: Any) -> Vote:
    """An approval, signed."""
    decided = now()
    values: dict[str, Any] = {
        "approval_id": item.approval_id,
        "action_digest": item.action_digest,
        "packet_digest": item.packet_digest,
        "outcome": DecisionOutcome.APPROVED,
        "approver_id": approver,
        "approver_authority": frozenset({"supervisor"}),
        "decided_at": decided,
        "expires_at": decided + timedelta(hours=1),
        "rationale": "checked against the invoice",
        **changes,
    }
    unsigned = Vote(**values)
    signature, key_id = SIGNER.sign("vote", unsigned.signed_body())
    return replace(unsigned, signature=signature, key_id=key_id)


def vote_cast(
    item: ApprovalItem,
    approver: str = "supervisor-1",
    outcome: DecisionOutcome = DecisionOutcome.APPROVED,
) -> EventDraft:
    """The event for that vote."""
    return event(
        events.VOTE_CAST,
        run_id=item.run_id,
        tenant=item.tenant,
        domain=EventDomain.HUMAN,
        actor=approver,
        action_id=item.action_id,
        payload={"approval_id": item.approval_id, "outcome": outcome.value},
        protected={"rationale": "checked against the invoice"},
    )


def told(
    record: ActionRecord,
    was: ActionStatus,
    to: ActionStatus,
    item: ApprovalItem | None = None,
    **changes: Any,
) -> EventDraft:
    """The one event that tells this move of ``record``."""
    kind = TOLD_BY[was, to]
    payload: dict[str, Any] = {}
    if kind == events.ACTION_RECONCILED:
        payload["landed"] = (
            "part_done" if to is ActionStatus.PART_DONE else to is ActionStatus.SUCCEEDED
        )
        if to is ActionStatus.UNVERIFIED:
            payload.update(landed=True, verified=False)
    if item is not None:
        payload["approval_id"] = item.approval_id
    values: dict[str, Any] = {
        "run_id": record.intent.run_id,
        "tenant": record.intent.tenant,
        "action_id": record.intent.action_id,
        "payload": payload,
        **changes,
    }
    return event(kind, **values)


def review_opened(item: ApprovalItem) -> EventDraft:
    """The event that opens a review after the fact."""
    return event(
        events.EMERGENCY_REVIEW_OPENED,
        run_id=item.run_id,
        tenant=item.tenant,
        action_id=item.action_id,
        payload={"approval_id": item.approval_id},
    )


# -- the same, put into a store -------------------------------------------------


def cast(store: Store, item: ApprovalItem, approver: str, **changes: Any) -> Vote:
    """Vote on ``item``: yes, unless ``changes`` say otherwise."""
    given = vote(item, approver, **changes)
    store.add_vote(given, vote_cast(item, approver, given.outcome))
    return given


def proposed(store: Store, **changes: Any) -> ActionRecord:
    """A stored action that policy allowed without a person."""
    record = action(**changes)
    store.create_action(record, [proposal(record)])
    return record


def waiting(
    store: Store, *approvers: str, quorum: int = 1, **changes: Any
) -> tuple[ActionRecord, ApprovalItem]:
    """A stored action that waits for its approval, with a yes of each of ``approvers``."""
    record = proposed(store, **changes)
    item = approval(record, quorum=quorum)
    move(store, record, ActionStatus.WAITING, item=item)
    for approver in approvers:
        cast(store, item, approver)
    return record, item


def move(
    store: Store,
    record: ActionRecord,
    to: ActionStatus,
    *,
    was: ActionStatus = ActionStatus.PROPOSED,
    item: ApprovalItem | None = None,
    **changes: Any,
) -> ActionRecord:
    """Move ``record`` with its event, and with the question it is to wait for."""
    return store.move_action(
        record.intent.action_id,
        expected=was,
        to=to,
        events=[told(record, was, to, item)],
        approval=item,
        **changes,
    )


def review(store: Store, item: ApprovalItem) -> None:
    """Open a review after the fact."""
    store.save_review(item, review_opened(item))


def start(
    store: Store, record: ActionRecord, item: ApprovalItem | None = None, **changes: Any
) -> ActionRecord:
    """Begin ``record``, with ``item`` as its approval. Conditions are given by name."""
    conditions: dict[str, Any] = {
        "clock": now,
        "switches": (),
        "conflicts_with": frozenset(),
        "limits": (),
        "grant_expires_at": None,
        "facts_expire_at": None,
        "build": record.intent.build,
        "release": None,
        "waiver_ends_at": None,
        "undo_names": recorded_undo,
        "address_undos": frozenset(),
    }
    for name in conditions.keys() & changes.keys():
        conditions[name] = changes.pop(name)
    if "at" in changes:
        at = changes.pop("at")
        conditions["clock"] = lambda: at
    values: dict[str, Any] = {
        "expected": ActionStatus.PROPOSED if item is None else ActionStatus.WAITING,
        "approval_id": None if item is None else item.approval_id,
        "event": started(record),
        **changes,
    }
    return store.begin_action(
        record.intent.action_id, conditions=StartConditions(**conditions), **values
    )


def finish(store: Store, record: ActionRecord, to: ActionStatus, **changes: Any) -> None:
    """Say how a started action ended."""
    move(store, record, to, was=ActionStatus.STARTED, **changes)


def limit(
    record: ActionRecord, scope: LimitScope = LimitScope.PRINCIPAL, **ceiling: Any
) -> LimitCheck:
    """A limit over one minute that applies to ``record``."""
    window = ceiling.pop("window", timedelta(minutes=1))
    return LimitCheck(
        Limit(scope, window, **ceiling),
        tenant=record.intent.tenant,
        capability=record.intent.capability,
        key=getattr(
            record.intent, "principal_id" if scope is LimitScope.PRINCIPAL else scope.value
        ),
        amount=record.intent.amount,
        currency=record.intent.currency,
    )
