"""The result, written for someone who has to decide whether to believe it."""

from __future__ import annotations

import json
import textwrap
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, Literal

from .catalogue import APP_CHECK, CHECKS, THEMES, Check

if TYPE_CHECKING:
    from .stores import StoreReport

Status = Literal["pass", "fail", "not_applicable"]

NOT_TESTED: Final = "not tested: "
"""Starts the detail of a check that could not run. It counts as a failure when the ordinary
call fails, because an untested control is not a working one. When the sample only gives the
check nothing to try, it is ``not_applicable``, and the report names it."""

_WIDTH = 96


@dataclass(frozen=True, slots=True)
class CheckResult:
    """One check, on one capability or on the application as a whole."""

    check_id: str
    title: str
    capability: str | None
    """``None`` when the check is about the application, not one capability."""
    status: Status
    detail: str
    """What was tried, or what went wrong. Never a protected value."""
    facts: frozenset[str] | None = None
    """Only those asked for by this sample. None for a check without a sample."""


@dataclass(frozen=True, slots=True)
class ConformanceReport:
    """Every result, and three ways to read it."""

    results: tuple[CheckResult, ...]
    app: str = ""
    profile: str = ""
    store: StoreReport | None = None
    """What the contract said about a store of your own. ``None`` if none was given."""
    facts: Mapping[str, frozenset[str]] = field(default_factory=dict)
    """By capability, the facts policy asked for in its ordinary call. A check on facts says
    nothing about a fact that is not here."""

    @property
    def ok(self) -> bool:
        """Whether something was checked and nothing failed, the given store included."""
        tried = any(result.status == "pass" for result in self.results)
        return tried and not self.failures and (self.store is None or self.store.ok)

    @property
    def failures(self) -> tuple[CheckResult, ...]:
        """The results on the application that failed. ``store`` has its own."""
        return tuple(result for result in self.results if result.status == "fail")

    def status_of(self, check_id: str) -> Status | None:
        """One answer for a check over all capabilities. ``None`` if it did not run.

        A single failing capability fails the check: an attacker needs only one.
        """
        found = {result.status for result in self.results if result.check_id == check_id}
        order: tuple[Status, ...] = ("fail", "pass", "not_applicable")
        for status in order:
            if status in found:
                return status
        return None

    def checked(self) -> tuple[Check, ...]:
        """The checks that ran, in catalogue order."""
        ran = {result.check_id for result in self.results}
        return tuple(check for check in CHECKS.values() if check.id in ran)

    def counts(self) -> dict[str, int]:
        """How many checks passed, failed and did not apply."""
        statuses = [self.status_of(check.id) for check in self.checked()]
        return {name: statuses.count(name) for name in ("pass", "fail", "not_applicable")}

    # -- for a program --------------------------------------------------------

    def as_json(self) -> str:
        """The whole report as JSON text, the same every time for the same application."""
        return json.dumps(
            {
                "app": self.app,
                "profile": self.profile,
                "ok": self.ok,
                "counts": self.counts(),
                "checks": [self._check_document(check) for check in self.checked()],
                "store_contract": None if self.store is None else self.store.as_document(),
            },
            indent=2,
        )

    def _check_document(self, check: Check) -> dict[str, Any]:
        return {
            "check_id": check.id,
            "title": check.title,
            "theme": check.theme,
            "status": self.status_of(check.id),
            "without_it": check.without_it,
            "results": [
                {"capability": r.capability, "status": r.status, "detail": r.detail}
                for r in self._of(check.id)
            ],
        }

    # -- for a person ---------------------------------------------------------

    def substitutions(self) -> Iterable[str]:
        """Make changes to the declarations visible even when the attack passed."""
        yield ("The bench used stand-ins for handlers, verifiers, previews, reconcilers, "
               "fact providers, the judge and the broker.")
        for name in ("CW-POL-01", "CW-POL-08", "CW-ID-07", "CW-RUN-05"):
            for detail, where in _grouped(r for r in self._of(name) if r.status == "pass"):
                yield f"{name} {', '.join(where)}: {detail}"

    def as_text(self) -> str:
        """The report as plain text: the verdict, what failed, then every control."""
        counts = self.counts()
        capabilities = {r.capability for r in self.results if r.capability is not None}
        name = self.app or "this application"
        lines = [
            f"Conformance of {name}" + (f", profile {self.profile}" if self.profile else ""),
            "=" * 40,
            f"{counts['pass'] + counts['fail']} controls attacked on {len(capabilities)} "
            f"{'capability' if len(capabilities) == 1 else 'capabilities'}: "
            f"{counts['pass']} hold, {counts['fail']} failed.",
            f"{counts['not_applicable']} more were not attacked, because they do not apply here.",
        ]
        for change in self.substitutions():
            lines.extend(_wrap(change, "", hang="  "))
        if any(self._reach(check) for check in self.checked()):
            lines.append("[1 of 3] after a control means: it applies to one capability of three.")
        if counts["fail"]:
            lines += ["", "What failed", "-" * 11, *self._failure_lines()]
        for theme in dict.fromkeys(THEMES.values()):
            checks = [check for check in self.checked() if check.theme == theme]
            if checks:
                held = sum(self.status_of(check.id) == "pass" for check in checks)
                applies = sum(self.status_of(check.id) != "not_applicable" for check in checks)
                lines += ["", f"{theme}: {held} of {applies} hold", "-" * len(theme)]
                for check in checks:
                    lines += self._check_lines(check)
        if self.store is not None:
            lines += ["", self.store.as_text().rstrip("\n")]
        return "\n".join(lines) + "\n"

    def _failure_lines(self) -> Iterable[str]:
        untested: dict[tuple[str | None, str], list[str]] = {}
        for check in self.checked():
            failed = [r for r in self._of(check.id) if r.status == "fail"]
            for result in failed:
                if result.detail.startswith(NOT_TESTED) and check.id != APP_CHECK:
                    untested.setdefault((result.capability, result.detail), []).append(check.id)
            shown = [
                r for r in failed if check.id == APP_CHECK or not r.detail.startswith(NOT_TESTED)
            ]
            if shown:
                yield f"{check.id}  should hold: {check.title}"
                for detail, where in _grouped(shown):
                    yield from _wrap(f"{', '.join(where)}: {detail}" if where else detail, "    ")
                yield from _wrap(f"Without it someone could {check.without_it}.", "    ")
        # The same missing example would otherwise fill the page once per check.
        for (capability, detail), ids in untested.items():
            yield f"{len(ids)} controls could not be tested on {capability or 'the application'}"
            yield from _wrap(detail.removeprefix(NOT_TESTED), "    ")

    def _check_lines(self, check: Check) -> Iterable[str]:
        results = self._of(check.id)
        status = self.status_of(check.id)
        mark = {"pass": "ok  ", "fail": "FAIL", "not_applicable": "n/a "}[str(status)]
        where = self._reach(check)
        yield from _wrap(f"{mark} {check.id:<10}  {check.title}{where}", "", hang=" " * 17)
        if status == "not_applicable":
            for detail, _ in _grouped(results):
                yield from _wrap(detail, " " * 17)
        elif status == "pass":
            for r in results:
                if r.status == "not_applicable" and r.detail.startswith(NOT_TESTED):
                    yield from _wrap(f"{r.capability}: {r.detail}", " " * 17)

    def _reach(self, check: Check) -> str:
        """``  [1 of 3]`` when a control applies to some of the capabilities, not to all."""
        named = [r for r in self._of(check.id) if r.capability is not None]
        applied = [r for r in named if r.status != "not_applicable"]
        return f"  [{len(applied)} of {len(named)}]" if 0 < len(applied) < len(named) else ""

    def _of(self, check_id: str) -> list[CheckResult]:
        return [result for result in self.results if result.check_id == check_id]


def _grouped(results: Iterable[CheckResult]) -> list[tuple[str, list[str]]]:
    """Join results that say the same thing about different capabilities."""
    groups: dict[str, list[str]] = {}
    for result in results:
        where = groups.setdefault(result.detail, [])
        if result.capability is not None:
            where.append(result.capability)
    return list(groups.items())


def _wrap(text: str, indent: str, *, hang: str | None = None) -> list[str]:
    return textwrap.wrap(
        text,
        _WIDTH,
        initial_indent=indent,
        subsequent_indent=indent if hang is None else hang,
        break_long_words=False,
        break_on_hyphens=False,
    )
