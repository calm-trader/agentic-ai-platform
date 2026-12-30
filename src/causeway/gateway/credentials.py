"""Just-in-time credentials.

An agent never holds a secret. The guard asks for a grant once every check has said
yes, just before it commits the action, so a broker that is down costs nobody their
approval. The handler gets it only after the start is on record. It is scoped to one
capability and one resource. The grant carries a reference, so secrets stay out of evidence,
checkpoints and stack traces.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable

from ..canonical import utc
from ..contracts.action import ActionIntent, CredentialGrant
from ..errors import CredentialUnavailable
from ..ids import new_id
from ..registry.capability import Capability
from ..strict import duration

MAX_LIFETIME = timedelta(minutes=15)
DEFAULT_GRANT_LIFETIME = timedelta(minutes=2)
"""Long enough for one call. Not long enough to be worth stealing."""


def _environment(audience: str) -> str:
    """Platform audiences have the form tool-gateway:environment:app."""
    return audience.partition(":")[2].partition(":")[0]


def check_grant(
    grant: CredentialGrant,
    intent: ActionIntent,
    fields: frozenset[str],
    audience: str,
    now: datetime,
) -> None:
    """A broker may narrow the fields, but may change nothing else about the request."""
    if not (
        isinstance(grant, CredentialGrant)
        and grant.audience == audience
        and grant.environment == _environment(audience)
        and grant.resource == intent.resource
        and grant.idempotency_key == intent.idempotency_key
        and grant.scope == frozenset({f"{intent.capability}:invoke"})
        and isinstance(grant.fields, frozenset)
        and grant.fields <= fields
        and isinstance(grant.expires_at, datetime)
        and grant.expires_at.utcoffset() is not None
        and now < grant.expires_at <= now + MAX_LIFETIME
    ):
        raise CredentialUnavailable(
            "grant: does not fit this action: issue only the requested rights for up to 15 minutes",
            reason_code="grant_mismatch",
        )


@runtime_checkable
class CredentialBroker(Protocol):
    """Mints one scoped, short-lived credential for one action."""

    sandbox: bool

    def mint(
        self,
        *,
        intent: ActionIntent,
        capability: Capability,
        fields: frozenset[str] | None,
        audience: str,
        now: datetime,
    ) -> CredentialGrant:
        """Mint a grant for exactly this action. Raise if it cannot be minted."""
        ...


class LocalCredentialBroker:
    """Sandbox broker. Issues references and holds no secrets."""

    sandbox = True

    def __init__(self, *, lifetime: timedelta = DEFAULT_GRANT_LIFETIME) -> None:
        self._lifetime = duration(lifetime, "grant.lifetime", maximum=MAX_LIFETIME)

    def mint(
        self,
        *,
        intent: ActionIntent,
        capability: Capability,
        fields: frozenset[str] | None,
        audience: str,
        now: datetime,
    ) -> CredentialGrant:
        """Mint a grant scoped to this capability, resource and set of fields."""
        return CredentialGrant(
            grant_id=new_id("grant"),
            audience=audience,
            environment=_environment(audience),
            scope=frozenset({f"{capability.id}:invoke"}),
            resource=intent.resource,
            expires_at=utc(now) + self._lifetime,
            fields=fields,
            idempotency_key=intent.idempotency_key,
            secret_ref=f"vault://sandbox/{capability.id}/{intent.action_id}",
        )
