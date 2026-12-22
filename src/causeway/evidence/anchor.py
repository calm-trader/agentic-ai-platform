"""Anchors: a signed note of where the chain ended, kept somewhere else.

A hash chain proves its events agree with each other. It cannot prove that the last
hundred were not cut off, or that the whole chain was not rebuilt from scratch: both
results are perfectly consistent. An anchor stored outside the reach of whoever can
write the store closes that gap, up to the moment it was taken.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ..authority.signer import Signer
from ..contracts.store import ChainHead, Store
from ..errors import EvidenceChainBroken, SignatureInvalid


@dataclass(frozen=True, slots=True)
class Anchor:
    """A signed chain head."""

    sequence: int
    event_hash: str | None
    taken_at: datetime
    signature: str
    key_id: str
    algorithm: str

    @property
    def head(self) -> ChainHead:
        """The position this anchor fixes."""
        return ChainHead(sequence=self.sequence, event_hash=self.event_hash)

    def signed_body(self) -> dict[str, Any]:
        """The part the signature covers."""
        return _body(self.head, self.taken_at)


def _body(head: ChainHead, taken_at: datetime) -> dict[str, Any]:
    return {"sequence": head.sequence, "event_hash": head.event_hash, "taken_at": taken_at}


def anchor(store: Store, signer: Signer, *, now: datetime | None = None) -> Anchor:
    """Sign the current head. Refuses a chain that is already broken."""
    # Head first: an event added in between is then simply not covered.
    head = store.head()
    store.verify()
    taken_at = now or datetime.now(UTC)
    signature, key_id = signer.sign("anchor", _body(head, taken_at))
    return Anchor(
        sequence=head.sequence,
        event_hash=head.event_hash,
        taken_at=taken_at,
        signature=signature,
        key_id=key_id,
        algorithm=signer.algorithm,
    )


def verify_anchor(store: Store, held: Anchor, signer: Signer) -> None:
    """Check that the store still contains the history ``held`` was taken from.

    Detects truncation below the anchor, and any rewrite of the events before it,
    including one that recomputed every hash.

    It cannot detect:

    * anything after the anchor. Events added later and then cut off leave no trace,
      so how often you take an anchor is how much you can lose;
    * a change by someone who holds the signing key, or who can also replace the
      anchor. With ``HmacSigner`` every verifier holds that key;
    * an event that was false, or never written, in the first place;
    * a change to the action, approval or run tables, which are not in the chain.
    """
    if held.algorithm != signer.algorithm or not signer.verify(
        "anchor", held.signed_body(), held.signature, held.key_id
    ):
        raise SignatureInvalid("the anchor is not authentic")
    store.verify()
    check_contains(held.head, {e.sequence: e.event_hash for e in store.events()})


def check_contains(head: ChainHead, hashes: dict[int, str]) -> None:
    """Whether a verified chain, given as its hashes, passes through ``head``."""
    if head.sequence == 0:
        return
    if head.sequence not in hashes:
        raise EvidenceChainBroken(
            f"the chain ends before event {head.sequence}, which an anchor proves existed"
        )
    if hashes[head.sequence] != head.event_hash:
        raise EvidenceChainBroken(f"history up to event {head.sequence} was rewritten")
