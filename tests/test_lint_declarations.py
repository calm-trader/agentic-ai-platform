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
    REFUSED,
    TODAY,
    Agency,
    App,
    missing_lookup,
    pay_and_tell,
    payment_route,
    small_payments,
)

from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier
from causeway.errors import ConfigurationError, ValidationFailed
from causeway.lint import RULES, LintReport, Severity, lint_app
from causeway.registry.patterns import accepts_prose

HERE = Path(__file__).parent / "lint_cases" / "declared.py"
EVERY_FAULT = [
    pytest.param(rule, name, build, id=f"{rule}: {name}")
    for rule, cases in FAULTS.items()
    for name, build in cases.items()
]


def test_every_declaration_rule_has_a_planted_fault() -> None:
    by_source = {"CWL215"}  # it needs the handler's file: tests/test_lint_coverage.py
    assert set(FAULTS) | by_source == {r for r in RULES if r.startswith("CWL2")}


def test_declared_text_only_needs_a_masking_review() -> None:
    app = FAULTS["CWL202"]["prose the approver sees masked"]().spec()
    finding, = lint_app(app, today=TODAY).findings
    assert finding.message == (
        "pay_claim: 'note' may hold claim_file and must be masked for uncleared approvers"
    )
    assert finding.fix == (
        "Mask this text on the review screen for anyone without clearance. "
        "If it matters to the decision, ask a cleared approver. "
        "If it names a payee, give it a pattern."
    )


@pytest.mark.parametrize(("message", "build"), REFUSED.values(), ids=REFUSED.keys())
def test_registration_refuses_before_lint(message: str, build: Callable[[], App]) -> None:
    with pytest.raises(ConfigurationError) as caught:
        build()
    assert message in str(caught.value)


@pytest.mark.parametrize("case", ["destination", "lookup"])
def test_possible_payee(case: str) -> None:
    app = FAULTS["CWL221"][case]().spec()
    report = lint_app(app, today=TODAY)
    assert len(report.findings) == 1
    warning, = report.findings
    assert report.ok and warning.severity is Severity.WARNING
    assert warning.rule == "CWL221"
    assert warning.message == (
        "pay_claim: 'route' has names_party=False, so address checks may miss a payee"
    )
    assert warning.fix == (
        "Set names_party=True for a payee. For a channel or branch, write "
        "`# causeway: allow CWL221 -- reason` above the capability and explain why."
    )


def test_party_neighbours() -> None:
    for destination in True, False:
        for value in True, None:
            app = payment_route(destination, value)
            assert lint_app(app.spec(), today=TODAY).findings == ()
    route = payment_route(False).capabilities[-1].arguments[-1]
    read = replace(READ, arguments=(*READ.arguments, route))
    pay = replace(PAY, arguments=(*PAY.arguments, replace(route, resolves=None)))
    assert lint_app(App([read, pay]).spec(), today=TODAY).findings == ()


def test_lookup_present_even_with_an_empty_name() -> None:
    pay = payment_route(False).capabilities[-1]
    route = replace(pay.arguments[-1], resolves="")
    app = App([READ, replace(pay, arguments=(*PAY.arguments, route))])
    assert [f.rule for f in lint_app(app.spec(), today=TODAY).findings] == ["CWL221"]


def test_channel_waiver(tmp_path: Path) -> None:
    source = tmp_path / "payments.py"
    source.write_text(
        "from causeway.registry.capability import Capability\n"
        "# causeway: allow CWL221 -- route selects a channel\n"
        "PAY = Capability(id='pay_claim')\n"
    )
    report = lint_app(payment_route(True).spec(), source_paths=[source, HERE], today=TODAY)
    assert report.ok and report.findings == ()
    assert [(w.rule, w.used) for w in report.waivers] == [("CWL221", True)]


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


@pytest.mark.parametrize(("rule", "name", "build"), EVERY_FAULT)
def test_each_fault_is_found_and_nothing_else(
    rule: str, name: str, build: Callable[[], App]
) -> None:
    if name == "a list with a valid id pattern":
        app = build().spec()
        assert not lint_app(app, today=TODAY).findings
        with pytest.raises(ValidationFailed, match="expected form"):
            app.capabilities[-1].arguments[-1].normalise(["a sentence"])
        return
    report = lint_app(build().spec(), today=TODAY)
    assert {f.rule for f in report.findings} == {rule}
    if rule == "CWL219":
        assert [f.severity for f in report.findings] == [Severity.WARNING]
        assert report.ok
        return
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


@pytest.mark.parametrize("pattern", [r"CL-\d{6}", r"[A-Z0-9_-]{1,64}", r"[a-z]{1,24}"])
def test_a_tight_pattern_passes(pattern: str) -> None:
    assert accepts_prose(pattern) is None


def test_a_pattern_that_backtracks_cannot_hang_the_linter() -> None:
    started = time.perf_counter()
    assert "white space" in str(accepts_prose(r"([a-z ]+)+X"))
    assert time.perf_counter() - started < 5


def test_a_prohibited_capability_is_not_nagged_about() -> None:
    r5 = RiskTier.R5_PROHIBITED
    banned = replace(PAY, id="end_benefits", risk_tier=r5, handler=None, reconciler=None)
    app = App([READ, banned], allowed=frozenset({"summarise_claim"}))
    assert lint_app(app.spec(), today=TODAY).findings == ()


def test_asking_for_every_payment_still_needs_a_total() -> None:
    with pytest.raises(ConfigurationError, match="money needs a total"):
        App([READ, small_payments()], ask_above=Decimal(0))


def test_payments_that_add_up_per_claim_are_fine() -> None:
    total = Limit(LimitScope.RESOURCE, timedelta(days=30), Decimal(1000))
    app = App([READ, small_payments(limits=(total,))])
    assert lint_app(app.spec(), today=TODAY).findings == ()
    app.ask_above = Decimal(100)
    (warning,) = lint_app(app.spec(), today=TODAY).findings
    assert warning.rule == "CWL217" and "touches money" in warning.message


def test_a_short_window_is_fine_beside_a_long_one_and_a_warning_on_a_count() -> None:
    """A burst limit is a sound second limit. On its own it lets anything through in a day."""
    burst = Limit(LimitScope.SUBJECT, timedelta(minutes=1), max_count=5)
    beside = replace(PAY, limits=(burst, *PAY.limits))
    assert lint_app(App([READ, beside]).spec(), today=TODAY).findings == ()
    hour = replace(PAY.limits[0], window=timedelta(hours=1))
    with pytest.raises(ConfigurationError, match="money needs a total"):
        replace(PAY, limits=(hour,))
    report = lint_app(App([replace(READ, limits=(burst,)), PAY]).spec(), today=TODAY)
    assert [(f.rule, f.severity) for f in report.findings] == [("CWL219", Severity.WARNING)]


def test_a_short_window_does_not_add_up_what_is_paid_per_claim() -> None:
    """The long limit is per customer, so many payments on one claim still pass it."""
    second = Limit(LimitScope.RESOURCE, timedelta(seconds=1), Decimal(1000))
    with pytest.raises(ConfigurationError, match="money needs a total for each claim_id"):
        small_payments(limits=(second, *PAY.limits))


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
    fault = App([READ, missing_lookup()]).spec()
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
        "from causeway.contracts.risk import Touches\n"
        "from causeway.registry.capability import Capability\n\n"
        "# causeway: allow CWL207 -- the office checks closed claims by phone\n"
        "PAY = Capability(id='pay_claim', touches=Touches.RECORD)\n"
    )
    fault = App([READ, missing_lookup()]).spec()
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


def test_fact_question_needs_a_noun() -> None:
    class Records:
        names = frozenset({"docs.received", "credit.received"})

    cap = replace(PAY, id="debt.post", summary="Record a received bank credit")
    app = replace(App([READ, cap]).spec(), fact_providers=(Records(),))
    questions = [f for f in lint_app(app, today=TODAY).findings if f.rule == "CWL206"]
    question, = questions
    assert "'credit'" in question.message and "credit.received" in question.message
    assert question.message.endswith("?") and "writes_facts" in question.fix


def test_group_amounts_in_thresholds_and_bounds() -> None:
    large = replace(PAY, max_amount=Decimal(50000))
    spec = App([READ, large], ask_above=Decimal(20000)).spec()
    warning, = lint_app(spec, today=TODAY).findings
    assert "above 20,000" in warning.message
    amount = replace(large.arguments[1], minimum=1000, maximum=50000)
    assert amount.bounds == "minimum=1,000 maximum=50,000"
    with pytest.raises(ValidationFailed, match="between 1,000 and 50,000"):
        amount.normalise(100000)
