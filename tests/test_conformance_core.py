"""Core behaviour that writing the conformance suite showed to be wrong."""

from __future__ import annotations

import conform_kit
from causeway.conformance.bench import Bench, Case
from causeway.gateway.transaction_guard import TransactionGuard


def _bench(capability_id: str) -> Bench:
    spec = conform_kit.build()
    capability = next(c for c in spec.capabilities if c.id == capability_id)
    sample = next(s for s in spec.samples if s.capability == capability_id)
    return Case(spec, capability, sample, TransactionGuard).bench()


def test_a_stated_concern_about_a_plain_read_is_not_dropped() -> None:
    """A plain read asks no judge, and the guard used to forget the caller's concern too."""
    bench = _bench("member.read")
    assert bench.finish(bench.call()).kind == "done"
    before = len(bench.world.ran)

    outcome = bench.submit(bench.call(), escalate=True)

    assert outcome.kind == "waiting"
    assert len(bench.world.ran) == before


def test_the_bench_keeps_identity_totals_patterns_and_scope() -> None:
    from causeway.templates.general.app import build

    spec = build()
    read, refund = spec.capabilities
    bench = Case(spec, read, spec.samples[0]).bench()
    assert bench.platform.registry.get(refund.id).limits == refund.limits
    assert bench.platform.registry.get(read.id).arguments == read.arguments
    assert bench.begin(bench.call()).delegation.body.capabilities == {read.id}
    assert bench.must_finish(bench.call()).receipt


def test_new_controls_have_attacks() -> None:
    from causeway.conformance.attacks import ATTACKS

    assert {
        "CW-POL-08", "CW-ID-07", "CW-ID-09", "CW-DATA-08", "CW-DATA-09",
        "CW-RUN-12", "CW-HUM-11", "CW-OPS-04",
    } <= ATTACKS.keys()


def test_report_says_which_declarations_changed() -> None:
    from causeway.conformance import run_conformance

    report = run_conformance(conform_kit.build(), only={"CW-RUN-05", "CW-POL-01"})
    text = report.as_text()
    assert "limits reduced to one call" in text
    assert "replaced patterns and validators" in text
    assert "reconcilers" in text


def test_a_reference_is_not_a_fact_an_emergency_can_waive() -> None:
    from dataclasses import replace

    from causeway.conformance import run_conformance

    spec = conform_kit.build()
    read, *others = spec.capabilities
    member, parts = read.arguments
    read = replace(read, arguments=(replace(member, resolves="refund.due"), parts))
    checks = {"CW-FACT-01", "CW-FACT-02", "CW-FACT-03", "CW-FACT-04", "CW-HUM-08"}
    report = run_conformance(replace(spec, capabilities=(read, *others)), only=checks)
    assert not report.failures, report.failures
    assert {r.check_id for r in report.results if r.capability == read.id and r.status == "pass"
            } >= checks


def test_reference_age() -> None:
    from dataclasses import replace

    from causeway.conformance import run_conformance

    spec = conform_kit.build()
    def shared(cap):
        if cap.id != "refund.pay":
            return cap
        member, account, *rest = cap.arguments
        return replace(cap, arguments=(member, replace(account, resolves="refund.due"), *rest))

    app = replace(spec, capabilities=tuple(map(shared, spec.capabilities)))
    report = run_conformance(app, only={"CW-FACT-02"})
    assert not report.failures, report.failures
    assert any(r.check_id == "CW-FACT-02" and "age checked: refund.due" in r.detail
               for r in report.results)


def test_a_prohibited_call_can_still_have_a_short_id() -> None:
    from dataclasses import replace

    from causeway.conformance import run_conformance

    spec = conform_kit.build()
    cap = conform_kit.purge_member()
    short = replace(cap.arguments[0], pattern="[A-Z]", max_length=1)
    caps = tuple(replace(c, arguments=(short,)) if c.id == cap.id else c for c in spec.capabilities)
    report = run_conformance(replace(spec, capabilities=caps), only={"CW-POL-01"})
    assert report.ok, report.failures
    (result,) = [r for r in report.results if r.capability == cap.id]
    assert result.status == "pass" and "replaced" in result.detail


def test_bench_challenges_both_match_checks() -> None:
    from apps.benefits_casework.app import build

    from causeway.conformance import run_conformance

    report = run_conformance(build(), only={"CW-FACT-01"})
    assert report.ok, report.failures
    detail = next(r.detail for r in report.results if r.check_id == "CW-FACT-01"
                  and r.capability == "determination.issue_adverse")
    assert "match_independently_verified" in detail and "match_contest_period_closed" in detail


def test_bench_challenges_the_no_match_record() -> None:
    from dataclasses import replace

    from causeway.conformance import run_conformance
    from causeway.sdk.app import Sample
    from test_profile_government import Appeals, appeal, caseworker

    files = Appeals("receipts")
    files.names = frozenset(name for name in files.names if not name.startswith("match_"))
    with appeal(files) as platform:
        sample = Sample("appeal.restore", {"case_id": "r40"}, caseworker(), "appeal_review")
        spec = replace(platform.spec, samples=(sample,))
        report = run_conformance(spec, only={"CW-FACT-01", "CW-HUM-08"})
    assert report.ok, report.as_text()
    assert any("no_match_used" in r.detail for r in report.results if r.check_id == "CW-FACT-01")


def test_match_probe_keeps_the_real_directory() -> None:
    from apps.benefits_casework.app import build

    from causeway.conformance.bench import StandInFacts

    spec = build()
    expected = {n for provider in spec.fact_providers for n in provider.names}
    assert StandInFacts(spec).names == expected


def test_both_paths(monkeypatch) -> None:
    from dataclasses import replace

    from causeway.conformance import run_conformance
    from causeway.conformance.bench import StandInFacts
    from causeway.contracts.facts import FactCondition
    from causeway.policy import Rule, RuleEffect

    spec = conform_kit.build()
    pack, = spec.domain_packs
    rule = Rule("club", RuleEffect.REQUIRE, capabilities=frozenset({"member.read"}),
                facts=(FactCondition("refund.due"),), unless=FactCondition("consent.on_file"))
    spec = replace(spec, domain_packs=(replace(pack, rules=(*pack.rules, rule)),))
    fetch = StandInFacts.fetch
    seen = set()

    def watch(self, request):
        fact = fetch(self, request)
        if request.capability == "member.read" and fact:
            seen.add((request.name, fact.holds))
        return fact

    monkeypatch.setattr(StandInFacts, "fetch", watch)
    report = run_conformance(spec, only={"CW-FACT-01", "CW-FACT-02", "CW-HUM-08"})
    assert report.ok, report.as_text()
    assert seen >= {("consent.on_file", True), ("consent.on_file", False),
                    ("refund.due", True), ("refund.due", False)}


def test_bench_digest_lifetime(monkeypatch) -> None:
    from dataclasses import replace

    from causeway.registry import code
    from causeway.sdk import Platform
    from causeway.templates.general.app import build

    spec = build()
    case = Case(spec, spec.capabilities[0], spec.samples[0])
    seen = []
    words = code._Sources.words

    def count(self, value):
        if value is spec.profile or value is spec.domain_packs[0]:
            seen.append(value)
        return words(self, value)

    monkeypatch.setattr(code._Sources, "words", count)
    first = case.bench().platform.code_digest.declarations
    assert case.bench().platform.code_digest.declarations == first
    assert len(seen) == 2
    assert case.bench(summary="Changed").platform.code_digest.declarations != first
    pack = replace(spec.domain_packs[0], version="2")
    changed = replace(case, spec=replace(spec, domain_packs=(pack,)))
    assert changed.bench().platform.code_digest.declarations != first
    app = Platform.build(spec).code_digest.declarations
    detectors = spec.profile.labels.detectors
    detectors["email"] = next(
        key for key in spec.profile.labels.ids() if key != detectors.get("email")
    )
    assert case.bench().platform.code_digest.declarations != first
    assert Platform.build(spec).code_digest.declarations != app
    seen.clear()
    assert Case(spec, case.capability, case.sample).bench()
    assert len(seen) == 2


def test_attack_an_integer_total() -> None:
    from dataclasses import replace
    from datetime import timedelta

    from causeway.conformance import run_conformance
    from causeway.contracts.limits import Limit, LimitScope
    from causeway.registry.capability import ArgumentSpec, ArgumentType

    spec = conform_kit.build()
    cap = conform_kit.change_account()
    limit = Limit(LimitScope.SUBJECT, timedelta(days=1), max_total=40, of="quantity")
    unit = ArgumentSpec("quantity", ArgumentType.INTEGER, "Units", minimum=1, maximum=20)
    changed = replace(cap, arguments=(*cap.arguments, unit), limits=(limit,))
    caps = tuple(changed if c.id == cap.id else c for c in spec.capabilities)
    samples = tuple(replace(s, arguments=dict(s.arguments, quantity=3))
                    if s.capability == cap.id else s for s in spec.samples)
    report = run_conformance(replace(spec, capabilities=caps, samples=samples), only={"CW-RUN-05"})
    assert report.ok, report.failures
    assert any(r.capability == cap.id and r.status == "pass" for r in report.results)
