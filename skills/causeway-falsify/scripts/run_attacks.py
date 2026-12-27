"""Try to refute the app's claims: the conformance suite, then the team's own attacks.

    python run_attacks.py --app my_team.app:build --attacks tests/attacks

Each attack is a pytest function whose docstring has three lines:

    Claim: what the app promises
    Refuted if: what somebody would see if the promise is broken
    Seen failing: how the author broke the control and watched this test fail

One test in the folder starts with ``Control:`` and shows that the ordinary call works.

Exit codes: 0 every claim survived, 1 blocked, 2 not checked.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from _support import CannotCheck, Finding, conformance, finish, load_app, parser, release_id, run

from causeway.sdk.app import AppSpec

MINIMUM = 3
"""Fewer attacks than this say more about the effort than about the app."""

PARTS = ("Claim", "Refuted if", "Seen failing")

ANSWERS = ("AssertionError", "assert ", "Failed: DID NOT RAISE", "causeway.errors.")
"""How a failure starts when the app gave the wrong answer. A ``TypeError`` is the test's own
mistake: it refutes nothing, and must not look as if it did."""


@dataclass
class Attack:
    """One attack as written, and how it ended."""

    name: str
    where: str
    parts: dict[str, str]
    control: bool
    asserts: bool
    outcome: str = "not run"


def main() -> int:
    """Run both halves and say which claims are still standing."""
    options = parser("Try to refute an app's claims.")
    options.add_argument("--app", required=True, help="module:function returning the AppSpec")
    options.add_argument("--attacks", type=Path, required=True, help="folder of attack tests")
    options.add_argument(
        "--skip-conformance",
        action="store_true",
        help="only the team's attacks. The result is then never a pass.",
    )
    args = options.parse_args()

    spec = load_app(args.app)
    attacks = read(args.attacks)
    findings = [*quality(attacks)]
    execute(args.attacks, attacks)
    findings += verdicts(attacks)
    notes = [f"{a.outcome:10} {a.parts.get('Claim', a.name)}" for a in attacks if not a.control]
    if args.skip_conformance:
        findings.append(
            Finding(
                "NOT-RUN",
                "conformance",
                "the suite was skipped",
                "Run it before you claim anything.",
            )
        )
    else:
        findings += suite(spec, notes)
    data = [
        {"claim": a.parts.get("Claim", ""), "test": a.name, "outcome": a.outcome}
        for a in attacks
        if not a.control
    ]
    return finish(
        "Falsify", findings, as_json=args.json, notes=notes, data=data, release=release_id(spec)
    )


def suite(spec: AppSpec, notes: list[str]) -> Iterator[Finding]:
    """The framework's own attacks. If they cannot run, the attacks above still count."""
    try:
        results = conformance(spec)
    except CannotCheck as exc:
        yield Finding("NOT-RUN", "conformance", str(exc), "Not evidenced is not a pass.")
        return
    counts = Counter(result["status"] for result in results)
    notes.append(
        f"conformance: {counts['pass'] + counts['fail']} attacked, {counts['pass']} passed, "
        f"{counts['fail']} failed; {counts['not_applicable']} not attacked, they do not apply"
    )
    if not counts["pass"]:
        yield Finding("NOT-RUN", "conformance", "no check passed", "It tested nothing here.")
    for result in results:
        if result["status"] == "fail":
            yield Finding(
                "REFUTED",
                f"{result['check']} {result['capability'] or ''}".strip(),
                f"{result['title']}: {result['detail']}",
                "Repair the control, not the check.",
            )


def read(folder: Path) -> list[Attack]:
    """Every test function, from its source."""
    files = sorted(folder.rglob("test_*.py")) if folder.is_dir() else []
    if not files:
        raise CannotCheck(f"{folder} holds no test files")
    found = []
    for file in files:
        try:
            tree = ast.parse(file.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError) as exc:
            raise CannotCheck(f"{file} cannot be read: {exc}") from exc
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
                text = " ".join((ast.get_docstring(node) or "").split())
                found.append(
                    Attack(
                        name=node.name,
                        where=f"{file}:{node.lineno}",
                        parts=split(text),
                        control=text.startswith("Control:"),
                        asserts=any(isinstance(item, ast.Assert) for item in ast.walk(node)),
                    )
                )
    return found


def split(text: str) -> dict[str, str]:
    """The three labelled parts of a docstring."""
    pieces = re.split(rf"\b({'|'.join(PARTS)}):", text)
    return {name: body.strip() for name, body in zip(pieces[1::2], pieces[2::2], strict=False)}


def quality(attacks: list[Attack]) -> Iterator[Finding]:
    """An attack that cannot fail proves nothing, so its form is checked first."""
    real = [attack for attack in attacks if not attack.control]
    if len(real) < MINIMUM:
        yield Finding(
            "TOO-FEW",
            "attacks",
            f"{len(real)} attacks, at least {MINIMUM} are needed",
            "Take the next promise from the intake's must_never list.",
        )
    if len(real) == len(attacks):
        yield Finding(
            "NO-CONTROL",
            "attacks",
            "no test shows that the ordinary call works",
            "Add one that starts with 'Control:'. A broken app refuses everything.",
        )
    names = Counter(attack.name for attack in attacks)
    for attack in attacks:
        if names[attack.name] > 1:
            yield Finding(
                "DUPLICATE", attack.where, f"same test name: {attack.name}",
                "Give each attack its own name so its result can be matched.",
            )
        missing = [name for name in PARTS if not attack.parts.get(name)]
        if missing and not attack.control:
            yield Finding(
                "UNCLEAR",
                attack.where,
                f"{attack.name} does not say: {missing}",
                "Write the claim, what would refute it, and how you saw it fail.",
            )
        if not attack.asserts:
            yield Finding(
                "NO-ASSERT",
                attack.where,
                f"{attack.name} asserts nothing",
                "Assert on the other system: no payment, no letter, no share.",
            )


def execute(folder: Path, attacks: list[Attack]) -> None:
    """Run the tests in their own process and read the machine's report."""
    with tempfile.TemporaryDirectory() as scratch:
        report = Path(scratch) / "attacks.xml"
        ran = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                str(folder),
                "-q",
                "-p",
                "no:cacheprovider",
                f"--rootdir={folder}",
                f"--junitxml={report}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if not report.exists():
            raise CannotCheck(f"pytest did not run: {(ran.stdout + ran.stderr)[-400:]}")
        cases = list(ElementTree.parse(report).getroot().iter("testcase"))
    for attack in attacks:
        mine = [c for c in cases if str(c.get("name")).split("[")[0] == attack.name]
        bad = [
            child for case in mine for child in case if child.tag in ("failure", "error", "skipped")
        ]
        if mine and not bad:
            attack.outcome = "survived"
        elif any(
            child.tag == "failure" and str(child.get("message")).startswith(ANSWERS)
            for child in bad
        ):
            attack.outcome = "refuted"
        # Anything else proves nothing either way, so it stays "not run".


def verdicts(attacks: list[Attack]) -> Iterator[Finding]:
    """What the runs mean."""
    for attack in attacks:
        claim = attack.parts.get("Claim", attack.name)
        if attack.control and attack.outcome != "survived":
            yield Finding(
                "CONTROL-FAILED",
                attack.where,
                "the ordinary call does not work",
                "Repair this first. Until then a refusal means nothing.",
            )
        elif attack.outcome == "refuted":
            yield Finding("REFUTED", attack.where, claim, "Repair the app. Keep the attack.")
        elif attack.outcome != "survived":
            yield Finding(
                "NOT-RUN",
                attack.where,
                f"{claim} (skipped or broken)",
                "A test that did not run is not a claim that survived.",
            )


if __name__ == "__main__":
    run(main)
