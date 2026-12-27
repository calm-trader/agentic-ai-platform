"""The published answers and named tests must agree with the catalogue."""

import ast
import re
from collections import Counter
from pathlib import Path

from causeway.failures.checks import CHECKS, catalogue

ROOT = Path(__file__).resolve().parents[1]
CASES = catalogue()
README = (ROOT / "README.md").read_text()
PAGE = (ROOT / "docs/known-failures.md").read_text()


def test_the_public_numbers_come_from_the_cases() -> None:
    counts = Counter(case["class"] for case in CASES)
    expected = {
        "count": len(CASES), "stopped.count": counts["stopped"],
        "part.count": counts["in part"], "rest.count": counts["not reached"],
    }
    pattern = r"<!-- fact:failures\.([\w.]+count|count) -->([\d,]+)<!-- /fact -->"
    for text in (PAGE, README):
        found = re.findall(pattern, text)
        if text == PAGE:
            assert {key for key, value in found} == expected.keys()
        for key, value in found:
            assert int(value.replace(",", "")) == expected[key]
        rest = re.sub(pattern, "", text)
        assert not re.search(r"\b\d+ (?:reported failures|are stopped|are not reached)", rest)


def test_the_published_rows_belong_to_the_right_class() -> None:
    groups = {"stopped": "stopped", "part": "in part", "rest": "not reached"}
    for name, kind in groups.items():
        table = PAGE.split(f"<!-- fact:failures.{name}.table -->")[1].split("<!-- /fact -->")[0]
        assert re.findall(r"^\| (KF-\d+) ", table, re.M) == [
            case["id"] for case in CASES if case["class"] == kind
        ]
        published = {line.split(" | ")[0][2:]: line for line in table.splitlines()
                     if line.startswith("| KF-")}
        for case in CASES:
            if case["class"] == kind:
                assert published[case["id"]].endswith(f" | {case['after']} |")
    assert {key for case in CASES for key in case["checks"]} == CHECKS.keys()


def test_each_claim_keeps_its_checks_and_class() -> None:
    # The page groups by class and omits check ids. Keep the reviewed order and mapping.
    table = ROOT / "tests/fixtures/failure_checks.txt"
    for line, case in zip(table.read_text().splitlines(), CASES, strict=True):
        name, verdict, checks = line.split(" | ")
        assert name == case["id"]
        assert verdict == case["class"], name
        assert ([] if checks == "-" else checks.split(",")) == case["checks"], name
        if name == "KF-22":
            # Code already loaded into the process needs isolation outside the guard.
            assert "ISO" in case["after"] and verdict == "in part"


def test_each_test_named_in_a_claim_exists() -> None:
    claim = README + (ROOT / "docs/threat-model.md").read_text()
    named = re.findall(r"(test_\w+\.py)::(test_\w+)", claim)
    tests = {
        (path.name, node.name)
        for path in (ROOT / "tests").glob("test_*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.FunctionDef)
    }
    paths = set(re.findall(r"tests/(test_\w+\.py)", claim))
    assert paths and paths <= {path for path, name in tests}
    assert set(named) <= tests
    # A row can also name a test without repeating the file.
    assert set(re.findall(r"\b(test_\w+)(?![\w.])", claim)) <= {name for path, name in tests}
    assert {
        ("test_speech.py", "test_no_argument_holds_words"),
        ("test_report.py", "test_report_equals_record"),
        ("test_memory_plane.py", "test_no_public_method_writes_a_lasting_note"),
        ("test_true_numbers.py", "test_an_application_cannot_record_a_platform_event"),
    } <= tests
