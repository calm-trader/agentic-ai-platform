"""The platform's typed failure modes.

Two rules govern this module, and both come from the north-star invariant that
authorization uncertainty must fail closed:

1. Every refusal is a distinct type carrying a machine-readable ``reason_code``
   that appears verbatim in evidence. "Denied" and "we could not tell" are not
   the same outcome to an auditor, so they are not the same exception here.
2. Nothing in this module inherits from a success path. There is no exception
   a caller can swallow to obtain an allow; the only way to execute a side
   effect is for the transaction guard to return a receipt.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .life.action import Next


class PublicCode(StrEnum):
    """Short codes for refusals. A tool adapter can also report ``token_expired``.

    A precise reason can itself be a leak: "denied, information barrier" tells the
    asker a deal exists, and "denied, SAR" is an offence. The exact reason goes to
    restricted evidence. A rule may opt in to disclosing its reason.
    """

    NOT_PERMITTED = "not_permitted"
    DENIED = "denied"
    NEEDS_APPROVAL = "needs_approval"
    INVALID_REQUEST = "invalid_request"
    LIMIT_REACHED = "limit_reached"
    UNAVAILABLE = "unavailable"
    DUPLICATE = "duplicate"
    OUTCOME_UNKNOWN = "outcome_unknown"


class CausewayError(Exception):
    """Base class for every platform failure."""

    reason_code: str = "platform_error"

    def recovery(self) -> Advice | None:
        """An app may disclose its own reason, never a platform recovery instruction."""
        if isinstance(self.reason_code, RuleReason):
            return None
        return _ADVICE.get(self.reason_code)

    def record_code(self, never_started: frozenset[str]) -> str:
        """An action row loses the type. Keep collisions in restricted evidence alone."""
        code = self.reason_code
        if isinstance(code, RuleReason) and (code in _ADVICE or code in never_started):
            return "denied_by_rule"
        return code


class ConfigurationError(CausewayError):
    """The platform is misconfigured; refuse rather than guess."""

    reason_code = "configuration_error"


_NOTE = (
    "memory: lasting notes were removed: keep it in the system that owns the record, "
    "through a capability of its own"
)
_COUNT = (
    "statement slot: list counts were removed: cite one request and use {resource} "
    "for its record"
)
_REMOVED = {
    ("ArgumentBindings", "items"): (
        "ArgumentBindings.items: one request can act on only one record: "
        "bind resource to one string argument and send one request per record"
    ),
    ("Capability", "max_items"): (
        "Capability.max_items: list actions were removed: omit max_items "
        "and send one request per record"
    ),
    ("When", "part_done"): (
        "When.PART_DONE: list results were removed: use When.DONE for each completed request"
    ),
    ("slot", "items"): _COUNT,
    ("slot", "items_done"): _COUNT,
    ("domain", "memory"): _NOTE,
    **{("capability", name): f"{name}: reserved: choose another id. {_NOTE}"
       for name in ("memory.keep", "memory.forget", "memory_keep", "memory_forget")},
    ("AppSpec", "overlap"): (
        "AppSpec.overlap: only one version can start work: remove overlap and "
        "finish waiting work before switching, or ask for fresh approval afterwards"
    ),
}


def check_removed(*names: object, kind: str = "capability") -> None:
    """Explain retired declarations without reserving ordinary arguments of the same name."""
    for name in names:
        if isinstance(name, str) and (kind, name) in _REMOVED:
            raise ConfigurationError(_REMOVED[kind, name])


class ContractViolation(CausewayError):
    """A caller broke a canonical contract (bad shape, missing field)."""

    reason_code = "contract_violation"


class KeyConflict(ContractViolation):
    """An idempotency key is already held, by another action or in another run."""

    reason_code = "idempotency_key_conflict"


class EarlierDelivery(KeyConflict):
    reason_code = "outcome_open"


class AuthorityError(CausewayError):
    """Base class for anything wrong with identity, delegation or approval."""

    reason_code = "authority_error"


class SignatureInvalid(AuthorityError):
    """A delegation envelope's signature did not verify."""

    reason_code = "signature_invalid"


class DelegationExpired(AuthorityError):
    """A delegation envelope is outside its validity window."""

    reason_code = "delegation_expired"


class AttenuationViolation(AuthorityError):
    """A child delegation asked for rights its parent did not hold.

    Delegation may only narrow. This is raised at mint time, so an envelope
    that widens authority never exists to be presented.
    """

    reason_code = "attenuation_violation"


class AudienceMismatch(AuthorityError):
    """An envelope was presented to a service it was not minted for."""

    reason_code = "audience_mismatch"


class ReplayDetected(AuthorityError):
    """A nonce or approval was presented a second time."""

    reason_code = "replay_detected"


class DigestMismatch(AuthorityError):
    """An approval or policy decision does not bind to the action presented.

    This is the defence against approving one payload and executing another.
    """

    reason_code = "digest_mismatch"


class RuleReason(str):
    """An app's own reason. Its spelling never selects recovery advice."""


class Advice(StrEnum):
    """Framework outcomes that can change what the caller should do next."""

    DIFFERENT = KeyConflict.reason_code
    TIME = "run_time_over"
    SIGN_IN = "sign_in_required"
    ENDED = "run_ended"
    STALE = "stale_code"
    VERSION = "stale_version"
    TOKEN = "token_expired"
    HOLD = "outcome_open"
    EXPIRED = "approval_expired"
    CHANGED = "stale_preview"
    STOPPED = "kill_switch"
    FORM = "changed_form"
    DENIED = "approval_denied"


_ADVICE = {item.value: item for item in Advice}


class PolicyDenied(CausewayError):
    """The action was refused.

    What a caller of the guard gets says only the public code, unless the rule chose to
    disclose its reason. The exact reason can itself be protected information, so it
    is in restricted evidence: see ``Platform.why``.
    """

    reason_code = "policy_denied"

    def __init__(self, message: str, *, reason_code: str | None = None) -> None:
        super().__init__(message)
        if reason_code:
            self.reason_code = reason_code
        self.public_code: PublicCode = PublicCode.NOT_PERMITTED
        self.action_id: str | None = None
        self.next_step: Next | None = None
        self.retryable = False
        self.disclosed = False
        """Set when the rule that refused allows its reason to be told."""


class ApprovalRequired(CausewayError):
    """The action needs a human decision that has not been made yet.

    Not a failure: it is the workflow's cue to checkpoint and pause. Resume with
    the ``action_id`` and ``run_id``. The guard stored the action, so there is nothing for
    the caller to restate, or to change.
    """

    reason_code = "approval_required"

    def __init__(self, message: str, *, action_id: str, approval_id: str, run_id: str) -> None:
        super().__init__(message)
        self.run_id = run_id
        self.action_id = action_id
        self.approval_id = approval_id


class NotExecuted(CausewayError):
    """Raised by a handler to promise that nothing happened downstream.

    The only failure that frees an idempotency key. Any other exception leaves the
    outcome unknown, because a timeout says nothing about whether the effect landed.
    """

    reason_code = "not_executed"


class OutcomeUnknown(CausewayError):
    """The attempt broke off and the effect may have landed. Reconcile, do not retry."""

    reason_code = "outcome_unknown"

    def __init__(self, message: str, *, action_id: str) -> None:
        super().__init__(message)
        self.action_id = action_id


class FactUnavailable(CausewayError):
    """A system of record could not be reached. Denied for now, and retryable."""

    reason_code = "fact_unavailable"


class CredentialUnavailable(CausewayError):
    """No credential could be minted. Nothing ran, and trying later may help."""

    reason_code = "credential_unavailable"

    def __init__(self, message: str, *, reason_code: str | None = None) -> None:
        super().__init__(message)
        if reason_code is not None:
            self.reason_code = reason_code


class LimitReached(CausewayError):
    """A cumulative limit has no headroom left for this action."""

    reason_code = "limit_reached"

    def __init__(self, message: str, *, reason_code: str | None = None) -> None:
        super().__init__(message)
        if reason_code is not None:
            self.reason_code = reason_code


class ProfileViolation(ConfigurationError):
    """The deployment does not meet what its industry profile requires to start."""

    reason_code = "profile_violation"


class StoreUnavailable(CausewayError):
    """The store failed. Nothing may execute without it."""

    reason_code = "store_unavailable"


class BudgetExhausted(CausewayError):
    """A run exceeded a declared budget (steps, model calls, tokens, tool calls, time)."""

    reason_code = "budget_exhausted"
    action_id: str | None = None


class CapabilityNotRegistered(CausewayError):
    """The requested capability is not in the registry, so it cannot execute."""

    reason_code = "capability_not_registered"


class ValidationFailed(CausewayError):
    """Typed intent failed the capability's schema or semantic validators."""

    reason_code = "validation_failed"


class JudgmentUnavailable(CausewayError):
    """The judgment plane could not answer, so the caller must fail closed."""

    reason_code = "judgment_unavailable"


class EvidenceChainBroken(CausewayError):
    """The evidence ledger failed its integrity check."""

    reason_code = "evidence_chain_broken"


class NotSent(JudgmentUnavailable):
    """A model client knows the request never left the machine, on any attempt."""

    reason_code = "not_sent"
