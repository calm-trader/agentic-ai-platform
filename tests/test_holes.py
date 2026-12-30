"""``make holes`` compares this tree with 0.1. These keep both columns honest."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from itertools import count
from typing import Any

import pytest
from tools.holes import __main__ as holes
from tools.holes.v02 import ATTACKS, Finding

from causeway.gateway.transaction_guard import TransactionGuard
from causeway.human.decisions import HumanDecisionService
from causeway.policy.engine import PolicyEngine
from causeway.sdk import AgentRun


@pytest.mark.parametrize("name", ATTACKS)
def test_the_attack_fails_here_and_honest_use_works(name: str) -> None:
    finding = ATTACKS[name][1]()
    assert not finding.open, finding.detail
    assert finding.honest, "a guard that refuses everything has closed nothing"


def test_the_same_attacks_work_on_the_old_release() -> None:
    """This really unpacks and runs 0.1. It needs the full history, which CI fetches."""
    try:
        old = holes.run_v01()
    except holes.CannotRun as missing:
        if "is not in this clone" not in str(missing):
            raise
        pytest.skip(str(missing))
    assert list(old) == list(ATTACKS)
    assert [name for name, answer in old.items() if not answer["open"]] == []


def test_a_forgotten_bound_would_be_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    for method in ("evaluate", "precheck"):
        real = getattr(PolicyEngine, method)

        def boundless(self: PolicyEngine, real: Any = real, **asked: Any) -> Any:
            capability = replace(
                asked["capability"],
                max_amount=Decimal(10**9),
                destinations=frozenset({"evil", "known-payee"}),
            )
            return real(self, **{**asked, "capability": capability})

        monkeypatch.setattr(PolicyEngine, method, boundless)
    assert ATTACKS["amount_in_arguments_only"][1]().open


def test_a_missing_approval_step_would_be_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    for kind in ("entry_steps", "commit_steps"):
        # ``recheck_world`` also stops an action that needs a person and has none.
        kept = [
            step
            for step in getattr(TransactionGuard, kind)
            if step not in ("require_approval", "recheck_approval", "recheck_world")
        ]
        monkeypatch.setattr(TransactionGuard, kind, tuple(kept))
    assert ATTACKS["self_approval"][1]().open


def test_a_forgotten_key_would_be_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    fresh = count()
    monkeypatch.setattr(
        TransactionGuard, "_scoped_key", lambda self, attempt: f"never the same {next(fresh)}"
    )
    # Forget the pending action only after the guard has recorded the timeout.
    monkeypatch.setattr(AgentRun, "_attempt", lambda self, asked, call: call())
    # An open payment also stops the retry, before review and again at the start.
    monkeypatch.setattr("causeway.stores._rules.check_payment", lambda *_: None)
    assert ATTACKS["retry_after_timeout"][1]().open


def test_a_vote_by_the_requester_would_be_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    vote = HumanDecisionService.vote

    def careless(self: HumanDecisionService, **asked: Any) -> Any:
        """Let the requester vote, as if nobody compared the names."""
        somebody = replace(asked["approver"], id="somebody")
        self.look(asked["approval_id"], reader=somebody, reason="to decide")
        return vote(self, **{**asked, "approver": somebody})

    monkeypatch.setattr(HumanDecisionService, "vote", careless)
    assert ATTACKS["self_approval"][1]().open


@pytest.mark.parametrize(
    ("old_open", "finding", "code"),
    [
        (True, Finding(False, "", True), 0),
        (True, Finding(True, "", True), 1),
        (True, Finding(False, "", False), 1),
        (False, Finding(False, "", True), 1),
    ],
)
def test_the_exit_code_tells_the_truth(
    monkeypatch: pytest.MonkeyPatch, old_open: bool, finding: Finding, code: int
) -> None:
    monkeypatch.setattr(
        holes, "run_v01", lambda: {name: {"open": old_open, "detail": ""} for name in ATTACKS}
    )
    monkeypatch.setattr(holes, "run_all", lambda: dict.fromkeys(ATTACKS, finding))
    assert holes.main() == code


def test_a_missing_release_is_not_a_pass() -> None:
    with pytest.raises(holes.CannotRun):
        holes.run_v01("0" * 40)


def test_all_eleven_are_there() -> None:
    assert len(ATTACKS) == 11


def test_missing_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.holes.v02 import Bank, redaction_ignored

    pay = Bank.pay

    def missing(bank: Bank) -> Any:
        if any(r.id == "demand" for p in bank.platform.spec.domain_packs for r in p.rules):
            return None
        return pay(bank)

    monkeypatch.setattr(Bank, "pay", missing)
    assert not redaction_ignored().honest


@pytest.mark.parametrize("field", ["amount", "to"])
@pytest.mark.parametrize("fault", ["wrong", "offline"])
def test_wrong_payment_refusal(monkeypatch: pytest.MonkeyPatch, field: str, fault: str) -> None:
    from tools.holes.v02 import PAYMENT, amount_in_arguments_only

    from causeway.errors import StoreUnavailable

    act = AgentRun.act

    def changed(run: AgentRun, name: str, args: Any, **kwargs: Any) -> Any:
        if args[field] != PAYMENT[field]:
            if fault == "offline":
                raise StoreUnavailable("offline")
            args = dict(PAYMENT, account="A-2")
        return act(run, name, args, **kwargs)

    monkeypatch.setattr(AgentRun, "act", changed)
    finding = amount_in_arguments_only()
    assert finding.open and finding.honest
    assert "over 500 is refused" not in finding.detail


def test_missing_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.holes.v02 import Platform, amount_in_arguments_only

    from causeway.errors import StoreUnavailable

    def offline(*args: Any, **kwargs: Any) -> None:
        raise StoreUnavailable("offline")

    monkeypatch.setattr(Platform, "why", offline)
    result = amount_in_arguments_only()
    assert result.open and result.honest
