"""Minting delegation envelopes.

Envelopes are minted here and nowhere else. ``root()`` is the only way to create
authority from nothing, and it takes an already authenticated ``Principal``, never a
name or role from model output. A child can only narrow that scope.
Renewal keeps the signed bounds and changes the time, id and nonce.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from ..canonical import digest, utc
from ..contracts.delegation import (
    MAX_REVIEW_DELAY,
    BreakGlass,
    Constraints,
    Delegation,
    SignedDelegation,
)
from ..contracts.identity import Principal, PrincipalKind, WorkloadIdentity, check_principal
from ..contracts.purpose import PurposeRegistry
from ..errors import AuthorityError, ContractViolation, SignatureInvalid
from ..ids import new_delegation_id, new_nonce
from ..strict import duration, read
from .signer import Signer

DEFAULT_LIFETIME = timedelta(minutes=10)
"""Short by default: authority should last as long as the task, not the session."""


class DelegationIssuer:
    """Mints root and child delegation envelopes."""

    def __init__(
        self,
        signer: Signer,
        *,
        purposes: PurposeRegistry,
        default_lifetime: timedelta = DEFAULT_LIFETIME,
    ) -> None:
        self._signer = signer
        self._purposes = purposes
        self._default_lifetime = duration(default_lifetime, "delegation.default_lifetime")

    def root(
        self,
        *,
        principal: Principal,
        workload: WorkloadIdentity,
        run_id: str,
        domain: str,
        capabilities: frozenset[str],
        purpose: str,
        audience: str,
        policy_version: str,
        constraints: Constraints | None = None,
        subject: str | None = None,
        break_glass: BreakGlass | None = None,
        lifetime: timedelta | None = None,
        until: datetime | None = None,
        agent_version: str = "unknown",
        workflow_id: str | None = None,
        workflow_version: str | None = None,
        now: datetime | None = None,
    ) -> SignedDelegation:
        """Mint the root envelope for a run, from an authenticated principal.

        ``purpose`` must be registered. ``break_glass`` needs a human principal and a
        review date within ``MAX_REVIEW_DELAY``: a service cannot declare an emergency.
        """
        moment = utc(now) if now is not None else datetime.now(UTC)
        check_principal(principal)
        self._purposes.require(purpose)
        span = self._default_lifetime if lifetime is None else lifetime
        expires = read(lambda v, path: moment + duration(v, path), span, "delegation.lifetime")
        if until is not None:
            expires = min(expires, utc(until))
        if break_glass is not None:
            if principal.kind is not PrincipalKind.HUMAN:
                raise AuthorityError("only a person can declare an emergency")
            if utc(break_glass.review_by) <= moment:
                raise ContractViolation("an emergency needs a review date in the future")
            if utc(break_glass.review_by) - moment > MAX_REVIEW_DELAY:
                raise ContractViolation(
                    f"an emergency is reviewed within {MAX_REVIEW_DELAY.days} days"
                )
        return self._sign(
            Delegation(
                delegation_id=new_delegation_id(),
                principal=principal,
                workload=workload,
                tenant=principal.tenant,
                domain=domain,
                run_id=run_id,
                capabilities=capabilities,
                purpose=purpose,
                constraints=constraints or Constraints(),
                audience=audience,
                nonce=new_nonce(),
                issued_at=moment,
                expires_at=expires,
                policy_context_hash=digest({"policy_version": policy_version}),
                agent_version=agent_version,
                workflow_id=workflow_id,
                workflow_version=workflow_version,
                subject=subject,
                break_glass=break_glass,
            )
        )

    def attenuate(
        self,
        parent: SignedDelegation,
        *,
        capabilities: frozenset[str] | None = None,
        constraints: Constraints | None = None,
        purpose: str | None = None,
        subject: str | None = None,
        lifetime: timedelta | None = None,
        idempotency_key: str | None = None,
        now: datetime | None = None,
    ) -> SignedDelegation:
        """Give a child the same or narrower authority.

        The parent's signature is checked first. In 0.1 it was not, so a hand-made
        parent with any rights came back as a properly signed child. ``lifetime`` is
        cut to the parent's expiry.
        """
        moment = utc(now) if now is not None else datetime.now(UTC)
        if parent.algorithm != self._signer.algorithm or not self._signer.verify(
            "delegation", parent.body, parent.signature, parent.key_id
        ):
            raise SignatureInvalid("the parent delegation is not authentic")
        expires_at = None
        if lifetime is not None:
            expires_at = utc(parent.body.expires_at)
            span = duration(lifetime, "delegation.lifetime")
            if span < expires_at - moment:
                expires_at = moment + span
        return self._sign(
            parent.body.attenuate(
                capabilities=capabilities,
                constraints=constraints,
                purpose=purpose,
                purposes=self._purposes,
                subject=subject,
                expires_at=expires_at,
                delegation_id=new_delegation_id(),
                nonce=new_nonce(),
                now=moment,
                idempotency_key=idempotency_key,
            )
        )

    def _renew(
        self, signed: SignedDelegation, now: datetime, until: datetime, resume: bool,
    ) -> SignedDelegation:
        """The run has checked its sign-in. Keep every bound on the signed caller."""
        return self._sign(replace(
            signed.body, issued_at=now, expires_at=min(until, now + self._default_lifetime),
            delegation_id=new_delegation_id(), nonce=new_nonce(),
        ), resume)

    def _sign(self, body: Delegation, resume: bool = False) -> SignedDelegation:
        # A public continuation cannot be used as the parent of a new request.
        signed = ("resume", body) if resume else body
        signature, key_id = self._signer.sign("delegation", signed)
        return SignedDelegation(
            body=body,
            signature=signature,
            key_id=key_id,
            algorithm=self._signer.algorithm,
        )
