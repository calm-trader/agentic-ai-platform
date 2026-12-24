"""What a lint run found, in a form a person and a pipeline can both use."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from enum import StrEnum


class Severity(StrEnum):
    """Whether a finding fails the build."""

    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, slots=True)
class Finding:
    """One problem, where it is, and what to do about it."""

    rule: str
    severity: Severity
    path: str
    line: int
    """0 when the finding is about a declaration whose source line is not known."""
    message: str
    fix: str


@dataclass(frozen=True, slots=True)
class Waiver:
    """An accepted exception. Always reported, so nobody accepts one in silence."""

    rule: str
    path: str
    line: int
    reason: str
    used: bool
    """Whether it covered a finding in this run."""


@dataclass(frozen=True, slots=True)
class LintReport:
    """The result of one run."""

    findings: tuple[Finding, ...]
    waivers: tuple[Waiver, ...] = ()
    files_read: tuple[str, ...] = ()
    """What was looked at. A file missing from here was not checked."""

    @property
    def ok(self) -> bool:
        """True when nothing of error severity is left. Warnings do not fail."""
        return not any(item.severity is Severity.ERROR for item in self.findings)

    def merge(self, other: LintReport) -> LintReport:
        """Combine a source report and a declaration report into one."""
        waivers: dict[tuple[str, str, int], Waiver] = {}
        for item in (*self.waivers, *other.waivers):
            key = (item.rule, item.path, item.line)
            if key not in waivers or item.used:
                waivers[key] = item
        return LintReport(
            findings=sort_findings((*self.findings, *other.findings)),
            waivers=tuple(sorted(waivers.values(), key=lambda w: (w.path, w.line, w.rule))),
            files_read=tuple(sorted({*self.files_read, *other.files_read})),
        )

    def to_text(self) -> str:
        """The report for a terminal."""
        lines: list[str] = []
        for item in self.findings:
            lines.append(f"{item.path}:{item.line}: {item.rule} {item.severity}: {item.message}")
            lines.append(f"    fix: {item.fix}")
        if self.waivers:
            lines.append("waivers:")
        for waiver in self.waivers:
            state = "" if waiver.used else " (covers nothing here)"
            lines.append(f"  {waiver.path}:{waiver.line}: {waiver.rule} -- {waiver.reason}{state}")
        errors = sum(item.severity is Severity.ERROR for item in self.findings)
        lines.append(
            f"{len(self.files_read)} files read, {errors} errors, "
            f"{len(self.findings) - errors} warnings, {len(self.waivers)} waivers"
        )
        return "\n".join(lines)

    def to_json(self) -> str:
        """The report for a pipeline."""
        return json.dumps(
            {
                "ok": self.ok,
                "findings": [asdict(item) for item in self.findings],
                "waivers": [asdict(item) for item in self.waivers],
                "files_read": list(self.files_read),
            },
            indent=2,
            sort_keys=True,
        )


def sort_findings(findings: Iterable[Finding]) -> tuple[Finding, ...]:
    """One finding per rule and line, in reading order, so two runs compare equal."""
    unique: dict[tuple[str, int, str, str], Finding] = {}
    for item in findings:
        # Declarations have no line, so several can share (path, 0, rule).
        detail = item.message if item.line == 0 else ""
        unique.setdefault((item.path, item.line, item.rule, detail), item)
    return tuple(unique[key] for key in sorted(unique))
