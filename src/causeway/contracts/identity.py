"""Who is asking, and how strongly do we know it.

Identity is a workload-security problem, not a prompt-engineering problem. A
compromised model or agent process must be unable to forge who authorized an
action or what scope was granted, so none of the types here are ever
constructed from model output. They are built by the runtime from the
authenticated session and the deployment's own attested identity, and they
travel inside a signed envelope.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum, StrEnum
from types import MappingProxyType
from typing import Protocol

from .. import strict
from ..canonical import canonical_json, one_spelling, utc
from ..errors import ContractViolation
from ..strict import Id as Id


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
    proof: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        for key in ("id", "tenant", "session_id", "proof"):
            object.__setattr__(self, key, strict.plain(getattr(self, key)))
        for key in ("roles", "entitlements"):
            values = getattr(self, key)
            if isinstance(values, frozenset):
                object.__setattr__(self, key, frozenset(map(strict.plain, values)))
        object.__setattr__(self, "session_risk", strict.share(self.session_risk, "session_risk"))
        proved = self.authenticated_at
        if isinstance(proved, datetime) and proved.tzinfo is not None:
            # In local time, fifteen minutes can be an hour more when the clocks change.
            object.__setattr__(self, "authenticated_at", utc(proved))


def check_id(what: str, value: str) -> strict.Id:
    return strict.identifier(value, what)


def same_subject(held: str | None, requested: str | None) -> bool:
    """Only the exact subject may use a grant or receive an answer."""
    return held == requested


def party_key(value: str) -> str:
    """Group totals, warnings, conflicts and returns. Never use this to grant access."""
    text = strict.comparison(value, party=True)
    return re.sub(r"[0-9]+", lambda m: m[0].lstrip("0") or "0", text)


def subject_key(subject: str | None) -> str | None:
    return party_key(subject) if subject is not None else None


def person_key(person: str) -> str:
    """Only for exclusion or counting, never for access."""
    return strict.comparison(person)


def _mixes_alphabets(value: str) -> bool:
    """Within one word. A name in Cyrillic before a domain in Latin is an ordinary address."""
    for word in re.findall(r"[^\W\d_]+", value):
        names = {unicodedata.name(char, "").partition(" ")[0] for char in word}
        if len(names & {"LATIN", "CYRILLIC", "GREEK"}) > 1:
            return True
    return False


def check_principal(principal: Principal) -> None:
    """``check_id`` for the person, the tenant and every role. Asked wherever one comes in."""
    if not isinstance(principal, Principal):
        raise ContractViolation("sign-in: invalid principal: return a Principal")
    check_id("the id of a person or service", principal.id)
    if not isinstance(principal.kind, PrincipalKind) or not isinstance(
        principal.auth_strength, AuthStrength
    ):
        raise ContractViolation("sign-in: invalid identity: use PrincipalKind and AuthStrength")
    if _mixes_alphabets(principal.id):
        raise ContractViolation(
            "sign-in: the id of a person or service mixes alphabets: "
            "pass the permanent id from your identity provider"
        )
    check_id("a tenant", principal.tenant)
    for roles in (principal.roles, principal.entitlements):
        if not isinstance(roles, (set, frozenset)):
            raise ContractViolation("roles: invalid collection: supply a frozenset of ids")
        for role in roles:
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

    def __post_init__(self) -> None:
        strict.boolean(self.attested, "workload.attested")
        for key in ("service", "version", "environment"):
            value = strict.identifier(getattr(self, key), f"workload.{key}", public=True)
            object.__setattr__(self, key, value)


class SignInVerifier(Protocol):
    """The site's sign-in service, which vouches for a person."""

    def verify(self, token: str, *, now: datetime) -> Principal:
        """Check the token at the given time and return the proven principal."""
        ...


class UnknownTenant(ContractViolation):
    """The app was not set up for this tenant."""

    reason_code = "unknown_tenant"


class UnprovenPerson(ContractViolation):
    """The person did not come from this platform's sign-in."""

    reason_code = "unproven_person"


@dataclass(frozen=True, slots=True, kw_only=True)
class OwnerKey:
    """Exact authority. Keep missing and empty subjects distinct."""

    app: Id
    tenant: Id
    principal: Id
    subject: str | None
    purpose: str
    scope_tag: str

    def __post_init__(self) -> None:
        for name in ("purpose", "scope_tag"):
            object.__setattr__(self, name, strict.text(getattr(self, name), name))
        if self.subject is not None:
            strict.optional_text(self.subject, "subject")


@dataclass(frozen=True, slots=True, kw_only=True)
class RequestKey:
    key_tag: str | None
    written_tag: str
    request_tag: str
    former_tags: Mapping[str, tuple[str | None, str]]

    def __post_init__(self) -> None:
        if self.key_tag is not None:
            strict.text(self.key_tag, "key_tag")
        strict.optional_text(self.written_tag, "written_tag")
        strict.optional_text(self.request_tag, "request_tag")
        if not isinstance(self.former_tags, Mapping):
            strict.fail("former_tags", "invalid tags: give a mapping")
        saved = {}
        for name, pair in self.former_tags.items():
            strict.text(name, "former_tags")
            if type(pair) is not tuple or len(pair) != 2:
                strict.fail("former_tags", "invalid pair: give (key, request)")
            key, request = pair
            if key is not None:
                strict.text(key, "former_tags.key")
            strict.optional_text(request, "former_tags.request")
            saved[name] = pair
        object.__setattr__(self, "former_tags", MappingProxyType(saved))

    def for_name(self, current: str, name: str) -> tuple[str | None, str]:
        if current == name:
            return self.key_tag, self.request_tag
        return self.former_tags.get(name, (None, ""))


class Identity:
    """Use the owning run for names and the typed written arguments for repeats."""

    def __init__(self, *, tag: Callable[[str, str], str], encode: Callable[[object], str],
                 owner_for: Callable[[str], OwnerKey],
                 former: Callable[[str], tuple[str, ...]]) -> None:
        self._tag = tag
        self._encode = encode
        self._owner_for = owner_for
        self._former = former

    @staticmethod
    def owner(app: str, tenant: str, principal: str, subject: str | None,
              purpose: str, scope_tag: str) -> OwnerKey:
        return OwnerKey(app=strict.identifier(app, "app"),
                        tenant=strict.identifier(tenant, "tenant"),
                        principal=strict.identifier(principal, "principal"),
                        subject=subject, purpose=purpose, scope_tag=scope_tag)

    @staticmethod
    def currency(code: str) -> str:
        from ..registry.currency import _PLACES

        unit = strict.text(code, "currency").strip()
        if not unit.isascii():
            return code
        standard = unit.upper()
        return standard if standard in _PLACES else code

    @staticmethod
    def key_tag(tag: Callable[[str, str], str], app: str, tenant: str, capability: str,
                person: str, subject: str | None, key: str, *, workflow: bool = False) -> str:
        if workflow:
            return "case:" + tag("idempotency", canonical_json(["case", key]))
        return tag("idempotency", canonical_json([
            app, tenant, capability, person, subject, one_spelling(key)
        ]))

    def request(self, run_id: str, capability: str, purpose: str,
                written: Mapping[str, object], client_key: str | None) -> RequestKey:
        owner = self._owner_for(strict.text(run_id, "run_id"))
        strict.text(capability, "capability")
        strict.text(purpose, "purpose")
        if client_key is not None:
            strict.text(client_key, "client_key")
        payload = self._encode(written)

        def mark(*parts: object) -> str:
            return self._tag("idempotency", canonical_json(parts))

        def pair(name: str) -> tuple[str | None, str]:
            key = None if client_key is None else self.key_tag(
                self._tag, owner.app, owner.tenant, name, owner.principal, owner.subject, client_key
            )
            return key, mark("request", name, purpose, payload)

        key, request = pair(capability)
        return RequestKey(key_tag=key, written_tag=mark("written", owner.tenant, payload),
                          request_tag=request, former_tags={
                              name: pair(name) for name in self._former(capability)
                          })
