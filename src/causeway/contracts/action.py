"""Typed intent, action digests and execution receipts.

The most important boundary in the platform is between *proposal* and
*execution*. A model proposes a typed intent; the platform decides whether the
caller is authorized, what obligations apply, and whether the side effect may
execute. Nothing in this module can execute anything -- these are the data
types that cross that boundary.

``ActionIntent.digest`` is the identity of a proposed side effect. A policy
decision, a human approval and an execution receipt all bind to it, which is
what stops an approval for one payload being spent on another.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from ..canonical import digest
from ..errors import ContractViolation
from .risk import RiskTier


@dataclass(frozen=True, slots=True)
class ActionIntent:
    """A typed request to change or read something, built only by the guard.

    The policy-relevant values (``resource``, ``subject``, ``destination``,
    ``amount``) are derived from the validated arguments through the capability's
    bindings. A caller cannot state them separately. In 0.1 it could, so a 500 cap
    checked one number while the handler paid another.

    ``repr`` leaves out every value that comes from the arguments, so that a log line or an
    error tracker does not keep them.
    """

    action_id: str
    run_id: str
    tenant: str
    capability: str
    capability_version: str
    arguments: Mapping[str, Any] = field(repr=False)
    """Validated, normalised, and with tokens already resolved to real values."""
    purpose: str
    principal_id: str
    salt: str = field(repr=False)
    """Random per action. Keeps the digest from being guessed back to a small argument."""
    resource: str | None = field(default=None, repr=False)
    subject: str | None = field(default=None, repr=False)
    destination: str | None = field(default=None, repr=False)
    amount: Decimal | None = field(default=None, repr=False)
    currency: str | None = None
    requested_fields: frozenset[str] | None = None
    labels: frozenset[str] = frozenset()
    """Labels of the data in the arguments, plus those the capability always touches."""
    idempotency_key: str | None = None

    def __post_init__(self) -> None:
        if not self.capability:
            raise ContractViolation("an intent must name a capability")
        if not self.purpose:
            raise ContractViolation("purpose-of-use is mandatory on every intent")
        if self.amount is not None and self.currency is None:
            raise ContractViolation("an amount without a currency cannot be bounded by policy")

    @property
    def digest(self) -> str:
        """What an approval binds to: this payload, in this run, at this version."""
        return digest({"salt": self.salt, "run_id": self.run_id, "effect": self._effect()})

    @property
    def effect_digest(self) -> str:
        """What the action would do, ignoring which attempt it is.

        It holds the real values and is unsalted, so never write it to the open ledger,
        and never let an agent learn whether two of them are equal. The guard compares
        repeats by ``ActionRecord.request_tag`` instead.
        """
        return digest(self._effect())

    def _effect(self) -> dict[str, Any]:
        return {
            "capability": self.capability,
            "capability_version": self.capability_version,
            "arguments": self.arguments,
            "purpose": self.purpose,
            "tenant": self.tenant,
            "principal_id": self.principal_id,
            "resource": self.resource,
            "subject": self.subject,
            "destination": self.destination,
            "amount": self.amount,
            "currency": self.currency,
            "requested_fields": self.requested_fields,
        }


class ResultClass(StrEnum):
    """The shape of an execution outcome, without its payload.

    Evidence records the class; the payload itself lives behind a protected
    reference, because receipts are widely readable and payloads are not.
    """

    SUCCESS = "success"
    DUPLICATE = "duplicate"  # idempotent replay; the prior receipt was returned
    FAILED = "failed"
    COMPENSATED = "compensated"
    UNVERIFIED = "unverified"  # executed, but the post-condition did not confirm
    UNKNOWN = "unknown"  # the attempt broke off; the effect may or may not have landed


@dataclass(frozen=True, slots=True)
class CredentialGrant:
    """A just-in-time, audience-bound credential minted after a policy allow.

    Agents never hold long-lived secrets. The transaction guard requests a
    grant only once the decision is ``ALLOW``, scoped to exactly the resource
    the action named and expiring in the order of the action, not the session.
    """

    grant_id: str
    audience: str
    scope: frozenset[str]
    resource: str | None = field(repr=False)
    expires_at: datetime
    fields: frozenset[str] | None = None
    """Output fields the handler may fetch. Minimum necessary starts at the source
    system, not by trimming a full record afterwards."""
    approvers: tuple[str, ...] = ()
    """Whose yes let this start, for a document that must name its deciding official."""
    preview: Mapping[str, str] | None = field(default=None, repr=False)
    """The text the approvers read, or ``None`` if nobody read one. It was compared with
    the system of record before the start, and that system can still change. So compare it
    once more in the same step that sends, or send this text."""
    idempotency_key: str | None = None
    """To be passed to the downstream system, so its own duplicate check helps too."""
    # The secret material itself is never stored on the grant. Reference
    # indirection keeps credentials out of evidence, logs and checkpoints.
    secret_ref: str = ""


@dataclass(frozen=True, slots=True)
class ExecutionReceipt:
    """Proof of what actually happened, emitted as part of the transaction.

    A receipt is the *only* success value the transaction guard returns. If a
    caller does not hold a receipt, no side effect was authorised to occur.
    """

    action_id: str
    action_digest: str
    run_id: str
    capability: str
    risk_tier: RiskTier
    result_class: ResultClass
    executed_at: datetime
    policy_version: str
    decision_id: str
    evidence_ref: str
    idempotency_key: str | None = None
    approval_id: str | None = None
    output_digest: str | None = None
    verified: bool | None = None
    """``True`` confirmed, ``False`` checked and not confirmed, ``None`` nobody checked."""
    compensation_capability: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)
    output: Mapping[str, Any] = field(default_factory=dict, repr=False)
    """What the caller may see: declared fields only, protected values tokenised."""
    external_ref: str | None = None

    @property
    def is_reversible(self) -> bool:
        """Whether a compensating action was declared for this receipt."""
        return self.compensation_capability is not None
