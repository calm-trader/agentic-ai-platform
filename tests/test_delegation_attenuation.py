"""Delegation may only ever narrow, and only the issuer can make one.

These tests try to widen along every dimension the envelope carries.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from causeway.authority import DelegationVerifier
from causeway.contracts.delegation import MAX_REVIEW_DELAY, Constraints, SignedDelegation
from causeway.contracts.identity import PrincipalKind, WorkloadIdentity
from causeway.contracts.risk import RiskTier
from causeway.errors import (
    AttenuationViolation,
    AudienceMismatch,
    AuthorityError,
    ConfigurationError,
    ContractViolation,
    DelegationExpired,
    SignatureInvalid,
)
from store_helpers import EMERGENCY, ISSUER, NOW, PERSON, SIGNER


def root(**changes: Any) -> SignedDelegation:
    values: dict[str, Any] = {
        "principal": PERSON,
        "workload": WorkloadIdentity("agent", "1", "dev"),
        "run_id": "run-1",
        "domain": "payments",
        "capabilities": frozenset({"pay", "look"}),
        "purpose": "service",
        "audience": "guard",
        "policy_version": "1",
        "constraints": Constraints(
            max_amount=Decimal(100),
            currencies=frozenset({"EUR"}),
            destinations=frozenset({"queue-a"}),
            resources=frozenset({"r1"}),
            data_classes=frozenset({"public"}),
            max_risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
        ),
        "subject": "cust-1",
        "now": NOW,
        **changes,
    }
    return ISSUER.root(**values)


@pytest.mark.parametrize(
    "wider",
    [
        {"max_amount": Decimal(1000)},
        {"max_amount": None},
        {"currencies": frozenset({"EUR", "USD"})},
        {"destinations": frozenset({"queue-a", "queue-b"})},
        {"resources": None},
        {"data_classes": frozenset({"regulated"})},
        {"max_risk_tier": RiskTier.R4_HIGH_CONSEQUENCE},
    ],
)
def test_no_constraint_can_be_loosened(wider: dict[str, Any]) -> None:
    parent = root()
    with pytest.raises(AttenuationViolation, match="broader than the parent"):
        ISSUER.attenuate(parent, constraints=replace(parent.body.constraints, **wider), now=NOW)


@pytest.mark.parametrize(
    "wider",
    [
        {"capabilities": frozenset({"pay", "promote"})},
        {"purpose": "other"},
        {"subject": "cust-2"},
    ],
)
def test_no_right_can_be_added(wider: dict[str, Any]) -> None:
    with pytest.raises(AttenuationViolation):
        ISSUER.attenuate(root(), now=NOW, **wider)


def test_a_missing_capability_stops_before_policy() -> None:
    with pytest.raises(AttenuationViolation) as caught:
        ISSUER.attenuate(root(), capabilities=frozenset({"pay", "refund", "cancel"}), now=NOW)
    assert str(caught.value) == (
        "delegation: the parent does not hold 'cancel', 'refund' and no policy was asked: "
        "if needed, add 'cancel', 'refund' to capabilities= in Platform.begin and each "
        "parent run.spawn"
    )


def test_a_purpose_cannot_go_back_up() -> None:
    child = ISSUER.attenuate(root(), purpose="refund", now=NOW)
    with pytest.raises(AttenuationViolation):
        ISSUER.attenuate(child, purpose="service", now=NOW)


def test_a_child_cannot_outlive_its_parent() -> None:
    parent = root()
    child = ISSUER.attenuate(parent, lifetime=timedelta(days=7), now=NOW)
    assert child.body.expires_at == parent.body.expires_at
    with pytest.raises(AttenuationViolation):
        ISSUER.attenuate(parent, now=parent.body.expires_at)


def test_narrowing_works_and_chains() -> None:
    parent = root()
    child = ISSUER.attenuate(parent, capabilities=frozenset({"pay"}), purpose="refund", now=NOW)
    assert child.body.capabilities == frozenset({"pay"})
    assert child.body.parent_hash == parent.body_digest
    assert child.body.depth == 1
    assert child.body.nonce != parent.body.nonce
    assert child.body.subject == "cust-1"


def test_a_forged_parent_does_not_become_a_signed_child() -> None:
    """In 0.1 the issuer signed a child of any parent it was handed."""
    parent = root()
    rich = replace(parent.body, capabilities=frozenset({"pay", "promote"}))
    for forged in (replace(parent, body=rich), replace(parent, algorithm="none")):
        with pytest.raises(SignatureInvalid):
            ISSUER.attenuate(forged, now=NOW)


def test_a_root_needs_a_registered_purpose() -> None:
    with pytest.raises(ConfigurationError):
        root(purpose="because")


def test_only_a_person_declares_an_emergency_and_a_review_must_follow() -> None:
    assert root(break_glass=EMERGENCY).body.break_glass == EMERGENCY
    with pytest.raises(AuthorityError):
        root(break_glass=EMERGENCY, principal=replace(PERSON, kind=PrincipalKind.SERVICE))
    with pytest.raises(ContractViolation):
        root(break_glass=replace(EMERGENCY, review_by=NOW))
    latest = NOW + MAX_REVIEW_DELAY
    root(break_glass=replace(EMERGENCY, review_by=latest))
    with pytest.raises(ContractViolation):
        root(break_glass=replace(EMERGENCY, review_by=latest + timedelta(seconds=1)))
    with pytest.raises(ContractViolation):
        root(break_glass=replace(EMERGENCY, declared_by="someone-else"))


def test_the_verifier_names_what_is_wrong() -> None:
    verifier = DelegationVerifier(SIGNER)
    parent = root()
    one = ISSUER.attenuate(parent, capabilities=frozenset({"pay"}), now=NOW)

    def verify(envelope: SignedDelegation, **changes: Any) -> None:
        usual: dict[str, Any] = {"audience": "guard", "capability": "pay", "now": NOW}
        verifier.verify(envelope, **{**usual, **changes})

    verify(one)
    edited = replace(one, body=replace(one.body, capabilities=frozenset({"pay", "look"})))
    late, early = NOW + timedelta(minutes=11), NOW - timedelta(minutes=1)
    cases: list[tuple[SignedDelegation, dict[str, Any], type[Exception]]] = [
        (edited, {}, SignatureInvalid),
        (replace(one, algorithm="none"), {}, SignatureInvalid),
        (replace(one, key_id="other"), {}, SignatureInvalid),
        (one, {"now": late}, DelegationExpired),
        (one, {"now": early}, DelegationExpired),
        (one, {"audience": "elsewhere"}, AudienceMismatch),
        (one, {"capability": "look"}, AuthorityError),
        (parent, {}, AuthorityError),  # holds the capability, and one more
    ]
    for envelope, changes, error in cases:
        with pytest.raises(error):
            verify(envelope, **changes)


def test_zero_grant() -> None:
    with pytest.raises(ConfigurationError, match="positive"):
        root(lifetime=timedelta(0))
    with pytest.raises(ConfigurationError, match="positive"):
        type(ISSUER)(SIGNER, purposes=ISSUER._purposes, default_lifetime=timedelta(0))
    with pytest.raises(ConfigurationError, match="positive"):
        ISSUER.attenuate(root(), now=NOW, lifetime=timedelta(0))


def test_equal_scope() -> None:
    parent = root(lifetime=timedelta(seconds=1))
    child = ISSUER.attenuate(parent, now=NOW).body
    assert child.capabilities == parent.body.capabilities
    assert child.expires_at == parent.body.expires_at == NOW + timedelta(seconds=1)
    assert "root and narrowed" not in (type(ISSUER).__doc__ or "")
    assert "same or narrower" in (ISSUER.attenuate.__doc__ or "")


def test_elapsed_grant() -> None:
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    local = datetime(2026, 11, 1, 1, 55, tzinfo=ZoneInfo("America/Los_Angeles"))
    parent = root(now=local)
    child = ISSUER.attenuate(parent, now=local, lifetime=timedelta(minutes=6))
    assert parent.body.expires_at - local.astimezone(UTC) == timedelta(minutes=10)
    assert child.body.expires_at - local.astimezone(UTC) == timedelta(minutes=6)
