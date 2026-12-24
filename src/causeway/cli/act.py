"""Commands that write or run something: init, reconcile, serve-mcp and demo."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path
from typing import Any

from ..adapters.mcp import McpServer, take_over_stdio
from ..adapters.session import load_session
from ..adapters.tools import ToolResult, dispatch, resume, tool_name
from ..contracts.human import DecisionOutcome
from ..contracts.identity import AuthStrength, Principal, PrincipalKind
from ..contracts.store import ActionStatus
from ..errors import CausewayError, NotExecuted, OutcomeUnknown
from ..profiles import load_profile
from ..sdk.platform import Platform
from ..templates import write_template
from .loading import CannotRun, Outcome, cli_workload, load_app
from .reading import StoreToCheck


def init(args: argparse.Namespace) -> Outcome:
    """Write a small working app to start from."""
    load_profile(args.profile)  # a starter that cannot load would be a poor welcome
    written = write_template(args.profile, args.name, Path.cwd())
    lines = [f"wrote {path.relative_to(Path.cwd())}" for path in written]
    lines += ["", f"Read {args.name}/README.md, then try:", f"  pytest {args.name}"]
    lines += [f"  causeway conformance --app {args.name}.app:build"]
    data = {"files": [str(p) for p in written], "app": f"{args.name}.app:build"}
    return Outcome(0, "\n".join(lines), data)


def reconcile(args: argparse.Namespace) -> Outcome:
    """Ask the systems behind an app whether each unknown action really happened."""
    target = load_app(args.app)
    if target.built is None:
        if not args.store:
            raise CannotRun("give --store, or an --app that returns its own Platform")
        StoreToCheck(Path(args.store)).close()  # a wrong path must not become a new store
    platform = target.platform(args.store, args.key_file)
    if args.recover:
        platform.guard.recover()
    open_states = (ActionStatus.UNKNOWN, ActionStatus.UNVERIFIED)
    waiting = {r.intent.action_id: r for s in open_states for r in platform.store.actions(status=s)}
    if args.action:
        missing = sorted(set(args.action) - waiting.keys())
        if missing:
            raise CannotRun(f"these are not waiting to be reconciled: {', '.join(missing)}")
        waiting = {name: waiting[name] for name in args.action}
    found = []
    for action_id, record in waiting.items():
        try:
            platform.guard.reconcile(action_id)
            result = "happened"
        except NotExecuted:
            result = "did not happen"
        except OutcomeUnknown:
            result = "still unknown"
        except Exception as exc:  # their system failed, so the question stays open
            result = f"still unknown ({type(exc).__name__})"
        found.append(
            {"action_id": action_id, "capability": record.intent.capability, "result": result}
        )
    unsettled = [item for item in found if item["result"].startswith("still")]
    text = "\n".join(f"{i['action_id']}  {i['capability']}  {i['result']}" for i in found)
    if unsettled:
        text += f"\n{len(unsettled)} still unknown: a person has to look in the other system"
    data = {"ok": not unsettled, "actions": found}
    return Outcome(1 if unsettled else 0, text or "nothing to reconcile", data)


def serve_mcp(args: argparse.Namespace) -> Outcome:
    """Serve the app's tools to one agent over stdin and stdout."""
    source, sink = take_over_stdio()  # first, because loading the app runs its code
    session = load_session(args.session)
    server = McpServer(load_app(args.app).platform(args.store, args.key_file), session)
    print(f"causeway: serving, run {server.run_id}", file=sys.stderr, flush=True)
    server.serve(source, sink)
    return Outcome(0, "", None)


def demo(args: argparse.Namespace) -> Outcome:
    """Play the starter app of one profile through, on invented data in memory."""
    try:
        module = importlib.import_module(f"..templates.{args.profile}.app", __package__)
        platform = Platform.build(module.build())
    except (ImportError, CausewayError) as exc:
        raise CannotRun(f"no demo for {args.profile!r}: {exc}") from exc
    read, act = platform.spec.samples
    run = platform.begin(
        principal=read.principal,
        workload=cli_workload(attested=True),  # there is no real workload to attest to
        purpose=read.purpose,
        subject=read.subject,
    )
    story: list[dict[str, Any]] = []

    def say(title: str, result: ToolResult) -> ToolResult:
        story.append({"step": title, "result": result})
        return result

    say(
        "The agent reads a record. Protected values arrive as tokens.",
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
    refused = say(
        "It asks for a tool it was never given.",
        dispatch(run, "run_shell_command", {"command": "anything"}, "call-3"),
    )
    platform.store.verify()
    head = platform.store.head()
    ok = [item["result"]["status"] for item in story[-3:]] == ["done", "done", "refused"]
    lines = []
    for number, item in enumerate(story, 1):
        lines += [f"{number}. {item['step']}", f"   {json.dumps(item['result'])}"]
    lines += ["", f"The evidence chain is intact: {head.sequence} events."]
    data = {"ok": ok and refused["status"] == "refused", "story": story, "events": head.sequence}
    return Outcome(0 if ok else 1, "\n".join(lines), data)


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
