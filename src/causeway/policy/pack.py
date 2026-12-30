"""Policy packs: rules as versioned data that a risk owner can read and compare.

There are two kinds, because two different people write them.

* A **guardrail** pack says what must always hold. It may deny, and it may require.
  It can never allow. An industry profile ships one.
* A **domain** pack says what one business domain permits. It may allow only the
  capabilities of the domains it owns.

``compose`` joins them. Every rule that matches applies, a deny wins, and an action
no rule allows is denied. Adding a pack can therefore add demands and denials, and
the only thing that adds a permission is a domain pack, inside its own domain. In
0.1 the same promise was in the documentation, but a pack could lose an approval
requirement when it was composed.

A pack built in Python passes the same checks as one loaded from JSON.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from .. import strict
from ..canonical import digest
from ..contracts.facts import FactCondition
from ..contracts.identity import AuthStrength
from ..contracts.policy import Obligation
from ..contracts.risk import RiskTier, Touches
from ..errors import ConfigurationError, check_removed
from ..required import UNSET

if TYPE_CHECKING:
    from ..registry.capability import Capability, CapabilityRegistry


ASKS = frozenset({Obligation.REQUIRE_HUMAN_APPROVAL, Obligation.REQUIRE_DUAL_CONTROL})
"""Obligations that put a person in between."""


class RuleEffect(StrEnum):
    """What a matching rule does."""

    ALLOW = "allow"
    """Permits, on the conditions the rule states."""
    DENY = "deny"
    """Refuses. Nothing overrides it: not an allow, not an approval, not an emergency."""
    REQUIRE = "require"
    """Permits nothing. Adds demands to whatever another rule allows."""


class PackKind(StrEnum):
    """Who a pack speaks for."""

    GUARDRAIL = "guardrail"
    DOMAIN = "domain"
    COMPOSED = "composed"
    """The result of :func:`compose`. The only kind an engine accepts."""


@dataclass(frozen=True, slots=True)
class RuleQuery:
    """What a rule can look at. Built by the engine from trusted values only."""

    capability: str
    domain: str
    """The capability's registered domain, not the one a run claims."""
    roles: frozenset[str]
    purpose: str
    purpose_line: frozenset[str]
    """The purpose and everything above it."""
    labels: frozenset[str]
    amount: Decimal | None
    risk_tier: RiskTier
    touches: frozenset[Touches]
    retold: frozenset[str] = frozenset()
    """What the action may say in other words. It can only make a rule stricter: a deny or
    a demand sees it as a label, and an allow has to name it as well."""


def _check_type(owner: str, name: str, value: object, kind: type | tuple[type, ...]) -> None:
    if not isinstance(value, kind):
        raise ConfigurationError(f"{owner}: {name} has the wrong type {type(value).__name__}")


def _names(owner: str, name: str, values: frozenset[str]) -> None:
    _check_type(owner, name, values, frozenset)
    strict.members(values, f"{owner}.{name}", strict.name, kind=frozenset, empty=True)


def _obligations(owner: str, duties: frozenset[Obligation]) -> None:
    _check_type(owner, "obligations", duties, frozenset)
    for duty in duties:
        _check_type(owner, "obligations", duty, Obligation)


@dataclass(frozen=True, slots=True)
class Rule:
    """One rule. It matches when every condition it states matches.

    Rules have no priorities. The order in a file changes nothing except which of
    several denials is reported first.

    Two conditions read differently for a grant, so that a gap never widens access:

    * ``purposes``: a deny or require rule also covers every purpose *under* the ones
      it names, or narrowing a run would step around it. An allow rule covers only
      the purposes it names.
    * ``labels``: a deny or require rule matches when *any* of its labels is present.
      An allow rule matches only when there are labels and *all* of them are named.
      A write with a text of its own also counts what a model of its run read in clear,
      but only to be stricter.
    """

    id: str
    effect: RuleEffect

    # Conditions. Leaving one out means "any".
    capabilities: frozenset[str] = frozenset()
    principal_roles: frozenset[str] = frozenset()
    purposes: frozenset[str] = frozenset()
    domains: frozenset[str] = frozenset()
    labels: frozenset[str] = frozenset()
    amount_over: Decimal | None = None
    """Matches amounts strictly above this, as a bare number in the action's own
    currency. Name the capabilities too when currencies differ."""
    risk_tier_at_least: RiskTier | None = None

    # Demands. What must hold, or be done, when the rule matches.
    min_auth_strength: AuthStrength | None = None
    obligations: frozenset[Obligation] = frozenset()
    facts: tuple[FactCondition, ...] = ()
    waivable_facts: frozenset[str] = frozenset()
    """Which of *this rule's* facts a declared emergency may skip."""
    permitted_fields: frozenset[str] | None = None
    """Output fields this rule leaves visible. Empty means none; ``None`` means no limit."""
    retention_class: str | None = None

    reason_code: str = ""
    disclose_reason: bool = False
    """Let the caller see why this rule refused. Off by default: a reason can be a leak."""
    description: str = ""
    source: str = ""
    """The control this rule comes from, as an id in the profile's controls."""
    touches: frozenset[Touches] = frozenset()
    unless: FactCondition | None = None
    """A yes from the record lifts only this require rule's facts."""

    @property
    def questions(self) -> tuple[FactCondition, ...]:
        """Everything this rule can ask the record, on either path."""
        return (self.unless, *self.facts) if self.unless else self.facts

    def __post_init__(self) -> None:
        owner = f"rule {self.id!r}"
        _check_type(owner, "effect", self.effect, RuleEffect)
        strict.name(self.id, "rule.id")
        strict.boolean(self.disclose_reason, f"{owner}.disclose_reason")
        strict.optional_text(self.description, f"{owner}.description")
        strict.optional_text(self.source, f"{owner}.source")
        if self.reason_code != "":
            strict.name(self.reason_code, f"{owner}.reason_code")
        for name in ("capabilities", "principal_roles", "purposes", "domains", "labels",
                     "waivable_facts"):
            _names(owner, name, getattr(self, name))
        check_removed(*self.capabilities)
        check_removed(*self.domains, kind="domain")
        if self.permitted_fields is not None:
            _names(owner, "permitted_fields", self.permitted_fields)
        if self.retention_class is not None:
            strict.name(self.retention_class, f"{owner}.retention_class")
        if self.risk_tier_at_least is not None:
            _check_type(owner, "risk_tier_at_least", self.risk_tier_at_least, RiskTier)
        if self.min_auth_strength is not None:
            _check_type(owner, "min_auth_strength", self.min_auth_strength, AuthStrength)
        if self.amount_over is not None:
            _check_type(owner, "amount_over", self.amount_over, Decimal)
            strict.amount(self.amount_over, f"{owner}.amount_over")
        _obligations(owner, self.obligations)
        _check_type(owner, "facts", self.facts, tuple)
        for fact in self.facts:
            if type(fact) is not FactCondition:
                raise ConfigurationError(f"{owner}.facts: invalid condition: use FactCondition")
            strict.name(fact.name, f"{owner}.facts")
        if not isinstance(self.touches, frozenset) or not all(
            isinstance(item, Touches) for item in self.touches
        ):
            raise ConfigurationError(
                f"{owner}: invalid touches: write touches=frozenset({{Touches.RIGHT}})"
            )
        problems: list[str] = []
        demands = self.has_demands
        if self.effect is RuleEffect.ALLOW:
            if self.touches:
                problems.append("allow rule: use touches on a deny or require rule")
            if not self.capabilities:
                problems.append("an allow rule must name its capabilities")
            if self.amount_over is not None or self.risk_tier_at_least is not None:
                # "Allow above 500" is nearly always a cap written backwards.
                problems.append(
                    "an allow rule cannot use amount_over or risk_tier_at_least; "
                    "bound the capability, or add a deny or require rule"
                )
        elif self.effect is RuleEffect.DENY and demands:
            # "Deny, min_auth_strength 3" can be read as deny the strong or the weak.
            problems.append("a deny rule carries conditions only, no demands")
        elif self.effect is RuleEffect.REQUIRE and not demands:
            problems.append("a require rule that demands nothing does nothing")
        if self.reason_code and self.effect is not RuleEffect.DENY:
            problems.append("reason_code belongs on a deny rule")
        if self.disclose_reason and self.effect is not RuleEffect.DENY and not self.facts:
            problems.append("disclose_reason needs a rule that can refuse: a deny, or facts")
        if self.unless is not None:
            if type(self.unless) is not FactCondition:
                raise ConfigurationError(
                    f"{owner}: invalid unless: write unless=FactCondition('on_file')"
                )
            strict.name(self.unless.name, f"{owner}.unless")
            if self.effect is not RuleEffect.REQUIRE:
                problems.append("only facts can be skipped: put unless on a require rule")
            if not self.facts:
                problems.append("unless has no facts to skip: add facts or remove unless")
            if self.obligations & ASKS:
                problems.append("unless only skips facts: ask for a person in a separate rule")
        names = [condition.name for condition in self.facts]
        if len(set(names)) != len(names):
            problems.append("a fact is demanded twice")
        if not self.waivable_facts <= set(names):
            problems.append("waivable_facts names a fact the rule does not demand")
        for condition in self.questions:
            age = condition.max_age
            if age is not None and (not isinstance(age, timedelta)
                                    or age <= timedelta(0) or age.microseconds
                                    or age > timedelta(days=100000)):
                problems.append(f"{condition.name}.max_age: invalid duration: "
                                "use positive whole seconds up to 100000 days")
        if Obligation.RETAIN_AS_RECORD in self.obligations and self.retention_class is None:
            problems.append("retain_as_record needs a retention_class to say how long")
        if problems:
            raise ConfigurationError(f"{owner}: " + "; ".join(problems))

    @property
    def has_demands(self) -> bool:
        """Whether matching this rule asks for anything."""
        return bool(
            self.obligations
            or self.facts
            or self.min_auth_strength is not None
            or self.permitted_fields is not None
            or self.retention_class is not None
        )

    def matches_effects(self, touches: frozenset[Touches], tier: RiskTier) -> bool:
        if self.risk_tier_at_least is not None and tier < self.risk_tier_at_least:
            return False
        return not self.touches or bool(self.touches & touches)

    def matches(self, query: RuleQuery) -> bool:
        """Whether this rule applies to the action."""
        grants = self.effect is RuleEffect.ALLOW
        if self.capabilities and query.capability not in self.capabilities:
            return False
        if not self.matches_effects(query.touches, query.risk_tier):
            return False
        if self.principal_roles and not self.principal_roles & query.roles:
            return False
        if self.domains and query.domain not in self.domains:
            return False
        if self.purposes:
            held = frozenset({query.purpose}) if grants else query.purpose_line
            if not self.purposes & held:
                return False
        if self.labels:
            seen = query.labels | query.retold
            if grants and not (query.labels and seen <= self.labels):
                return False
            if not grants and not self.labels & seen:
                return False
        return self.amount_over is None or (
            query.amount is not None and query.amount > self.amount_over
        )


@dataclass(frozen=True, slots=True)
class TierPosture:
    """The controls a whole risk tier carries.

    Set per tier, so a new capability has its tier's controls on the day it is
    registered, whether or not anyone remembered them.
    """

    obligations: frozenset[Obligation] = frozenset()
    min_auth_strength: AuthStrength = AuthStrength.SINGLE_FACTOR
    requires_attested_workload: bool = False
    review_queue: str | None = None

    def __post_init__(self) -> None:
        _obligations("tier", self.obligations)
        _check_type("tier", "min_auth_strength", self.min_auth_strength, AuthStrength)
        strict.boolean(self.requires_attested_workload, "tier.requires_attested_workload")
        if self.review_queue is not None:
            strict.name(self.review_queue, "tier.review_queue")
        if Obligation.RETAIN_AS_RECORD in self.obligations:
            raise ConfigurationError("a tier cannot say how long; put retain_as_record in a rule")

    def join(self, other: TierPosture) -> TierPosture:
        """Everything either one demands."""
        return TierPosture(
            obligations=self.obligations | other.obligations,
            min_auth_strength=max(self.min_auth_strength, other.min_auth_strength),
            requires_attested_workload=(
                self.requires_attested_workload or other.requires_attested_workload
            ),
            review_queue=self.review_queue or other.review_queue,
        )


@dataclass(frozen=True, slots=True)
class Thresholds:
    """Where judgment signals start to matter, and how recent a step-up must be.

    Risk decisions, so they live in the pack where a risk owner can change, review
    and replay them.
    """

    injection_deny: float = 0.7
    """Deny at or above this probability of prompt injection."""
    egress_deny: float = 0.6
    """Deny at or above this probability that data leaves above its class."""
    board_block_review: float = 0.5
    """Send to a person at or above this level of concern from the model supervisors."""
    min_decision_confidence: float = 0.5
    """Send to a person when the model supervisors are less sure than this."""
    groundedness_floor: float = 0.6
    """Send to a person when the text is less supported by its sources than this."""
    anomaly_review: float = 0.7
    """Send to a person at or above this level of anomaly."""
    step_up_max_age_seconds: int = 300
    """A step-up older than this is no longer one."""

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if item.name == "step_up_max_age_seconds":
                strict.integer(1)(value, item.name)
                if value > timedelta.max // timedelta(seconds=1):
                    strict.fail(item.name, "duration too large: use fewer seconds")
            else:
                strict.probability(value, item.name)

    def join(self, other: Thresholds) -> Thresholds:
        """The tighter of the two, one by one."""
        return Thresholds(
            **{
                item.name: (max if item.name in FLOORS else min)(
                    getattr(self, item.name), getattr(other, item.name)
                )
                for item in fields(self)
            }
        )


FLOORS = frozenset({"min_decision_confidence", "groundedness_floor"})
"""Thresholds where a higher number is stricter. For all others, lower is stricter."""


def _enough_reason(reason: str) -> bool:
    if sum(any(c.isalpha() for c in word) for word in reason.split()) >= 4:
        return True
    # Count only letters from scripts that normally omit spaces between words.
    scripts = {"CJK", "HIRAGANA", "KATAKANA", "THAI", "LAO", "KHMER", "MYANMAR",
               "TIBETAN", "TANGUT", "YI", "JAVANESE", "BALINESE"}
    return sum(c.isalpha() and unicodedata.name(c, "").partition(" ")[0] in scripts
               for c in reason) >= 10


@dataclass(frozen=True, slots=True)
class NoPerson:
    """A time-limited waiver of a person deciding every call of one capability."""

    id: str
    capability: str
    owner: str
    reason: str
    until: date
    if not TYPE_CHECKING:
        id = capability = owner = reason = until = UNSET

    def __post_init__(self) -> None:
        # Use the same role test as CWL210. Lint itself imports policy.
        from ..lint.declarations import _is_alias

        for name in ("id", "capability"):
            try:
                strict.name(getattr(self, name), name)
            except ConfigurationError as exc:
                raise ConfigurationError(f"no_person: invalid {name}: write a plain name") from exc
        place = f"no_person {self.id!r}"
        if not isinstance(self.owner, str) or _is_alias(self.owner):
            raise ConfigurationError(f"{place}: invalid owner: name a role such as Head of Care")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ConfigurationError(f"{place}: empty reason: write why this needs no person "
                                     "in at least four words or 10 letters in scripts "
                                     "without word spaces")
        if not _enough_reason(self.reason):
            raise ConfigurationError(
                f"{place}: short reason: write why this needs no person in at least four words"
                " or 10 letters in scripts without word spaces"
            )
        latest = datetime.now(UTC).date() + timedelta(days=366)
        if type(self.until) is not date or self.until > latest:
            raise ConfigurationError(
                f"{place}: invalid end: write until as a date at most 366 days from today"
            )

    @property
    def ends_at(self) -> datetime:
        """The first instant the waiver no longer applies."""
        return datetime.combine(self.until + timedelta(days=1), time.min, UTC)

    def to_document(self) -> dict[str, str]:
        return {
            "id": self.id, "capability": self.capability, "owner": self.owner,
            "reason": self.reason, "until": self.until.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class PolicyPack:
    """A versioned set of rules and, in a guardrail pack, tier postures and thresholds."""

    name: str
    version: str
    kind: PackKind
    rules: tuple[Rule, ...] = ()
    owns_domains: frozenset[str] = frozenset()
    tier_posture: Mapping[RiskTier, TierPosture] = field(default_factory=dict)
    thresholds: Thresholds | None = None
    """Set on every guardrail pack; leaving them out means the defaults. A pack that
    said nothing would otherwise be loosened by the next one that did."""
    hard_deny_capabilities: frozenset[str] = frozenset()
    """Never run by an agent, whatever any rule says. Checked before any rule."""
    description: str = ""
    parts: tuple[PolicyPack, ...] = ()
    """The packs a composed pack was made from."""
    no_person: tuple[NoPerson, ...] = ()

    def __post_init__(self) -> None:
        owner = f"policy pack {self.name!r}"
        _check_type(owner, "kind", self.kind, PackKind)
        strict.name(self.name, "pack.name")
        if self.kind is PackKind.COMPOSED:
            strict.text(self.version, "pack.version")
        else:
            strict.name(self.version, "pack.version")
        strict.optional_text(self.description, "pack.description")
        for name in ("owns_domains", "hard_deny_capabilities"):
            _names(owner, name, getattr(self, name))
        check_removed(*self.hard_deny_capabilities)
        check_removed(*self.owns_domains, kind="domain")
        for name, kind in (("rules", Rule), ("parts", PolicyPack)):
            items = getattr(self, name)
            _check_type(owner, name, items, tuple)
            for item in items:
                _check_type(owner, name, item, kind)
        _check_type(owner, "tier_posture", self.tier_posture, Mapping)
        for tier, posture in self.tier_posture.items():
            _check_type(owner, "tier_posture", tier, RiskTier)
            _check_type(owner, "tier_posture", posture, TierPosture)
        if self.thresholds is not None:
            _check_type(owner, "thresholds", self.thresholds, Thresholds)
        problems: list[str] = []
        ids = [rule.id for rule in self.rules]
        repeated = sorted({rule_id for rule_id in ids if ids.count(rule_id) > 1})
        if repeated:
            problems.append(f"rule ids repeat: {repeated}")
        allows = [rule for rule in self.rules if rule.effect is RuleEffect.ALLOW]
        self._check_waivers(owner, allows)
        if self.kind is PackKind.GUARDRAIL:
            if allows:
                problems.append(f"a guardrail pack cannot allow: {[rule.id for rule in allows]}")
            if self.owns_domains:
                problems.append("a guardrail pack owns no domain")
        if self.kind is PackKind.DOMAIN:
            if not self.owns_domains:
                problems.append("a domain pack must say which domains it owns")
            if self.tier_posture or self.thresholds is not None:
                problems.append("tier_posture and thresholds belong in a guardrail pack")
            foreign = [rule.id for rule in allows if not rule.domains <= self.owns_domains]
            if foreign:
                problems.append(f"rules allow in a domain the pack does not own: {foreign}")
        if (self.kind is PackKind.COMPOSED) != bool(self.parts):
            problems.append("only compose() makes a composed pack")
        if problems:
            raise ConfigurationError(f"{owner}: " + "; ".join(problems))
        if self.kind is not PackKind.DOMAIN and self.thresholds is None:
            object.__setattr__(self, "thresholds", Thresholds())
        if self.kind is PackKind.DOMAIN:
            # Write the owned domains into each allow rule. Ownership then survives
            # composition, where the pack a rule came from is no longer visible.
            bound = tuple(
                replace(rule, domains=self.owns_domains)
                if rule.effect is RuleEffect.ALLOW and not rule.domains
                else rule
                for rule in self.rules
            )
            object.__setattr__(self, "rules", bound)
        object.__setattr__(self, "tier_posture", MappingProxyType(dict(self.tier_posture)))

    def _check_waivers(self, owner: str, allows: list[Rule]) -> None:
        if not isinstance(self.no_person, tuple) or not all(
            isinstance(item, NoPerson) for item in self.no_person
        ):
            raise ConfigurationError(f"{owner}: invalid no_person: supply a tuple of NoPerson")
        if self.kind is PackKind.COMPOSED and self.no_person != tuple(
            item for part in self.parts for item in part.no_person
        ):
            raise ConfigurationError(f"{owner}: waivers differ from the packs: use compose()")
        if not self.no_person:
            return
        if self.kind is PackKind.GUARDRAIL:
            raise ConfigurationError(f"{owner}: guardrail: put no_person in the domain pack")
        for field_name in ("id", "capability"):
            if len({getattr(item, field_name) for item in self.no_person}) != len(self.no_person):
                raise ConfigurationError(
                    f"{owner}: repeated {field_name}: use one waiver per capability and id"
                )
        for item in self.no_person:
            if not any(item.capability in rule.capabilities for rule in allows):
                raise ConfigurationError(
                    f"{owner}: no_person {item.id!r} for {item.capability!r}: "
                    "name a capability this pack allows"
                )

    def waiver_for(self, capability: Capability) -> NoPerson | None:
        """Only the owner can waive. The registry supplies the actual domain and arguments."""
        for part in self.parts or (self,):
            for item in part.no_person:
                if item.capability != capability.id:
                    continue
                if capability.domain not in part.owns_domains:
                    raise ConfigurationError(
                        f"{part.label}: {item.id} is for another domain: "
                        f"put no_person in the pack that owns {capability.domain}"
                    )
                if Touches.SYSTEM in capability.touches and any(
                    arg.text is not None for arg in capability.arguments
                ):
                    raise ConfigurationError(
                        f"{item.capability}: SYSTEM takes text and a person reads every call: "
                        f"remove no_person {item.id!r}"
                    )
                return item
        return None

    @property
    def label(self) -> str:
        """``name@version``, as recorded on every decision."""
        return f"{self.name}@{self.version}"

    def posture_for(self, tier: RiskTier) -> TierPosture:
        """Everything declared for ``tier`` *and for every tier below it*.

        A higher tier can only add. In 0.1 each tier stood alone, and the baseline's
        R4 lost the idempotency key that R3 demanded.
        """
        posture = TierPosture()
        for declared in sorted(self.tier_posture, reverse=True):
            if declared <= tier:
                posture = posture.join(self.tier_posture[declared])
        return posture

    def to_document(self) -> dict[str, Any]:
        """The pack as JSON data. The framework records its digest."""
        document: dict[str, Any] = {
            "name": self.name,
            "version": self.version,
            "kind": self.kind.value,
            "description": self.description,
            "rules": [rule_document(rule) for rule in self.rules],
            "hard_deny_capabilities": sorted(self.hard_deny_capabilities),
        }
        if self.no_person:
            document["no_person"] = [item.to_document() for item in self.no_person]
        if self.owns_domains:
            document["owns_domains"] = sorted(self.owns_domains)
        if self.tier_posture:
            document["tier_posture"] = {
                str(int(tier)): {
                    "obligations": sorted(posture.obligations),
                    "min_auth_strength": posture.min_auth_strength.name.lower(),
                    "requires_attested_workload": posture.requires_attested_workload,
                    **({"review_queue": posture.review_queue} if posture.review_queue else {}),
                }
                for tier, posture in sorted(self.tier_posture.items())
            }
        if self.thresholds is not None:
            document["thresholds"] = {
                item.name: getattr(self.thresholds, item.name) for item in fields(self.thresholds)
            }
        if self.parts:
            document["parts"] = [part.to_document() for part in self.parts]
        return document

    @property
    def artifact_digest(self) -> str:
        """Identifies this exact pack, whatever its name and version say."""
        return digest(self.to_document())

    def fact_names(self) -> frozenset[str]:
        """Every fact any rule can demand, including those an emergency may skip."""
        return frozenset(condition.name for rule in self.rules for condition in rule.questions)

    def unresolved(self, registry: CapabilityRegistry) -> tuple[str, ...]:
        """Capabilities and domains this pack names that are not registered.

        A misspelt capability in a deny rule denies nothing, so these matter. A
        guardrail pack may name things one application does not have; a linter can
        show them there. For a domain pack :meth:`validate_against` refuses them.
        """
        capabilities = registry.ids()
        domains = {capability.domain for capability in registry.all()}
        found = [
            f"{self.label} hard_deny_capabilities: {name}"
            for name in sorted(self.hard_deny_capabilities - capabilities)
        ]
        for rule in self.rules:
            found += [f"{self.label} rule {rule.id}: capability {name}"
                      for name in sorted(rule.capabilities - capabilities)]
            found += [f"{self.label} rule {rule.id}: domain {name}"
                      for name in sorted(rule.domains - domains)]
        return tuple(found)

    def validate_against(self, registry: CapabilityRegistry) -> None:
        """Refuse a pack that does not fit the registered capabilities.

        Checks, for each domain pack, that every name it uses is registered and that
        it allows only capabilities of the domains it owns. Checks that no
        capability belongs to a domain without an owner.
        """
        packs = self.parts or (self,)
        problems: list[str] = []
        for pack in packs:
            if pack.kind is not PackKind.DOMAIN:
                continue
            for item in pack.no_person:
                if item.capability in registry.ids():
                    pack.waiver_for(registry.get(item.capability))
            problems += [f"{item} is not registered" for item in pack.unresolved(registry)]
            for rule in pack.rules:
                if rule.effect is not RuleEffect.ALLOW:
                    continue
                for name in sorted(rule.capabilities & registry.ids()):
                    domain = registry.get(name).domain
                    if domain not in pack.owns_domains:
                        problems.append(
                            f"{pack.label} rule {rule.id} allows {name}, "
                            f"which belongs to domain {domain}"
                        )
        if self.kind is PackKind.COMPOSED:
            for capability in registry.all():
                if capability.domain not in self.owns_domains:
                    problems.append(
                        f"no pack owns domain {capability.domain} of capability {capability.id}"
                    )
        if problems:
            raise ConfigurationError(f"policy pack {self.name!r}: " + "; ".join(problems))


def compose(*packs: PolicyPack, name: str = "composed", version: str = "") -> PolicyPack:
    """Join packs into the one an engine evaluates.

    Every tier is composed through ``posture_for``, so a control a pack declares at
    R2 still holds at R3 when only another pack mentions R3.

    Refuses two packs that own the same domain, two that share a name or a rule id,
    and a set without a guardrail pack, because then no tier would carry controls.
    """
    if not any(pack.kind is PackKind.GUARDRAIL for pack in packs):
        raise ConfigurationError("compose needs at least one guardrail pack")
    if any(pack.kind is PackKind.COMPOSED for pack in packs):
        raise ConfigurationError("compose takes the original packs, not a composed one")
    names = [pack.name for pack in packs]
    if len(set(names)) != len(names):
        raise ConfigurationError(f"two packs share a name: {sorted(names)}")
    owners: dict[str, str] = {}
    rule_owners: dict[str, str] = {}
    for pack in packs:
        for domain in sorted(pack.owns_domains):
            if domain in owners:
                raise ConfigurationError(
                    f"domain {domain!r} is owned by both {owners[domain]!r} and {pack.name!r}"
                )
            owners[domain] = pack.name
        for rule in pack.rules:
            if rule.id in rule_owners:
                raise ConfigurationError(
                    f"rule id {rule.id!r} is in both {rule_owners[rule.id]!r} and {pack.name!r}"
                )
            rule_owners[rule.id] = pack.name

    tiers: dict[RiskTier, TierPosture] = {}
    for tier in RiskTier:
        posture = TierPosture()
        for pack in packs:
            posture = posture.join(pack.posture_for(tier))
        tiers[tier] = posture

    stated = [pack.thresholds for pack in packs if pack.thresholds is not None]
    thresholds = stated[0]
    for other in stated[1:]:
        thresholds = thresholds.join(other)

    return PolicyPack(
        name=name,
        version=version or "+".join(pack.label for pack in packs),
        kind=PackKind.COMPOSED,
        rules=tuple(rule for pack in packs for rule in pack.rules),
        owns_domains=frozenset(owners),
        tier_posture=tiers,
        thresholds=thresholds,
        hard_deny_capabilities=frozenset().union(
            *(pack.hard_deny_capabilities for pack in packs)
        ),
        description="composed from " + ", ".join(pack.label for pack in packs),
        parts=packs,
        no_person=tuple(item for pack in packs for item in pack.no_person),
    )


# -- reading and writing JSON ---------------------------------------------------


def load_pack(source: str | Path | Mapping[str, Any]) -> PolicyPack:
    """Load a pack from a JSON file or from parsed JSON, strictly.

    Any key the format does not know is refused with its place in the file. See
    :mod:`causeway.policy.strict` for everything else that is refused.
    """
    raw = strict.read_json(Path(source)) if isinstance(source, (str, Path)) else source
    return read_pack(raw, "$")


def read_pack(raw: Any, path: str) -> PolicyPack:
    """Read a pack out of a larger document, reporting places under ``path``."""
    with strict.StrictObject(raw, path) as obj:
        kind = obj.need("kind", strict.enumeration(PackKind))
        if kind is PackKind.COMPOSED:
            strict.fail(f"{path}.kind", "a composed pack is computed, never loaded")
        if kind is PackKind.DOMAIN:
            for key in ("tier_posture", "thresholds"):
                if obj.has(key):
                    strict.fail(f"{path}.{key}", "belongs in a guardrail pack")
        values: dict[str, Any] = {
            "name": obj.need("name", strict.name),
            "no_person": obj.get("no_person", strict.list_of(_read_waiver, allow_empty=True), ()),
            "version": obj.need("version", strict.name),
            "kind": kind,
            "description": obj.get("description", strict.optional_text, ""),
            "owns_domains": obj.get("owns_domains", strict.set_of(strict.name), frozenset()),
            "rules": obj.need("rules", strict.list_of(_read_rule, allow_empty=True)),
            "hard_deny_capabilities": obj.get(
                "hard_deny_capabilities",
                strict.set_of(strict.name, allow_empty=True),
                frozenset(),
            ),
            "tier_posture": obj.get("tier_posture", _read_postures, {}),
            "thresholds": obj.get("thresholds", _read_thresholds, None),
        }
    return strict.build(path, lambda: PolicyPack(**values))


def _read_waiver(raw: Any, path: str) -> NoPerson:
    with strict.StrictObject(raw, path) as obj:
        # Let NoPerson give the same advice for a missing word in JSON and Python.
        return strict.build(path, lambda: NoPerson(
            id=obj.get("id", strict.name, UNSET),
            capability=obj.get("capability", strict.name, UNSET),
            owner=obj.get("owner", strict.optional_text, UNSET),
            reason=obj.get("reason", strict.optional_text, UNSET),
            until=obj.get("until", strict.day, UNSET),
        ))


def _read_rule(raw: Any, path: str) -> Rule:
    names = strict.set_of(strict.name)
    none: frozenset[str] = frozenset()
    with strict.StrictObject(raw, path) as obj:
        values: dict[str, Any] = {
            "id": obj.need("id", strict.name),
            "effect": obj.need("effect", strict.enumeration(RuleEffect)),
            "capabilities": obj.get("capabilities", names, none),
            "principal_roles": obj.get("principal_roles", names, none),
            "purposes": obj.get("purposes", names, none),
            "domains": obj.get("domains", names, none),
            "labels": obj.get("labels", names, none),
            "amount_over": obj.get("amount_over", strict.amount, None),
            "risk_tier_at_least": obj.get("risk_tier_at_least", _read_tier, None),
            "touches": obj.get("touches", strict.set_of(strict.enumeration(Touches)), none),
            "min_auth_strength": obj.get("min_auth_strength", _read_auth, None),
            "obligations": obj.get(
                "obligations", strict.set_of(strict.enumeration(Obligation)), frozenset()
            ),
            # Let Rule give the same remedy for empty and omitted facts with unless.
            "facts": obj.get(
                "facts", strict.list_of(_read_fact, allow_empty=obj.has("unless")), ()
            ),
            "unless": obj.get("unless", _read_fact, None),
            "waivable_facts": obj.get("waivable_facts", names, none),
            "permitted_fields": obj.get(
                "permitted_fields", strict.set_of(strict.name, allow_empty=True), None
            ),
            "retention_class": obj.get("retention_class", strict.name, None),
            "reason_code": obj.get("reason_code", strict.name, ""),
            "disclose_reason": obj.get("disclose_reason", strict.boolean, False),
            "description": obj.get("description", strict.optional_text, ""),
            "source": obj.get("source", strict.optional_text, ""),
        }
    return strict.build(path, lambda: Rule(**values))


def _read_fact(raw: Any, path: str) -> FactCondition:
    with strict.StrictObject(raw, path) as obj:
        seconds = obj.get("max_age_seconds", strict.integer(1), 0)
        return FactCondition(
            name=obj.need("name", strict.name),
            max_age=timedelta(seconds=seconds) if seconds else None,
        )


def _read_tier(raw: Any, path: str) -> RiskTier:
    value = strict.integer(0)(raw, path)
    if value > max(RiskTier):
        strict.fail(path, f"there is no risk tier {value}")
    return RiskTier(value)


def _read_auth(raw: Any, path: str) -> AuthStrength:
    """A strength by name, such as ``"multi_factor"``. A bare number says nothing to a reader."""
    for member in AuthStrength:
        if raw == member.name.lower():
            return member
    strict.fail(path, f"{raw!r} is not one of {[item.name.lower() for item in AuthStrength]}")


def _read_postures(raw: Any, path: str) -> dict[RiskTier, TierPosture]:
    postures: dict[RiskTier, TierPosture] = {}
    with strict.StrictObject(raw, path) as obj:
        for tier in RiskTier:
            posture = obj.get(str(int(tier)), _read_posture, None)
            if posture is not None:
                postures[tier] = posture
    return postures


def _read_posture(raw: Any, path: str) -> TierPosture | None:
    with strict.StrictObject(raw, path) as obj:
        obligations: frozenset[Obligation] = obj.get(
            "obligations",
            strict.set_of(strict.enumeration(Obligation), allow_empty=True),
            frozenset(),
        )
        strength = obj.get("min_auth_strength", _read_auth, AuthStrength.SINGLE_FACTOR)
        attested = obj.get("requires_attested_workload", strict.boolean, False)
        queue = obj.get("review_queue", strict.name, None)
    return strict.build(path, lambda: TierPosture(obligations, strength, attested, queue))


def _read_thresholds(raw: Any, path: str) -> Thresholds | None:
    values: dict[str, Any] = {}
    with strict.StrictObject(raw, path) as obj:
        for item in fields(Thresholds):
            parser: strict.Parser[Any] = (
                strict.integer(1)
                if item.name == "step_up_max_age_seconds"
                else strict.probability
            )
            values[item.name] = obj.get(item.name, parser, item.default)
    return Thresholds(**values)


def rule_document(rule: Rule) -> dict[str, Any]:
    """The rule as JSON, leaving out what it does not state."""
    document: dict[str, Any] = {"id": rule.id, "effect": rule.effect.value}
    for item in fields(rule):
        value = getattr(rule, item.name)
        if item.name in document or value is None or value == item.default:
            continue
        document[item.name] = _plain(value)
    return document


def _plain(value: Any) -> Any:
    if isinstance(value, frozenset):
        return sorted(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, AuthStrength):
        return value.name.lower()
    if isinstance(value, RiskTier):
        return int(value)
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    if isinstance(value, FactCondition):
        age = value.max_age
        return {
            "name": value.name,
            **({} if age is None else {"max_age_seconds": int(age.total_seconds())}),
        }
    return value
