"""Rebuild what happened from evidence, starting from one action or one run.

    python replay.py --store evidence.db --action act_123
    python replay.py --platform my_team.app:live --run run_123 \\
        --protected --reader j.doe --tenant acme --reason "Incident 42: wrong recipient"

Reads open events and checks pending review ids. Use ``--protected`` with a reader, their tenant
and a reason to read restricted detail. Detail of another tenant stays closed. The live store
records each protected read.
``--reconcile`` asks the downstream system about an unknown action and settles it. It needs
``--platform``, because only the team's own wiring can ask.

Exit codes: 0 the story is complete, 1 something is unknown or broken, 2 not checked.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterator
from contextlib import closing, nullcontext, redirect_stdout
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
    if any(value is not None and not value.strip() for value in (args.action, args.run)):
        raise CannotCheck("incident: empty id: give a nonblank run or action id")
    if args.protected and not all(v.strip() for v in (args.reader, args.tenant, args.reason)):
        raise CannotCheck("--protected needs --reader, --tenant and --reason. Nothing was read.")
    if args.reconcile and not args.platform:
        raise CannotCheck("--reconcile needs --platform. Nothing was changed.")

    platform = load(args.platform) if args.platform is not None else None
    if platform is not None and not isinstance(platform, Platform):
        raise CannotCheck(f"{args.platform} did not return a Platform")
    if platform is not None:
        return told(args, platform, platform.store)
    return told(args, None, None)


def told(
    args: argparse.Namespace, platform: Platform | None, store: Store | None,
) -> int:
    """A file reader can still report a changed file when it closes."""
    with redirect_stdout(sys.stderr):
        close = store is None
        if store is None:
            store = opened(args.store, writable=args.protected)
        with closing(store) if close else nullcontext(store):
            findings, notes = story(args, platform, store)
    return finish("Incident replay", findings, as_json=args.json, notes=notes)


def story(
    args: argparse.Namespace, platform: Platform | None, store: Store,
) -> tuple[list[Finding], list[str]]:
    """What happened, from one store."""
    head = store.head()
    broken = damage(store)
    everything = store.events()
    run_id = args.run if args.run is not None else run_of(everything, args.action)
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
        run_ = reconstruct(store, run_id)
        unchanged(store, head)
        findings += settled(platform, run_, args.action)
        head = store.head()
        mine = [event for event in store.events() if event.run_id == run_id]
    chosen = [e for e in mine if args.action in (None, e.action_id) or e.action_id is None]
    notes = [f"run {run_id}, {len(mine)} events", "", "What happened"]
    notes += [line(event) for event in chosen]
    if not broken:
        findings += unknowns(reconstruct(store, run_id), chosen, args.action, store)
        notes += ["", "Who saw or received data about the same person", *seen(store, chosen)]
    notes += ["", "To stop it, narrowest first (a person decides and runs this)", *switches(chosen)]
    unchanged(store, head)
    if args.protected:
        # Only what the question is about. Reading more would be a disclosure of its own.
        about = [e for e in chosen if args.action in (None, e.action_id)]
        notes += ["", f"Protected detail, read by {args.reader}", *protected(store, about, args)]
    notes += ["", "Not visible here: access outside the guard, and events nobody wrote."]
    return findings, notes


def unchanged(store: Store, head: object) -> None:
    """Use a stable chain until the store can give us a snapshot."""
    if store.head() != head:
        raise CannotCheck("incident: evidence changed during replay: run the check again")


def opened(path: Path, *, writable: bool = False) -> Store:
    """Only a protected read needs to record access."""
    return SqliteStore.open_existing(path, writable=writable)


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
    run_: RunReconstruction, chosen: list[EvidenceEvent], action: str | None, store: Store,
) -> Iterator[Finding]:
    """What cannot be said from this evidence."""
    for key, item in run_.actions.items():
        if action in (None, key) and "delivery" in item:
            yield Finding("UNVERIFIED", key, item["delivery"], "Do not send again.", blocks=False)
    unresolved = set(run_.to_reconcile)
    unresolved.update(key for key, item in run_.actions.items()
                      if item.get("verified") is False and item.get("settled_by_person"))
    for action_id in sorted(unresolved):
        if action not in (None, action_id):
            continue
        item = run_.actions[action_id]
        if item.get("landed") is True:
            state = "failed" if item.get("verified") is False else "pending"
            yield Finding("UNVERIFIED", action_id, f"landed, verification {state}",
                          "Check the delivery against the record. Do not send again.")
        else:
            yield Finding(
                "OUTCOME-UNKNOWN",
                action_id,
                "it started, and nobody confirmed whether it landed",
                "Do not retry it. Ask the downstream system, then run --reconcile.",
            )
    for call in run_.open_model_calls:
        if action is None or any(
            event.action_id == action and event.payload.get("call_id") == call for event in chosen
        ):
            yield Finding("MODEL-OPEN", call, "the model never answered", "Check the call record.")
    started = {e.action_id for e in chosen if e.event_type == names.ACTION_STARTED}
    reviews = [e for e in chosen if e.event_type == names.EMERGENCY_REVIEW_OPENED
               and e.action_id in started]
    if not reviews:
        return
    pending = {item.approval_id for item in store.approvals() if item.after_the_fact}
    for event in reviews:
        if event.payload["approval_id"] in pending:
            yield Finding(
                "REVIEW-OPEN",
                str(event.action_id),
                "an emergency was used and its review is still open",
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
                + (f" {entry.delivery}" if entry.delivery else "")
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
            if receipt.verified is False:
                continue  # The final reconstruction reports failed verification.
            answer = "it did land"
        except NotExecuted:
            answer = "it did not land"
        except OutcomeUnknown:
            continue  # The final reconstruction reports what still needs checking.
        yield Finding("RECONCILED", action_id, answer, "Tell the people affected.", blocks=False)


if __name__ == "__main__":
    run(main)
