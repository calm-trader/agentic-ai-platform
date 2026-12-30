"""Check the private pytest report without loading pytest in the parent process."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .assessment import test_summary, tests_exit

PROBLEM = "guard could not be proven on this machine"


def _read(path: Path) -> tuple[list[str], list[list[str]]]:
    """Decode the same private file for both collection and execution."""
    try:
        collected, rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"{PROBLEM}: cannot read the pytest report: {exc}") from None
    if not (isinstance(collected, list) and all(isinstance(k, str) for k in collected)
            and isinstance(rows, list) and all(isinstance(row, list) and len(row) == 4
                and all(isinstance(v, str) for v in row) for row in rows)):
        raise RuntimeError(f"{PROBLEM}: invalid pytest report")
    return collected, rows


def check_report(path: Path, tests: list[str]) -> dict[str, bool]:
    return _phases(*_read(path), tests)


def _phases(collected: list[str], rows: list[list[str]], tests: list[str]) -> dict[str, bool]:
    if not collected or len(set(collected)) != len(collected):
        raise RuntimeError(f"{PROBLEM}: missing or repeated cases")
    phases: dict[str, list[str]] = {}
    failures: set[str] = set()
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
            failures.add(node)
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
    return {node: node in failures for node in phases}


def matches(test: str, node: str) -> bool:
    return test in (node, node.partition("[")[0]) or node.startswith(test + "::")


def run_tests(
    root: Path, nodes: list[str], *, attacks: Path | None = None,
    options: tuple[str, ...] = (), environment: dict[str, str] | None = None,
    partial: bool = False,
) -> tuple[dict[str, bool | None], str]:
    """Collect first, with filters disabled. Then require every phase and the matching exit."""
    if not nodes or len(set(nodes)) != len(nodes):
        raise RuntimeError(f"{PROBLEM}: empty or repeated selection")
    with tempfile.TemporaryDirectory() as scratch:
        def invoke(collect: bool) -> tuple[list[str], list[list[str]], int, str]:
            path = Path(scratch, "wanted" if collect else "ran")
            env = dict(os.environ if environment is None else environment)
            env.pop("PYTHONOPTIMIZE", None)
            env["PYTHONPATH"] = os.pathsep.join((
                str(Path(__file__).parent), env.get("PYTHONPATH", ""),
            ))
            cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                   "-p", "_pytest_proof", f"--proof-report={path}",
                   f"--rootdir={attacks or root}", *options]
            if collect:
                env.pop("PYTEST_ADDOPTS", None)
                cmd.extend(("--collect-only", "-o", "addopts="))
            cmd.extend([str(attacks)] if attacks else nodes)
            done = subprocess.run(cmd, cwd=root, env=env, capture_output=True,
                                  text=True, timeout=600)
            if done.returncode not in (0, 1) or not path.is_file():
                raise RuntimeError(f"{PROBLEM}: pytest stopped: {(done.stdout+done.stderr)[-800:]}")
            collected, rows = _read(path)
            return collected, rows, done.returncode, done.stdout

        expected, earlier, status, _ = invoke(True)
        if status or earlier or not expected or len(set(expected)) != len(expected):
            raise RuntimeError(f"{PROBLEM}: filtered or incomplete collection")
        collected, rows, status, output = invoke(False)
        if set(expected) != set(collected) or len(collected) != len(expected):
            lost = sorted(set(expected) - set(collected))
            raise RuntimeError(f"{PROBLEM}: collection changed: deselected {lost}")
        if set(collected) != {r[0] for r in rows} or any(
            not any(matches(test, n) for test in nodes) for n in collected
        ):
            raise RuntimeError(f"{PROBLEM}: missing or extra results")
        answers: dict[str, bool | None] = {}
        if partial:
            for test in nodes:
                cases = [n for n in collected if matches(test, n)]
                try:
                    answers[test] = test_summary(_phases(
                        cases, [r for r in rows if r[0] in cases], [test],
                    ))
                except RuntimeError:
                    answers[test] = None
        else:
            answers.update(_phases(collected, rows, nodes))
        tests_exit(answers, status)
        return answers, output


def checked(
    root: Path, nodes: list[str], *, attacks: Path | None = None,
) -> dict[str, bool | None]:
    return run_tests(root, nodes, attacks=attacks, partial=True)[0]
