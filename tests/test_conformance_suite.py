"""The suite itself: what it accepts, what it refuses to accept, and how it says so."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

import conform_kit
from causeway.conformance import APP_CHECK, CHECKS, THEMES, ConformanceReport, run_conformance
from causeway.conformance.attacks import ATTACKS
from causeway.conformance.catalogue import WIRING_CHECK
from causeway.contracts.identity import Principal
from causeway.errors import ConfigurationError, PolicyDenied
from causeway.gateway.credentials import LocalCredentialBroker
from causeway.gateway.transaction_guard import TransactionGuard
from causeway.policy.engine import PolicyEngine
from causeway.registry.capability import Capability
from causeway.sdk.app import AppSpec, Sample
from causeway.sdk.platform import Platform
from conform_kit import build, with_sample


@pytest.fixture(scope="module")
def report() -> ConformanceReport:
    conform_kit.TOUCHED.clear()
    return run_conformance(Platform.build(conform_kit.build()))


def _said(report: ConformanceReport, check_id: str = APP_CHECK) -> str:
    return " ".join(r.detail for r in report.failures if r.check_id == check_id)


def test_every_control_holds_on_an_application_that_has_everything(
    report: ConformanceReport,
) -> None:
    assert report.failures == ()
    assert report.counts() == {"pass": len(CHECKS), "fail": 0, "not_applicable": 0, "open": 0}
    assert report.ok


def test_no_real_handler_or_system_was_touched(report: ConformanceReport) -> None:
    assert report.ok
    assert conform_kit.TOUCHED == []


def test_every_check_has_an_attack_and_a_theme() -> None:
    assert set(ATTACKS) | {APP_CHECK, WIRING_CHECK} == set(CHECKS)
    assert all(check.theme in THEMES.values() for check in CHECKS.values())
    assert all(check.without_it for check in CHECKS.values())


def test_two_runs_say_exactly_the_same(report: ConformanceReport) -> None:
    again = run_conformance(Platform.build(conform_kit.build()))
    assert again.as_text() == report.as_text()
    assert again.as_json() == report.as_json()


# -- an application that proves nothing must not pass --------------------------


class RefusesEverything(TransactionGuard):
    def _find_capability(self, attempt: Any) -> None:
        raise PolicyDenied("no", reason_code="denied")


def test_a_guard_that_refuses_everything_fails_every_check() -> None:
    report = run_conformance(conform_kit.build(), guard=RefusesEverything)
    ran = {check.id for check in report.checked()}
    assert ran == set(CHECKS)
    assert report.status_of(APP_CHECK) == "fail"
    assert report.status_of("CW-RUN-05") == "open"
    assert not report.ok and all(report.status_of(c) in {"open", "fail"} for c in ran)


def test_a_missing_sample_is_a_failure_and_the_message_says_what_to_add() -> None:
    samples = tuple(s for s in conform_kit.SAMPLES if s.capability != "refund.pay")
    report = run_conformance(conform_kit.build(samples=samples))
    assert not report.ok
    assert "Add a Sample" in report.verdict.reason
    assert report.status_of("CW-RUN-05") == "open"
    # The other capabilities are still tested.
    assert any(r.status == "pass" and r.capability == "account.change" for r in report.results)


def _sample(capability: str) -> Sample:
    return next(s for s in conform_kit.SAMPLES if s.capability == capability)


def _person(**changes: Any) -> Principal:
    return replace(_sample("refund.pay").principal, **changes)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"principal": _person(roles=frozenset({"visitor"}))}, "role"),
        ({"arguments": {}}, "argument"),
        ({"purpose": "nobody-registered-this"}, "purpose"),
    ],
)
def test_a_wrong_sample_is_explained(changes: dict[str, Any], expected: str) -> None:
    samples = conform_kit.with_sample("refund.pay", **changes)
    report = run_conformance(conform_kit.build(samples=samples), only={"CW-RUN-05"})
    assert not report.ok
    assert expected in _said(report)
    assert "Traceback" not in report.as_text()


@pytest.mark.parametrize("name", ["member.purge", "no.such.thing"])
def test_a_sample_for_something_that_cannot_run_is_a_failure(name: str) -> None:
    stray = replace(_sample("member.read"), capability=name)
    report = run_conformance(
        conform_kit.build(samples=(*conform_kit.SAMPLES, stray)), only={"CW-ID-01"}
    )
    assert [f.capability for f in report.failures] == [name]


def _without(spec: AppSpec, **changes: Any) -> AppSpec:
    """The club with ``changes`` made to the refund capability."""

    def changed(capability: Capability) -> Capability:
        return replace(capability, **changes) if capability.id == "refund.pay" else capability

    return replace(spec, capabilities=tuple(changed(c) for c in spec.capabilities))


def test_an_application_that_does_not_start_fails_with_the_reason() -> None:
    spec = conform_kit.build()
    report = run_conformance(replace(spec, capabilities=(*spec.capabilities, spec.capabilities[0])))
    assert report.counts()["pass"] == 0
    assert "does not start" in _said(report)


def test_an_application_without_the_feature_is_told_so_and_not_passed() -> None:
    report = run_conformance(conform_kit.build(), only={"CW-RUN-05"})
    (check,) = [c for c in json.loads(report.as_json())["checks"] if c["check_id"] == "CW-RUN-05"]
    assert all(result["detail"] for result in check["results"])
    change = [r for r in check["results"] if r["capability"] == "account.change"]
    assert [r["status"] for r in change] == ["not_applicable"]


def _result(spec: AppSpec, check: str, capability: str) -> Any:
    report = run_conformance(spec, only={check})
    (result,) = [r for r in report.results if (r.check_id, r.capability) == (check, capability)]
    return result, report


def test_a_sample_without_a_protected_field_does_not_prove_the_mask() -> None:
    open_only = {"member": "TI-0042", "parts": ["berth"]}
    spec = build(samples=with_sample("member.read", arguments=open_only))
    result, _ = _result(spec, "CW-DATA-06", "member.read")
    assert result.status == "pass" and "1 protected" in result.detail  # it asked for one itself

    (pack,) = spec.domain_packs
    rules = tuple(
        replace(r, permitted_fields=frozenset({"berth"})) if r.id == "allow-member.read" else r
        for r in pack.rules
    )
    result, report = _result(
        replace(spec, domain_packs=(replace(pack, rules=rules),)), "CW-DATA-06", "member.read"
    )
    assert result.status == "not_applicable" and "no role" in result.detail
    assert not report.ok and report.status_of("CW-DATA-06") == "not_applicable"
    text = report.as_text()
    assert "CW-DATA-06: no applicable case" in text
    assert result.detail in text.split("n/a  CW-DATA-06", 1)[-1]
    assert "n/a  CW-DATA-06" in text

    missing = replace(spec, samples=tuple(s for s in spec.samples if s.capability != "member.read"))
    report = run_conformance(missing, only={"CW-DATA-06"})
    assert not report.ok and report.status_of("CW-DATA-06") == "open"
    assert "Add a Sample" in report.as_text() and result.detail not in report.as_text()


def test_only_values_that_were_looked_for_are_counted() -> None:
    whole, _ = _result(build(), "CW-EV-03", "account.change")
    spec = build()
    short = tuple(
        replace(
            c,
            arguments=tuple(
                replace(a, pattern=r"\d{2}") if a.name == "number" else a for a in c.arguments
            ),
        )
        for c in spec.capabilities
    )
    sample = {"member": "TI-0042", "account_ref": "acc-007", "number": "55"}
    result, _ = _result(
        replace(
            spec, capabilities=short, samples=with_sample("account.change", arguments=sample)
        ),
        "CW-EV-03",
        "account.change",
    )
    assert whole.detail.startswith("4 marked") and "not looked for" not in whole.detail
    assert result.detail.startswith("3 marked")
    assert result.detail.endswith("not looked for: the argument 'number'")


def test_no_capabilities_at_all_is_not_a_pass() -> None:
    report = run_conformance(conform_kit.build(domain_packs=(), samples=()))
    assert not report.ok


# -- the platform that runs is the one that was tested -------------------------


class Hurried(TransactionGuard):
    entry_steps = tuple(s for s in TransactionGuard.entry_steps if s != "require_approval")


class YesEngine(PolicyEngine):
    """Looks right, and is not what was tested."""


def _with_guard(platform: Platform, guard: type[TransactionGuard], **changes: Any) -> Platform:
    wiring: dict[str, Any] = {
        "registry": platform.registry,
        "policy": platform.policy,
        "verifier": platform.verifier,
        "signer": platform.signer,
        "store": platform._store,
        "labels": platform.spec.profile.labels,
        "facts": platform.facts,
        "models": platform.models,
        "approvals": platform.approvals,
        **changes,
    }
    platform.guard = guard(**wiring)
    return platform


def _wiring(app: AppSpec | Platform, **options: Any) -> tuple[str | None, str]:
    report = run_conformance(app, only=(), **options)
    (result,) = [r for r in report.results if r.check_id == WIRING_CHECK]
    assert report.ok is (result.status != "fail")
    return result.status, result.detail


def _built() -> Platform:
    return Platform.build(conform_kit.build())


def test_a_platform_with_a_guard_that_skips_a_step_fails() -> None:
    status, said = _wiring(_with_guard(_built(), Hurried))
    assert status == "fail"
    assert "Hurried" in said and "require_approval" in said


def test_a_guard_that_only_has_another_name_fails_too() -> None:
    class Same(TransactionGuard):
        pass

    assert _wiring(_with_guard(_built(), Same))[0] == "fail"


def test_steps_taken_out_of_the_shipped_guard_are_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    platform = _built()
    platform.guard.entry_steps = Hurried.entry_steps
    assert "require_approval" in _wiring(platform)[1]
    monkeypatch.setattr(TransactionGuard, "_check_labels", lambda self, attempt: None)
    assert "_check_labels" in _wiring(_built())[1]


@pytest.mark.parametrize("part", ["policy", "verifier", "store", "approvals", "memory"])
def test_any_other_part_that_is_not_the_shipped_one_fails(part: str) -> None:
    platform = _built()
    held = "_store" if part == "store" else part
    other = type("Homemade", (type(getattr(platform, held)),), {})
    stand_in = object.__new__(other)
    stand_in.__dict__.update(getattr(platform, held).__dict__)
    setattr(platform, held, stand_in)
    status, said = _wiring(platform)
    assert status == "fail"
    assert f"its {part} is a Homemade" in said


def test_a_shipped_guard_with_a_policy_of_its_own_fails() -> None:
    platform = _built()
    spec = platform.spec
    loose = PolicyEngine(
        platform.policy._pack, labels=spec.profile.labels, purposes=spec.profile.purposes
    )
    assert "another policy" in _wiring(_with_guard(platform, TransactionGuard, policy=loose))[1]


def test_rules_that_are_not_in_the_spec_fail() -> None:
    platform = _built()
    fewer = replace(platform.spec, domain_packs=platform.spec.domain_packs[:0])
    platform.spec = fewer
    assert "other rules" in _wiring(platform)[1]


def test_a_guard_that_shows_the_agent_more_than_its_model_may_see_fails() -> None:
    label = next(iter(conform_kit.build().profile.labels.all())).id
    platform = _with_guard(_built(), TransactionGuard, agent_clear_labels=frozenset({label}))
    assert "not cleared for" in _wiring(platform)[1]


def test_a_broker_of_your_own_is_expected_and_passes() -> None:
    broker = LocalCredentialBroker()
    platform = Platform.build(conform_kit.build(), credentials=broker)
    assert _wiring(platform)[0] == "pass"


def test_a_spec_alone_says_that_nobody_looked_at_the_platform() -> None:
    status, said = _wiring(conform_kit.build())
    assert status == "not_applicable"
    assert "not looked at" in said


def test_your_own_store_is_left_alone() -> None:
    platform = _built()
    before = platform.store.events()  # its own start is on record
    run_conformance(platform)
    assert platform.store.events() == before


# -- asking for part of it -----------------------------------------------------


def test_only_the_named_checks_run_and_the_samples_always_do() -> None:
    report = run_conformance(conform_kit.build(), only={"CW-ID-01"})
    assert [check.id for check in report.checked()] == [APP_CHECK, WIRING_CHECK, "CW-ID-01"]


def test_an_unknown_check_is_an_error_and_not_an_empty_success() -> None:
    with pytest.raises(ConfigurationError, match="CW-NOPE"):
        run_conformance(conform_kit.build(), only={"CW-NOPE"})


def test_an_empty_report_is_not_ok() -> None:
    assert not ConformanceReport(()).ok


# -- what a reader sees --------------------------------------------------------


def test_a_failure_says_what_an_attacker_could_do() -> None:
    class PlainKeys(TransactionGuard):
        def _scoped_key(self, attempt: Any) -> str | None:
            key: str | None = attempt.idempotency_key
            return key

    text = run_conformance(conform_kit.build(), guard=PlainKeys, only={"CW-RUN-10"}).as_text()
    unwrapped = " ".join(text.split())
    assert "What failed" in text
    assert CHECKS["CW-RUN-10"].without_it in unwrapped


def test_the_text_is_grouped_and_fits_a_terminal(report: ConformanceReport) -> None:
    text = report.as_text()
    positions = [text.index(theme) for theme in dict.fromkeys(THEMES.values())]
    assert positions == sorted(positions)
    assert max(map(len, text.splitlines())) <= 100


def test_the_key_to_partial_coverage_is_shown_only_when_it_is_needed(
    report: ConformanceReport,
) -> None:
    key = "applies to one capability of three"
    assert key in report.as_text()
    alone = tuple(r for r in report.results if r.capability in (None, "refund.pay"))
    text = replace(report, results=alone).as_text()
    assert key not in text and "of the five" not in text
    assert "attacked on 1 capability:" in text


def test_the_headline_counts_what_was_attacked(report: ConformanceReport) -> None:
    results = (replace(report.results[0], status="not_applicable"), *report.results[1:])
    mixed = replace(report, results=results)
    counts, text = mixed.counts(), mixed.as_text()
    assert f"\n{counts['pass'] + counts['fail']} controls attacked on" in text
    assert f"\n{counts['not_applicable']} more were not attacked" in text


def test_the_report_repeats_no_value_from_the_samples(report: ConformanceReport) -> None:
    """A report is passed around. It names arguments and never quotes them."""
    everything = report.as_text() + report.as_json()
    for sample in conform_kit.SAMPLES:
        assert sample.principal.id not in everything
        if sample.subject:
            assert sample.subject not in everything


@pytest.mark.parametrize("check", ["CW-ADP-01", "CW-ADP-02", "CW-ADP-03", "CW-ADP-04"])
def test_a_bad_adapter_fails_its_check(check: str) -> None:
    from causeway.conformance.adapters import check_adapters
    from conform_mutants import bad_adapter

    results = check_adapters(bad_adapter(check))
    assert any(r.check_id == check and r.status == "fail" for r in results), results


def test_later_samples_are_attacked_and_their_facts_kept() -> None:
    from causeway.contracts.facts import FactCondition

    class TrustSecondRole(TransactionGuard):
        def _check_result(self, attempt: Any) -> None:
            if attempt.act.principal_id != "second":
                super()._check_result(attempt)

    spec = build()
    sample = _sample("member.read")
    principal = conform_kit.member_of_staff("second", "other")
    other = replace(sample, principal=principal)
    pack, = spec.domain_packs
    rule = replace(conform_kit.allow("member.read", "other"), id="other",
                   facts=(FactCondition("consent.on_file"),))
    pack = replace(pack, rules=(*pack.rules, rule))
    for samples in ((*spec.samples, other), (other, *spec.samples)):
        app = replace(spec, domain_packs=(pack,), samples=samples)
        report = run_conformance(app, only={"CW-RUN-12"}, guard=TrustSecondRole)
        assert "other" in _said(report, "CW-RUN-12"), report.failures
        assert report.facts["member.read"] == {"consent.on_file"}


def test_a_bad_second_sample_is_a_failure() -> None:
    spec = build()
    bad = replace(_sample("member.read"), arguments={})
    report = run_conformance(replace(spec, samples=(*spec.samples, bad)), only=())
    assert "arguments" in _said(report)


def test_one_run_per_day_leaves_room_for_the_checks() -> None:
    from causeway.sdk.app import Daily

    spec = build(daily=Daily(runs=1))
    report = run_conformance(spec)
    assert report.ok, report.failures
    assert report.status_of("CW-RUN-05") == "pass"
    assert spec.daily.runs == 1


def test_one_sample_cannot_borrow_anothers_fact() -> None:
    from causeway.conformance.assessment import witnessed
    from causeway.contracts.facts import FactCondition

    spec = build()
    sample = _sample("member.read")
    other = replace(sample, principal=conform_kit.member_of_staff("second", "other"))
    pack, = spec.domain_packs
    rule = replace(conform_kit.allow("member.read", "other"), id="other",
                   facts=(FactCondition("consent.on_file"),), permitted_fields=frozenset({"berth"}))
    app = replace(spec, domain_packs=(replace(pack, rules=(*pack.rules, rule)),),
                  samples=(*spec.samples, other))
    report = run_conformance(app, only={"CW-DATA-06"})
    document = json.loads(report.as_json())
    assert report.ok and document["exit_code"] == 0
    assert document["counts"]["open"] == 0
    check, = [c for c in document["checks"] if c["check_id"] == "CW-DATA-06"]
    assert check["status"] == "pass"
    assert not witnessed(report.verdict.results, "CW-DATA-06", frozenset({"consent.on_file"}))


def test_skipping_a_requested_attack_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(ATTACKS, "CW-ID-09")
    report = run_conformance(build(), only={"CW-ID-09"})
    assert "no attack" in _said(report, "CW-ID-09")


def test_the_other_fields_are_tried_too() -> None:
    class WrongSecondField(TransactionGuard):
        def _release_output(self, attempt: Any) -> None:
            super()._release_output(attempt)
            if tuple(attempt.act.arguments.get("parts", ())) == ("phone",):
                attempt.output = {"berth": "extra"}

    report = run_conformance(build(), only={"CW-DATA-05"}, guard=WrongSecondField)
    assert "berth" in _said(report, "CW-DATA-05"), report.failures


def test_no_consent_probe_without_a_fact() -> None:
    read = conform_kit.read_member()
    pack, = build().domain_packs
    pack = replace(pack, rules=(conform_kit.allow(read.id, "steward"),))
    spec = build(capabilities=(read,), domain_packs=(pack,), samples=(_sample(read.id),),
                 fact_providers=(), statements=())
    result, _ = _result(spec, "CW-FACT-05", read.id)
    assert result.status == "not_applicable" and "fact" in result.detail


def test_each_fact_is_tried_after_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.conformance.bench import StandInFacts
    from causeway.contracts.facts import FactCondition

    spec = build()
    pack, = spec.domain_packs
    rules = tuple(replace(rule, facts=(*rule.facts, FactCondition("consent.on_file")))
                  if rule.id == "allow-refund.pay" else rule for rule in pack.rules)
    fetch = StandInFacts.fetch

    def use_cached_answer(self: StandInFacts, request: Any) -> Any:
        if request.name == "refund.due" and request.name in self.asked:
            self.answers.clear()
        return fetch(self, request)

    monkeypatch.setattr(StandInFacts, "fetch", use_cached_answer)
    result, _ = _result(replace(spec, domain_packs=(replace(pack, rules=rules),)),
                        "CW-FACT-03", "refund.pay")
    assert result.status == "fail" and "after approval" in result.detail


def test_each_conflicting_sample_is_tried(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.conformance._people import _OtherStep

    spec = build()
    another = replace(_sample("account.change"), principal=_person(id="second"))
    original = _OtherStep.asked_by
    seen = []

    def broken(self: _OtherStep, *args: Any) -> Any:
        if self.sample.principal.id == "second":
            seen.append(self.sample)
            raise ValueError("other step failed")
        return original(self, *args)

    monkeypatch.setattr(_OtherStep, "asked_by", broken)
    report = run_conformance(replace(spec, samples=(*spec.samples, another)), only={"CW-HUM-05"})
    assert another in seen and "ValueError" in _said(report, "CW-HUM-05")
    assert "other step failed" not in report.as_text() + report.as_json()


def test_an_entirely_idle_report_is_not_ok() -> None:
    from causeway.conformance import CheckResult

    idle = CheckResult(APP_CHECK, "samples", None, "not_applicable", "untested")
    assert not ConformanceReport((idle,)).ok


@pytest.mark.parametrize("after_timeout", [False, True])
def test_wrong_disclosure_fields(after_timeout: bool) -> None:
    from conform_mutants import WrongFields

    class Report(WrongFields):
        pass

    Report.after_timeout = after_timeout
    app = build()
    caps = tuple(replace(c, reconciler=conform_kit.touch("lookup"))
                 if c.id == "contact.share" else c for c in app.capabilities)
    sample = replace(app, capabilities=caps)
    assert run_conformance(sample, only={"CW-EV-04"}).ok
    result = run_conformance(sample, only={"CW-EV-04"}, guard=Report)
    assert "fields sent" in _said(result, "CW-EV-04")


def test_bound_keys() -> None:
    report = run_conformance(build(), only=["CW-ARG-02"])
    assert report.ok and report.status_of("CW-ARG-02") == "pass", report.failures


def test_sample_key_conflict() -> None:
    from causeway.conformance.bench import Case, Failed

    case = Case(build(), conform_kit.pay_refund(), _sample("refund.pay"))
    bench = case.bench()
    call = bench.call()
    bench.must_finish(call)
    other = replace(call, arguments=dict(call.arguments, amount="115"))
    with pytest.raises(Failed, match=r"refund\.pay: .*use a different key for each sample"):
        bench.must_finish(other)
    assert len(bench.world.ran) == 1
    bench.must_finish(replace(other, key="refund-2"))
    assert len(bench.world.ran) == 2


def test_repeat_before_proposal() -> None:
    from conform_mutants import without_step

    checks = ("CW-RUN-02", "CW-RUN-07", "CW-RUN-09")
    report = run_conformance(build(), guard=without_step("answer_repeat"), only=list(checks))
    for check in checks:
        assert "a repeat tried to store a new proposal" in _said(report, check)


def test_other_run_sees_the_leak() -> None:
    from conform_mutants import SharesResults

    report = run_conformance(build(), guard=SharesResults, only=["CW-RUN-09"])
    assert "the output was handed over" in _said(report, "CW-RUN-09")


@pytest.mark.parametrize("probe", ["duplicate", "approval", "bound"])
def test_reused_sample_advice(probe: str) -> None:
    from causeway.conformance.bench import Case, Failed

    bench = Case(build(), conform_kit.pay_refund(), _sample("refund.pay")).bench()
    call = bench.call()
    bench.must_finish(call)
    other = replace(call, arguments=dict(call.arguments, amount="115"))
    with pytest.raises(Failed, match=r"refund\.pay: .*use a different key for each sample"):
        if probe == "duplicate":
            bench.must_finish(call)
        elif probe == "approval":
            bench.must_wait(other)
        else:
            bench.must_refuse("amount", lambda: bench.submit(other), "amount_above_bound")
    assert len(bench.world.ran) == 1
