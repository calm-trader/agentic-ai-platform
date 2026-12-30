"""The ledger as a file: one JSON object per line, checkable without a store.

This is an export, not a place to write to. 0.1 used such a file as its ledger, and a
restart broke the chain. Only open events are exported; protected detail stays in the
store, reachable by its reference.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

from ..authority.signer import Signer
from ..canonical import canonical_json
from ..contracts.evidence import EventDomain, EvidenceEvent
from ..contracts.store import ChainHead, EventDraft, Store
from ..errors import ConfigurationError, ContractViolation, EvidenceChainBroken, SignatureInvalid
from ..publish import publish
from ..strict import parse_json
from . import events as names
from .anchor import Anchor, check_anchor
from .chain import EMPTY, check_link, event_from_json
from .view import snapshot, whole

FORMAT: Final = "causeway-evidence/1"
_HEADER: Final = {"format", "events", "head"}


def export_jsonl(
    store: Store, path: str | Path, *, reader: str = "", reason: str = ""
) -> ChainHead:
    """Write the whole chain to ``path``, readable by its owner only.

    Always the whole chain: a file with one run's events could not be checked,
    because its links would point at events that are not in it. On drives without
    hard links an interruption can leave a prefix. Check it with verify_jsonl.

    With a named reader the file includes the request. The store records the
    result only after publication. Check the destination before retrying an
    unanswered request, since the process may have stopped between those steps.
    """
    store = whole(store)
    if (reader or reason) and (not reader.strip() or not reason.strip()):
        raise ContractViolation("recording an export needs both a reader and a reason")
    request = None
    if reader:
        request = store.append(
            EventDraft(
                domain=EventDomain.HUMAN, event_type=names.EXPORT_REQUESTED,
                run_id=names.PLATFORM, tenant=names.PLATFORM, actor=reader,
                payload={"format": FORMAT, "include_protected": False},
                protected={"reason": reason},
            )
        )
    sample = snapshot(store)
    head, target = sample.head, Path(path)

    def write(file: Path) -> None:
        with file.open("w", encoding="utf-8", newline="\n") as handle:
            os.fchmod(handle.fileno(), 0o600)
            header = {"format": FORMAT, "events": head.sequence, "head": head.event_hash}
            handle.write(canonical_json(header) + "\n")
            for event in sample.events:
                handle.write(_line(event, event.event_hash) + "\n")

    publish(target, write, kind="file")
    if request is not None:
        store.append(
            EventDraft(
                domain=EventDomain.HUMAN, event_type=names.EVIDENCE_EXPORTED,
                run_id=names.PLATFORM, tenant=names.PLATFORM, actor=reader,
                payload=dict(request.payload, request_sequence=request.sequence,
                             event_count=head.sequence, head=head.event_hash),
            )
        )
    return head


def verify_jsonl(
    path: str | Path, *, held: Anchor | None = None, signer: Signer | None = None
) -> ChainHead:
    """Recompute an exported chain and return its head.

    On its own this shows that the file is consistent. Anyone can build a consistent
    file, so give ``held`` and ``signer`` to show it is the chain you anchored.
    """
    if (held is None) != (signer is None):
        raise SignatureInvalid("checking an anchor needs both the anchor and a signer")
    with Path(path).open(encoding="utf-8", newline="\n") as handle:
        lines = _records(handle)
        header, first = next(lines, (None, ""))
        if not isinstance(header, dict) or header.get("format") != FORMAT:
            raise EvidenceChainBroken("this is not a Causeway evidence export")
        # A claim nobody vouches for must not travel in a file that "verifies". The text
        # is compared too, for the same reason as below.
        if header.keys() != _HEADER or canonical_json(header) != first:
            raise EvidenceChainBroken("the first line says more than an export says")
        if type(header.get("events")) is not int:
            raise EvidenceChainBroken("events: invalid count: use a nonnegative integer")
        head = EMPTY
        hashes: dict[int, str] = {}
        for record, raw in lines:
            if not isinstance(record, dict) or record.keys() != {"event", "event_hash"}:
                raise EvidenceChainBroken("an evidence record cannot be read")
            event = event_from_json(record["event"])
            # Compare the text too. JSON readers keep the last of two equal keys, so a
            # line could show a person one value and this check another.
            if _line(event, record["event_hash"]) != raw:
                raise EvidenceChainBroken(f"the record of event {event.sequence} was changed")
            head = check_link(head, event, record["event_hash"])
            hashes[event.sequence] = event.event_hash
    if (header.get("events"), header.get("head")) != (head.sequence, head.event_hash):
        raise EvidenceChainBroken("the file is incomplete: its end is not where it says")
    if held is not None and signer is not None:
        check_anchor(held, signer, hashes)
    return head


def _line(event: EvidenceEvent, event_hash: str) -> str:
    fields = {f.name: getattr(event, f.name) for f in dataclasses.fields(event)}
    return canonical_json({"event": fields, "event_hash": event_hash})


def _records(lines: Iterator[str]) -> Iterator[tuple[Any, str]]:
    try:
        for line in lines:
            raw = line.removesuffix("\n")
            yield parse_json(raw, "evidence", number=float), raw
    except (ConfigurationError, ValueError) as exc:
        raise EvidenceChainBroken("the file is not valid JSON lines") from exc
