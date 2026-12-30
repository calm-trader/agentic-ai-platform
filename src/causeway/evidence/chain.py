"""The arithmetic of the evidence chain, shared by the store and the export reader.

Each event hashes its own contents and its predecessor's hash. The hash is also
stored beside the event when it is appended. Without that stored copy, an edit to
the *last* event would go unseen, because nothing after it disagrees yet.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from ..canonical import digest, utc
from ..contracts.evidence import EventDomain, EvidenceEvent
from ..contracts.store import ChainHead
from ..errors import EvidenceChainBroken

EMPTY = ChainHead(sequence=0, event_hash=None)
"""The head of a chain with no events. The first event has sequence 1."""


def protected_digest(payload: Mapping[str, Any], salt: str) -> str:
    """Digest of protected detail. The salt stops a short value being guessed back."""
    return digest({"salt": salt, "payload": payload})


def check_link(head: ChainHead, event: EvidenceEvent, stored_hash: str) -> ChainHead:
    """Check that ``event`` follows ``head``, and return the new head."""
    if type(event.sequence) is not int or event.sequence != head.sequence + 1:
        raise EvidenceChainBroken(
            f"expected event {head.sequence + 1}, found {event.sequence}: events are missing"
        )
    if event.prev_hash != head.event_hash:
        raise EvidenceChainBroken(f"event {event.sequence} does not chain onto its predecessor")
    if event.event_hash != stored_hash:
        raise EvidenceChainBroken(f"event {event.sequence} was changed after it was written")
    return ChainHead(sequence=event.sequence, event_hash=stored_hash)


def check_links(events: Iterable[tuple[EvidenceEvent, str]]) -> ChainHead:
    """Check a whole chain from its first event."""
    head = EMPTY
    for event, stored_hash in events:
        head = check_link(head, event, stored_hash)
    return head


def event_from_json(data: Mapping[str, Any]) -> EvidenceEvent:
    """Rebuild an event from its plain JSON form."""
    try:
        return EvidenceEvent(
            **{
                **data,
                "recorded_at": utc(datetime.fromisoformat(data["recorded_at"])),
                "domain": EventDomain(data["domain"]),
            }
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise EvidenceChainBroken("an evidence record cannot be read") from exc
