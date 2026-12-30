"""The store contract: attack a ``Store`` of your own and say which promises it keeps.

    from causeway.conformance import run_store_contract

    report = run_store_contract(lambda name: MyStore(database_url, schema=name))
    print(report.as_text())

You give one function. Called with a new name it opens an empty store. Called again with
the same name it opens a *second connection to the same data*. That is how two servers
share one ledger, and how a server finds its data after a restart. Point it at a test
database: the names are random, they begin with ``cw_``, and nothing is cleaned up.

For a custom store, give the opener a ``set_time(store, instant)`` method that moves
the fixture clock to the supplied UTC instant. The built-in stores have a test clock.

Give the same function to ``run_conformance(platform, store=...)``. ``CW-APP-02`` accepts
a store that is not shipped here only if its very class passed this contract in that run.

What this cannot show: that a commit survives losing power, that ``verify`` finds a row
somebody edited behind the store's back, that disposed text is gone from the disk and the
backups, or that two machines are as safe as two connections. It tests the store as your
function opens it: with other settings, such as another isolation level, the same class can
break. And a race that is not lost here in a few rounds can still be lost once a year. Read
how your database isolates transactions; do not only run this.
"""

from __future__ import annotations

import textwrap
from collections.abc import Collection
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from ..errors import ConfigurationError
from . import _store_basics, _store_starts, _store_upkeep, _store_watching
from ._store_bench import STORE_CHECKS as _registered
from ._store_bench import OpenStore, Place
from .assessment import CheckKey, Report, Result, assess, mark, store_totals
from .bench import Failed, NotApplicable, _plain
from .report import CheckResult, Status

__all__ = ["STORE_CHECKS", "OpenStore", "StoreReport", "run_store_contract"]

_MODULES = (_store_basics, _store_starts, _store_upkeep, _store_watching)
"""Imported because importing them registers their checks."""

STORE_CHECKS = MappingProxyType(_registered)
REQUIRED = frozenset(f"CW-STO-{number:02}" for number in range(1, 26))
"""The contract owns the inventory even if a module fails to register a check."""


@dataclass(frozen=True, slots=True)
class StoreReport:
    """What one store was seen to keep and to break."""

    store: str
    kind: type | None
    """The class that was tested. ``None`` if it could not be opened."""
    durable: bool
    """What the store said. One that says ``False`` was tested on one connection only."""
    results: tuple[CheckResult, ...]

    @property
    def failures(self) -> tuple[CheckResult, ...]:
        """The promises that were broken."""
        return tuple(result for result in self.results if result.status == "fail")

    def as_document(self) -> dict[str, Any]:
        """The report for a program, as plain JSON values."""
        return {
            "store": self.store,
            "durable": self.durable,
            **self.verdict.document(),
            "checks": [
                {"check_id": r.check_id, "title": r.title, "status": r.status, "detail": r.detail}
                for r in self.results
            ],
        }

    @property
    def ok(self) -> bool:
        """Whether every check ran and none failed."""
        return self.verdict.ok

    @property
    def verdict(self) -> Report:
        expected = frozenset(CheckKey("store", name, self.store) for name in REQUIRED)
        restart = CheckKey("store", "CW-STO-08", self.store)
        required = expected if self.durable else expected - {restart}
        results = tuple(
            Result(CheckKey("store", r.check_id, self.store), r.status, r.detail)
            for r in self.results
        )
        return assess(expected, results, required=required)

    def as_text(self) -> str:
        """The report for a person."""
        lines = [
            f"Store contract of {self.store}",
            "=" * 40,
            store_totals(self.verdict.results),
            "Not tested: power loss, rows edited behind the store's back, what stays on the disk",
            "after disposal, more than one machine, and other settings than the ones used here.",
            "",
        ]
        for result in self.results:
            lines.append(f"{mark(result.status)} {result.check_id}  {result.title}")
            if result.status != "pass":
                lines += textwrap.wrap(
                    result.detail, 96, initial_indent=" " * 16, subsequent_indent=" " * 16
                )
        return "\n".join(lines) + "\n"


def run_store_contract(
    open_store: OpenStore, *, only: Collection[str] | None = None
) -> StoreReport:
    """Run every check, each on data of its own, and say which promises hold.

    A store that raises something unexpected fails that check. It is never a pass. ``only``
    limits the run to some check ids, for work on one of them. Such a report is not ``ok``.
    """
    if set(STORE_CHECKS) != REQUIRED:
        wrong = sorted(REQUIRED.symmetric_difference(STORE_CHECKS))
        raise ConfigurationError(f"store checks: wrong ids {wrong}: register each contract id once")
    wanted = frozenset(REQUIRED if only is None else only)
    if unknown := sorted(wanted - set(STORE_CHECKS)):
        raise ConfigurationError(f"there are no store checks {unknown}")
    kinds: set[type] = set()
    durable = True
    results: list[CheckResult] = []
    for check_id, (title, attack) in STORE_CHECKS.items():
        if check_id not in wanted:
            continue
        status: Status = "fail"
        place: Place | None = None
        try:
            place = Place(open_store, kinds)
            durable = durable and place.durable
            detail = attack(place)
            if not isinstance(detail, str) or not detail.strip():
                raise Failed(f"{check_id}: missing result: report what ran")
            status = "pass"
        except NotApplicable as exc:
            status = "not_applicable" if check_id == "CW-STO-08" and not durable else "fail"
            detail = str(exc)
        except Failed as exc:
            status, detail = "fail", str(exc)
        except Exception as exc:
            status, detail = "fail", f"the check stopped on {type(exc).__name__}: {_plain(exc)}"
        finally:
            if place is not None and (error := place.close()) and status != "fail":
                status, detail = "fail", error
        results.append(CheckResult(check_id, title, None, status, detail))
    # With more than one class, no single one passed everything.
    kind = next(iter(kinds)) if len(kinds) == 1 else None
    name = " or ".join(sorted(found.__name__ for found in kinds)) or "a store that did not open"
    return StoreReport(name, kind, bool(kinds) and durable, tuple(results))
