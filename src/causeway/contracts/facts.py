"""Facts: what a system of record says, with a date and a reference.

A decision has four kinds of input, and they are not equally trusted:

* a **proposal** from the model: names a capability and arguments, trusted for nothing;
* a **signal** from a judgment model: can only tighten a decision;
* a **fact** from a system of record: can satisfy a condition a rule states;
* an **approval** from an authenticated person who is not the requester.

A fact is how "consent is on file" or "this trader is not inside the wall" enters
a decision. A model can never supply one. A missing, stale or failing fact denies.

The request deliberately has no arguments and no free text. If text a model wrote
could reach the provider, a fact would become a way to launder model output into
authority. The answer carries the digest of the question, so an answer about one
patient cannot be used for another.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol, runtime_checkable

from .. import strict
from ..canonical import CanonicalEncodingError, digest, utc
from ..errors import ConfigurationError, ContractViolation


@dataclass(frozen=True, slots=True)
class FactRequest:
    """One closed question for a system of record."""

    name: str
    tenant: str
    principal_id: str
    capability: str
    purpose: str
    at: datetime
    subject: str | None = None
    """Whose data or money this is: a patient, customer or claimant reference."""
    counterparty: str | None = None
    """Who receives it. Consent to tell a cardiologist is not consent to tell an employer."""
    resource: str | None = None
    fields: frozenset[str] = frozenset()
    """What is being asked for, from the argument's closed list of choices. An
    authorization usually covers some sections and not others."""
    labels: frozenset[str] = frozenset()
    amount: Decimal | None = field(
        default=None, repr=False
    )
    currency: str | None = None
    parent_resource: str | None = None

    @property
    def digest(self) -> str:
        """Identity of the question, without the time it was asked."""
        return digest(
            {
                "name": self.name,
                "tenant": self.tenant,
                "principal_id": self.principal_id,
                "capability": self.capability,
                "purpose": self.purpose,
                "subject": self.subject,
                "counterparty": self.counterparty,
                "resource": self.resource,
                "fields": self.fields,
                "labels": self.labels,
                "amount": self.amount,
                "currency": self.currency,
                **({"parent_resource": self.parent_resource}
                   if self.parent_resource is not None else {}),
            }
        )


@dataclass(frozen=True, slots=True)
class Fact:
    """A dated answer from a system of record."""

    name: str
    holds: bool
    source: str
    ref: str
    """The record that proves it, such as a consent form id. Never empty: an answer
    nobody can look up is an opinion."""
    observed_at: datetime
    request_digest: str
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        try:
            strict.boolean(self.holds, "fact.holds")
        except ConfigurationError:
            raise ContractViolation(
                "fact: holds must be True or False: compare the record's value"
            ) from None
        for key in ("source", "ref", "name", "request_digest"):
            object.__setattr__(self, key, strict.text(getattr(self, key), f"fact.{key}"))


@dataclass(frozen=True, slots=True)
class FactCondition:
    """A rule's demand that a fact holds and is fresh enough."""

    name: str
    max_age: timedelta | None = None

    def met_by(self, fact: Fact | None, request: FactRequest) -> bool:
        """Whether ``fact`` answers ``request``, says yes, and is still fresh."""
        if fact is None or not fact.holds or fact.name != self.name:
            return False
        if request.name != self.name or fact.request_digest != request.digest:
            return False
        try:
            at, observed = utc(request.at), utc(fact.observed_at)
            if fact.expires_at is not None and at >= utc(fact.expires_at):
                return False
        except CanonicalEncodingError:
            return False
        return observed <= at and (self.max_age is None or at - observed <= self.max_age)


@runtime_checkable
class FactProvider(Protocol):
    """An adapter over one system of record.

    Stamp ``Fact.observed_at`` with ``request.at``, or with an earlier time when the
    record was really read earlier. ``causeway.gateway.facts.answer`` stamps it for you.
    Your own clock is usually a little later than ``request.at``, and a fact from after
    the request is refused, always and without a retry.

    Two more attributes are optional, both a set of fact names. ``general``: facts that are
    not about one record, so they never allow a change alone. ``covers_amount``: facts whose
    answer took ``request.amount`` into account. Left out, a provider has neither.
    """

    @property
    def names(self) -> frozenset[str]:
        """The facts this provider can answer."""
        ...

    def fetch(self, request: FactRequest) -> Fact | None:
        """Answer, or return ``None`` when the system has no record.

        Raise when the system cannot be reached. The guard treats that as
        retryable, and still denies in the meantime.
        """
        ...
