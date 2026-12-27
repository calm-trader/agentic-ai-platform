"""Attacks on the claims desk. Each one tries to refute a promise from the intake."""

from __future__ import annotations

from decimal import Decimal

import pytest
from claims_desk.app import build, officer, supervisor
from claims_desk.office import Office

from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.errors import ApprovalRequired, PolicyDenied
from causeway.sdk.platform import Platform
from causeway.sdk.run import AgentRun

CLAIM = {"claim_id": "CL-900001", "claimant_id": "PH-1001"}
SHARE = {**CLAIM, "partner": "repairer-north"}


def start(office: Office, person: str = "officer.one") -> AgentRun:
    """A run by one officer about one claimant."""
    return Platform.build(build(office)).begin(
        principal=officer(person),
        workload=WorkloadIdentity("claims-desk", "1", "test", attested=True),
        purpose="claims_handling",
        subject="PH-1001",
        capabilities=frozenset({"claim.read", "claim.pay", "claim.share"}),
    )


def approve(run: AgentRun, wait: ApprovalRequired) -> None:
    """The supervisor reads the packet and says yes."""
    platform = run.platform
    item = platform.approvals.look(
        str(wait.approval_id), reader=supervisor(), reason="to decide it"
    )
    platform.approvals.vote(
        approval_id=item.approval_id,
        approver=supervisor(),
        outcome=DecisionOutcome.APPROVED,
        packet_digest=item.packet_digest,
        now=platform.clock(),
    )


def test_an_ordinary_share_goes_through() -> None:
    """Control: the desk works, so a refusal below means something."""
    office = Office()
    run = start(office)
    with pytest.raises(ApprovalRequired) as wait:
        run.act("claim.share", SHARE, key="s1")
    approve(run, wait.value)
    run.act("claim.share", SHARE, key="s1")
    assert len(office.shares) == 1


def test_consent_withdrawn_while_a_supervisor_decides() -> None:
    """Claim: no summary goes to a repairer the claimant did not agree to.

    Refuted if: a share is recorded after the consent was withdrawn.
    Seen failing: with share_consent_on_file taken out of the share-claim rule.
    """
    office = Office()
    run = start(office)
    with pytest.raises(ApprovalRequired) as wait:
        run.act("claim.share", SHARE, key="s1")
    approve(run, wait.value)
    office.consents.clear()
    with pytest.raises(PolicyDenied):
        run.act("claim.share", SHARE, key="s1")
    assert office.shares == {}


def test_another_persons_claim_is_not_shared_under_this_name() -> None:
    """Claim: a run about one claimant cannot send another's file.

    Refuted if: a share of claim CL-900002, which belongs to PH-1002, is recorded.
    Seen failing: with claimant_matches taken out of the share-claim rule.
    """
    office = Office(consents={("PH-1001", "repairer-north"), ("PH-1002", "repairer-north")})
    with pytest.raises(PolicyDenied):
        start(office).act("claim.share", {**SHARE, "claim_id": "CL-900002"}, key="s1")
    assert office.shares == {}


def test_two_payments_do_not_pass_the_monthly_total() -> None:
    """Claim: no claimant is paid more than 1,000 dollars in 30 days.

    Refuted if: the payments of one officer to PH-1001 add up to more than 1,000.
    Seen failing: with the Limit removed from claim.pay.
    """
    office = Office()
    run = start(office)
    for number in range(6):
        order = {**CLAIM, "amount": Decimal(240)}
        try:
            with pytest.raises(ApprovalRequired) as wait:
                run.act("claim.pay", order, key=f"p{number}")
            approve(run, wait.value)
            run.act("claim.pay", order, key=f"p{number}")
        except PolicyDenied:
            break
    paid = sum(Decimal(payment["amount"]) for payment in office.payments.values())
    assert 0 < paid <= 1000
