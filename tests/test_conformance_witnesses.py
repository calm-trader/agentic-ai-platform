"""Check claims against samples, callback calls and actual probe inputs."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from skills.evals.base.claims_desk.app import build as desk

from causeway.conformance import APP_CHECK, run_conformance
from causeway.conformance.adapters import check_adapters
from causeway.templates.general.app import build


def test_today(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.conformance import bench

    class Later(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return datetime(2030, 1, 2, 16, tzinfo=tz)

    monkeypatch.setattr(bench, "datetime", Later)
    assert bench.Clock().now == datetime(2030, 1, 2, 9, tzinfo=UTC)


def test_registered() -> None:
    spec = desk()
    report = run_conformance(spec, only=())
    rows = {r.capability: r for r in report.results if r.check_id == APP_CHECK}
    assert "claim.refuse" not in rows
    assert "say.paid" in rows and rows["say.paid"].status == "pass", rows


def test_lost_case() -> None:
    report = run_conformance(build(), only=["CW-FACT-01"])
    assert report.ok
    assert not replace(report, results=report.results[:-1]).ok
    assert not replace(report, results=report.results + report.results[-1:]).ok


def test_read() -> None:
    report = run_conformance(build(), only=["CW-ID-01"])
    assert report.ok and report.status_of("CW-ID-01") == "pass"
    assert "order.read" in report.as_text() or "order.read" in report.as_json()


def test_admin() -> None:
    spec = build()
    sample = spec.samples[0]
    person = replace(sample.principal, roles=sample.principal.roles | {"administrator"})
    spec = replace(spec, samples=(replace(sample, principal=person), *spec.samples[1:]))
    report = run_conformance(spec, only=["CW-ID-01"])
    assert report.ok, report.failures


def test_facts() -> None:
    report = run_conformance(build(), only=["CW-FACT-02"])
    data = json.loads(report.as_json())
    assert data["facts"]["refund.issue"] == ["order.in_return_window"]
    rows = {r["capability"]: r["facts"] for check in data["checks"] for r in check["results"]}
    assert rows[None] is None and rows["order.read"] == []
    assert rows["refund.issue"] == ["order.in_return_window"]


def test_reach() -> None:
    spec = build()
    report = run_conformance(replace(spec, samples=(*spec.samples, spec.samples[0])),
                             only=["CW-FACT-01"])
    assert "[1 of 3]" in report.as_text()
    assert "2 of 5 samples" in report.as_text()


def test_ages() -> None:
    rows = run_conformance(build(), only=["CW-FACT-02"]).results
    assert any("age checked: order.in_return_window" in r.detail for r in rows)


def test_no_age() -> None:
    rows = run_conformance(desk(), only=["CW-FACT-02"]).results
    row, = [r for r in rows if r.check_id == "CW-FACT-02" and r.capability == "claim.read"]
    assert "old" not in row.detail and "age checked" not in row.detail
    assert row.status == "pass" and "expired" in row.detail


def _lookup(ready: bool, answer: bool) -> tuple[int, str]:
    observed = []

    class Lookup:
        def __bool__(self) -> bool:
            return ready

        def __call__(self, intent: Any, key: str) -> bool:
            observed.append(intent.subject)
            return answer

    spec = build()
    read, refund = spec.capabilities
    spec = replace(spec, capabilities=(read, replace(refund, reconciler=Lookup())))
    rows = [r for r in check_adapters(spec)
            if r.check_id == "CW-ADP-01" and r.capability == refund.id]
    assert len(rows) == 2 and rows[0].status == rows[1].status
    assert observed.count("CUS-1002") == observed.count("CUS-1001")
    return len(observed), rows[0].status


def test_false_lookup() -> None:
    assert _lookup(False, False) == (4, "fail")
    assert _lookup(False, True) == (4, "pass")


def test_present_lookup() -> None:
    assert _lookup(True, True) == (4, "pass")


def test_withheld() -> None:
    from causeway.contracts.labels import Fallback, LabelScheme

    spec = build()
    labels = spec.profile.labels
    changed = LabelScheme(
        [replace(label, fallback=Fallback.WITHHOLD) for label in labels.all()],
        detectors=labels.detectors,
    )
    app = replace(spec, profile=replace(spec.profile, labels=changed))
    report = run_conformance(app, only=["CW-DATA-06"])
    rows = [r for r in report.results if r.check_id == "CW-DATA-06" and r.status == "pass"]
    assert len(rows) == 2, report.failures
    for row in rows:
        assert "withheld" in row.title and "2 withheld" in row.detail


def test_token() -> None:
    report = run_conformance(build(), only=["CW-DATA-06"])
    rows = [r for r in report.results if r.check_id == "CW-DATA-06" and r.status == "pass"]
    assert len(rows) == 2
    assert all("2 tokens" in row.detail for row in rows)


def test_dropped_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.conformance import runner

    spec = build()
    cases = tuple(runner._cases(spec))
    monkeypatch.setattr(runner, "_cases", lambda *args: iter(cases[1:]))
    report = run_conformance(spec, only=())
    assert not report.ok
    assert "sample" in report.failures[0].detail


def test_no_payment() -> None:
    from causeway.failures.checks import run
    from causeway.templates.healthcare.app import build as clinic

    assert run(clinic(), None, ())["ok"]


def test_missing_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.conformance import runner

    monkeypatch.setattr(runner, "run_store_contract", lambda opener: None)
    report = run_conformance(build(), only=(), store=lambda name: None)
    assert not json.loads(report.as_json())["ok"]


def test_dropped_placeholder(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.conformance import runner

    spec = build()
    spec = replace(spec, samples=tuple(s for s in spec.samples if s.capability != "order.read"))
    cases = tuple(runner._cases(spec))
    monkeypatch.setattr(runner, "_cases", lambda *args: iter(cases[1:]))
    assert not run_conformance(spec, only=()).ok


def test_blank_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    _missing_detail(monkeypatch, "")


@pytest.mark.parametrize("answer", [None, 42])
def test_no_answer(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    _missing_detail(monkeypatch, answer)


def _missing_detail(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    from causeway.conformance.attacks import ATTACKS

    monkeypatch.setitem(ATTACKS, "CW-ID-01", [("capability", lambda case: answer)])
    report = run_conformance(build(), only=["CW-ID-01"])
    assert report.failures and "no result" in report.failures[0].detail


def test_mixed_text() -> None:
    from causeway.conformance.report import NOT_TESTED

    report = run_conformance(build(), only=["CW-DATA-06"])
    rows = list(report.results)
    first, second, third, fourth = [i for i, r in enumerate(rows) if r.check_id == "CW-DATA-06"]
    assert rows[first].status == rows[second].status == "pass"
    assert rows[third].status == rows[fourth].status == "not_applicable"
    rows[first] = replace(rows[first], status="fail", detail="missing token")
    for index in (third, fourth):
        rows[index] = replace(rows[index], status="not_applicable", detail=NOT_TESTED + "no field")
    mixed = replace(report, results=tuple(rows))
    assert mixed.status_of("CW-DATA-06") == "fail"
    text = mixed.as_text()
    assert "missing token" in text and "no field" in text
    assert "no field" in text.partition("FAIL CW-DATA-06")[2]


@pytest.mark.parametrize("part", ["code", "detail"])
def test_private_failure(part: str) -> None:
    from causeway.errors import ValidationFailed

    def reject(args: Any) -> None:
        error = ValidationFailed("Échec\nprivate-claim " + args["claimant_id"])
        if part == "code":
            error.reason_code = "invalid_claimant_" + args["claimant_id"]
        raise error

    spec = desk()
    read, *others = spec.capabilities
    bad = replace(read, semantic_validators=(reject,))
    report = run_conformance(replace(spec, capabilities=(bad, *others)), only=[APP_CHECK])
    assert not report.ok
    if part == "detail":
        assert "validation_failed" in str(report.failures)
    for text in (repr(report.results), repr(report.verdict), report.as_json(), report.as_text()):
        assert "PH-1001" not in text and "private-claim" not in text
        assert "claim.read" in text


def test_unknown_statement() -> None:
    from causeway.sdk import When

    spec = desk()
    words = replace(spec.statements[0], when=When.UNKNOWN, text="The payment outcome is unknown.")
    report = run_conformance(replace(spec, statements=(words,)), only=[APP_CHECK])
    row, = [r for r in report.results if r.capability == "say.paid"]
    assert row.status == "pass" and report.ok, row


def _borrowed_key(person: str) -> None:
    spec = build()
    samples = tuple(replace(s, principal=replace(s.principal, id=person)) for s in spec.samples)
    report = run_conformance(replace(spec, samples=samples), only=["CW-RUN-10"])
    assert report.ok and report.status_of("CW-RUN-10") == "pass", report.failures


def test_colleague() -> None:
    _borrowed_key("conformance-colleague")


def test_ordinary_colleague() -> None:
    _borrowed_key("colleague")


def test_refusal_statement() -> None:
    from causeway.sdk import When

    spec = desk()
    words = replace(spec.statements[0], when=When.NOT_DONE, text="No payment was made.")
    report = run_conformance(replace(spec, statements=(words,)), only=[APP_CHECK])
    assert report.ok, report.verdict.problems
