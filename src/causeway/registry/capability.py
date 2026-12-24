"""The typed capability registry.

The tool plane is the primary safety boundary, because it is what controls
real-world effects. A generic tool ("run this SQL", "send this HTTP request",
"execute this shell command") hands an agent an unbounded blast radius and
leaves policy nothing specific to reason about. A narrow business capability
("issue a refund up to an approved bound", "open a model review case") is small
enough to type, to tier, to bound and to verify afterwards.

So capabilities are registered, not discovered. A capability that is not in the
registry cannot execute, whatever the model proposes and whatever a delegation
envelope happens to name. Registration is also where the platform learns the
facts it needs before it has any idea what the capability does: its risk tier,
whether it is reversible, what it may spend, where it may send data, and how to
check afterwards that it actually happened.
"""

from __future__ import annotations

import inspect
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, fields, is_dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any, Final

from ..canonical import digest
from ..contracts.action import ActionIntent, CredentialGrant
from ..contracts.delegation import Constraints
from ..contracts.human import ApprovalRequirement
from ..contracts.identity import AuthStrength
from ..contracts.limits import Limit, LimitScope
from ..contracts.risk import RiskTier
from ..errors import CapabilityNotRegistered, ConfigurationError, ValidationFailed


class ArgumentType(StrEnum):
    """The argument shapes the platform will normalise and digest."""

    STRING = "string"
    INTEGER = "integer"
    DECIMAL = "decimal"
    BOOLEAN = "boolean"
    ENUM = "enum"
    STRING_LIST = "string_list"


MAX_DECIMAL_PLACES: Final = 64
"""On either side of the point. Beyond it a short text such as ``1E+999999`` would unfold
into a million digits."""


def _plain(amount: Decimal, name: str) -> Decimal:
    """The one spelling of a number: 40, 40.00 and 4E+1 all become ``Decimal("40")``.

    Works on the text, because ``Decimal.normalize`` rounds to the context's precision.
    """
    exponent = amount.as_tuple().exponent
    if not isinstance(exponent, int) or not (
        exponent >= -MAX_DECIMAL_PLACES and amount.adjusted() <= MAX_DECIMAL_PLACES
    ):
        raise ValidationFailed(f"{name!r} is out of range")
    if amount == 0:
        return Decimal(0)
    text = f"{amount:f}"
    return Decimal(text.rstrip("0").rstrip(".") if "." in text else text)


@dataclass(frozen=True, slots=True)
class ArgumentSpec:
    """One argument of a typed capability."""

    name: str
    type: ArgumentType
    description: str
    required: bool = True
    choices: tuple[str, ...] = field(default_factory=tuple)
    max_length: int | None = None
    pattern: str | None = None
    """Full-match regular expression. Required on any argument that is bound to a
    subject, resource or destination, so prose cannot travel in an identifier.
    ``\\d``, ``\\w`` and ``\\s`` mean ASCII only, as they do in the schema a model gets."""
    any_script: bool = False
    """Let the pattern take letters of every script, such as names. Without it an argument
    that is bound to a subject, resource or destination takes ASCII only: a second way to
    write an id would be a second person to a limit."""
    accepts_labels: frozenset[str] = frozenset()
    """Labels of protected data that may appear here. Anything else is refused."""
    free_text: bool = False
    """True for prose a model writes. Detectors run over it as a backstop."""

    def normalise(self, value: Any) -> Any:
        """Coerce ``value`` into its canonical form, or refuse it.

        Normalisation happens before the action digest is taken, so that two
        clients spelling the same action differently -- ``"10"`` and ``10.00``,
        or a list in a different order -- produce the same digest and therefore
        the same approval and the same idempotent result.
        """
        match self.type:
            case ArgumentType.STRING:
                if not isinstance(value, str):
                    raise ValidationFailed(f"{self.name!r} must be a string")
                return self._text(value)
            case ArgumentType.INTEGER:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValidationFailed(f"{self.name!r} must be an integer")
                return value
            case ArgumentType.DECIMAL:
                try:
                    # Route through str so a float argument cannot smuggle in
                    # binary-floating-point error on a monetary amount.
                    amount = Decimal(str(value))
                except (InvalidOperation, ValueError) as exc:
                    raise ValidationFailed(f"{self.name!r} must be a decimal") from exc
                if not amount.is_finite():
                    raise ValidationFailed(f"{self.name!r} must be finite")
                return _plain(amount, self.name)
            case ArgumentType.BOOLEAN:
                if not isinstance(value, bool):
                    raise ValidationFailed(f"{self.name!r} must be a boolean")
                return value
            case ArgumentType.ENUM:
                if value not in self.choices:
                    raise ValidationFailed(f"{self.name!r} must be one of {list(self.choices)}")
                return value
            case ArgumentType.STRING_LIST:
                if not isinstance(value, (list, tuple)) or not all(
                    isinstance(item, str) for item in value
                ):
                    raise ValidationFailed(f"{self.name!r} must be a list of strings")
                items = {self._text(item) for item in value}
                if self.choices and not items <= set(self.choices):
                    raise ValidationFailed(f"{self.name!r} takes only {list(self.choices)}")
                # Sorted and de-duplicated: membership is what the argument
                # means, so two orderings are the same action.
                return sorted(items)
        raise ConfigurationError(f"unhandled argument type {self.type!r}")

    def _text(self, value: str) -> str:
        """Trim one string and hold it to its length and pattern."""
        text = value.strip()
        if self.max_length is not None and len(text) > self.max_length:
            raise ValidationFailed(f"{self.name!r} exceeds its {self.max_length}-character limit")
        flags = 0 if self.any_script else re.ASCII
        if self.pattern is not None and re.fullmatch(self.pattern, text, flags) is None:
            raise ValidationFailed(f"{self.name!r} does not have the expected form")
        return text


@dataclass(frozen=True, slots=True)
class OutputSpec:
    """One field a capability may return. Undeclared fields are dropped."""

    name: str
    label: str | None = None
    """The data label the value carries, or ``None`` for unprotected data."""


@dataclass(frozen=True, slots=True)
class ArgumentBindings:
    """Which arguments carry the values policy reasons about.

    The guard reads amount, destination, resource and subject from here and from
    nowhere else, so what policy checks is always what the handler gets.
    """

    resource: str | None = None
    subject: str | None = None
    destination: str | None = None
    amount: str | None = None
    currency: str | None = None
    fixed_currency: str | None = None
    fields: str | None = None
    """A string-list argument naming the output fields the caller wants."""


@dataclass(frozen=True, slots=True)
class CapabilityResult:
    """What a capability handler returns.

    ``output`` is whatever the caller needs next. ``external_ref`` is the
    downstream system's own identifier, which is what makes post-execution
    verification and reconciliation possible.
    """

    output: dict[str, Any] = field(default_factory=dict, repr=False)
    external_ref: str | None = None
    disclosed: tuple[str, ...] = ()
    """What was sent to someone outside, by category, for the disclosure record. Leave it
    empty and the record lists the output fields."""

    @property
    def output_digest(self) -> str:
        """Digest of the output, recorded on the receipt."""
        return digest(self.output)


Handler = Callable[[ActionIntent, CredentialGrant], CapabilityResult]
"""A capability's implementation. It receives a just-in-time credential and
never reads one from the environment."""

Preview = Callable[[ActionIntent], Mapping[str, str]]
"""Reads what a reviewer must see from the system that holds it. It must change nothing."""

Verifier = Callable[[ActionIntent, CapabilityResult], bool]
"""A post-condition: did the side effect actually land? Retrying a mutation
without checking is how duplicates happen."""

SemanticValidator = Callable[[Mapping[str, Any]], None]
"""A domain check that a schema cannot express. Raises ``ValidationFailed``."""


Reconciler = Callable[[ActionIntent, str | None], bool | None]
"""Asks the downstream system whether an unknown action landed, by intent and
idempotency key. ``None`` means it still cannot tell."""


@dataclass(frozen=True, slots=True)
class Capability:
    """A narrow, typed business capability the platform is willing to execute.

    Registration is where mistakes are cheapest, so everything that can be checked
    here is, and a capability that fails never becomes callable.
    """

    id: str
    version: str
    owner: str
    domain: str
    """The business domain that owns it. Rules match this, not what a run claims."""
    summary: str
    """What a reviewer sees as the title. Written here, never by the agent."""
    risk_tier: RiskTier
    arguments: tuple[ArgumentSpec, ...]
    handler: Handler | None = None
    """What does it. Every capability has one, except R5: that never runs, so it has none."""
    bindings: ArgumentBindings = field(default_factory=ArgumentBindings)
    outputs: tuple[OutputSpec, ...] = ()
    labels: frozenset[str] = frozenset()
    """Protected data this capability always touches, whatever the arguments."""

    irreversible: bool = False
    compensation_capability: str | None = None
    verifier: Verifier | None = None
    reconciler: Reconciler | None = None
    semantic_validators: tuple[SemanticValidator, ...] = ()

    destinations: frozenset[str] | None = None
    """Allowed destinations. ``None`` means data does not leave the platform."""
    max_amount: Decimal | None = None
    currencies: frozenset[str] | None = None
    limits: tuple[Limit, ...] = ()

    required_auth_strength: AuthStrength = AuthStrength.SINGLE_FACTOR
    requires_attested_workload: bool = False
    approval: ApprovalRequirement | None = None
    """Who approves when policy asks for a person. Required from R3 upward."""
    preview: Preview | None = None
    """What to show a reviewer when the arguments only name the thing, such as a
    letter's id. Approving an id nobody opened is not approval."""
    conflicts_with: frozenset[str] = frozenset()
    """Capabilities the same person may not also have performed on this resource."""
    writes_facts: frozenset[str] = frozenset()
    """Facts this capability can change in the system of record. Declaring any
    forces a human approval, or an agent could create the fact it later relies on."""

    def __post_init__(self) -> None:
        specs = {spec.name: spec for spec in self.arguments}
        problems: list[str] = []
        if len(specs) != len(self.arguments):
            problems.append("argument names repeat")
        for role in ("resource", "subject", "destination", "amount", "currency", "fields"):
            name = getattr(self.bindings, role)
            if name is None:
                continue
            spec = specs.get(name)
            if spec is None:
                problems.append(f"{role} is bound to unknown argument {name!r}")
            elif role != "fields" and not spec.required:
                problems.append(f"{name!r} carries the {role}, so it must be required")
            elif role in ("resource", "subject", "destination") and not (
                spec.pattern or spec.type is ArgumentType.ENUM
            ):
                problems.append(f"{name!r} carries the {role}, so it needs a pattern or choices")
            elif role == "amount" and spec.type is not ArgumentType.DECIMAL:
                problems.append(f"{name!r} carries the amount, so it must be a decimal")
            elif role == "fields" and not (spec.type is ArgumentType.STRING_LIST and spec.choices):
                problems.append(f"{name!r} carries the fields, so it must be a list with choices")
        bounds_amount = self.max_amount is not None or any(
            limit.max_amount is not None for limit in self.limits
        )
        if bounds_amount and self.bindings.amount is None:
            problems.append("an amount is bounded but no argument is bound to it")
        if self.bindings.amount and not (self.bindings.currency or self.bindings.fixed_currency):
            problems.append("an amount needs a currency argument or a fixed currency")
        if self.bindings.currency in specs:
            # A total is kept for each currency, so two spellings would be two limits.
            allowed = self.currencies or specs[self.bindings.currency].choices
            if not (self.currencies or specs[self.bindings.currency].type is ArgumentType.ENUM):
                allowed = ()
            if not allowed or len({name.strip().upper() for name in allowed}) != len(allowed):
                problems.append(
                    f"{self.bindings.currency!r} carries the currency, so it needs choices, each "
                    "spelled once; or set currencies, or a fixed currency"
                )
            problems += self._limits_by_currency(frozenset(allowed))
        elif self.bindings.fixed_currency:
            problems += self._limits_by_currency(frozenset({self.bindings.fixed_currency}))
        if self.destinations is not None and self.bindings.destination is None:
            problems.append("destinations are bounded but no argument is bound to them")
        for limit in self.limits:
            if limit.scope in (LimitScope.SUBJECT, LimitScope.RESOURCE) and (
                getattr(self.bindings, limit.scope.value) is None
            ):
                problems.append(f"a {limit.scope.value} limit needs a {limit.scope.value} binding")
        if self.conflicts_with and self.bindings.resource is None:
            problems.append("separation of duties needs a resource binding")
        if self.risk_tier is RiskTier.R5_PROHIBITED:
            if self.handler is not None:
                problems.append("R5 never runs, so it takes no handler")
        elif self.handler is None:
            problems.append("a handler is missing; only R5 has none")
        if self.risk_tier.has_side_effect and self.risk_tier is not RiskTier.R5_PROHIBITED:
            if self.verifier is None:
                problems.append("a side effect needs a verifier")
            if not self.irreversible and self.compensation_capability is None:
                problems.append("declare a compensation, or say irreversible=True")
        if RiskTier.R3_CUSTOMER_IMPACT <= self.risk_tier < RiskTier.R5_PROHIBITED and (
            self.approval is None or not self.approval.authority
        ):
            problems.append("R3 and above must name who can approve")
        if self.irreversible and self.compensation_capability:
            problems.append("an irreversible capability cannot declare a compensation")
        for callback in (self.handler, self.verifier, self.reconciler, self.preview):
            if inspect.iscoroutinefunction(callback):
                problems.append("async callbacks are not supported; a coroutine is always truthy")
        if problems:
            raise ConfigurationError(f"capability {self.id!r}: " + "; ".join(problems))

    def _limits_by_currency(self, allowed: frozenset[str]) -> list[str]:
        """What is wrong with the amount limits, given the currencies this may use.

        Amounts in two currencies cannot be added up. So one limit of 100 for five
        currencies would be 100 in each of them, and nobody would have said so.
        """
        problems: list[str] = []
        covered: dict[LimitScope, set[str]] = {}
        for limit in self.limits:
            if limit.max_amount is None:
                continue
            if limit.currency is None and len(allowed) > 1:
                problems.append(f"a {limit.scope.value} amount limit must name its currency")
            elif limit.currency is not None and limit.currency not in allowed:
                problems.append(f"a limit is in {limit.currency!r}, which this does not use")
            elif limit.currency is not None:
                covered.setdefault(limit.scope, set()).add(limit.currency)
        for scope, named in covered.items():
            if missing := sorted(allowed - named):
                problems.append(f"no {scope.value} amount limit covers {missing}")
        return problems

    @property
    def registry_key(self) -> str:
        """The versioned key under which the capability is registered."""
        return f"{self.id}@{self.version}"

    @property
    def registered_constraints(self) -> Constraints:
        """The capability's own bounds, folded into every delegation.

        A delegation can narrow these further but never past them, so a
        capability registered with a £500 ceiling cannot be talked into £5,000
        by any envelope, prompt or plan.
        """
        return Constraints(
            max_amount=self.max_amount,
            currencies=self.currencies,
            destinations=self.destinations,
            max_risk_tier=self.risk_tier,
        )

    def normalise(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """Validate and canonicalise ``arguments`` against the schema.

        Unknown arguments are rejected rather than dropped: silently ignoring a
        field a caller thought was meaningful is how an approver ends up
        reviewing a different action than the one that executes. Errors never repeat what
        was sent: they are kept as evidence, and a refused value may be one, such as a
        card code, that must not be kept at all.
        """
        specs = {spec.name: spec for spec in self.arguments}
        unknown = set(arguments) - set(specs)
        if unknown:
            raise ValidationFailed(f"{self.id}: {len(unknown)} unknown argument(s)")

        normalised: dict[str, Any] = {}
        for name, spec in specs.items():
            if name not in arguments:
                if spec.required:
                    raise ValidationFailed(f"{self.id}: missing required argument {name!r}")
                continue
            normalised[name] = spec.normalise(arguments[name])
        for role in ("subject", "resource", "destination"):
            name = getattr(self.bindings, role)
            if name is not None and specs[name].type is ArgumentType.STRING:
                _spelled_once(specs[name], normalised[name])

        for validator in self.semantic_validators:
            validator(normalised)
        return normalised

    def as_written(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """The arguments in one spelling each, to tell a repeat from a new request.

        It checks nothing and never raises for a bad value. A token usually fails the
        value's own pattern, so each argument is taken alone: one that cannot be
        normalised is only trimmed, and the others still are. No semantic validator runs,
        because it would be handed the token and may fail on it in any way it likes.
        """
        specs = {spec.name: spec for spec in self.arguments}
        spelled: dict[str, Any] = {}
        for name, value in arguments.items():
            try:
                spelled[name] = specs[name].normalise(value)
            except (KeyError, ValidationFailed):
                spelled[name] = _trimmed(value)
        return spelled


def _spelled_once(spec: ArgumentSpec, text: str) -> None:
    """Refuse an id in another spelling: wide letters, digits of another script, an accent
    apart from its letter, or something that cannot be seen. Limits, separation of duties
    and the history of a person go by the exact text, and the other system may not."""
    if text.isascii():
        return
    odd = any(
        unicodedata.category(char) in ("Cc", "Cf") or (char.isdigit() and not char.isascii())
        for char in text
    )
    if odd or not spec.any_script or unicodedata.normalize("NFKC", text) != text:
        raise ValidationFailed(f"{spec.name!r} is not in its plain spelling")


def _trimmed(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
        return sorted({item.strip() for item in value})
    return value


def _declared(value: Any) -> Any:
    """A declaration as plain data, the same in every process."""
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _declared(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, Mapping):
        return {str(key): _declared(item) for key, item in value.items()}
    if isinstance(value, frozenset | set):
        return sorted(str(item) for item in value)
    if isinstance(value, tuple | list):
        return [_declared(item) for item in value]
    if callable(value):
        named = value if hasattr(value, "__qualname__") else type(value)
        return f"{named.__module__}.{named.__qualname__}"
    return value if value is None or isinstance(value, bool | int) else str(value)


class CapabilityRegistry:
    """The control-plane registry of capabilities the platform will execute."""

    def __init__(self, capabilities: Iterable[Capability] = ()) -> None:
        self._by_id: dict[str, Capability] = {}
        self._frozen = False
        for capability in capabilities:
            self.register(capability)

    def register(self, capability: Capability) -> None:
        """Add a capability, refusing to silently replace an existing one."""
        if self._frozen:
            raise ConfigurationError("the registry is frozen once a platform is built")
        if capability.id in self._by_id:
            raise ConfigurationError(
                f"capability {capability.id!r} is already registered; "
                "register a new version explicitly rather than shadowing it"
            )
        self._by_id[capability.id] = capability

    def freeze(self) -> None:
        """Stop further registration, after checking that references resolve."""
        for capability in self._by_id.values():
            named = capability.conflicts_with | (
                {capability.compensation_capability}
                if capability.compensation_capability
                else frozenset()
            )
            missing = sorted(named - set(self._by_id))
            if missing:
                raise ConfigurationError(f"{capability.id!r} refers to unregistered {missing}")
        self._frozen = True

    def get(self, capability_id: str) -> Capability:
        """Look up a capability, or refuse the action outright."""
        try:
            return self._by_id[capability_id]
        except KeyError:
            raise CapabilityNotRegistered(
                f"capability {capability_id!r} is not registered, so it cannot execute"
            ) from None

    def has(self, capability_id: str) -> bool:
        """Whether a capability is registered."""
        return capability_id in self._by_id

    def all(self) -> tuple[Capability, ...]:
        """Every registered capability, in registration order."""
        return tuple(self._by_id.values())

    def ids(self) -> frozenset[str]:
        """The set of registered capability identifiers."""
        return frozenset(self._by_id)

    @property
    def digest(self) -> str:
        """Identifies everything declared here, for the record of what was in force.

        A callback counts by its name, so a change inside a handler does not show. The
        version of the capability is there for that.
        """
        return digest([_declared(self._by_id[key]) for key in sorted(self._by_id)])

    def routing_criteria(self) -> dict[str, str | None]:
        """Capability summaries shaped as ``Choice`` criteria.

        This is how intent routing stays closed: the judgment plane can only
        select a capability that is actually registered, because the option set
        *is* the registry.
        """
        return {capability.id: capability.summary for capability in self._by_id.values()}
