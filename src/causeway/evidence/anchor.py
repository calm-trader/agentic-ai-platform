"""Anchors: a signed note of where the chain ended, kept somewhere else.

A hash chain proves its events agree with each other. It cannot prove that the last
hundred were not cut off, or that the whole chain was not rebuilt from scratch: both
results are perfectly consistent. An anchor stored outside the reach of whoever can
write the store closes that gap, up to the moment it was taken.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from .. import strict
from ..authority.signer import Signer
from ..canonical import canonical_json, utc
from ..contracts.store import ChainHead, Store
from ..errors import EvidenceChainBroken, SignatureInvalid
from ..publish import publish
from .view import snapshot

FORMAT: Final = "causeway-anchor/1"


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
    head = snapshot(store).head
    taken_at = datetime.now(UTC) if now is None else utc(now)
    signature, key_id = signer.sign("anchor", _body(head, taken_at))
    return Anchor(
        sequence=head.sequence,
        event_hash=head.event_hash,
        taken_at=taken_at,
        signature=signature,
        key_id=key_id,
        algorithm=signer.algorithm,
    )


def write_anchor(held: Anchor, path: str | Path) -> None:
    """Write ``held`` as one line of JSON. Never over an anchor that is already there.

    Keep it where nobody who can write the store can reach it.
    """
    def write(file: Path) -> None:
        _write(held, file)

    publish(Path(path), write, kind="file")


def _write(held: Anchor, path: Path) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(canonical_json({"format": FORMAT, **asdict(held)}) + "\n")


def write_bundle(held: Anchor, path: str | Path, key: bytes) -> None:
    """Make both files visible together."""
    def build(folder: Path) -> None:
        folder.mkdir(mode=0o700)
        _write(held, folder / "anchor.json")
        (folder / "key.pem").write_bytes(key)

    publish(Path(path), build, kind="directory")


def read_anchor(path: str | Path) -> Anchor:
    """Read an anchor file. It proves nothing until ``verify_anchor`` checks it."""
    source = Path(path)
    with strict.StrictObject(strict.read_json(source), source.name) as obj:
        if obj.need("format", strict.text) != FORMAT:
            raise ValueError(f"{source.name} is not a Causeway anchor")
        return Anchor(
            sequence=obj.need("sequence", strict.integer(0)),
            event_hash=obj.need("event_hash", strict.optional(strict.text)),
            taken_at=obj.need("taken_at", strict.moment),
            signature=obj.need("signature", strict.text),
            key_id=obj.need("key_id", strict.text),
            algorithm=obj.need("algorithm", strict.text),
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
    verified_head(store, strict.required(held, SignatureInvalid(
        "verify_anchor: missing anchor: give the anchor and signer"
    )), signer)


def verified_head(
    store: Store, held: Anchor | None, signer: Signer | None, *, records: bool = False,
) -> ChainHead:
    """The head actually checked, including the anchor check if requested."""
    sample = snapshot(store, records=records)
    if held is not None and signer is not None:
        check_anchor(held, signer, {e.sequence: e.event_hash for e in sample.events})
    elif held is not None or signer is not None:
        raise SignatureInvalid("checking an anchor needs both the anchor and a signer")
    return sample.head


def check_anchor(held: Anchor, signer: Signer, hashes: dict[int, str]) -> None:
    if held.algorithm != signer.algorithm or not signer.verify(
        "anchor", held.signed_body(), held.signature, held.key_id
    ):
        raise SignatureInvalid("the anchor is not authentic")
    check_contains(held.head, hashes)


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
