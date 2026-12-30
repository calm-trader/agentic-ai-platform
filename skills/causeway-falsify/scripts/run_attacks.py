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
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from _support import (
    MINIMUM_ATTACKS,
    CannotCheck,
    Finding,
    checked,
    conformance,
    finish,
    load_app,
    parser,
    release_id,
    run,
)

from causeway.conformance import assessment
from causeway.sdk.app import AppSpec

PARTS = ("Claim", "Refuted if", "Seen failing")


@dataclass
class Attack:
    """One attack as written, and how it ended."""

    name: str
    node: str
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
    if not any(item.code == "DUPLICATE" for item in findings):
        try:
            answers = checked(Path.cwd(), [a.node for a in attacks], attacks=args.attacks)
        except CannotCheck as exc:
            findings.append(Finding(
                "NOT-RUN", "attacks", str(exc), "Run the full test suite.", incomplete=True,
            ))
        else:
            for attack in attacks:
                answer = answers[attack.node]
                attack.outcome = {True: "refuted", False: "survived", None: "not run"}[answer]
            findings += verdicts(attacks)
    notes = [f"{a.outcome:10} {a.parts.get('Claim', a.name)}" for a in attacks if not a.control]
    if args.skip_conformance:
        findings.append(
            Finding(
                "NOT-RUN",
                "conformance",
                "the suite was skipped",
                "Run it before you claim anything.", incomplete=True,
            )
        )
    else:
        findings += suite(spec, notes)
    data = [
        {"claim": a.parts.get("Claim", ""), "test": a.name,
         "outcome": a.outcome, "control": a.control}
        for a in attacks
    ]
    return finish(
        "Falsify", findings, as_json=args.json, notes=notes, data=data, release=release_id(spec)
    )


def suite(spec: AppSpec, notes: list[str]) -> Iterator[Finding]:
    """The framework's own attacks. If they cannot run, the attacks above still count."""
    try:
        results = conformance(spec)
    except CannotCheck as exc:
        yield Finding(
            "NOT-RUN", "conformance", str(exc), "Supply the missing evidence.", incomplete=True,
        )
        return
    counts = assessment.counts(assessment.check_states(results).values())
    notes.append(f"conformance: {assessment.tried(counts)} attacked, {counts['pass']} passed, "
                 f"{counts['fail']} failed; {counts['not_applicable']} do not apply")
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
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
                "test_"
            ):
                owner = next((c.name + "::" for c in ast.walk(tree)
                              if isinstance(c, ast.ClassDef) and node in c.body), "")
                text = " ".join((ast.get_docstring(node) or "").split())
                found.append(
                    Attack(
                        name=node.name,
                        node=f"{file.relative_to(folder).as_posix()}::{owner}{node.name}",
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
    if len(real) < MINIMUM_ATTACKS:
        yield Finding(
            "TOO-FEW",
            "attacks",
            f"{len(real)} attacks, at least {MINIMUM_ATTACKS} are needed",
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


def verdicts(attacks: list[Attack]) -> Iterator[Finding]:
    """What the runs mean."""
    for attack in attacks:
        claim = attack.parts.get("Claim", attack.name)
        if attack.outcome == "not run":
            yield Finding(
                "NOT-RUN", attack.where, f"{claim} (skipped or broken)",
                "Check the fixture and run the complete test.", incomplete=True,
            )
        elif attack.control and attack.outcome != "survived":
            yield Finding(
                "CONTROL-FAILED",
                attack.where,
                "the ordinary call does not work",
                "Repair this first. Until then a refusal means nothing.",
            )
        elif attack.outcome == "refuted":
            yield Finding("REFUTED", attack.where, claim, "Repair the app. Keep the attack.")


if __name__ == "__main__":
    run(main)
