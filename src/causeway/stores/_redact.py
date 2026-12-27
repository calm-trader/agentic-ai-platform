"""What is left of an action, its approval and its votes once their period has ended.

Keep the ids, times, status, capability, purpose and salted digests that prove what ran.
Keep keyed references and amounts for later decisions.
The salts go: with a salt gone, a digest cannot be used to test guesses.
"""

from __future__ import annotations

from dataclasses import replace

from ..contracts.action import ActionIntent
from ..contracts.delegation import Constraints, SignedDelegation
from ..contracts.human import ApprovalItem, EvidencePacket, Vote
from ..contracts.identity import Principal
from ..contracts.risk import Touches
from ..contracts.store import COUNTS_TOWARD_LIMITS, ActionRecord


def action(record: ActionRecord, *, action_digest: str) -> ActionRecord:
    """The blanked action. ``action_digest`` is the one taken when it was created."""
    intent = record.intent
    # Keep a payment for future returns, but never the amount quoted in a message.
    money = (Touches.MONEY in record.touches if record.touches is not None
             else bool(record.compensation or record.undo_tags or record.settled_by_person))
    payment = money and record.status in COUNTS_TOWARD_LIMITS
    return replace(
        record,
        # Built field by field. A field added later is then blank until someone
        # decides here that it may be kept.
        intent=ActionIntent(
            action_id=intent.action_id,
            run_id=intent.run_id,
            tenant=intent.tenant,
            capability=intent.capability,
            capability_version=intent.capability_version,
            arguments={},
            purpose=intent.purpose,
            principal_id=intent.principal_id,
            salt="",
            idempotency_key=intent.idempotency_key,
            amount=intent.amount if payment else None,
            currency=intent.currency if payment and intent.amount is not None else None,
        ),
        delegation=_delegation(record.delegation, intent.capability),
        signals={},
        obligations=frozenset(),
        agent_note="",
        written={},
        given_ref=None,
        pending_fields={},
        given_item=None,
        quantities=record.quantities if record.status in COUNTS_TOWARD_LIMITS else {},
        read_labels=frozenset(),
        reason_code="",
        released=None,
        clear_labels=None,
        checks_address=False,
        receipt=None
        if record.receipt is None
        else replace(
            record.receipt, output={}, output_digest=None, external_ref=None,
            notes=("landed",) if "landed" in record.receipt.notes else (),
        ),
        # A return of an unknown amount cannot prove a payment was reversed.
        amount_disposed=record.amount_disposed or (intent.amount is not None and not payment),
        redacted=True,
        action_digest=action_digest,
    )


def _delegation(signed: SignedDelegation, capability: str) -> SignedDelegation:
    """A stub that says who and when. It has no signature, so it authorises nothing."""
    body = signed.body
    return replace(
        signed,
        signature="",
        body=replace(
            body,
            principal=Principal(body.principal.id, body.principal.kind, body.principal.tenant),
            capabilities=frozenset({capability}),
            constraints=Constraints(),
            nonce="",
            parent_hash=None,
            idempotency_key=None,
            labels=frozenset(),
            subject=None,
            break_glass=None,
        ),
    )


def approval(item: ApprovalItem) -> ApprovalItem:
    """The item with an empty packet. ``packet_digest`` stays, so votes still verify."""
    return replace(
        item,
        excluded=frozenset(),
        address_changes=(),
        packet=EvidencePacket(
            title=item.packet.title,
            capability=item.packet.capability,
            risk_tier=item.packet.risk_tier,
            arguments={},
            purpose=item.packet.purpose,
            requested_by=item.packet.requested_by,
            policy_rationale="",
            salt="",
        ),
    )


def vote(cast: Vote) -> Vote:
    """The vote without its reasons. Its signature covers their digest, and still holds."""
    return replace(
        cast,
        rationale="",
        rationale_salt="",
        rationale_digest=cast.signed_body()["rationale_digest"],
    )
