"""What is left of an action, its approval and its votes once their period has ended.

The aim is to keep what proves *that* something happened, and nothing about *whom* or
*what* it concerned. So ids, times, status, capability, purpose and salted digests stay.
The salts go: with a salt gone, a digest cannot be used to test guesses.
"""

from __future__ import annotations

from dataclasses import replace

from ..contracts.action import ActionIntent
from ..contracts.delegation import Constraints, SignedDelegation
from ..contracts.human import ApprovalItem, EvidencePacket, Vote
from ..contracts.identity import Principal
from ..contracts.store import ActionRecord


def action(record: ActionRecord, *, action_digest: str) -> ActionRecord:
    """The blanked action. ``action_digest`` is the one taken when it was created."""
    intent = record.intent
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
        ),
        delegation=_delegation(record.delegation, intent.capability),
        signals={},
        obligations=frozenset(),
        agent_note="",
        request_tag="",
        written={},
        read_labels=frozenset(),
        reason_code="",
        released=None,
        clear_labels=None,
        receipt=None
        if record.receipt is None
        else replace(record.receipt, output={}, output_digest=None, external_ref=None, notes=()),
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
