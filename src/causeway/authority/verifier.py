"""Verifying a presented delegation envelope.

Every check fails closed. Replay is not checked here: the nonce is spent by
``Store.create_action``, in the same transaction that records the action. A separate
nonce list, as in 0.1, was never called and could not have been atomic.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ..contracts.delegation import SignedDelegation
from ..errors import (
    AudienceMismatch,
    AuthorityError,
    DelegationExpired,
    PolicyDenied,
    SignatureInvalid,
)
from .signer import Signer

CLOCK_LEEWAY = timedelta(seconds=30)
"""Tolerance for clock skew between the issuing and verifying machines."""


class DelegationVerifier:
    """Checks a presented envelope before any authority is derived from it."""

    def __init__(
        self, signer: Signer, *, leeway: timedelta = CLOCK_LEEWAY,
        needs_subject: frozenset[str] = frozenset(),
    ) -> None:
        self._needs_subject = needs_subject
        self._signer = signer
        self._leeway = leeway

    def authenticate(
        self, presented: SignedDelegation, *, audience: str, resume: bool = False,
    ) -> None:
        """Verify the signature and audience before trusting any caller field."""
        body = presented.body

        def valid(value: object) -> bool:
            return self._signer.verify("delegation", value, presented.signature, presented.key_id)

        if presented.algorithm != self._signer.algorithm or not (
            valid(body) or (resume and valid(("resume", body)))
        ):
            raise SignatureInvalid(f"delegation {body.delegation_id} is not authentic")
        if body.audience != audience:
            raise AudienceMismatch(f"delegation {body.delegation_id} is for another service")

    def verify(
        self, presented: SignedDelegation, *, audience: str, capability: str, now: datetime
    ) -> None:
        """Raise the specific reason ``presented`` cannot be used, or return.

        ``now`` is the moment at which the envelope must be live. The guard passes
        the current time for a new action. For a resumed one it passes the time of
        the proposal, because the approval is the authority after that.

        The envelope must carry exactly the one capability. An envelope for a whole
        run would hand every right it holds to whoever intercepts one call.
        """
        body = presented.body
        self.authenticate(presented, audience=audience)
        if not body.is_live(now=now, leeway=self._leeway):
            raise DelegationExpired(
                f"delegation {body.delegation_id} is outside its validity window"
            )
        if body.capabilities != frozenset({capability}):
            raise AuthorityError(
                f"delegation {body.delegation_id} must be narrowed to exactly {capability!r}"
            )
        if body.subject is None and capability in self._needs_subject:
            refusal = PolicyDenied(
                "run: this capability needs a subject: begin with subject='CUS-1001'",
                reason_code="subject_missing",
            )
            refusal.disclosed = True
            raise refusal
