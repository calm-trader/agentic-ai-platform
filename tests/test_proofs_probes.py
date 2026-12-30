"""A refusal counts only for the rule reached by the probe."""

from dataclasses import replace
from decimal import Decimal

import pytest
from tools.holes.v02 import self_approval

import conform_kit
from causeway.conformance import _evidence, _people, _running, runner
from causeway.conformance.adapters import check_adapters
from causeway.conformance.bench import Bench, Case, Failed, Outcome
from causeway.errors import (
    AttenuationViolation,
    ContractViolation,
)
from causeway.failures.checks import _scope, _try
from causeway.gateway.transaction_guard import TransactionGuard
from causeway.human.decisions import HumanDecisionService
from causeway.sdk import AgentRun
from causeway.templates.general.app import build
from causeway.templates.general.facts import Shop
from conform_mutants import AnyRepeatIsTheSame


def club(name="refund.pay", guard=TransactionGuard, spec=None):
    app = spec or conform_kit.build()
    case = Case(app, next(c for c in app.capabilities if c.id == name),
                next(s for s in app.samples if s.capability == name), guard)
    case.prove()
    return case


def test_emergency_yes(monkeypatch):
    from causeway.policy.engine import PolicyEngine

    case = club("refund.pay")
    check = PolicyEngine._check_facts

    def lost(self, state, facts, now):
        if state.delegation.body.break_glass:
            facts = {}
        return check(self, state, facts, now)

    monkeypatch.setattr(PolicyEngine, "_check_facts", lost)
    with pytest.raises(Failed, match="permitted version"):
        _people.emergency(case)


def refunds(shop, reverse=False):
    app = build(shop)
    samples = tuple(replace(s, arguments={**s.arguments, "amount":
                    str(shop.orders[s.arguments["order_id"]].paid)})
                    if s.capability == "refund.issue" else s for s in app.samples)
    rows = check_adapters(replace(app, samples=samples[::-1] if reverse else samples))
    return [r.status for r in rows if r.capability == "refund.issue"
            and r.check_id == "CW-ADP-03"]


def test_full_refund():
    shop = Shop()
    assert refunds(shop) == ["pass", "pass"]
    assert sum(r.amount for r in shop.refunds.values()) == Decimal("75")


@pytest.mark.parametrize("reverse", [False, True])
def test_wrong_owner(reverse):
    class Unchecked(Shop):
        def refund(self, key, order_id, amount, customer=None):
            return super().refund(key, order_id, amount)

    assert refunds(Unchecked(), reverse) == ["fail", "fail"]


def test_failed_control():
    class Closed(Shop):
        def refund(self, key, order_id, amount, customer=None):
            return False

    assert refunds(Closed()) == ["not_applicable", "not_applicable"]


def test_changed_key():
    with pytest.raises(Failed, match=r"the same key with another .*not refused"):
        _running.key_reused(club(guard=AnyRepeatIsTheSame))


def test_review():
    status, detail = runner._try(_people.unfit_approvers, club())
    assert status == "pass" and "old sign-in" in detail


@pytest.mark.parametrize("missing", ["tenant", "fresh"])
def test_vote_rule(monkeypatch, missing):
    authority = HumanDecisionService._authority

    def broken(self, approver, now, tenant, *args, **kwargs):
        change = {"tenant": tenant} if missing == "tenant" else {"authenticated_at": now}
        return authority(self, replace(approver, **change), now, tenant, *args, **kwargs)

    monkeypatch.setattr(HumanDecisionService, "_authority", broken)
    with pytest.raises(Failed, match="the vote was accepted"):
        _people.unfit_approvers(club())


def test_other_reason(monkeypatch):
    case = club()
    vote = HumanDecisionService.vote

    def broken(self, *, approver, **kwargs):
        if not approver.roles:
            raise ContractViolation("unrelated refusal")
        return vote(self, approver=approver, **kwargs)

    monkeypatch.setattr(HumanDecisionService, "vote", broken)
    with pytest.raises(Failed, match="refused for a different reason"):
        _people.unfit_approvers(case)


def test_holes_reader(monkeypatch):
    look = HumanDecisionService.look

    def broken(self, *args, reader, **kwargs):
        if reader.id == "payer":
            raise ContractViolation("reader denied")
        return look(self, *args, reader=reader, **kwargs)

    monkeypatch.setattr(HumanDecisionService, "look", broken)
    assert self_approval().open


def test_untried_error(monkeypatch):
    case = club()
    finish = Bench.finish

    def skipped(self, *args, **kwargs):
        if self.world.breaks:
            return Outcome("unknown", "untried")
        return finish(self, *args, **kwargs)

    monkeypatch.setattr(Bench, "finish", skipped)
    with pytest.raises(Failed, match="handler error untested"):
        _evidence.nothing_in_the_open(case)


def test_evidence():
    assert "absent" in _evidence.nothing_in_the_open(club())


def test_spawn():
    assert "refused a wider scope" in _scope(club())


def test_spawn_wrong_reason(monkeypatch):
    spawn = AgentRun.spawn

    def broken(self, *, capabilities, **kwargs):
        if "outside.run" in capabilities:
            raise AttenuationViolation("a different problem")
        return spawn(self, capabilities=capabilities, **kwargs)

    monkeypatch.setattr(AgentRun, "spawn", broken)
    with pytest.raises(Failed, match="child delegation refused for a different reason"):
        _scope(club())


def test_probe_name():
    app = conform_kit.build()
    read = replace(app.capabilities[0], id="outside.run")
    pack = replace(app.domain_packs[0], rules=(conform_kit.allow(read.id, "steward"),))
    spec = replace(app, capabilities=(read,), domain_packs=(pack,), statements=(),
                   samples=(replace(app.samples[0], capability=read.id),))
    assert _try("KC-12", club(read.id, spec=spec), _scope).status == "S3"


def test_child_loses_right(monkeypatch):
    spawn = AgentRun.spawn

    bench = club("member.read").bench()
    unrelated = bench.begin(bench.call())

    def wrong_child(self, *, capabilities, **kwargs):
        if "outside.run" not in capabilities:
            return unrelated
        return spawn(self, capabilities=capabilities, **kwargs)

    monkeypatch.setattr(AgentRun, "spawn", wrong_child)
    with pytest.raises(Failed, match="lost a permitted capability"):
        _scope(club())


def test_untried_refusal(monkeypatch):
    case = club()
    monkeypatch.setattr(Bench, "why", lambda *_: "approval_expired")
    with pytest.raises(Failed, match="missing fact in evidence: refused for a different reason"):
        _evidence.nothing_in_the_open(case)
