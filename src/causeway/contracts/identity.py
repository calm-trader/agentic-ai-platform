"""Who is asking, and how strongly do we know it.

Identity is a workload-security problem, not a prompt-engineering problem. A
compromised model or agent process must be unable to forge who authorized an
action or what scope was granted, so none of the types here are ever
constructed from model output. They are built by the runtime from the
authenticated session and the deployment's own attested identity, and they
travel inside a signed envelope.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import IntEnum, StrEnum
from typing import Final

from ..errors import ContractViolation


class AuthStrength(IntEnum):
    """How strongly the calling human or service was authenticated.

    Ordered so policy can require a floor ("R4 needs at least STEP_UP") with a
    comparison rather than a lookup table. ``UNAUTHENTICATED`` exists so that
    an absent credential is represented explicitly and denies, rather than
    being represented by ``None`` and accidentally passing a truthiness check.
    """

    UNAUTHENTICATED = 0
    SINGLE_FACTOR = 1
    MULTI_FACTOR = 2
    STEP_UP = 3  # re-authenticated for this specific action
    HARDWARE_BOUND = 4  # phishing-resistant, device-bound credential


class PrincipalKind(StrEnum):
    """What kind of thing the authenticated principal is."""

    HUMAN = "human"
    SERVICE = "service"


class DataClass(StrEnum):
    """Data sensitivity classes used by policy, retrieval and egress control.

    Kept deliberately small and generic. Institutions map their own scheme onto
    these in a policy pack rather than forking the platform's enum.
    """

    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"  # e.g. customer PII, account data
    REGULATED = "regulated"  # e.g. cardholder data, health, material non-public

    @property
    def rank(self) -> int:
        """Position on the sensitivity scale. The only place the order is defined."""
        return list(DataClass).index(self)


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated user or service on whose behalf a run happens.

    ``roles`` and ``entitlements`` are what the enterprise IAM asserted, not
    what a prompt claimed. The platform never reads a role out of model output
    or out of retrieved content.
    """

    id: str
    kind: PrincipalKind
    tenant: str
    roles: frozenset[str] = field(default_factory=frozenset)
    entitlements: frozenset[str] = field(default_factory=frozenset)
    auth_strength: AuthStrength = AuthStrength.UNAUTHENTICATED
    session_id: str | None = None
    session_risk: float = 0.0  # 0 = normal, 1 = maximally anomalous session
    authenticated_at: datetime | None = None
    """When the session last proved who it is. Step-up means *recently, for this*;
    a strong credential used this morning is not a step-up this afternoon."""

    def __post_init__(self) -> None:
        if not 0.0 <= self.session_risk <= 1.0:
            raise ValueError("session_risk must be within [0, 1]")
        proved = self.authenticated_at
        if proved is not None and proved.tzinfo is not None:
            # In local time, fifteen minutes can be an hour more when the clocks change.
            object.__setattr__(self, "authenticated_at", proved.astimezone(UTC))


_INVISIBLE: Final = frozenset(
    "\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0"
) | frozenset(chr(code) for code in (*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)))
"""Characters that show nothing and that Unicode counts as letters, marks or symbols."""


def check_id(what: str, value: str) -> None:
    """Refuse an id that can look like another one and not be equal to it.

    "The same person?" is asked by comparing ids exactly. An id has to be in Unicode's
    composed form, without white space around it and without characters nobody can see.
    Upper and lower case stay as they came, because in some directories they are two people.
    """
    if (
        not value
        or value != value.strip()
        or unicodedata.normalize("NFC", value) != value
        or any(
            char in _INVISIBLE
            or (char != " " and unicodedata.category(char)[0] in "CZ")
            for char in value
        )
    ):
        raise ContractViolation(
            f"{what} is empty, has white space around it, holds a character that cannot be "
            "seen, or is not in Unicode's composed form (NFC); pass the permanent id from "
            "your identity provider"
        )


def check_principal(principal: Principal) -> None:
    """``check_id`` for the person, the tenant and every role. Asked wherever one comes in."""
    check_id("the id of a person or service", principal.id)
    check_id("a tenant", principal.tenant)
    for role in principal.roles | principal.entitlements:
        check_id("a role or entitlement", role)


def check_reader(reader: Principal) -> None:
    """``check_principal``, for somebody who asks to see what is on file. The record of a
    read names them, so it has to be a person or service that did sign in."""
    check_principal(reader)
    if reader.auth_strength <= AuthStrength.UNAUTHENTICATED:
        raise ContractViolation("whoever reads this has to sign in first")


@dataclass(frozen=True, slots=True)
class WorkloadIdentity:
    """The agent process itself: what code is running, where, at what version.

    High-risk capabilities can require an attested workload (a known image
    digest on a known deployment), so that "the agent asked for it" means a
    specific reviewed artifact asked for it.
    """

    service: str
    version: str
    environment: str  # e.g. "dev", "staging", "prod"
    image_digest: str | None = None
    attested: bool = False
