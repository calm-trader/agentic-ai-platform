"""Waivers: exact in reach, never silent, never without a reason."""

from __future__ import annotations

import json
from pathlib import Path

from causeway.lint import LintReport, lint_paths

CALL = "requests.post('https://records.example.test')"


def lint(tmp_path: Path, body: str) -> LintReport:
    file = tmp_path / "flow.py"
    file.write_text("import requests\n" + body)
    return lint_paths([file])


def rules(report: LintReport) -> list[tuple[str, int]]:
    return [(f.rule, f.line) for f in report.findings]


def test_a_waiver_on_the_line_or_above_covers_it_and_is_listed(tmp_path: Path) -> None:
    for body, line in (
        (f"{CALL}  # causeway: allow CWL101 -- start-up health check\n", 2),
        (f"# causeway: allow CWL101 -- start-up health check\n{CALL}\n", 2),
        (f"# causeway: allow CWL101 -- start-up health check\n# see the runbook\n{CALL}\n", 2),
    ):
        report = lint(tmp_path, body)
        assert report.ok and report.findings == ()
        assert [(w.rule, w.line, w.reason, w.used) for w in report.waivers] == [
            ("CWL101", line, "start-up health check", True)
        ]
        assert "start-up health check" in report.to_text()


def test_a_waiver_without_a_reason_is_an_error_and_covers_nothing(tmp_path: Path) -> None:
    for comment in (
        "# causeway: allow CWL101",
        "# causeway: allow CWL101 --",
        "# causeway: allow CWL101 -- ...",
        "# causeway: allow CWL101 because I said so",
        "# causeway: allow all -- trust me",
    ):
        report = lint(tmp_path, f"{CALL}  {comment}\n")
        assert rules(report) == [("CWL002", 2), ("CWL101", 2)], comment
        assert report.waivers == ()


def test_a_waiver_reaches_one_line_and_one_rule(tmp_path: Path) -> None:
    body = f"{CALL}  # causeway: allow CWL101 -- fine\n{CALL}\n"
    assert rules(lint(tmp_path, body)) == [("CWL101", 3)]
    body = f"{CALL}  # causeway: allow CWL102 -- wrong rule\n"
    assert rules(lint(tmp_path, body)) == [("CWL003", 2), ("CWL101", 2)]
    both = "import os\nrequests.post(os.environ['X_KEY'])  # causeway: allow CWL101, CWL108 -- ok\n"
    assert rules(lint(tmp_path, both)) == []


def test_a_waiver_inside_a_string_is_text(tmp_path: Path) -> None:
    body = "requests.post('# causeway: allow CWL101 -- no')\n"
    report = lint(tmp_path, body)
    assert rules(report) == [("CWL101", 2)]
    assert report.waivers == ()


def test_the_rules_about_waivers_cannot_be_waived(tmp_path: Path) -> None:
    body = "x = 1  # causeway: allow CWL002 -- quiet\n"
    assert rules(lint(tmp_path, body)) == [("CWL003", 2)]


def test_json_carries_everything(tmp_path: Path) -> None:
    report = lint(tmp_path, f"{CALL}\n{CALL}  # causeway: allow CWL101 -- fine\n")
    data = json.loads(report.to_json())
    assert data["ok"] is False
    assert set(data["findings"][0]) == {"rule", "severity", "path", "line", "message", "fix"}
    assert data["waivers"][0]["reason"] == "fine"
    assert data["files_read"] == [(tmp_path / "flow.py").as_posix()]


def test_model_and_argument_text_cannot_be_waived(tmp_path: Path) -> None:
    for name in "CWL122", "CWL123":
        source = Path(__file__).parent / "lint_cases" / f"{name.lower()}_bad.py"
        lines = source.read_text().splitlines()
        index = next(i for i, line in enumerate(lines) if f"expect: {name}" in line)
        lines[index] = lines[index].split("#")[0] + f"# causeway: allow {name} -- reviewed"
        report = lint(tmp_path, "\n".join(lines))
        assert (name, index + 2) in rules(report)
        assert ("CWL003", index + 2) in rules(report)
        assert not report.waivers
