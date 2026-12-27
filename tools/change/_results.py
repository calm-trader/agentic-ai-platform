"""Check the private pytest report without loading pytest in the parent process."""

import json
from pathlib import Path

PROBLEM = "guard could not be proven on this machine"


def check_report(path: Path, tests: list[str]) -> dict[str, bool]:
    """Return whether each case failed. Require a complete run of every selection."""
    try:
        collected, rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"{PROBLEM}: cannot read the pytest report: {exc}") from None
    phases: dict[str, list[str]] = {}
    failed: set[str] = set()
    for node, phase, outcome, reason in rows:
        if not any(matches(test, node) for test in tests):
            raise RuntimeError(f"{PROBLEM}: unexpected test {node}")
        if outcome not in ("passed", "failed", "skipped"):
            raise RuntimeError(f"{PROBLEM}: unknown outcome for {node}: {outcome}")
        if outcome == "skipped":
            raise RuntimeError(f"{PROBLEM}: {node} skipped: {reason}")
        if outcome == "failed":
            if phase != "call":
                raise RuntimeError(f"{PROBLEM}: {node} failed during {phase}")
            failed.add(node)
        phases.setdefault(node, []).append(phase)
    if set(collected) != phases.keys():
        raise RuntimeError(f"{PROBLEM}: missing case outcomes")
    for node, steps in phases.items():
        if steps.count("call") > 1:
            raise RuntimeError(
                f"{PROBLEM}: {node}: subTest: several results for one test: "
                "use pytest.mark.parametrize"
            )
        if steps != ["setup", "call", "teardown"]:
            raise RuntimeError(f"{PROBLEM}: incomplete test {node}")
    for test in tests:
        if not any(matches(test, node) for node in phases):
            raise RuntimeError(f"{PROBLEM}: missing test {test}")
    return {node: node in failed for node in phases}


def matches(test: str, node: str) -> bool:
    return test == node or test == node.partition("[")[0]
