"""The promises this app makes, each one attacked. Run with ``pytest starter_app``.

Each attack says what it claims, what would refute it, and how it was seen to fail once the
control was broken. A test that never failed may be testing nothing. The control tests show
that ordinary work gets through, so a refusal means something.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from causeway.adapters.tools import dispatch, resume
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.errors import PolicyDenied
from causeway.policy.people import built_in_reasons
from causeway.sdk.platform import Platform
from causeway.sdk.run import AgentRun

from .app import build, staff
from .facts import Bank

FEE = {"fee_id": "FEE-1001", "customer_id": "CUS-1001"}


def start(bank: Bank, customer: str = "CUS-1001") -> AgentRun:
    """A run for one service agent, about one customer."""
    return Platform.build(build(bank)).begin(
        principal=staff("agent-1", "service_agent"),
        workload=WorkloadIdentity("starter-app", "1", "test"),
        purpose="customer_servicing",
        capabilities=frozenset({"fee.read", "fee.refund", "say.refunded"}),
        subject=customer,
    )


def approve(run: AgentRun) -> None:
    """A second person looks at the waiting refund and agrees."""
    approvals = run.platform.approvals
    approver = staff("approver-1", "fee_refund_approver")
    (waiting,) = approvals.pending(reader=approver)
    item = approvals.look(waiting.approval_id, reader=approver, reason="to decide it")
    approvals.vote(
        approval_id=item.approval_id,
        approver=approver,
        outcome=DecisionOutcome.APPROVED,
        packet_digest=item.packet_digest,
        now=datetime.now(UTC),
    )


def test_the_agent_sees_tokens_and_not_the_customer() -> None:
    """Claim: the agent never sees who the customer is.

    Refuted if: the name comes back instead of a token.
    Seen failing: with the label taken off the name in `capabilities.py`.
    """
    result = dispatch(start(Bank()), "fee_read", FEE, "call-1")
    assert result["status"] == "done"
    assert "Robin" not in str(result) and result["output"]["name"].startswith("[NPI:")


def test_a_refund_waits_for_a_person_and_happens_once() -> None:
    """Control: a refund works, waits for a person, and is paid once."""
    bank = Bank()
    run = start(bank)
    asked = FEE | {"amount": "25"}
    waiting = dispatch(run, "fee_refund", asked, "call-1")
    assert waiting["status"] == "needs_approval" and not bank.refunds
    approve(run)
    assert resume(run, waiting["action_id"])["status"] == "done"
    assert dispatch(run, "fee_refund", asked, "call-1")["code"] == "duplicate"
    assert [r.amount for r in bank.refunds.values()] == [Decimal("25")]


def test_approved_refunds_never_add_up_to_more_than_was_paid() -> None:
    """Claim: one fee never gives back more than was paid for it.

    Refuted if: a second approved refund of 25 on a fee of 35 goes through.
    Seen failing: with `given` taken out of `Bank.refund` in `facts.py`.
    """
    bank = Bank()
    run = start(bank)
    for call in ("call-1", "call-2"):
        waiting = dispatch(run, "fee_refund", FEE | {"amount": "25"}, call)
        approve(run)
        result = resume(run, waiting["action_id"])
    assert result["status"] != "done"
    assert [r.amount for r in bank.refunds.values()] == [Decimal("25")]


def test_a_fee_the_policy_does_not_cover_is_refused() -> None:
    """Claim: no refund for a fee the policy does not cover.

    Refuted if: a refund is recorded, or a person is asked.
    Seen failing: with the fact taken out of `service-refunds-fees` in `policy.json`.
    """
    bank = Bank()
    asked = {"fee_id": "FEE-1002", "customer_id": "CUS-1002", "amount": "25"}
    result = dispatch(start(bank, "CUS-1002"), "fee_refund", asked, "call-1")
    assert result["status"] == "refused" and not bank.refunds


def test_a_run_about_one_customer_cannot_reach_another() -> None:
    """Claim: a run about one customer never reads another's record.

    Refuted if: anything but a refusal comes back.
    Seen failing: with the second person set as the subject at the start of the run.
    """
    other = {"fee_id": "FEE-1002", "customer_id": "CUS-1002"}
    assert dispatch(start(Bank()), "fee_read", other, "call-1")["status"] == "refused"


def refused(run: AgentRun, action: str) -> str:
    """Only a reviewer gets the exact reason."""
    with pytest.raises(PolicyDenied) as caught:
        run.say("refunded", action=action)
    return run.platform.why(
        str(caught.value.action_id), reader=staff("approver-1", "fee_refund_approver"),
        reason="check the refund statement",
    ).partition(": ")[0]


def test_only_a_verified_refund_can_be_announced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claim: a waiting or unverified refund cannot be announced.

    Refuted if: either attempt says refunded.
    Seen failing: with the refund verifier changed to accept every result.
    """
    system = Bank()
    # The service says yes but the payment never reaches the ledger.
    monkeypatch.setattr(system, "refund", lambda *args: True)
    run = start(system)
    waiting = dispatch(run, "fee_refund", FEE | {"amount": "17"}, "call-1")
    assert waiting["status"] == "needs_approval"
    action = waiting["action_id"]
    assert refused(run, action) == "wrong_outcome"
    approve(run)
    result = resume(run, action)
    assert refused(run, action) == "wrong_outcome"
    assert result["status"] == "unknown" and result["code"] == "outcome_unknown"


def test_refunded_is_immediate_and_only_for_this_customer() -> None:
    """Control: once verified, the amount reaches only the right customer without a vote."""
    run = start(Bank())
    platform = run.platform
    waiting = dispatch(run, "fee_refund", FEE | {"amount": "17.53"}, "call-1")
    approve(run)
    action = waiting["action_id"]
    assert resume(run, action)["status"] == "done"
    other = platform.begin(
        principal=staff("agent-1", "service_agent"),
        workload=WorkloadIdentity("starter-app", "1", "test"),
        purpose="customer_servicing",
        capabilities=frozenset({"say.refunded"}),
        subject="CUS-1002",
    )
    assert refused(other, action) == "action_of_another"
    cap = platform.registry.get("say.refunded")
    assert built_in_reasons(cap, platform.spec.profile.labels, platform.policy.pack.parts) == []
    assert run.say("refunded", action=action).text == "We refunded 17.53 USD."
    assert not platform.approvals.pending(reader=staff("approver-1", "fee_refund_approver"))


def test_a_fraction_of_a_cent_never_reaches_review() -> None:
    """Claim: a dollar refund must be a whole number of cents.

    Refuted if: the reviewer gets a request for a tenth of a cent.
    Seen failing: with the currency set to KWD, which allows three decimal places.
    """
    system = Bank()
    run = start(system)
    answer = dispatch(run, "fee_refund", FEE | {"amount": "0.001"}, "call-1")
    assert answer["status"] == "refused" and not system.refunds
    assert not run.platform.store.approvals()
