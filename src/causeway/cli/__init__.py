"""The ``causeway`` command line.

Every command ends in one of three ways, so a pipeline can tell them apart:

* 0: it ran, and what it looked at is fine;
* 1: it ran and found something, such as a lint error, a widened policy or a denial;
* 2: it could not finish. Read both the findings and the missing checks.

``--json`` prints one JSON document in place of the text. ``--app`` imports and runs the
module you name; see ``loading.py``. Commands print exact reasons, because they are for
the people who operate an app. Do not hand this command line to an agent as a tool.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from contextlib import redirect_stdout
from typing import Any, NoReturn

from .. import __version__
from ..conformance import assessment
from ..contracts.identity import AuthStrength
from ..errors import CausewayError
from ..templates import available_templates
from . import act, check, look
from .loading import HELP, CannotRun, Outcome, command_stores

__all__ = ["CommandParser", "build_parser", "main"]


KEY_HELP = (
    "with --store: a file with 32 or more random characters, the same one at every start, "
    "or repeats are not recognised. Make one with: openssl rand -hex 32"
)


OPEN_STORE = (
    "for a store of your own: a function that takes a name and opens the store of that name in "
    "a test database. The store contract is run on it, and what it writes stays there"
)


class CommandParser(argparse.ArgumentParser):
    """Only options explicitly declared repeatable may accumulate values."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.register("action", None, _Once)

    def parse_args(self, *args: Any, **kwargs: Any) -> Any:
        """Catch empty selections before any command can infer a default."""
        parsed = super().parse_args(*args, **kwargs)
        for name in ("app", "open_store", "store", "file", "key_file", "against", "only",
                     "source", "paths", "workflow", "session"):
            given = getattr(parsed, name, None)
            if given is None:
                continue
            values = given if isinstance(given, list) else [given]
            if any(isinstance(value, str) and not value.strip() for value in values):
                hint = "MODULE:NAME" if name in ("app", "open_store") else "a value"
                option = "path" if name == "paths" else "--" + name.replace("_", "-")
                if name == "file":
                    gate = getattr(parsed, "command", None) == "gate"
                    option = "--evidence" if gate else "file"
                self.error(f"{option}: blank selector: give {hint}")
        return parsed

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        exc = SystemExit(assessment.NOT_CHECKED)
        exc.add_note(message)
        raise exc


class _Once(argparse.Action):
    def __call__(
        self, parser: argparse.ArgumentParser, namespace: argparse.Namespace,
        values: Any, option_string: str | None = None,
    ) -> None:
        seen = vars(namespace).setdefault("_seen", set())
        if option_string and self.dest in seen:
            parser.error(f"{option_string}: repeated option: give it once")
        if self.dest == "removed_key":
            parser.error("--public-key: removed for signing: use evidence anchor DIR --bundle "
                         "with a new directory for both files")
        seen.add(self.dest)
        setattr(namespace, self.dest, values)


def build_parser() -> argparse.ArgumentParser:
    """Every command and its options."""
    parser = CommandParser(
        prog="causeway",
        description="Inspect, check and serve an app built on Causeway.",
        epilog="Exit codes: 0 good, 1 a finding, 2 incomplete.",
    )
    parser.add_argument("--version", action="version", version=f"causeway {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    both = CommandParser(add_help=False)
    both.add_argument("--json", action="store_true", help="print one JSON document")
    needs_app = CommandParser(add_help=False, parents=[both])
    needs_app.add_argument("--app", required=True,
                           metavar="MODULE:FACTORY", help=HELP)
    may_app = CommandParser(add_help=False, parents=[both])
    may_app.add_argument("--app", metavar="MODULE:FACTORY", help=HELP)
    profiles = available_templates()

    new = commands.add_parser("init", parents=[both], help="write a working starter app")
    new.add_argument("name", help="a Python package name, created in the current folder")
    new.add_argument("--profile", choices=profiles, default="general")
    new.set_defaults(func=act.init)

    show = commands.add_parser("capabilities", parents=[needs_app], help="list what the app can do")
    show.set_defaults(func=look.capabilities)

    draw = commands.add_parser("graph", parents=[needs_app], help="print workflows as Mermaid")
    draw.add_argument("--workflow", help="only this one")
    draw.set_defaults(func=look.graph)

    policy = commands.add_parser("policy", help="ask about policy, or compare two versions")
    questions = policy.add_subparsers(dest="question", required=True, metavar="QUESTION")
    ask = questions.add_parser(
        "simulate",
        parents=[needs_app],
        help="would this be allowed, and why? Changes nothing",
        description="Starts from the app's sample for the capability. Options replace parts of it.",
    )
    ask.add_argument("capability")
    ask.add_argument("--arguments", metavar="JSON")
    ask.add_argument("--purpose")
    ask.add_argument("--subject")
    ask.add_argument("--role", action="append", help="repeat for more; replaces the sample's roles")
    ask.add_argument("--auth",
                     choices=[level.name.lower() for level in AuthStrength])
    ask.add_argument("--attested", action="store_true", help="assume an attested workload")
    ask.add_argument("--fact", action="append", default=[], metavar="NAME=true|false")
    ask.add_argument("--all-facts", action="store_true", help="assume every other fact holds")
    ask.add_argument("--signal", action="append", default=[], metavar="NAME=NUMBER")
    ask.set_defaults(func=look.simulate)
    compare = questions.add_parser(
        "diff", parents=[both], help="exit 1 if the new pack lets more through"
    )
    compare.add_argument(
        "old", help="a file, or REF:path for a file in git; ./ before a file name with a colon"
    )
    compare.add_argument("new", help="a file, or REF:path")
    compare.set_defaults(func=check.policy_diff)

    lint = commands.add_parser(
        "lint", parents=[may_app], help="find routes around the guard and weak declarations"
    )
    lint.add_argument("paths", nargs="*", help="what to read; the folder of --app if left out")
    lint.set_defaults(func=check.lint)

    failures = commands.add_parser(
        "failures", parents=[needs_app], help="try the reported failures with stand-ins"
    )
    failures.add_argument("--only", metavar="KF-ID")
    failures.set_defaults(func=check.failures)

    attack = commands.add_parser(
        "conformance", parents=[needs_app], help="attack the app, one control at a time"
    )
    attack.add_argument("--only", action="append", metavar="CHECK", help="repeat for more")
    attack.add_argument("--open-store", metavar="MODULE:FUNCTION", help=OPEN_STORE)
    attack.set_defaults(func=check.conformance)

    outside = commands.add_parser(
        "controls", parents=[needs_app], help="show the profile's control table"
    )
    outside.add_argument(
        "--run", action="store_true", help="run every check that an enforced control names"
    )
    outside.add_argument("--open-store", metavar="MODULE:FUNCTION", help=OPEN_STORE)
    outside.set_defaults(func=check.controls)

    gate = commands.add_parser(
        "gate",
        parents=[needs_app],
        help="lint, conformance, controls, policy and evidence as one verdict",
    )
    gate.add_argument("--source", action="append", default=[], help="what to read; repeatable")
    gate.add_argument("--against", metavar="REF", help="git commit to compare policy files with")
    gate.add_argument(
        "--accept-widening", metavar="REASON", help="who agreed to a wider policy, and why"
    )
    gate.add_argument("--evidence", dest="file", metavar="FILE", help="an exported chain")
    gate.add_argument("--store", metavar="FILE", help="a SQLite store to verify instead")
    gate.add_argument("--open-store", metavar="MODULE:FUNCTION", help=OPEN_STORE)
    _anchor_options(gate)
    gate.add_argument(
        "--skip",
        action="append",
        default=[],
        choices=check.PARTS,
        help="leave a part out, and say so in the verdict",
    )
    gate.add_argument("--proof", metavar="FILE", help="write a build proof for production")
    gate.add_argument("--adapters", action="store_true",
                      help="run real handlers and providers on your test system")
    gate.add_argument("--not-here", metavar="ID=WHY", action="append", default=[],
                      help="explain why an open condition does not apply")
    gate.set_defaults(func=check.gate)

    evidence = commands.add_parser("evidence", help="take an evidence chain away, or check one")
    chain = evidence.add_subparsers(dest="question", required=True, metavar="QUESTION")
    custody = chain.add_parser("custody", parents=[needs_app],
                               help="show retention and remaining copies, sign in on stdin")
    scope = custody.add_mutually_exclusive_group(required=True)
    scope.add_argument("--run")
    scope.add_argument("--action")
    scope.add_argument("--subject-ref")
    custody.set_defaults(func=check.custody)
    export = chain.add_parser(
        "export", parents=[may_app], help="write the chain to a file an auditor can check"
    )
    export.add_argument("out", help="the file to write; it must not exist yet")
    export.add_argument("--store", metavar="FILE", help="the SQLite store to read")
    export.add_argument("--by", required=True, metavar="WHO", help="who takes the copy")
    export.add_argument("--reason", required=True, metavar="WHY", help="why; both are recorded")
    export.set_defaults(func=check.evidence_export)
    note = chain.add_parser(
        "anchor", parents=[needs_app], help="sign where the chain ends now, to keep elsewhere"
    )
    note.add_argument("out", help="the file to write; it must not exist yet")
    note.add_argument("--bundle", action="store_true",
                      help="write anchor.json and key.pem in one new directory")
    note.add_argument("--public-key", dest="removed_key", nargs="?", help=argparse.SUPPRESS)
    note.set_defaults(func=check.evidence_anchor)
    verify = chain.add_parser("verify", parents=[may_app], help="recompute a chain")
    verify.add_argument("file", nargs="?", help="an exported JSONL file")
    verify.add_argument("--store", metavar="FILE", help="a SQLite store instead")
    _anchor_options(verify)
    verify.set_defaults(func=check.evidence_verify)

    save = commands.add_parser(
        "backup", parents=[both], help="copy a SQLite store while it is in use, and check the copy"
    )
    save.add_argument("store", metavar="STORE", help="the store to copy")
    save.add_argument("out", metavar="OUT", help="the file to write; it must not exist yet")
    save.add_argument("--by", required=True, metavar="WHO", help="who makes it; the copy keeps it")
    save.set_defaults(func=act.backup)

    settle = commands.add_parser(
        "reconcile", parents=[needs_app], help="settle actions whose outcome is unknown"
    )
    settle.add_argument("action", nargs="*", help="action ids; all unknown ones if left out")
    settle.add_argument("--store", metavar="FILE", help="the SQLite store to work on")
    settle.add_argument("--key-file", metavar="FILE", help=KEY_HELP)
    settle.add_argument(
        "--recover",
        action="store_true",
        help="first close what a stopped process left open. Refused while anything else has the "
        "store open",
    )
    settle.add_argument(
        "--mark-unknown",
        action="store_true",
        help="say that the one action named is stuck, so that its system can be asked. Works "
        "while others run. Needs --by and --reason",
    )
    settle.add_argument("--by", metavar="ID", help="who decided that it is stuck")
    settle.add_argument("--reason", metavar="TEXT", help="why; kept as protected detail")
    settle.set_defaults(func=act.reconcile)

    serve = commands.add_parser(
        "serve-mcp", parents=[needs_app], help="serve the app's tools over MCP on stdin and stdout"
    )
    serve.add_argument(
        "--session", required=True, metavar="FILE", help="who the server acts for, and why"
    )
    serve.add_argument("--store", metavar="FILE", help="keep state in this SQLite file")
    serve.add_argument("--key-file", metavar="FILE", help=KEY_HELP)
    serve.set_defaults(func=act.serve_mcp)

    play = commands.add_parser(
        "demo", parents=[both], help="play a starter app through on invented data"
    )
    play.add_argument("--profile", choices=profiles, default="general")
    play.set_defaults(func=act.demo)
    return parser


def _anchor_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--anchor", metavar="FILE", help="a signed anchor kept somewhere else")
    parser.add_argument("--public-key", metavar="PEM", help="the key to check the anchor with")


def main(argv: list[str] | None = None) -> int:
    """Run one command and return its exit code."""
    words = sys.argv[1:] if argv is None else argv
    try:
        args = build_parser().parse_args(words)
    except SystemExit as exc:
        if exc.code and "--json" in words and words[0] != "serve-mcp":
            return _could_not_run(exc.__notes__[0], as_json=True)
        _say("")
        raise
    try:
        # Whatever the app prints while it loads must not end up inside the JSON.
        with redirect_stdout(sys.stderr), command_stores():
            outcome: Outcome = args.func(args)
    except (CannotRun, CausewayError) as exc:
        return _could_not_run(str(exc), as_json=args.json)
    except KeyboardInterrupt:
        return _could_not_run("interrupted", as_json=args.json)
    except (Exception, SystemExit) as exc:
        return _could_not_run(f"{type(exc).__name__}: {exc}", as_json=args.json)
    if args.json and outcome.data is not None:
        _say(json.dumps(outcome.data, indent=2) + "\n")
    elif outcome.text:
        _say(_printable(outcome.text) + "\n")
    return outcome.code


def _say(text: str) -> None:
    """Print, and mind nothing if the reader has left, as ``head`` does.

    What is left in the buffer goes nowhere, or Python would complain about it on exit.
    """
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def _could_not_run(problem: str, *, as_json: bool) -> int:
    decision = assessment.review("command", missing=[problem])
    if as_json:
        _say(json.dumps({**decision.document(), "could_not_run": problem}, indent=2) + "\n")
    print(f"causeway: could not run: {_printable(problem)}", file=sys.stderr)
    return decision.exit_code


def _printable(text: str) -> str:
    """Without control characters: text from a file must not be able to drive a terminal."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "?", text)
