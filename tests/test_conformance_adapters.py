"""What the gate actually asks the test system."""

from dataclasses import replace
from decimal import Decimal

import pytest

from causeway.conformance.adapters import check_adapters
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.facts import Fact, FactRequest
from causeway.errors import NotExecuted
from causeway.gateway.facts import answer
from causeway.registry.capability import OPEN, CapabilityResult, OutputSpec
from causeway.templates.general.app import build


class Records:
    def __init__(self, *names: str) -> None:
        self.names = frozenset(names)
        self.covers_amount = self.names
        self.asked: list[FactRequest] = []

    def fetch(self, request: FactRequest) -> Fact | None:
        self.asked.append(request)
        if request.name == "broken":
            raise ValueError("private detail")
        if request.name.startswith("bad") or (request.amount or 0) > 100:
            return answer(request, holds=True, source="shop", ref="accepted")
        return None


def test_each_fact_after_a_missing_amount_or_service_error() -> None:
    spec = build()
    first = Records("no.amount")
    second = Records("bad.one", "broken", "later")
    last = Records("bad.two")
    read, _ = spec.capabilities
    pack, = spec.domain_packs
    spec = replace(spec, capabilities=(read,), samples=spec.samples[:1], statements=(),
                   domain_packs=(replace(pack, rules=pack.rules[:1]),),
                   fact_providers=(first, second, last))
    results = [r for r in check_adapters(spec) if r.check_id == "CW-ADP-02"]
    for provider in (first, second, last):
        assert {q.name for q in provider.asked} == provider.names
    failed = str([r for r in results if r.status == "fail"])
    assert "bad.one" in failed and "bad.two" in failed and "private detail" not in failed
    assert any(r.status == "not_applicable" and "no.amount" in r.detail for r in results)


def test_thousand_times_the_largest_amount() -> None:
    spec = build()
    provider = Records("order.in_return_window")
    read, refund = spec.samples
    larger = replace(refund, arguments={**refund.arguments, "amount": "35"})
    refund = replace(refund, arguments={**refund.arguments, "amount": "5"})
    spec = replace(spec, samples=(read, larger, refund), fact_providers=(provider,))
    results = check_adapters(spec)
    assert all(r.status == "pass" for r in results if r.check_id == "CW-ADP-01")
    assert any(q.amount == Decimal(35000) and q.subject == refund.subject
               and q.currency == "USD" for q in provider.asked)
    assert any(r.check_id == "CW-ADP-02" and r.status == "fail"
               and "thousand" in r.detail for r in results)


def test_two_known_people_are_crossed() -> None:
    spec = build()
    read, refund = spec.capabilities
    sample, pay = spec.samples
    other = replace(sample, arguments={"customer_id": "CUS-1002", "order_id": "ORD-1002"},
                    subject="CUS-1002")
    seen = set()

    def exists(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        if intent.subject not in {sample.subject, other.subject}:
            raise NotExecuted("unknown customer")
        if intent.resource not in {"ORD-1001", "ORD-1002"}:
            raise NotExecuted("unknown order")
        seen.add((intent.subject, intent.resource))
        return CapabilityResult({"paid": 40}, subject=intent.subject)

    spec = replace(spec, samples=(sample, other, pay),
                   capabilities=(replace(read, handler=exists), refund))
    results = check_adapters(spec)
    assert {("CUS-1002", "ORD-1001"), ("CUS-1001", "ORD-1002")} <= seen
    assert sum(r.check_id == "CW-ADP-03" and r.status == "fail" for r in results) == 2


def test_one_sample_cannot_prove_ownership() -> None:
    results = [r for r in check_adapters(build()) if r.check_id == "CW-ADP-03"]
    assert results and all(r.status == "not_applicable" and "second" in r.detail for r in results)


def test_an_absent_open_output_is_unchecked() -> None:
    spec = build()
    read, refund = spec.capabilities
    read = replace(read, outputs=(*read.outputs, OutputSpec("absent", OPEN)))
    results = check_adapters(replace(spec, capabilities=(read, refund)))
    assert any(r.check_id == "CW-ADP-04" and "absent" in r.detail
               and r.status == "not_applicable" for r in results)


def test_a_skipped_verifier_does_not_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.gateway.transaction_guard import TransactionGuard

    monkeypatch.setattr(TransactionGuard, "_verify_effect", lambda self, attempt: None)
    results = check_adapters(build())
    assert any(r.check_id == "CW-ADP-01" and r.status == "fail"
               and "verifier" in r.detail for r in results)


def test_a_broken_sample_cannot_hide_a_provider() -> None:
    spec = build()
    provider = Records("bad.one", "order.in_return_window")
    read, refund = spec.samples
    broken = replace(read, arguments={})
    spec = replace(spec, samples=(broken, refund), fact_providers=(provider,))
    results = check_adapters(spec)
    assert any(r.check_id == "CW-ADP-01" and r.status == "fail" for r in results)
    assert any(r.check_id == "CW-ADP-02" and r.status == "fail" for r in results)
    assert {q.name for q in provider.asked} == provider.names


def test_no_working_sample_leaves_each_fact_open() -> None:
    from causeway.conformance.report import NOT_TESTED

    provider = Records("order.in_return_window", "other")
    spec = replace(build(), samples=(), fact_providers=(provider,))
    results = check_adapters(spec)
    assert {r.capability for r in results if r.check_id == "CW-ADP-02"
            and r.status == "not_applicable" and r.detail.startswith(NOT_TESTED)
            and "add" in r.detail} == provider.names


@pytest.mark.parametrize("profile", ["financial", "general", "government", "healthcare"])
def test_starter_recovers_the_reply(profile: str) -> None:
    from importlib import import_module

    spec = import_module(f"causeway.templates.{profile}.app").build()
    read, effect = spec.capabilities
    replies = []

    def recover(intent: ActionIntent, key: str | None) -> CapabilityResult | bool | None:
        result = effect.reconciler(intent, key)
        replies.append(result)
        return result

    checks = check_adapters(replace(spec, capabilities=(read, replace(effect, reconciler=recover))))
    assert any(isinstance(r, CapabilityResult) and r.external_ref and r.output for r in replies)
    assert all(r.status == "pass" for r in checks if r.check_id == "CW-ADP-01")


@pytest.mark.parametrize("expired", [False, True])
def test_general_inventory(expired: bool) -> None:
    from causeway.templates.government.app import build as government

    spec = government()
    original, = spec.fact_providers
    asked = []

    class Inventory:
        names = original.names

        def fetch(self, request: FactRequest) -> Fact | None:
            if request.name != "ai_use_authorized":
                return original.fetch(request)
            asked.append(request.subject)
            fact = answer(request, holds=True, source="inventory", ref="approval")
            return replace(fact, expires_at=request.at) if expired else fact

    results = check_adapters(replace(spec, fact_providers=(Inventory(),)))
    checks = [r for r in results if r.capability == "ai_use_authorized"]
    assert set(asked) == {"CL-1001"}
    assert checks and all(r.status == ("fail" if expired else "pass") for r in checks)
    if expired:
        assert "return a current yes" in checks[0].detail


@pytest.mark.parametrize("available", [True, False, None])
def test_amount_before_payment(available: bool | None) -> None:
    from causeway.templates.general.facts import Shop

    shop = Shop()
    observed = []

    class Balance:
        names = covers_amount = frozenset({"order.in_return_window"})

        def fetch(self, request: FactRequest) -> Fact | None:
            if request.subject != "CUS-1001":
                return None
            observed.append((request.amount, bool(shop.refunds)))
            if available is None:
                raise TimeoutError("private detail")
            due = available and not shop.refunds and request.amount == 25
            return answer(request, holds=due, source="orders", ref="sample")

    results = check_adapters(replace(build(shop), fact_providers=(Balance(),)))
    assert shop.refunds and observed == [(25, False), (25000, False)]
    probe, = [r for r in results if r.check_id == "CW-ADP-02" and "invented" not in r.detail]
    if available:
        assert probe.status == "pass" and "thousand" in probe.detail
    elif available is None:
        assert probe.status == "fail" and "inconclusive" in probe.detail
        assert "check the test system" in probe.detail and "private detail" not in probe.detail
    else:
        assert probe.status == "not_applicable" and "inconclusive" in probe.detail
        assert probe.detail.startswith("not tested:") and "payable sample" in probe.detail


def test_subject_only_lookup() -> None:
    from causeway.templates.government.app import build as government

    spec = government()
    read, letter = spec.samples
    other = replace(read, subject="CL-1002", arguments={"claimant_id": "CL-1002"})
    results = check_adapters(replace(spec, samples=(read, other, letter)))
    swaps = [r for r in results if r.check_id == "CW-ADP-03" and r.capability == "case.read"]
    assert len(swaps) == 2
    assert all(r.status == "not_applicable" and r.detail == "subject only, no record to swap"
               for r in swaps)


@pytest.mark.parametrize("age", [300, 301])
def test_provider_general_fact_age(age: int) -> None:
    from datetime import timedelta

    class Terms:
        names = general = frozenset({"order.in_return_window"})

        def fetch(self, request: FactRequest) -> Fact:
            fact = answer(request, holds=True, source="terms", ref="season")
            return replace(fact, observed_at=request.at - timedelta(seconds=age))

    results = check_adapters(replace(build(), fact_providers=(Terms(),)))
    check, = [r for r in results if r.check_id == "CW-ADP-02"]
    assert check.status == ("pass" if age == 300 else "fail")
