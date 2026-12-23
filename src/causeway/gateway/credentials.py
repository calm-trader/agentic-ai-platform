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

from ..contracts.action import ActionIntent, CredentialGrant
from ..ids import new_id
from ..registry.capability import Capability

DEFAULT_GRANT_LIFETIME = timedelta(minutes=2)
"""Long enough for one call. Not long enough to be worth stealing."""


@runtime_checkable
class CredentialBroker(Protocol):
    """Mints one scoped, short-lived credential for one action."""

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

    def __init__(self, *, lifetime: timedelta = DEFAULT_GRANT_LIFETIME) -> None:
        self._lifetime = lifetime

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
            scope=frozenset({f"{capability.id}:invoke"}),
            resource=intent.resource,
            expires_at=now + self._lifetime,
            fields=fields,
            idempotency_key=intent.idempotency_key,
            secret_ref=f"vault://sandbox/{capability.id}/{intent.action_id}",
        )
