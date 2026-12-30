"""Commands that write or run something: init, backup, reconcile, serve-mcp and demo."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from ..adapters.mcp import McpServer, take_over_stdio
from ..adapters.session import load_session
from ..adapters.tools import ToolResult, dispatch, resume, tool_name
from ..canonical import to_rfc3339, utc
from ..conformance import assessment
from ..contracts.human import DecisionOutcome
from ..contracts.identity import AuthStrength, Principal, PrincipalKind
from ..contracts.store import ActionSummary, queued
from ..errors import CausewayError, EvidenceChainBroken, OutcomeUnknown
from ..evidence.view import snapshot, whole
from ..life import action as life
from ..profiles import load_profile
from ..sdk.app import NOBODY
from ..sdk.platform import Platform
from ..stores import SqliteStore
from ..templates import write_template
from .loading import CannotRun, Outcome, cli_workload, load_app


def init(args: argparse.Namespace) -> Outcome:
    """Write a small working app to start from."""
    load_profile(args.profile)  # a starter that cannot load would be a poor welcome
    written = write_template(args.profile, args.name, Path.cwd())
    lines = [f"wrote {path.relative_to(Path.cwd())}" for path in written]
    lines += ["", f"Read {args.name}/README.md, then try:", f"  pytest {args.name}"]
    lines += [f"  causeway conformance --app {args.name}.app:build"]
    data = {"files": [str(p) for p in written], "app": f"{args.name}.app:build"}
    return Outcome(assessment.PASSED, "\n".join(lines), data)


def backup(args: argparse.Namespace) -> Outcome:
    """Copy a store that may be in use. Everything is switched off in the copy."""
    try:
        head = SqliteStore.back_up(args.store, args.out, by=args.by)
    except EvidenceChainBroken as exc:
        data = {"file": args.out, "problem": str(exc)}
        return Outcome.reviewed(assessment.review("backup", [str(exc)]), f"{args.out}: {exc}", data)
    advice = "Close all waiting workers before activating the restored copy."
    text = (
        f"copied {args.store} to {args.out}: intact, {head.sequence} events\n"
        "Everything is switched off in the copy, so nothing acts on it before a person has "
        f"settled what happened since.\n{advice}"
    )
    return Outcome.reviewed(assessment.review("backup"), text, {
        "file": args.out, "events": head.sequence, "head": head.event_hash, "restore": advice,
    })


def _here(platform: Platform, item: ActionSummary) -> bool:
    return whole(platform.store).owns_run(item.run_id, platform.audience)


def _waiting(platform: Platform, selected: list[str]) -> dict[str, ActionSummary]:
    wanted = set(selected)
    return {
        item.action_id: item for item in queued(platform.store, "lookup")
        if (not wanted or item.action_id in wanted)
        and _here(platform, item)
        and (life.awaiting_lookup(item) or not life.erased(platform.store.action(item.action_id)))
    }


def reconcile(args: argparse.Namespace) -> Outcome:
    """Ask the systems behind an app whether each unknown action really happened.

    Also names the actions that started and never ended. It changes none of those, unless
    ``--mark-unknown`` picks one or ``--recover`` takes all of them after a crash.
    """
    if any(not name.strip() for name in args.action):
        raise CannotRun("reconcile: empty action id: name an action or omit the list")
    if args.mark_unknown and not (len(args.action) == 1 and args.by and args.reason):
        raise CannotRun("--mark-unknown takes one action id, --by and --reason")
    if (args.by or args.reason) and not args.mark_unknown:
        raise CannotRun("--by and --reason belong to --mark-unknown")
    if args.mark_unknown and args.recover:
        raise CannotRun("--recover marks every action, so leave out --mark-unknown")
    target = load_app(args.app)
    if target.built is None and not args.store:
        raise CannotRun("give --store, or an --app that returns its own Platform")
    platform = target.platform(args.store, args.key_file, existing=True)
    if args.recover:
        platform.guard.recover()
    if args.mark_unknown:
        platform.guard.mark_unknown(args.action[0], by=args.by, reason=args.reason)
    waiting = _waiting(platform, args.action)
    requested = dict.fromkeys(args.action) or waiting
    if args.action:
        missing = requested.keys() - waiting.keys()
        if missing:
            # A closed check can be reported by id. Never ask the verifier again.
            for row in queued(platform.store, "reports"):
                if (row.action_id in missing and _here(platform, row)
                        and life.display(platform.store.action(row.action_id), "warning")[0]):
                    missing.remove(row.action_id)
        if missing:
            raise CannotRun(
                f"these are not waiting to be reconciled: {', '.join(sorted(missing))}; "
                "one that started and is stuck needs --mark-unknown"
            )
    errors = {}
    for action_id in requested:
        if action_id not in waiting:
            continue
        try:
            platform.guard.reconcile(action_id)
        except OutcomeUnknown as exc:
            errors[action_id] = str(exc)
        except Exception as exc:
            errors[action_id] = type(exc).__name__

    # Another worker can finish too. Read the final records after all lookups.
    sampled = platform.store.head()
    found = []
    unsettled = 0
    for action_id in requested:
        record = platform.store.action(action_id)
        result, needs_review = life.display(record, "lookup", errors.get(action_id))
        unsettled += needs_review
        found.append(
            {"action_id": action_id, "capability": record.intent.capability, "result": result}
        )
    text = "\n".join(f"{i['action_id']}  {i['capability']}  {i['result']}" for i in found)
    if unsettled:
        text += f"\n{unsettled} need review: a person has to look in the other system"
    left = platform.guard.stuck()
    names = {item.action_id for item in left}
    running = [
        item
        for item in queued(platform.store, "dispatch")
        if item.action_id not in names and _here(platform, item)
    ]
    if not args.action and _waiting(platform, []).keys() - waiting.keys():
        raise CannotRun("incident: open work changed: check again")
    if platform.store.head() != sampled:
        raise CannotRun("incident: evidence changed during the report: check again")
    now = platform.clock()
    stuck, going = (_ages(items, now) for items in (left, running))
    for item in stuck:
        text += (
            f"\n{item['action_id']}  {item['capability']}  started {item['age_seconds']} s ago and "
            "never ended: it may have happened"
        )
    if stuck:
        text += (
            f"\n{len(stuck)} stuck: --mark-unknown --by ID --reason TEXT with one id lets this "
            "command ask about it. After a crash, with nothing else running, --recover takes all"
        )
    for item in going:
        text += (
            f"\n{item['action_id']}  {item['capability']}  started {item['age_seconds']} s ago and "
            "may still be running: look again later"
        )
    review = assessment.operation("reconcile", not unsettled and not stuck, "review actions")
    data = {"actions": found, "stuck": stuck, "running": going}
    return Outcome.reviewed(review, text.strip() or "nothing to reconcile", data)


def _ages(items: Sequence[ActionSummary], now: datetime) -> list[dict[str, Any]]:
    return [
        {
            "action_id": item.action_id,
            "capability": item.capability,
            "since": to_rfc3339(item.since),
            "age_seconds": max(0, int((utc(now) - utc(item.since)).total_seconds())),
        }
        for item in items
    ]


def serve_mcp(args: argparse.Namespace) -> Outcome:
    """Serve the app's tools to one agent over stdin and stdout."""
    source, sink = take_over_stdio()  # first, because loading the app runs its code
    session = load_session(args.session)
    server = McpServer(load_app(args.app).platform(args.store, args.key_file), session)
    print(f"causeway: serving, run {server.run_id}", file=sys.stderr, flush=True)
    server.serve(source, sink)
    return Outcome(assessment.PASSED, "", None)


def demo(args: argparse.Namespace) -> Outcome:
    """Play the starter app of one profile through, on invented data in memory."""
    try:
        module = importlib.import_module(f"..templates.{args.profile}.app", __package__)
        platform = Platform.build(module.build())
    except (ImportError, CausewayError) as exc:
        raise CannotRun(f"no demo for {args.profile!r}: {exc}") from exc
    read, act = platform.spec.samples[:2]
    run = platform.begin(
        principal=read.principal,
        workload=cli_workload(attested=True),  # there is no real workload to attest to
        purpose=read.purpose,
        capabilities=frozenset({read.capability, act.capability}),
        subject=NOBODY if read.subject is None else read.subject,
    )
    story: list[dict[str, Any]] = []

    def say(title: str, result: ToolResult) -> ToolResult:
        story.append({"step": title, "result": result})
        return result

    say(
        "The agent reads a record. Read clear values, copy genuine tokens exactly, "
        "and never pass on [withheld].",
        dispatch(run, tool_name(read.capability), read.arguments, "call-1"),
    )
    name = tool_name(act.capability)
    waiting = say(
        "It asks for something with consequences. A person has to agree.",
        dispatch(run, name, act.arguments, "call-2"),
    )
    if waiting["status"] == "needs_approval":
        _approve(platform, read.principal)
        say("A second person approved it, so it runs.", resume(run, waiting["action_id"]))
    say(
        "The agent sends the same call again. It does not happen twice.",
        dispatch(run, name, act.arguments, "call-2"),
    )
    say(
        "It asks for a tool it was never given.",
        dispatch(run, "run_shell_command", {"command": "anything"}, "call-3"),
    )
    head = snapshot(platform.store).head
    observed = [item["result"]["status"] for item in story[-3:]]
    review = assessment.operation("demo", observed == ["done", "done", "refused"],
                                  "the demo did not finish as expected")
    lines = []
    for number, item in enumerate(story, 1):
        lines += [f"{number}. {item['step']}", f"   {json.dumps(item['result'])}"]
    lines += ["", f"The evidence chain is intact: {head.sequence} events."]
    data = {"story": story, "events": head.sequence}
    return Outcome.reviewed(review, "\n".join(lines), data)


def _approve(platform: Platform, colleague: Principal) -> None:
    """Two invented people with the right authority, in case one is not enough."""
    (waiting,) = platform.approvals.pending(reader=colleague)
    for number in range(waiting.quorum):
        reviewer = Principal(
            id=f"demo-approver-{number + 1}",
            kind=PrincipalKind.HUMAN,
            tenant=waiting.tenant,
            roles=waiting.authority,
            auth_strength=AuthStrength.STEP_UP,
            authenticated_at=platform.clock(),
        )
        item = platform.approvals.look(
            waiting.approval_id, reader=reviewer, reason="to decide it"
        )
        platform.approvals.vote(
            approval_id=item.approval_id,
            approver=reviewer,
            outcome=DecisionOutcome.APPROVED,
            packet_digest=item.packet_digest,
            now=platform.clock(),
        )
