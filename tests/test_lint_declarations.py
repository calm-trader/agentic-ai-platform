"""The declaration rules over real ``Capability`` objects."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from tests.lint_cases.declared import (
    CLEAN,
    FAULTS,
    PAY,
    READ,
    TODAY,
    Agency,
    App,
    pay_and_tell,
    small_payments,
)

from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier
from causeway.lint import RULES, LintReport, Severity, lint_app
from causeway.lint.declarations import accepts_prose

HERE = Path(__file__).parent / "lint_cases" / "declared.py"
EVERY_FAULT = [
    pytest.param(rule, build, id=f"{rule}: {name}")
    for rule, cases in FAULTS.items()
    for name, build in cases.items()
]


def test_every_declaration_rule_has_a_planted_fault() -> None:
    by_source = {"CWL215"}  # it needs the handler's file: tests/test_lint_coverage.py
    assert set(FAULTS) | by_source == {r for r in RULES if r.startswith("CWL2")}


def test_the_clean_app_is_silent() -> None:
    report = lint_app(CLEAN(), today=TODAY)
    assert report.findings == ()
    assert report.ok


@pytest.mark.parametrize(
    "reach",
    [
        {"domains": frozenset({"claims"}), "risk_tier_at_least": RiskTier.R2_REVERSIBLE_WRITE},
        {"capabilities": frozenset({PAY.id})},
        {"domains": frozenset({"claims"}), "amount_over": Decimal(100)},
    ],
)
def test_a_key_for_writes_only_is_fine(reach: dict[str, Any]) -> None:
    assert lint_app(App(key_for=reach).spec(), today=TODAY).findings == ()


@pytest.mark.parametrize(("rule", "build"), EVERY_FAULT)
def test_each_fault_is_found_and_nothing_else(rule: str, build: Callable[[], App]) -> None:
    report = lint_app(build().spec(), today=TODAY)
    assert {f.rule for f in report.findings} == {rule}
    serious = RULES[rule].severity is Severity.ERROR
    masked = all("masked" in f.message for f in report.findings)
    assert report.ok is (not serious or masked)


@pytest.mark.parametrize(
    "owner", ["Registrar", "Head of Group Risk", "Privacy Analyst", "payments-team-lead"]
)
def test_a_role_is_not_mistaken_for_an_alias(owner: str) -> None:
    assert lint_app(App(owner=owner).spec(), today=TODAY).ok


@pytest.mark.parametrize(
    "name", ["execute_trade", "message_patient", "release_wire", "evidence.request"]
)
def test_a_business_verb_is_not_generic(name: str) -> None:
    assert lint_app(App([READ, replace(PAY, id=name)]).spec(), today=TODAY).ok


@pytest.mark.parametrize("pattern", [r"CL-\d{6}", r"[A-Z0-9_-]{1,64}", r"[a-z]+( [a-z]+)?"])
def test_a_tight_pattern_passes(pattern: str) -> None:
    assert accepts_prose(pattern) is None


def test_a_pattern_that_backtracks_cannot_hang_the_linter() -> None:
    started = time.perf_counter()
    assert "backtracks" in str(accepts_prose(r"([a-z ]+)+X"))
    assert time.perf_counter() - started < 5


def test_a_prohibited_capability_is_not_nagged_about() -> None:
    r5 = RiskTier.R5_PROHIBITED
    banned = replace(PAY, id="end_benefits", risk_tier=r5, handler=None, reconciler=None, limits=())
    app = App([READ, banned], allowed=frozenset({"summarise_claim"}))
    assert lint_app(app.spec(), today=TODAY).findings == ()


@pytest.mark.parametrize(
    "app",
    [
        App([READ, small_payments()], ask_above=Decimal(0)),
        App(
            [
                READ,
                small_payments(
                    limits=(Limit(LimitScope.RESOURCE, timedelta(days=30), Decimal(1000)),)
                ),
            ],
            ask_above=Decimal(100),
        ),
    ],
    ids=["asks above nothing", "adds up per claim"],
)
def test_payments_that_somebody_or_something_adds_up_are_fine(app: App) -> None:
    assert lint_app(app.spec(), today=TODAY).findings == ()


def test_a_short_window_is_fine_beside_a_long_one_and_a_warning_on_a_count() -> None:
    """A burst limit is a sound second limit. On its own it lets anything through in a day."""
    burst = Limit(LimitScope.SUBJECT, timedelta(minutes=1), max_count=5)
    beside = replace(PAY, limits=(burst, *PAY.limits))
    assert lint_app(App([READ, beside]).spec(), today=TODAY).findings == ()
    hour = replace(PAY.limits[0], window=timedelta(hours=1))
    assert lint_app(App([READ, replace(PAY, limits=(hour,))]).spec(), today=TODAY).findings == ()
    report = lint_app(App([replace(READ, limits=(burst,)), PAY]).spec(), today=TODAY)
    assert [(f.rule, f.severity) for f in report.findings] == [("CWL219", Severity.WARNING)]


def test_a_short_window_does_not_add_up_what_is_paid_per_claim() -> None:
    """The long limit is per customer, so many payments on one claim still pass it."""
    second = Limit(LimitScope.RESOURCE, timedelta(seconds=1), Decimal(1000))
    app = App([READ, small_payments(limits=(second, *PAY.limits))])
    assert [f.rule for f in lint_app(app.spec(), today=TODAY).findings] == ["CWL218"]


def test_declaring_the_fact_settles_cwl206() -> None:
    honest = replace(
        PAY,
        summary="Record consent to release a claim file",
        writes_facts=frozenset({"release_consent_on_file"}),
    )
    assert lint_app(App([READ, honest]).spec(), today=TODAY).ok


def _only(report: LintReport) -> tuple[str, int]:
    (one,) = report.findings
    return one.path, one.line


def test_a_source_path_gives_the_line_of_the_declaration() -> None:
    lines = HERE.read_text().splitlines()
    expected = lines.index("PAY = Capability(") + 1
    fault = App([READ, replace(PAY, reconciler=None)]).spec()
    found = _only(lint_app(fault, source_paths=[HERE], today=TODAY))
    assert found == (HERE.as_posix(), expected)
    assert _only(lint_app(fault, today=TODAY)) == ("app:claims-desk/pay_claim", 0)


def test_cwl205_points_into_the_handler() -> None:
    line = pay_and_tell.__code__.co_firstlineno + 2
    report = lint_app(App([READ, replace(PAY, handler=pay_and_tell)]).spec(), today=TODAY)
    assert _only(report) == (str(HERE), line)


def test_a_waiver_at_the_declaration_applies(tmp_path: Path) -> None:
    source = tmp_path / "claims_tools.py"
    source.write_text(
        "from causeway.registry.capability import Capability\n\n"
        "# causeway: allow CWL207 -- the bank settles unknown payments by phone\n"
        "PAY = Capability(id='pay_claim')\n"
    )
    fault = App([READ, replace(PAY, reconciler=None)]).spec()
    report = lint_app(fault, source_paths=[source, HERE], today=TODAY)
    assert report.ok and report.findings == ()
    assert [(w.rule, w.used) for w in report.waivers] == [("CWL207", True)]
    fixed = lint_app(CLEAN(), source_paths=[source, HERE], today=TODAY)
    assert [f.rule for f in fixed.findings] == ["CWL003"]


@pytest.mark.parametrize(
    "app",
    [
        Agency("eligibility_determination"),
        Agency("yearly_check"),
        Agency("claimant_service", id="claimant.send_letter", summary="Send a letter"),
    ],
    ids=["a purpose with a notice", "a narrower one", "takes nothing away"],
)
def test_an_action_with_a_notice_or_with_no_need_of_one_is_fine(app: App) -> None:
    assert "CWL220" not in {f.rule for f in lint_app(app.spec(), today=TODAY).findings}
