"""Rebuild what happened from evidence, starting from one action or one run.

    python replay.py --store evidence.db --action act_123
    python replay.py --platform my_team.app:live --run run_123 \\
        --protected --reader j.doe --tenant acme --reason "Incident 42: wrong recipient"

Reads open events only, unless ``--protected`` is given with a reader, the tenant they belong
to and a reason. Detail of another tenant stays closed. Each protected read is written into
the same ledger, so read the live store, not a copy.
``--reconcile`` asks the downstream system about an unknown action and settles it. It needs
``--platform``, because only the team's own wiring can ask.

Exit codes: 0 the story is complete, 1 something is unknown or broken, 2 not checked.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

from _support import CannotCheck, Finding, finish, load, parser, run

from causeway.contracts.evidence import EvidenceEvent
from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind
from causeway.contracts.store import Store
from causeway.errors import CausewayError, EvidenceChainBroken, NotExecuted, OutcomeUnknown
from causeway.evidence import events as names
from causeway.evidence.replay import RunReconstruction, history_for, reconstruct
from causeway.sdk.platform import Platform
from causeway.stores import SqliteStore


def main() -> int:
    """Check the chain, tell the story, list what nobody knows."""
    options = parser("Rebuild an incident from evidence.")
    source = options.add_mutually_exclusive_group(required=True)
    source.add_argument("--store", type=Path, help="path of a SqliteStore file")
    source.add_argument("--platform", help="module:function returning the team's Platform")
    start = options.add_mutually_exclusive_group(required=True)
    start.add_argument("--action")
    start.add_argument("--run")
    options.add_argument("--protected", action="store_true", help="read restricted detail")
    options.add_argument("--reader", default="", help="who reads it")
    options.add_argument("--tenant", default="", help="the tenant the reader belongs to")
    options.add_argument("--reason", default="", help="why, for the record")
    options.add_argument("--reconcile", action="store_true", help="settle the unknown actions")
    args = options.parse_args()
    if args.protected and not all(v.strip() for v in (args.reader, args.tenant, args.reason)):
        raise CannotCheck("--protected needs --reader, --tenant and --reason. Nothing was read.")
    if args.reconcile and not args.platform:
        raise CannotCheck("--reconcile needs --platform. Nothing was changed.")

    platform = load(args.platform) if args.platform else None
    if platform is not None and not isinstance(platform, Platform):
        raise CannotCheck(f"{args.platform} did not return a Platform")
    if platform is not None:
        return told(args, platform, platform.store)
    with closing(opened(args.store)) as store:
        return told(args, None, store)


def told(args: argparse.Namespace, platform: Platform | None, store: Store) -> int:
    """What happened, from one store."""
    broken = damage(store)
    everything = store.events()
    run_id = args.run or run_of(everything, args.action)
    mine = [event for event in everything if event.run_id == run_id]
    if not mine:
        raise CannotCheck(f"there is no evidence for run {run_id!r}")

    findings: list[Finding] = []
    if broken:
        findings.append(
            Finding(
                "CHAIN-BROKEN",
                "evidence",
                broken,
                "Stop. Copy the file for forensics. Compare with the last anchor kept elsewhere.",
            )
        )
    if args.reconcile and platform is not None and not broken:
        findings += settled(platform, reconstruct(store, run_id), args.action)
        mine = [event for event in store.events() if event.run_id == run_id]
    chosen = [e for e in mine if args.action in (None, e.action_id) or e.action_id is None]
    notes = [f"run {run_id}, {len(mine)} events", "", "What happened"]
    notes += [line(event) for event in chosen]
    if not broken:
        findings += unknowns(reconstruct(store, run_id), chosen, args.action)
        notes += ["", "Who saw or received data about the same person", *seen(store, chosen)]
    notes += ["", "To stop it, narrowest first (a person decides and runs this)", *switches(chosen)]
    if args.protected:
        # Only what the question is about. Reading more would be a disclosure of its own.
        about = [e for e in chosen if args.action in (None, e.action_id)]
        notes += ["", f"Protected detail, read by {args.reader}", *protected(store, about, args)]
    notes += ["", "Not visible here: access outside the guard, and events nobody wrote."]
    return finish("Incident replay", findings, as_json=args.json, notes=notes)


def opened(path: Path) -> SqliteStore:
    """An existing store. Opening a wrong path or an empty file would create an empty one."""
    if not path.is_file() or path.stat().st_size == 0:
        raise CannotCheck(f"there is no store at {path}")
    return SqliteStore(path)


def damage(store: Store) -> str:
    """What is wrong with the chain, or an empty string."""
    try:
        store.verify()
    except EvidenceChainBroken as exc:
        return str(exc)
    return ""


def run_of(everything: tuple[EvidenceEvent, ...], action_id: str) -> str:
    """The run an action belongs to, from open events. The stored action is protected."""
    for event in everything:
        if event.action_id == action_id:
            return event.run_id
    raise CannotCheck(f"there is no evidence for action {action_id!r}")


def line(event: EvidenceEvent) -> str:
    """One event as one line."""
    facts = " ".join(f"{key}={value}" for key, value in sorted(event.payload.items()))
    action = f" [{event.action_id}]" if event.action_id else ""
    return f"  {event.sequence:4} {event.recorded_at:%Y-%m-%d %H:%M:%S} {event.actor}: " + (
        f"{event.event_type}{action} {facts}".rstrip()
    )


def unknowns(
    run_: RunReconstruction, chosen: list[EvidenceEvent], action: str | None
) -> Iterator[Finding]:
    """What cannot be said from this evidence."""
    for action_id in run_.to_reconcile:
        if action in (None, action_id):
            yield Finding(
                "OUTCOME-UNKNOWN",
                action_id,
                "it started, and nobody confirmed whether it landed",
                "Do not retry it. Ask the downstream system, then run --reconcile.",
            )
    voted = {e.payload.get("approval_id") for e in chosen if e.event_type == names.VOTE_CAST}
    for event in chosen:
        if event.event_type == names.EMERGENCY_REVIEW_OPENED and (
            event.payload.get("approval_id") not in voted
        ):
            yield Finding(
                "REVIEW-OPEN",
                str(event.action_id),
                "an emergency was used and nobody reviewed it",
                "Someone other than the requester reviews it now.",
            )


def seen(store: Store, chosen: list[EvidenceEvent]) -> list[str]:
    """Everyone who saw the data of the people in these events, in any run."""
    people = sorted({event.subject_ref for event in chosen if event.subject_ref})
    lines = []
    for number, person in enumerate(people, start=1):
        for entry in history_for(store, person):
            lines.append(
                f"  person {number}: {entry.at:%Y-%m-%d %H:%M:%S} {entry.on_behalf_of} "
                f"{entry.kind} {entry.capability or entry.event_type} [{entry.run_id}]"
            )
    return lines or ["  no event names a person"]


def switches(chosen: list[EvidenceEvent]) -> list[str]:
    """The call that would stop each capability involved. Printed, never run."""
    used = sorted({str(e.payload["capability"]) for e in chosen if "capability" in e.payload})
    return [
        f'  store.set_switch("capability:{name}", off=True, by="<your id>", reason="<incident>")'
        for name in used
    ] or ["  no capability was used"]


def protected(store: Store, chosen: list[EvidenceEvent], args: Any) -> list[str]:
    """Restricted detail of these events. Every read is recorded by the store."""
    lines = []
    # Whoever runs this signed in to the machine that holds the store. No more is known.
    reader = Principal(
        id=args.reader,
        kind=PrincipalKind.HUMAN,
        tenant=args.tenant,
        auth_strength=AuthStrength.SINGLE_FACTOR,
    )
    for event in chosen:
        if event.protected_ref is None or event.event_type == names.PROTECTED_READ:
            continue
        try:
            detail = store.protected(event.protected_ref, reader=reader, reason=args.reason)
            lines.append(f"  {event.sequence:4} {event.event_type}: {dict(detail)}")
        except CausewayError as exc:
            lines.append(f"  {event.sequence:4} {event.event_type}: not available, {exc}")
    return lines


def settled(platform: Platform, run_: RunReconstruction, action: str | None) -> Iterator[Finding]:
    """Ask the downstream system about each unknown action, once."""
    for action_id in run_.to_reconcile:
        if action not in (None, action_id):
            continue
        try:
            receipt = platform.guard.reconcile(action_id)
            answer = "it did land"
            if receipt.items is not None:
                answer = f"{receipt.items_done} of {receipt.items} landed"
        except NotExecuted:
            answer = "it did not land"
            tags = platform.store.action(action_id).item_tags
            if tags:
                answer = f"0 of {len(tags)} landed"
        except OutcomeUnknown:
            answer = "the other system cannot tell"
        yield Finding("RECONCILED", action_id, answer, "Tell the people affected.", blocks=False)


if __name__ == "__main__":
    run(main)
