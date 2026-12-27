"""Inline waivers: ``# causeway: allow CWL101 -- reason``.

A waiver after code covers that line. A waiver on a line of its own covers the
next line of code. It never covers more than one line, so an exception cannot
grow quietly. One without a reason covers nothing and is itself an error.
"""

from __future__ import annotations

import io
import re
import tokenize
from collections.abc import Iterable
from dataclasses import dataclass

from .catalogue import RULES, finding
from .report import Finding, Waiver

_MARK = re.compile(r"#\s*causeway\s*:\s*(?P<rest>.*)$", re.IGNORECASE)
_ALLOW = re.compile(r"allow\s+(?P<ids>CWL\d{3}(?:\s*,\s*CWL\d{3})*)\s*(?:--\s*(?P<reason>.*))?$")


@dataclass(frozen=True, slots=True)
class _Parsed:
    rule: str
    line: int
    covers: int
    reason: str


class WaiverSheet:
    """The waivers of one file."""

    def __init__(self, path: str, source: str) -> None:
        self._path = path
        self._parsed: list[_Parsed] = []
        self.problems: list[Finding] = []
        lines = source.splitlines()
        # Tokenising, not searching text: the marker inside a string is not a waiver.
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type is not tokenize.COMMENT:
                continue
            mark = _MARK.search(token.string)
            if mark is None:
                continue
            line = token.start[0]
            allow = _ALLOW.match(mark["rest"].strip())
            reason = (allow["reason"] or "").strip() if allow else ""
            if allow is None or not re.search(r"\w", reason):
                self.problems.append(
                    finding("CWL002", path, line, "this waiver has no rule id or no reason")
                )
                continue
            alone = token.line[: token.start[1]].strip() == ""
            covers = _next_code_line(lines, line) if alone else line
            for rule in re.split(r"\s*,\s*", allow["ids"]):
                if rule not in RULES or rule.startswith("CWL0") or rule in {"CWL122", "CWL123"}:
                    self.problems.append(
                        finding("CWL003", path, line, f"{rule} is not a rule that can be waived")
                    )
                    continue
                self._parsed.append(_Parsed(rule, line, covers, reason))

    def apply(
        self, findings: Iterable[Finding], *, judge_unused: str
    ) -> tuple[list[Finding], list[Waiver]]:
        """Split off what is waived.

        ``judge_unused`` is the rule prefix this run checks. A source run cannot know
        whether a CWL2 waiver is still needed, so it does not complain about one.
        """
        kept: list[Finding] = []
        used: set[_Parsed] = set()
        for item in findings:
            cover = [w for w in self._parsed if w.rule == item.rule and w.covers == item.line]
            if cover:
                used.update(cover)
            else:
                kept.append(item)
        for spare in self._parsed:
            if spare not in used and spare.rule.startswith(judge_unused):
                kept.append(
                    finding(
                        "CWL003", self._path, spare.line, f"the waiver for {spare.rule} is unused"
                    )
                )
        waivers = [Waiver(w.rule, self._path, w.line, w.reason, w in used) for w in self._parsed]
        return kept, waivers


def _next_code_line(lines: list[str], line: int) -> int:
    """The first line below ``line`` that is not another comment."""
    index = line
    while index < len(lines) and lines[index].lstrip().startswith("#"):
        index += 1
    return index + 1
