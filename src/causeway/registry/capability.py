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

import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, is_dataclass
from datetime import timedelta
from decimal import Decimal
from enum import Enum, StrEnum
from functools import wraps
from typing import TYPE_CHECKING, Any, Final, TypeVar
from uuid import UUID

from .. import strict
from ..canonical import PLAIN_TYPES, _record_fields, digest
from ..contracts.action import ActionIntent, CredentialGrant
from ..contracts.action import id_text as id_text
from ..contracts.delegation import Constraints
from ..contracts.human import ApprovalRequirement
from ..contracts.identity import AuthStrength, DataClass, Identity
from ..contracts.limits import Limit, LimitScope
from ..contracts.risk import FLOOR, RiskTier, Touches
from ..contracts.store import AddressLinks, address_restorations
from ..errors import (
    CapabilityNotRegistered,
    ConfigurationError,
    PolicyDenied,
    ValidationFailed,
    check_removed,
)
from ..ids import ACTION_PATTERN
from ..required import UNSET, missing
from .patterns import EXAMPLES, accepts_prose, digits_only, id_limit, minimum_width


class _Label(Enum):
    OPEN = "open"


OPEN: Final[Any] = _Label.OPEN
"""An explicit choice to leave an output without a label."""


class _Inside(frozenset[str]):
    """Distinct from an accidentally empty list of destinations."""


INSIDE: Final = _Inside()
"""Text stays in the organisation's own systems."""


class Text(StrEnum):
    """Who will read prose in an argument."""

    FOR_A_PERSON = "for_a_person"
    SEARCH_WORDS = "search_words"


class ArgumentType(StrEnum):
    """The argument shapes the platform will normalise and digest."""

    STRING = "string"
    INTEGER = "integer"
    DECIMAL = "decimal"
    BOOLEAN = "boolean"
    ENUM = "enum"
    STRING_LIST = "string_list"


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
    text: Text | None = None
    links: frozenset[str] = frozenset()
    holds_address: bool = False
    resolves: str | None = None
    minimum: int | Decimal | None = None
    maximum: int | Decimal | None = None
    names_party: bool | None = None
    """Does the value name a person or company? Applies to each item of a list."""

    @property
    def bounds(self) -> str:
        if self.minimum is None or self.maximum is None:
            return ""
        return f"minimum={self.minimum:,} maximum={self.maximum:,}"

    @property
    def length_limit(self) -> int | None:
        if self.text is not None or not self.pattern:
            return self.max_length
        limit = id_limit(self.pattern, self.any_script, self.holds_address)
        return limit if self.max_length is None else min(limit, self.max_length)

    def _check_number(self, value: int | Decimal) -> None:
        if self.minimum is not None and self.maximum is not None and not (
            self.minimum <= value <= self.maximum
        ):
            raise ValidationFailed(
                f"{self.name!r}: out of range: use a value between {self.minimum:,} "
                f"and {self.maximum:,}"
            )

    def normalise(self, value: Any) -> Any:
        """Coerce ``value`` into its canonical form, or refuse it.

        Normalisation happens before the action digest is taken, so that two
        clients spelling a number as ``"10"`` and ``10.00`` agree. This method sorts
        lists and removes duplicates.
        """
        path = repr(self.name)
        try:
            match self.type:
                case ArgumentType.STRING:
                    return self._text(strict.optional_text(value, path))
                case ArgumentType.INTEGER | ArgumentType.DECIMAL:
                    number = (strict.whole(value, path) if self.type is ArgumentType.INTEGER
                              else strict.decimal(value, path))
                    self._check_number(number)
                    return number
                case ArgumentType.BOOLEAN:
                    return strict.boolean(value, path)
                case ArgumentType.ENUM:
                    return strict.choice(value, path, self.choices)
                case ArgumentType.STRING_LIST:
                    words = strict.list_of(strict.optional_text, allow_empty=True)(value, path)
                    items = {self._text(item) for item in words}
                    if self.choices and not items <= set(self.choices):
                        raise ValidationFailed(f"{path}: unknown item: use {self.choices}")
                    return sorted(items)
        except ConfigurationError as exc:
            raise ValidationFailed(str(exc)) from None
        raise ConfigurationError(f"unhandled argument type {self.type!r}")

    def _text(self, value: str) -> str:
        """Trim one string and hold it to its length and pattern."""
        limit = self.length_limit
        if (self.pattern and self.text is None and limit is not None
                and any(map(str.isspace, value))):
            raise ValidationFailed(
                f"{self.name!r} does not have the expected form: white space in id: "
                "remove all spaces" + EXAMPLES
            )
        # Leave controls at either edge for the same check as the middle of a note.
        text = value.strip(" \t\n") if self.text is Text.FOR_A_PERSON else value.strip()
        if limit is not None and len(text) > limit:
            raise ValidationFailed(
                f"{self.name!r} exceeds its {limit}-character limit: use at most {limit} characters"
            )
        flags = 0 if self.any_script else re.ASCII
        if self.pattern is not None and re.fullmatch(self.pattern, text, flags) is None:
            raise ValidationFailed(
                f"{self.name!r} does not have the expected form: match its pattern" + EXAMPLES
            )
        return text


RETURN_OF: Final = ArgumentSpec(
    "return_of", ArgumentType.STRING, "Action id of the original payment or loan",
    pattern=ACTION_PATTERN, names_party=False,
)


@dataclass(frozen=True, slots=True, init=False)
class OutputSpec:
    """One field a capability may return. OPEN reads back as None."""

    name: str
    _label: str | None

    if TYPE_CHECKING:
        def __init__(self, name: str, label: str) -> None: ...
    else:
        def __init__(self, name: str, label: str = UNSET, *, _label: str | None = UNSET) -> None:
            # replace() copies the stored label. An explicit label always wins.
            value = _label if label is UNSET else label
            object.__setattr__(self, "name", name)
            object.__setattr__(self, "_label", None if value is OPEN else value)
            if label is None or not self.said:
                raise missing(
                    f"output {name!r}",
                    f"say who may read {name!r}: a label of the profile, or OPEN",
                )

    @property
    def label(self) -> str | None:
        return self._label

    @property
    def said(self) -> bool:
        return self._label is not UNSET


_Declaration = TypeVar("_Declaration")


def _single_record(cls: type[_Declaration]) -> type[_Declaration]:
    """Explain retired inputs before Python reports an unexpected argument."""
    init = vars(cls)["__init__"]

    @wraps(init)
    def checked(self: _Declaration, *args: Any, **kwargs: Any) -> None:
        if cls is ArgumentBindings and len(args) >= 8:
            check_removed("items", kind=cls.__name__)
        check_removed(*kwargs, kind=cls.__name__)
        init(self, *args, **kwargs)

    type.__setattr__(cls, "__init__", checked)
    return cls


@_single_record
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

    def __post_init__(self) -> None:
        code = self.fixed_currency
        if code is not None:
            if not isinstance(code, str) or not code.strip():
                raise ConfigurationError("empty fixed_currency: supply a nonempty currency code")
            object.__setattr__(self, "fixed_currency", Identity.currency(code))


@dataclass(frozen=True, slots=True)
class CapabilityResult:
    """What a handler returns or a reconciler recovers.

    ``output`` is whatever the caller needs next. ``external_ref`` is the
    downstream system's own identifier, which is what makes post-execution
    verification and reconciliation possible.
    """

    output: dict[str, Any] = field(default_factory=dict, repr=False)
    external_ref: str | int | None = None
    disclosed: tuple[str, ...] | None = None
    """Fields sent to someone outside. An empty tuple means no fields.
    None means no field report. A lookup that omits it keeps any earlier report."""

    subject: str | None = field(default=None, repr=False)
    tenant: str | None = None

    def __post_init__(self) -> None:
        ref = self.external_ref
        ref = str(ref) if isinstance(ref, UUID) else strict.plain(ref)
        object.__setattr__(self, "external_ref", ref)
        if self.tenant is not None:
            object.__setattr__(self, "tenant", strict.identifier(self.tenant, "result.tenant"))
        object.__setattr__(self, "subject", strict.plain(self.subject))

    @property
    def output_digest(self) -> str:
        """Digest of the output, recorded on the receipt."""
        return digest(self.output)


Handler = Callable[[ActionIntent, CredentialGrant], CapabilityResult]
"""A capability's implementation. It receives a just-in-time credential and
never reads one from the environment."""

Preview = Callable[[ActionIntent], Mapping[str, str]]
"""Reads what a reviewer must see from the system that holds it. It must change nothing."""

Verifier = Callable[[ActionIntent, CapabilityResult], bool | None]
"""A post-condition: did the side effect actually land? Retrying a mutation
without checking is how duplicates happen."""

SemanticValidator = Callable[[Mapping[str, Any]], None]
"""A domain check that a schema cannot express. Raises ``ValidationFailed``."""


Reconciler = Callable[[ActionIntent, str | None], CapabilityResult | bool | None]
"""Asks the downstream system whether an unknown action landed, by intent and
idempotency key. Return the record if found, True for delivery alone, False
for a certain non-effect or None if the system cannot tell."""


def _effects(touches: object) -> frozenset[Touches]:
    if isinstance(touches, Touches):
        return frozenset({touches})
    if isinstance(touches, Collection):
        values = tuple(touches)
        if values and all(isinstance(value, Touches) for value in values):
            return frozenset(values)
    return frozenset()  # Report the missing choice with the other problems.


class _Destinations(frozenset[str]):
    """Keep the class declarations when the capability is copied."""

    def __init__(self, classes: Mapping[str, DataClass]) -> None:
        self.classes = dict(classes)


@_single_record
@dataclass(frozen=True, slots=True, kw_only=True)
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
    touches: frozenset[Touches] = UNSET
    risk_tier: RiskTier
    if not TYPE_CHECKING:
        risk_tier = None
    arguments: tuple[ArgumentSpec, ...]
    handler: Handler | None = None
    """What does it. Every capability has one, except R5: that never runs, so it has none."""
    bindings: ArgumentBindings = field(default_factory=ArgumentBindings)
    outputs: tuple[OutputSpec, ...] = ()
    labels: frozenset[str] = frozenset()
    """Protected data this capability always touches, whatever the arguments."""

    formerly: tuple[str, ...] = ()
    """Earlier ids of this capability. Only the current id can be called."""
    irreversible: bool = False
    compensation_capability: str | None = None
    verifier: Verifier | None = None
    reconciler: Reconciler | None = None
    reconciles_versions: frozenset[str] = frozenset()
    """Earlier versions whose open actions ``reconciler`` can also answer for. Name one only
    if the key, the target system and the meaning of the arguments are the same as then. A
    wrong "it did not happen" frees the key, and the next attempt pays a second time."""
    semantic_validators: tuple[SemanticValidator, ...] = ()

    destinations: frozenset[str] | None = None
    """Allowed destinations. Use INSIDE for text that stays in your own systems."""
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

    compiled: bool = field(default=False, init=False)
    """Only statements compiled by the framework may set this."""

    if TYPE_CHECKING:
        # The constructor accepts single effects and mappings. Readers get frozen sets.
        def __init__(
            self,
            *,
            id: str,
            version: str,
            owner: str,
            domain: str,
            summary: str,
            arguments: tuple[ArgumentSpec, ...],
            handler: Handler | None = None,
            bindings: ArgumentBindings = ArgumentBindings(),
            outputs: tuple[OutputSpec, ...] = (),
            labels: frozenset[str] = frozenset(),
            formerly: tuple[str, ...] = (),
            irreversible: bool = False,
            compensation_capability: str | None = None,
            verifier: Verifier | None = None,
            reconciler: Reconciler | None = None,
            reconciles_versions: frozenset[str] = frozenset(),
            semantic_validators: tuple[SemanticValidator, ...] = (),
            max_amount: Decimal | None = None,
            currencies: frozenset[str] | None = None,
            limits: tuple[Limit, ...] = (),
            required_auth_strength: AuthStrength = AuthStrength.SINGLE_FACTOR,
            requires_attested_workload: bool = False,
            approval: ApprovalRequirement | None = None,
            preview: Preview | None = None,
            conflicts_with: frozenset[str] = frozenset(),
            writes_facts: frozenset[str] = frozenset(),
            touches: Touches | Collection[Touches],
            risk_tier: RiskTier | None = None,
            destinations: Mapping[str, DataClass] | Collection[str] | None = None,
        ) -> None: ...

    @property
    def _while_waiting(self) -> bool:
        return not self.risk_tier.has_side_effect

    @property
    def asks_a_person(self) -> bool:
        """Whether the declared effects need a person to decide."""
        if self.compiled:
            return False
        return (
            self.irreversible
            or bool(self.touches & {Touches.MONEY, Touches.RIGHT, Touches.CARE, Touches.SYSTEM})
            or self.unchecked_resource
            or (
                Touches.MESSAGE in self.touches
                and any(arg.text is not None or self.unbound(arg) for arg in self.arguments)
            )
        )

    @property
    def unchecked_resource(self) -> bool:
        """Binding a message to a record does not prove that the record exists."""
        return (not self.compiled and Touches.MESSAGE in self.touches
                and self.bindings.resource != self.bindings.subject
                and any(arg.name == self.bindings.resource and not arg.resolves
                        for arg in self.arguments))

    def unbound(self, arg: ArgumentSpec) -> bool:
        bind = self.bindings
        return not arg.resolves and arg.name not in (bind.subject, bind.resource, bind.destination)

    def _party_problems(self, arg: ArgumentSpec) -> list[str]:
        if type(arg.names_party) not in (bool, type(None)):
            return [f"{arg.name!r}: invalid names_party: use True, False or None"]
        if arg.names_party is False and arg.name in (
            self.bindings.subject, self.bindings.resource
        ):
            return [f"{arg.name!r}: bound subject or resource: remove names_party=False"]
        if arg.names_party and arg.type in (ArgumentType.BOOLEAN, ArgumentType.DECIMAL):
            return [f"{arg.name!r}: cannot hold an id: remove names_party=True"]
        return []

    def check_address_parties(self) -> None:
        """A destination, list or lookup can name a supplier or just a branch."""
        for arg in self.arguments:
            if arg.names_party is not None or arg.holds_address is True or arg.name in (
                self.bindings.subject, self.bindings.resource
            ):
                continue
            if arg.type in (ArgumentType.STRING, ArgumentType.INTEGER) or (
                arg.type == ArgumentType.STRING_LIST and not arg.choices
            ):
                raise ConfigurationError(
                    f"{self.id}.{arg.name}: missing party declaration: write names_party=True "
                    "if it names a person or company, or names_party=False otherwise"
                )

    @property
    def stays_inside(self) -> bool:
        return isinstance(self.destinations, _Inside)

    @property
    def fixed_destination(self) -> str | None:
        if self.bindings.destination is None and self.destinations:
            return next(iter(self.destinations))
        return None

    def class_for(self, destination: str) -> DataClass:
        """The declared ceiling for a destination. A name alone means PUBLIC."""
        if isinstance(self.destinations, _Destinations):
            return self.destinations.classes.get(destination, DataClass.PUBLIC)
        return DataClass.PUBLIC

    def __post_init__(self) -> None:
        self._check_collections()
        strict.boolean(self.irreversible, f"{self.id}.irreversible")
        strict.boolean(self.requires_attested_workload, f"{self.id}.requires_attested_workload")
        effects = _effects(self.touches)
        object.__setattr__(self, "touches", effects)
        if not isinstance(self.required_auth_strength, AuthStrength):
            raise ConfigurationError(f"{self.id}.required_auth_strength: invalid: use AuthStrength")
        if self.risk_tier is not None and not isinstance(self.risk_tier, RiskTier):
            raise ConfigurationError(f"{self.id}.risk_tier: invalid: use RiskTier")
        self._set_tier(self.risk_tier)
        for arg in self.arguments:
            self._check_menu(arg)
        specs = {spec.name: spec for spec in self.arguments}
        destination = specs.get(self.bindings.destination or "")
        if (self.destinations is None and destination is not None
                and destination.type is ArgumentType.ENUM):
            self._freeze_destinations(destination.choices)
        else:
            self._freeze_destinations(self.destinations)
        problems: list[str] = []
        if not isinstance(self.formerly, tuple) or any(
            not isinstance(old, str) or not old.strip() or old.startswith(("say.", "memory."))
            for old in self.formerly
        ):
            problems.append("invalid former ids: use formerly=('old.id',)")
        if not self.touches:
            problems.append(
                "say what it touches: touches=Touches.NOTHING for a read, "
                "or one or more of RECORD, MESSAGE, MONEY, RIGHT, CARE, SYSTEM"
            )
        check_removed(self.id, self.compensation_capability, *self.conflicts_with)
        if self.id.startswith("memory.") or (
            self.id.startswith("say.") and not isinstance(self, _FrameworkCapability)
        ):
            problems.append("say. and memory. are reserved: choose another id")

        for arg in self.arguments:
            if arg.type is ArgumentType.STRING and arg.choices:
                problems.append(f"{arg.name!r} is a STRING with choices: use ArgumentType.ENUM")
            examples = EXAMPLES if arg.text is None else ""
            problems.extend(problem + examples for problem in self._string_problems(arg))
            problems.extend(self._number_problems(arg))
            problems.extend(self._party_problems(arg))
            if arg.name == RETURN_OF.name and arg != RETURN_OF:
                problems.append("return_of: expected one action id: use RETURN_OF in arguments")
            problems.extend(self._key_problems(arg))
        problems.extend(self._effect_problems())
        if len({out.name for out in self.outputs}) != len(self.outputs):
            problems.append("duplicate output: name each field once")
        for out in self.outputs:
            strict.text(out.name, f"{self.id}.output")
            if out.label is not None and (not isinstance(out.label, str) or not out.label.strip()):
                problems.append(f"say who may read {out.name!r}: a label of the profile, or OPEN")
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
            elif role == "amount" and spec.type is not ArgumentType.DECIMAL:
                problems.append(f"{name!r} carries the amount, so it must be a decimal")
            elif role == "fields" and not (spec.type is ArgumentType.STRING_LIST and spec.choices):
                problems.append(f"{name!r} carries the fields, so it must be a list with choices")
            elif (role == "fields" and not self.risk_tier.has_side_effect
                  and set(spec.choices) - {out.name for out in self.outputs}):
                problems.append(f"{self.id}.{name}: unknown read fields: name only outputs")
        bounds_amount = self.max_amount is not None or any(
            limit.max_amount is not None for limit in self.limits
        )
        if bounds_amount and self.bindings.amount is None:
            problems.append("an amount is bounded but no argument is bound to it")
        if self.bindings.amount and not (self.bindings.currency or self.bindings.fixed_currency):
            problems.append("an amount needs a currency argument or a fixed currency")
        problems.extend(self._currency_problems(specs))
        problems.extend(self._destination_problems(destination))
        for limit in self.limits:
            if limit.of is not None:
                unit = specs.get(limit.of)
                if (not unit or not unit.required or unit.type is not ArgumentType.INTEGER
                        or unit.minimum is None or unit.maximum is None or unit.minimum < 0):
                    problems.append(
                        f"{limit.of!r} cannot be totalled: name a required bounded INTEGER "
                        "with minimum=0 or higher and set maximum"
                    )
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
            if Touches.MONEY in self.touches and not callable(self.reconciler):
                problems.append("MONEY needs a lookup: supply reconciler=lambda intent, key: None "
                                "if the system cannot tell")
            if self.verifier is None:
                problems.append("a side effect needs a verifier")
            if not self.irreversible and self.compensation_capability is None:
                problems.append("declare a compensation, or say irreversible=True")
        if RiskTier.R3_CUSTOMER_IMPACT <= self.risk_tier < RiskTier.R5_PROHIBITED and (
            not self.compiled and (self.approval is None or not self.approval.authority)
        ):
            problems.append("R3 and above must name who can approve")
        deciders = self.approval.decider_arguments if self.approval else frozenset()
        if wrong := sorted(
            deciders.difference(a.name for a in self.arguments if self.unbound(a))
        ):
            problems.append(
                f"decider_arguments {wrong}: name arguments that are not bound, because "
                "whoever the action is about cannot decide it"
            )
        if self.irreversible and self.compensation_capability:
            problems.append("an irreversible capability cannot declare a compensation")
        if not isinstance(self.reconciles_versions, frozenset) or not all(
            isinstance(version, str) and version for version in self.reconciles_versions
        ):
            # A plain string would be searched for a part of itself: "1" is in "10".
            problems.append("reconciles_versions is a frozenset of version names")
        elif self.reconciles_versions and self.reconciler is None:
            problems.append("reconciles_versions needs a reconciler")
        for role in ("handler", "verifier", "reconciler", "preview"):
            callback = getattr(self, role)
            if callback is not None:
                strict.sync(callback, f"{self.id}.{role}")
        for validator in self.semantic_validators:
            strict.sync(validator, f"{self.id}.semantic_validators")
        if problems:
            raise ConfigurationError(f"capability {self.id!r}: " + "; ".join(problems))

        object.__setattr__(self, "max_amount", self.registered_constraints.max_amount)

    def _check_collections(self) -> None:
        for field_name in ("labels", "currencies", "conflicts_with", "writes_facts"):
            values = getattr(self, field_name)
            if field_name == "currencies" and values is None:
                continue
            strict.members(values, f"{self.id}.{field_name}", strict.text,
                           kind=frozenset, empty=True)
        for field_name in ("arguments", "outputs", "limits", "semantic_validators"):
            if type(getattr(self, field_name)) is not tuple:
                raise ConfigurationError(f"{self.id}.{field_name}: wrong collection: use a tuple")
        for arg in self.arguments:
            for field_name in ("accepts_labels", "links"):
                strict.members(getattr(arg, field_name), f"{arg.name}.{field_name}",
                               strict.text, kind=frozenset, empty=True)

    def _check_menu(self, arg: ArgumentSpec) -> None:
        from ..protect.detect import format_problem

        path = f"{self.id}.{arg.name}"
        strict.boolean(arg.required, f"{path}.required")
        strict.boolean(arg.any_script, f"{path}.any_script")
        address = f"{path}.holds_address (say holds_address=True or False)"
        strict.boolean(arg.holds_address, address)
        if arg.resolves is not None:
            strict.name(arg.resolves, f"{path}.resolves")
        if not isinstance(arg.type, ArgumentType):
            raise ConfigurationError(f"{path}: invalid type: use ArgumentType")
        currency = arg.name == self.bindings.currency
        menu = f"{path}.choices" + (" (currency: nonempty codes)" if currency else "")
        if arg.type is ArgumentType.ENUM and not arg.choices:
            raise ConfigurationError(f"{menu}: empty enum: give a nonempty tuple of choices")
        strict.members(arg.choices, menu, strict.text, kind=tuple, empty=True)
        for choice in arg.choices:
            if problem := format_problem(choice):
                raise ConfigurationError(f"{menu}: {problem}")
        if arg.choices and arg.type in (ArgumentType.BOOLEAN, ArgumentType.INTEGER,
                                       ArgumentType.DECIMAL):
            raise ConfigurationError(f"{path}.choices: unused menu: use ENUM or STRING_LIST")
        if arg.max_length is not None:
            length = strict.integer(1)(arg.max_length, f"{path}.max_length")
            object.__setattr__(arg, "max_length", length)
        if ((arg.pattern is not None or arg.max_length is not None)
                and arg.type not in (ArgumentType.STRING, ArgumentType.STRING_LIST)):
            raise ConfigurationError(f"{path}: invalid type: bind a typed identifier "
                                     "or remove pattern and max_length")
        if arg.pattern is not None:
            width = minimum_width(arg.pattern, arg.any_script)
            if width is None:
                raise ConfigurationError(f"{path}: invalid pattern: give a valid pattern")
            limit = arg.length_limit
            if limit is not None and limit < width:
                raise ConfigurationError(f"{path}: max_length too small: allow at least {width}")
        if arg.choices and arg.type is ArgumentType.STRING_LIST:
            try:
                if any(arg._text(choice) != choice for choice in arg.choices):
                    raise ValidationFailed("choice changes spelling")
            except ValidationFailed as exc:
                raise ConfigurationError(
                    f"{path}: unusable choices: match pattern and length"
                ) from exc

    def _destination_problems(self, spec: ArgumentSpec | None) -> list[str]:
        name = self.bindings.destination
        if self.stays_inside:
            if name is not None:
                return ["INSIDE has no destination: remove the binding or name destinations"]
            return []
        if self.destinations and any(
            not isinstance(place, str) or not place.strip() for place in self.destinations
        ):
            return ["empty destination: name each recipient or use INSIDE for internal text"]
        if spec is not None and not any(
            _can_send(spec, place) for place in self.destinations or ()
        ):
            return [f"{name!r} has no allowed destination: give destinations matching the argument"]
        if name is not None or Touches.MESSAGE in self.touches:
            return []  # A message already requires a bound recipient.
        if self.destinations and len(self.destinations) > 1:
            return ["several destinations: bind the destination argument"]
        if not self.destinations and any(arg.text is not None for arg in self.arguments):
            return ["text has no destination: name destinations, bind a destination "
                    "or say destinations=INSIDE"]
        return []

    def _number_problems(self, arg: ArgumentSpec) -> list[str]:
        number = arg.type in (ArgumentType.INTEGER, ArgumentType.DECIMAL)
        low, high = arg.minimum, arg.maximum
        if low is None and high is None:
            if (not number or self.touches == {Touches.NOTHING}
                    or arg.name == self.bindings.amount):
                return []
            return [f"{arg.name!r} has no bounds: set minimum and maximum or bind the amount"]

        def valid(value: int | Decimal) -> bool:
            if type(value) is int:
                return True
            if arg.type is not ArgumentType.DECIMAL or not isinstance(value, Decimal):
                return False
            try:
                strict.decimal(value, arg.name)
            except ConfigurationError:
                return False
            return True

        if not number:
            return [f"{arg.name!r} is not a number: remove minimum and maximum"]
        if (low is None or high is None or not valid(low) or not valid(high)
                or low > high):
            return [f"{arg.name!r} has invalid bounds: set minimum and maximum in order "
                    "using integers for INTEGER and finite numbers for DECIMAL"]
        return []

    def _set_tier(self, tier: RiskTier | None) -> None:
        if tier is None:
            floor = RiskTier.R3_CUSTOMER_IMPACT if self.irreversible else RiskTier.R1_INTERNAL_READ
            object.__setattr__(self, "risk_tier", max([floor, *(FLOOR[t] for t in self.touches)]))

    def _freeze_destinations(
        self, destinations: Mapping[str, DataClass] | Collection[str] | None,
    ) -> None:
        if isinstance(destinations, (str, bytes)):
            raise ConfigurationError("destinations: scalar text: use a collection of names")
        if isinstance(destinations, Mapping):
            if not all(isinstance(level, DataClass) for level in destinations.values()):
                raise ConfigurationError("destinations: invalid classification: use DataClass")
            object.__setattr__(self, "destinations", _Destinations(destinations))
        elif destinations is not None and not isinstance(destinations, frozenset):
            object.__setattr__(self, "destinations", frozenset(destinations))

    def _effect_problems(self) -> list[str]:
        problems = []
        read = not self.risk_tier.has_side_effect
        if self.touches and (
            (self.risk_tier is not RiskTier.R5_PROHIBITED
             and read != (self.touches == {Touches.NOTHING}))
            or (Touches.NOTHING in self.touches and len(self.touches) > 1)
        ):
            problems.append(
                "a read touches NOTHING alone and is R0 or R1; anything else is R2 or higher"
            )
        for tier in (RiskTier.R2_REVERSIBLE_WRITE, RiskTier.R3_CUSTOMER_IMPACT):
            if self.risk_tier >= tier:
                continue
            effects = sorted(effect for effect in self.touches if FLOOR[effect] == tier)
            reasons = ["touches " + " and ".join(effects)] if effects else []
            if self.irreversible and tier == RiskTier.R3_CUSTOMER_IMPACT:
                reasons.append("cannot be undone")
            if reasons:
                problems.append(f"it {' and '.join(reasons)}, so it is at least {tier.label}")
        if self.compensation_capability == self.id:
            problems.append(
                "it names itself as its own undo; name the capability that puts it back"
            )
        if Touches.MESSAGE in self.touches and not self.bindings.destination:
            problems.append("it touches MESSAGE, so bind the argument that says who receives it")
        if Touches.MONEY in self.touches:
            if not self.bindings.amount:
                problems.append(
                    "it touches MONEY: bind the amount with ArgumentBindings(amount=...)"
                )
        elif self.bindings.amount is not None:
            problems.append("an amount is bound, so it touches MONEY")
        if self.bindings.amount is None and self.risk_tier.has_side_effect:
            for arg in self.arguments:
                if _looks_like_money(arg):
                    problems.append(f"{arg.name!r} looks like money: bind the amount")
        return problems

    def _currency_problems(self, specs: Mapping[str, ArgumentSpec]) -> list[str]:
        """Only currencies a caller can choose need totals. Each choice must work."""
        bound = self.bindings
        allowed = Constraints(currencies=self.currencies).currencies
        if allowed is not None and self.currencies and len(allowed) != len(self.currencies):
            raise ConfigurationError("currencies: carries the currency twice: spell it once")
        problems = []
        menu: Collection[str] = ()
        if bound.currency is not None and bound.currency in specs:
            code = specs[bound.currency]
            if code.type is ArgumentType.ENUM:
                menu = tuple(Identity.currency(c) for c in code.choices)
                if allowed is not None and not set(menu) <= allowed:
                    problems.append("unusable currency choices: match choices to currencies")
            elif code.type is ArgumentType.STRING and allowed:
                menu = allowed
                try:
                    if any(code.normalise(c) != c for c in self.currencies or ()):
                        problems.append("currency has spaces: give each code in plain spelling")
                except (ValidationFailed, re.error, ValueError, OverflowError):
                    problems.append("unusable currency: match the pattern to currencies"
                                    + EXAMPLES)
            if not menu or len(set(menu)) != len(menu):
                problems.append(
                    f"{code.name!r} carries the currency: give nonempty choices spelled once "
                    "or set currencies or a fixed currency"
                )
        fixed = bound.fixed_currency
        if fixed is not None:
            if allowed is not None and fixed not in allowed:
                problems.append("unusable fixed_currency: include it in currencies")
            if menu and set(menu) != {fixed}:
                problems.append("currency choices differ from fixed_currency: use one binding")
            menu = (fixed,)
        if menu:
            problems.extend(self._limits_by_currency(frozenset(menu)))
        if Touches.MONEY in self.touches:
            problems.extend(self._money_total(frozenset(menu)))
        return problems

    def _money_total(self, currencies: frozenset[str]) -> list[str]:
        bound = self.bindings
        scope = LimitScope.RESOURCE if bound.resource else LimitScope.SUBJECT
        totals = [
            limit for limit in self.limits
            if limit.scope is scope and limit.max_amount is not None
            and limit.window >= timedelta(days=30)
        ]
        name = bound.resource or bound.subject or "subject"
        prefix = f"Limit(LimitScope.{scope.name}, timedelta(days=365), max_amount="
        if len(currencies) > 1:
            covered = {limit.currency for limit in totals}
            if currencies <= covered:
                return []
            advice = ", ".join(
                f"{prefix}Decimal('1'), currency={code!r})" for code in sorted(currencies)
            )
        elif totals:
            return []
        else:
            advice = f"{prefix}...)"
        return [f"money needs a total for each {name}: add {advice}"]

    def _key_problems(self, arg: ArgumentSpec) -> list[str]:
        bind = self.bindings
        single = arg.name in (bind.resource, bind.subject, bind.destination)
        if not single and arg.resolves is None:
            return []
        if arg.text is not None:
            return [f"{arg.name} is prose: bind a typed identifier"]
        try:
            for choice in arg.choices:
                _spelled_once(arg, choice)
        except ValidationFailed:
            return [f"{arg.name}: invalid key spelling: use plain ids or set any_script=True "
                    "for composed letters"]
        if arg.type is ArgumentType.ENUM:
            return []
        many = not single and arg.type is ArgumentType.STRING_LIST
        if not arg.pattern or not (arg.type is ArgumentType.STRING or many):
            return [f"{arg.name}: invalid key: bind a typed identifier with a pattern or choices"]
        if re.fullmatch(arg.pattern, "", 0 if arg.any_script else re.ASCII):
            return [f"{arg.name}: empty id: require at least one character"]
        return []

    def _string_problems(self, arg: ArgumentSpec) -> list[str]:
        if arg.text is not None:
            problems = []
            if arg.type not in (ArgumentType.STRING, ArgumentType.STRING_LIST):
                problems.append(f"{arg.name!r} is text: use ArgumentType.STRING or STRING_LIST")
            if not isinstance(arg.text, Text) or (
                arg.text is Text.SEARCH_WORDS and self.touches and self.touches != {Touches.NOTHING}
            ):
                problems.append(f"{arg.name!r} is not a read query: use Text.FOR_A_PERSON")
            if arg.max_length is None:
                if arg.text is Text.FOR_A_PERSON:
                    problems.append(
                        f"{arg.name!r} is text: give it text=Text.FOR_A_PERSON with max_length"
                    )
                else:
                    problems.append(f"{arg.name!r} is text: add max_length=100")
            return problems
        if arg.type not in (ArgumentType.STRING, ArgumentType.STRING_LIST):
            return []
        if arg.type is ArgumentType.STRING_LIST and arg.choices and not arg.pattern:
            return []
        if self.compiled and self.id == "say.quote" and arg.name == "citation":
            # A citation is looked up verbatim, including spaces in a document title.
            return []
        if not arg.pattern:
            return [
                f"{arg.name!r} is a string with no pattern: give it a pattern if it is an id, "
                "or text=Text.FOR_A_PERSON with max_length if a person reads it"
                ". If it names a payee, give it a pattern"
            ]
        if problem := accepts_prose(
            arg.pattern, any_script=arg.any_script, address=arg.holds_address is True
        ):
            return [f"{arg.name!r} {problem}: give a bounded id pattern without spaces "
                    "or use text=Text.FOR_A_PERSON with max_length"]
        flags = 0 if arg.any_script else re.ASCII
        if digits_only(arg.pattern, arg.any_script):
            bind = self.bindings
            if not arg.resolves and arg.name not in (
                bind.subject, bind.resource, bind.destination,
                bind.currency, bind.fields
            ):
                return [f"{arg.name!r} takes digits only and may hold a card number: "
                        "bind the id or name a fact with resolves="]
            return []
        if not arg.accepts_labels:
            samples = ("4111111111111111", "4111-1111-1111-1111", "123-45-6789",
                       "123456789", "sk-abcdefghijklmnop1234",
                       "AKIAABCDEFGHIJKLMNOP", "ghp_abcdefghijklmnop1234")
            if any(re.fullmatch(arg.pattern, sample, flags) for sample in samples):
                return [f"{arg.name!r} can hold a card number, SSN or key: add a prefix, "
                        "narrow the width or declare accepts_labels"]
        if arg.name != self.bindings.destination and arg.holds_address is not True:
            probes = ("a@b.co", "https://a.example/x", "+14155550123")
            if any(re.fullmatch(arg.pattern, probe, flags) for probe in probes):
                return [
                    f"{arg.name!r} can hold an address: send to the address your records hold "
                    "and bind a channel; if it is data to store, say holds_address=True"
                ]
        return []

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
    def address_arguments(self) -> frozenset[str]:
        """Only a write can change the address on file."""
        if self.compiled or not self.risk_tier.has_side_effect:
            return frozenset()
        return frozenset(arg.name for arg in self.arguments if arg.holds_address)

    @property
    def registry_key(self) -> str:
        """The versioned key under which the capability is registered."""
        return f"{self.id}@{self.version}"

    def can_reconcile(self, version: str) -> bool:
        """Whether this may say what became of an action that ``version`` ran. Another
        version may look in another system or for another key, and find nothing there."""
        return self.reconciler is not None and (
            version == self.version or version in self.reconciles_versions
        )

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
            destinations=(None if self.stays_inside or self.destinations is None
                          else frozenset(self.destinations)),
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
        try:
            arguments = strict.mapping(arguments, "arguments")
        except ConfigurationError as exc:
            raise ValidationFailed(str(exc)) from None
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
            if spec.resolves is not None or name in (
                self.bindings.subject, self.bindings.resource, self.bindings.destination
            ):
                item = normalised[name]
                for key in item if isinstance(item, list) else (item,):
                    _spelled_once(spec, key)

        bind = self.bindings
        if bind.amount:
            currency = normalised[bind.currency] if bind.currency else bind.fixed_currency
            assert currency is not None  # Registration requires a currency binding.
            try:
                strict.minor_units(normalised[bind.amount], "amount", currency)
            except ConfigurationError as exc:
                raise ValidationFailed(str(exc)) from None
        for validator in self.semantic_validators:
            result = strict.sync(validator, f"{self.id}.validator")(normalised)
            if result is not None:
                raise ConfigurationError(
                    f"{self.id}.validator: unexpected result: raise on failure or return None"
                )
        return normalised

    def _value(self, spec: ArgumentSpec, value: Any) -> Any:
        item = spec.normalise(value)
        return Identity.currency(item) if spec.name == self.bindings.currency else item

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
                spelled[name] = self._value(specs[name], value)
            except (KeyError, ValidationFailed):
                spec = specs.get(name)
                is_id = spec and spec.pattern and not spec.text
                spelled[name] = value if is_id else _trimmed(value)
        return spelled


class _FrameworkCapability(Capability):
    """Built by the statement compiler only."""

    __slots__ = ()

    def __post_init__(self) -> None:
        if not self.id.startswith("say."):
            raise ConfigurationError("statement: invalid id: use a say. name")
        object.__setattr__(self, "compiled", True)
        super().__post_init__()


def _can_send(spec: ArgumentSpec, place: str) -> bool:
    try:
        if spec.type is ArgumentType.STRING:
            _spelled_once(spec, place)
        return bool(spec.normalise(place) == place)
    except (ValidationFailed, re.error):
        return False


def _looks_like_money(arg: ArgumentSpec) -> bool:
    if arg.type not in (ArgumentType.DECIMAL, ArgumentType.INTEGER):
        return False
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", arg.name)
    words = set(re.split(r"[^a-z0-9]+", name.lower()))
    money = {"amount", "price", "payment", "premium", "refund", "credit", "sum"}
    return bool(words & money)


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
    if type(value) in PLAIN_TYPES:
        return value
    if is_dataclass(value) and not isinstance(value, type):
        fields = _record_fields(value)
        if isinstance(value, Capability) and not value.formerly:
            del fields["formerly"]  # Preserve the digest of an unchanged declaration.
        return {name: _declared(item) for name, item in fields.items()}
    if isinstance(value, _Inside):
        return "INSIDE"
    if isinstance(value, _Destinations):
        return _declared(value.classes)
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
        self._families: dict[str, tuple[str, ...]] = {}
        self._frozen = False
        for capability in capabilities:
            self.register(capability)

    def register(self, capability: Capability) -> None:
        """Add a capability, refusing to silently replace an existing one."""
        if self._frozen:
            raise ConfigurationError("the registry is frozen once a platform is built")
        if capability.id in self._by_id:
            raise ConfigurationError(
                f"capability {capability.id!r}: already registered: "
                "use a fresh registry for a replacement version"
            )
        family = (capability.id, *capability.formerly)
        for name in family:
            if name in self._families or family.count(name) > 1:
                raise ConfigurationError(
                    f"{name}: repeated capability id: name only one successor with formerly="
                )
        self._families.update(dict.fromkeys(family, family))
        self._by_id[capability.id] = capability

    @staticmethod
    def proposal_name(value: object, charge_refusal: Callable[[], None]) -> str:
        """Only a readable id may reach a lookup, even when the budget is spent."""
        try:
            return strict.text(value, "capability")
        except ConfigurationError:
            charge_refusal()
            raise PolicyDenied(
                "capability: invalid name: give a nonblank text id", reason_code="invalid_request"
            ) from None

    @staticmethod
    def refused_names(asked: Iterable[object]) -> list[str]:
        """Only render plain names. A malformed proposal may not even have a repr."""
        names = []
        for value in asked:
            try:
                name = strict.text(value, "capability")
            except ConfigurationError:
                name = "<invalid>"
            names.append(ascii(name)[1:-1][:200])
        return sorted(names)

    def family(self, name: str) -> tuple[str, ...]:
        """Names to look up in the record, current id first. Retired ids stand alone."""
        return self._families.get(name, (name,))

    def undo_names(self, name: str, recorded: str | None) -> frozenset[str]:
        """An old effect can still be reversed by either declaration."""
        current = self._by_id.get(self.family(name)[0])
        today = current.compensation_capability if current else None
        return frozenset(
            alias for undo in (recorded, today) if undo for alias in self.family(undo)
        )

    def undoes(self, name: str) -> frozenset[str]:
        """Keep the declaration a reader on another build might lack."""
        return frozenset(
            alias for cap in self.all() if cap.compensation_capability == name
            for alias in self.family(cap.id)
        )

    def address_undos(self, history: AddressLinks = ()) -> frozenset[str]:
        """Both the write and each declared undo must name the party."""
        writes: set[str] = set()
        for original in self.all():
            if not original.address_arguments:
                continue
            if not original.bindings.subject:
                raise ConfigurationError(
                    f"{original.id}: address write: add subject='party_id' to ArgumentBindings "
                    "using the argument that names the party"
                )
            writes.update(self.family(original.id))
        names = address_restorations(history, writes, self.undo_names)
        for name in names:
            undo = self._by_id.get(self.family(name)[0])
            if undo and not undo.bindings.subject:
                raise ConfigurationError(
                    f"{undo.id}: address undo: add subject='party_id' to ArgumentBindings "
                    "using the argument that names the party"
                )
        return names

    def freeze(self, history: AddressLinks = ()) -> None:
        """Stop further registration, after checking that references resolve."""
        # Only this build can require new declarations. Old starts keep their own.
        undos = self.address_undos()
        if history:
            self.address_undos(history)
        for capability in self._by_id.values():
            if capability.address_arguments or capability.id in undos:
                capability.check_address_parties()
            named = capability.conflicts_with | (
                {capability.compensation_capability}
                if capability.compensation_capability
                else frozenset()
            )
            missing = sorted(named - set(self._by_id))
            if missing:
                raise ConfigurationError(f"{capability.id!r} refers to unregistered {missing}")
            if RETURN_OF in capability.arguments and not any(
                c.compensation_capability == capability.id and RETURN_OF not in c.arguments
                and bool(c.bindings.amount) == bool(capability.bindings.amount)
                for c in self.all()
            ):
                raise ConfigurationError(
                    f"{capability.id}: no original for RETURN_OF: set "
                    f'compensation_capability="{capability.id}" on the original'
                )
            if capability.compensation_capability:
                undo = self.get(capability.compensation_capability)
                if not undo.risk_tier.has_side_effect or undo.risk_tier is RiskTier.R5_PROHIBITED:
                    raise ConfigurationError(
                        f"{capability.id!r}: {undo.id!r} cannot undo it: name a write that can"
                    )
                measured = RETURN_OF not in capability.arguments and (
                    capability.bindings.amount or any(limit.of for limit in capability.limits)
                )
                if measured and RETURN_OF not in undo.arguments:
                    raise ConfigurationError(
                        f"{undo.id}: must name one {capability.id} action: add RETURN_OF to "
                        'arguments and pass return_of=receipt.action_id in the request'
                    )
                if measured and capability.bindings.amount and not undo.bindings.amount:
                    raise ConfigurationError(
                        f"{undo.id}: missing refund amount: bind amount and currency"
                    )
                if measured:
                    for limit in capability.limits:
                        if limit.of and not any(
                            a.name == limit.of and a.required and a.type is ArgumentType.INTEGER
                            for a in undo.arguments
                        ):
                            raise ConfigurationError(
                                f"{undo.id}: missing return quantity: add a required INTEGER "
                                f"argument named {limit.of}"
                            )
                by_subject = (undo.bindings.subject and capability.bindings.subject
                              and not capability.bindings.resource)
                if not (undo.bindings.resource or by_subject):
                    raise ConfigurationError(
                        f"{capability.id!r}: {undo.id!r} names no record: bind a resource"
                    )
                if capability.bindings.subject and not undo.bindings.subject:
                    raise ConfigurationError(
                        f"{capability.id}: {undo.id} binds no subject: "
                        f"bind {capability.bindings.subject} as its subject"
                    )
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
