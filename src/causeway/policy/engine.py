"""The policy decision point.

``PolicyEngine`` turns trusted inputs into one decision. It is pure: no I/O, no
model call, no clock and no memory of earlier calls. The same inputs give the same
decision apart from its random id, so a recorded decision can be replayed.

The guard calls it in three steps, cheapest first:

1. :meth:`~PolicyEngine.precheck` denies whatever needs no outside data. Nothing
   protected has reached a model or another system yet.
2. :meth:`~PolicyEngine.required_facts` names the facts to fetch.
3. :meth:`~PolicyEngine.evaluate` decides. A decision still waiting for required
   signals cannot authorize execution.

Whatever the engine cannot interpret it denies: an unknown label or purpose, a
signal that is not a number, a missing payment amount, a
capability whose domain nobody owns.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum

from .. import strict
from ..contracts.action import ActionIntent
from ..contracts.delegation import Constraints, SignedDelegation
from ..contracts.facts import Fact, FactCondition, FactRequest
from ..contracts.identity import AuthStrength, DataClass, Principal, same_subject
from ..contracts.labels import LabelScheme
from ..contracts.policy import (
    BoardAdvice,
    BoardOutcome,
    DecisionTier,
    Effect,
    Obligation,
    PolicyDecision,
    PublicCode,
)
from ..contracts.purpose import PurposeRegistry
from ..contracts.risk import RiskTier, Touches, proposed_tier
from ..errors import ConfigurationError, RuleReason
from ..ids import new_id
from ..protect import is_prose
from ..registry.capability import Capability
from .grounds import Conditional, demands, exceptions, problem, purpose_lines
from .pack import ASKS, NoPerson, PackKind, PolicyPack, Rule, RuleEffect, RuleQuery, Thresholds
from .people import needs_person
from .reads import protected_public_read


class Reason(StrEnum):
    """The exact reasons the engine gives. Restricted evidence only.

    Two more forms exist: ``fact_missing:<name>``, and the ``reason_code`` a deny
    rule states (``denied_by_rule:<id>`` when it states none). Values are stable:
    tests, reports and incident searches depend on them.
    """

    ALLOWED = "allowed"
    APPROVAL_REQUIRED = "approval_required"

    PROHIBITED_AUTONOMY = "prohibited_autonomy"
    INTENT_MISMATCH = "intent_mismatch"
    """The intent does not describe this capability, version or run."""
    TENANT_BOUNDARY = "tenant_boundary"
    PRINCIPAL_MISMATCH = "principal_mismatch"
    PURPOSE_MISMATCH = "purpose_mismatch"
    UNKNOWN_PURPOSE = "unknown_purpose"
    UNKNOWN_LABEL = "unknown_label"
    CAPABILITY_NOT_DELEGATED = "capability_not_delegated"
    DELEGATION_EXPIRED = "delegation_expired"
    RISK_TIER_ABOVE_DELEGATION = "risk_tier_above_delegation"
    DOMAIN_NOT_OWNED = "domain_not_owned"

    NO_MATCHING_RULE = "no_matching_rule"
    INSUFFICIENT_AUTH_STRENGTH = "insufficient_auth_strength"
    STEP_UP_STALE = "step_up_stale"
    WORKLOAD_NOT_ATTESTED = "workload_not_attested"

    SUBJECT_MISSING = "subject_missing"
    SUBJECT_OUT_OF_SCOPE = "subject_out_of_scope"
    RESOURCE_MISSING = "resource_missing"
    RESOURCE_OUT_OF_SCOPE = "resource_out_of_scope"
    DATA_CLASS_MISSING = "data_class_missing"
    DATA_CLASS_OUT_OF_SCOPE = "data_class_out_of_scope"
    AMOUNT_MISSING = "amount_missing"
    AMOUNT_INVALID = "amount_invalid"
    AMOUNT_ABOVE_BOUND = "amount_above_bound"
    CURRENCY_MISSING = "currency_missing"
    CURRENCY_NOT_PERMITTED = "currency_not_permitted"
    DESTINATION_MISSING = "destination_missing"
    DESTINATION_NOT_ALLOWLISTED = "destination_not_allowlisted"

    SEPARATION_NOT_DECLARED = "separation_not_declared"
    """Separation of duties is demanded, but the capability names no conflicting duty."""
    RETENTION_CONFLICT = "retention_conflict"
    """Rules name different retention classes and nothing says which is longer."""

    GUARDRAIL_MISSING = "guardrail_missing"
    PROMPT_INJECTION_SUSPECTED = "prompt_injection_suspected"
    EGRESS_ABOVE_CLASSIFICATION = "egress_above_classification"
    UNGROUNDED_EFFECT = "ungrounded_effect"
    STALE_CODE = "stale_code"
    WAIVER_ENDED = "waiver_ended"
    WRONG_RECORD = "wrong_record"
    GRANT_MISMATCH = "grant_mismatch"
    EGRESS_CLASS_REFUSED = "egress_class_refused"
    LINK_NOT_ALLOWED = "link_not_allowed"
    UNPROVEN_PERSON = "unproven_person"
    UNKNOWN_TENANT = "unknown_tenant"
    MODEL_CHANGED = "model_changed"
    DAILY_RUNS = "daily_runs"
    DAILY_TOKENS = "daily_tokens"
    NO_SUCH_ACTION = "no_such_action"
    ACTION_OF_ANOTHER = "action_of_another"
    WRONG_OUTCOME = "wrong_outcome"
    VALUE_MISSING = "value_missing"
    VALUE_WRONG_FORM = "value_wrong_form"
    STALE_SOURCE = "stale_source"
    NO_SUCH_SOURCE = "no_such_source"
    SOURCE_NOT_REVIEWED = "source_not_reviewed"
    REFERENCE_UNRESOLVED = "reference_unresolved"


_PUBLIC: Mapping[str, PublicCode] = {
    Reason.APPROVAL_REQUIRED: PublicCode.NEEDS_APPROVAL,
    Reason.GUARDRAIL_MISSING: PublicCode.UNAVAILABLE,
    Reason.SUBJECT_MISSING: PublicCode.INVALID_REQUEST,
    Reason.RESOURCE_MISSING: PublicCode.INVALID_REQUEST,
    Reason.AMOUNT_MISSING: PublicCode.INVALID_REQUEST,
    Reason.AMOUNT_INVALID: PublicCode.INVALID_REQUEST,
    Reason.CURRENCY_MISSING: PublicCode.INVALID_REQUEST,
    Reason.DESTINATION_MISSING: PublicCode.INVALID_REQUEST,
}
"""Every reason not listed is ``not_permitted``. A missing consent, a deny rule and a
role the caller lacks look the same from outside, on purpose."""

SIGNAL_RANGES: Mapping[str, tuple[float, float]] = {
    "injection_probability": (0.0, 1.0),
    "egress_probability": (0.0, 1.0),
    "board_concern": (0.0, 1.0),
    "board_confidence": (0.0, 1.0),
    "groundedness": (0.0, 1.0),
    "anomaly": (0.0, 1.0),
    "proposed_risk_tier": (0.0, float(max(RiskTier))),
}
"""The signals the engine understands and the values each may have. A signal with any
other name is dropped, so it can neither help nor appear to have been considered."""


def _may_waive(delegation: SignedDelegation) -> bool:
    return delegation.body.break_glass is not None


def effective_labels(intent: ActionIntent, capability: Capability) -> frozenset[str]:
    """Every label this action touches, for matching rules and obligations.

    Taken from the intent, from the capability, and from the outputs that could come
    back. An output counts unless the request names its fields and leaves it out. Whether
    the read must name its subject does not depend on that: see ``_check_scope``.
    """
    asked = intent.requested_fields
    returned = frozenset(
        output.label
        for output in capability.outputs
        if output.label is not None and (asked is None or output.name in asked)
    )
    return intent.labels | capability.labels | returned


def retold_labels(
    intent: ActionIntent, capability: Capability, read: frozenset[str]
) -> frozenset[str]:
    """What the action may say in other words: ``read``, if it changes something and has text.

    A model that has seen a value can put it in words that nothing recognises. So rules and
    obligations treat what such a run writes as if it carried every label it has read. This
    only makes a decision stricter. Bounds of the run look at the action alone.
    """
    if not capability.risk_tier.has_side_effect:
        return frozenset()
    text = any(is_prose(spec) and intent.arguments.get(spec.name) for spec in capability.arguments)
    return read if text else frozenset()


def released_fields(
    intent: ActionIntent, capability: Capability, *, permitted: frozenset[str] | None = None
) -> frozenset[str]:
    """Every field this action may give out, by name.

    A caller who names no fields gets all that the rules permit, so that is what consent is
    asked about and what a reviewer reads. An empty list would say "nothing" of the widest
    request there is.
    """
    every = {output.name for output in capability.outputs}
    for argument in capability.arguments:
        if argument.name == capability.bindings.fields:
            every.update(argument.choices)
    fields = frozenset(every)
    if intent.requested_fields is not None:
        fields &= intent.requested_fields
    return fields if permitted is None else fields & permitted


def fact_request(
    name: str, intent: ActionIntent, *, fields: frozenset[str], now: datetime,
    parent_resource: str | None = None,
) -> FactRequest:
    """The one question that answers ``name`` for this action. Only identifiers that
    passed a pattern get in. ``fields`` comes from ``released_fields``.

    The engine rebuilds the question to check the answer. An answer to a different
    question, such as one about another patient, is refused.
    """
    return FactRequest(
        name=name,
        tenant=intent.tenant,
        principal_id=intent.principal_id,
        capability=intent.capability,
        purpose=intent.purpose,
        at=now,
        subject=intent.subject,
        counterparty=intent.destination,
        resource=intent.resource,
        parent_resource=parent_resource,
        amount=intent.amount,
        currency=intent.currency,
        fields=fields,
        labels=intent.labels,
    )


def current_auth_strength(principal: Principal, *, at: datetime, window: timedelta) -> AuthStrength:
    """How strongly the principal is authenticated at ``at``.

    Step-up means re-authenticated for this. Once that is older than ``window``, or
    nobody recorded when it happened, the session counts as ordinary multi-factor.
    """
    if principal.auth_strength < AuthStrength.STEP_UP:
        return principal.auth_strength
    proved = principal.authenticated_at
    if proved is None or proved.tzinfo is None or not timedelta(0) <= at - proved <= window:
        return AuthStrength.MULTI_FACTOR
    return principal.auth_strength


class _Denied(Exception):
    """Internal: stops an evaluation at the first reason to refuse."""

    def __init__(
        self, reason: str, tier: DecisionTier, explanation: str, *, disclose: bool = False
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.tier = tier
        self.explanation = explanation
        self.disclose = disclose


@dataclass(slots=True)
class _Evaluation:
    """What one evaluation has worked out so far. Lives for a single call."""

    intent: ActionIntent
    delegation: SignedDelegation
    capability: Capability
    constraints: Constraints
    labels: frozenset[str]
    read: frozenset[str]
    authority_at: datetime
    rules: tuple[Rule, ...] = ()
    obligations: frozenset[Obligation] = frozenset()
    conditions: tuple[FactCondition, ...] = ()
    skipped: tuple[FactCondition, ...] = ()
    waived: frozenset[str] = frozenset()
    waiver: NoPerson | None = None
    permitted_fields: frozenset[str] = frozenset()
    board: BoardAdvice | None = None
    retention_class: str | None = None
    facts: tuple[Fact, ...] = ()
    signals: dict[str, float] = field(default_factory=dict)

    @property
    def signals_wanted(self) -> tuple[str, ...]:
        """What a model must have looked at before this may run."""
        if self.capability.compiled:
            return ()
        wanted = []
        if self.capability.risk_tier.has_side_effect:
            wanted.append("injection_probability")
        if self.intent.destination is not None:
            wanted.append("egress_probability")
        return tuple(wanted)


class PolicyEngine:
    """Evaluates actions against one composed policy pack."""

    def __init__(
        self,
        pack: PolicyPack,
        *,
        labels: LabelScheme,
        purposes: PurposeRegistry,
        retention_days: Mapping[str, int | None] | None = None,
        general_facts: frozenset[str] = frozenset(),
        covers_amount: frozenset[str] = frozenset(),
    ) -> None:
        """Check that the pack uses only labels and purposes that exist.

        ``retention_days`` gives the length of each retention class, ``None`` meaning
        no fixed end. With it, an action under several classes is kept for the
        longest. Without it, two different classes on one action are refused.
        """
        for name, values in (("general_facts", general_facts), ("covers_amount", covers_amount)):
            strict.members(values, name, strict.name, kind=frozenset, empty=True)
        if retention_days is not None:
            retention_days = strict.map_of(strict.optional(strict.integer(1)))(
                retention_days, "retention_days"
            )
        self._general = general_facts
        self._covers_amount = covers_amount
        if pack.kind is not PackKind.COMPOSED:
            raise ConfigurationError(
                f"policy pack {pack.name!r} must go through compose() first; "
                "on its own it lacks either permissions or tier controls"
            )
        self._purpose_lines = purpose_lines(purposes)
        for rule in pack.rules:
            unknown = sorted(
                [f"label {name!r}" for name in rule.labels - labels.ids()]
                + [f"purpose {name!r}" for name in rule.purposes - self._purpose_lines.keys()]
            )
            if (
                retention_days is not None
                and rule.retention_class is not None
                and rule.retention_class not in retention_days
            ):
                unknown.append(f"retention class {rule.retention_class!r}")
            if unknown:
                raise ConfigurationError(f"rule {rule.id!r} uses unknown {', '.join(unknown)}")
        for item in labels.all():
            if Obligation.RETAIN_AS_RECORD in item.obligations:
                raise ConfigurationError(
                    f"label {item.id!r}: retain_as_record needs a rule that names the class"
                )
        self._pack = pack
        self._labels = labels
        self._thresholds = pack.thresholds or Thresholds()
        self._retention_days = dict(retention_days or {})

    @property
    def pack(self) -> PolicyPack:
        """The pack this engine evaluates."""
        return self._pack

    @property
    def version(self) -> str:
        """The pack's name and version, as recorded on every decision."""
        return self._pack.label

    @property
    def step_up_window(self) -> timedelta:
        """How long a step-up counts."""
        return timedelta(seconds=self._thresholds.step_up_max_age_seconds)

    # -- the three calls the guard makes -----------------------------------------

    def precheck(
        self,
        *,
        intent: ActionIntent,
        delegation: SignedDelegation,
        capability: Capability,
        authority_at: datetime,
        read: frozenset[str] = frozenset(),
    ) -> PolicyDecision | None:
        """A denial, if one follows without facts or signals. ``None`` allows nothing.

        ``read``, here and below, is every label a model of the run had seen in clear when
        this was asked for. See ``retold_labels``.
        """
        state = self._begin(intent, delegation, capability, authority_at, read)
        try:
            self._deterministic(state, authority_at)
        except _Denied as denied:
            return self._deny(state, denied, authority_at)
        return None

    def required_facts(
        self,
        *,
        intent: ActionIntent,
        delegation: SignedDelegation,
        capability: Capability,
        read: frozenset[str] = frozenset(),
    ) -> tuple[FactCondition, ...]:
        """The facts this action needs, without those a declared emergency skips."""
        rules = self._matching(intent, delegation, capability, read)
        return demands(rules, emergency=_may_waive(delegation))[0]

    def released_fields(
        self,
        *,
        intent: ActionIntent,
        delegation: SignedDelegation,
        capability: Capability,
        read: frozenset[str] = frozenset(),
    ) -> frozenset[str]:
        """What this action may give out under the rules that match it."""
        rules = self._matching(intent, delegation, capability, read)
        return released_fields(intent, capability, permitted=_permitted(rules))

    def retention_class(
        self,
        *,
        intent: ActionIntent,
        delegation: SignedDelegation,
        capability: Capability,
        read: frozenset[str] = frozenset(),
    ) -> str | None:
        """How long the rules that match say to keep this, also if they then refuse it.
        ``None`` if they do not say, or do not agree."""
        try:
            return self._retention(self._matching(intent, delegation, capability, read))
        except _Denied:
            return None

    def evaluate(
        self,
        *,
        intent: ActionIntent,
        delegation: SignedDelegation,
        capability: Capability,
        facts: Mapping[str, Fact],
        signals: Mapping[str, float] | None,
        now: datetime,
        authority_at: datetime,
        read: frozenset[str] = frozenset(),
        board: BoardAdvice | None = None,
    ) -> PolicyDecision:
        """Decide.

        ``authority_at`` is when the delegation and the login had to be valid: when
        the action was proposed. ``now`` is when the facts have to hold. They differ
        while an action waits for a person.

        ``signals=None`` gives the deterministic part only. If the action needs
        signals, the decision then stops at ``L1`` and must not be executed.
        """
        state = self._begin(intent, delegation, capability, authority_at, read)
        state.board = board
        try:
            self._deterministic(state, now)
            self._check_facts(state, facts, now)
            if board is not None and board.outcome is not BoardOutcome.CLEAR:
                state.obligations |= {Obligation.REQUIRE_HUMAN_APPROVAL}
            if signals is not None:
                self._check_signals(state, signals)
        except _Denied as denied:
            return self._deny(state, denied, now)
        return self._permit(state, now, complete=signals is not None or not state.signals_wanted)

    # -- steps ---------------------------------------------------------------------

    def _begin(
        self,
        intent: ActionIntent,
        delegation: SignedDelegation,
        capability: Capability,
        authority_at: datetime,
        read: frozenset[str],
    ) -> _Evaluation:
        return _Evaluation(
            intent=intent,
            delegation=delegation,
            capability=capability,
            constraints=delegation.body.constraints.under(capability.registered_constraints),
            labels=effective_labels(intent, capability),
            read=read,
            authority_at=authority_at,
        )

    def _matching(
        self,
        intent: ActionIntent,
        delegation: SignedDelegation,
        capability: Capability,
        read: frozenset[str],
    ) -> tuple[Rule, ...]:
        query = RuleQuery(
            capability=capability.id,
            domain=capability.domain,
            roles=delegation.body.principal.roles,
            purpose=intent.purpose,
            purpose_line=self._purpose_lines.get(intent.purpose, frozenset({intent.purpose})),
            labels=effective_labels(intent, capability),
            retold=retold_labels(intent, capability, read),
            amount=intent.amount,
            risk_tier=capability.risk_tier,
            touches=capability.touches,
        )
        # A grant must cover the whole read history. If any does, keep the
        # duties of every grant that covered the action before the extra read.
        action = query
        if query.retold and any(
            rule.effect is RuleEffect.ALLOW and rule.matches(query) for rule in self._pack.rules
        ):
            action = replace(query, retold=frozenset())
        return tuple(
            rule for rule in self._pack.rules
            if (rule.matches(action) if rule.effect is RuleEffect.ALLOW else rule.matches(query))
        )

    def _deterministic(self, state: _Evaluation, now: datetime) -> None:
        self._check_invariants(state)
        self._apply_rules(state)
        self._check_scope(state)
        self._collect_obligations(state, now)
        if (
            Obligation.REQUIRE_HUMAN_APPROVAL not in state.obligations
            and not _may_waive(state.delegation)
        ):
            allow = next(rule for rule in state.rules if rule.effect is RuleEffect.ALLOW)
            missing = problem(
                state.capability, allow, state.conditions, self._general, self._covers_amount,
                intent=state.intent,
            )
            if missing:
                raise _Denied(
                    Reason.UNGROUNDED_EFFECT, DecisionTier.L1_CACHED_AUTHORIZATION, missing
                )
        self._check_identity(state)

    def _check_invariants(self, state: _Evaluation) -> None:
        """Checks no rule can influence."""
        intent, capability, body = state.intent, state.capability, state.delegation.body

        def refuse_if(broken: bool, reason: Reason, why: str) -> None:
            if broken:
                raise _Denied(reason, DecisionTier.L0_LOCAL_INVARIANT, why)

        refuse_if(
            capability.id in self._pack.hard_deny_capabilities
            or capability.risk_tier is RiskTier.R5_PROHIBITED,
            Reason.PROHIBITED_AUTONOMY,
            "an agent may never do this",
        )
        refuse_if(
            intent.capability != capability.id
            or intent.capability_version != capability.version
            or intent.run_id != body.run_id,
            Reason.INTENT_MISMATCH,
            "the intent is for another capability, version or run",
        )
        refuse_if(
            intent.tenant != body.tenant,
            Reason.TENANT_BOUNDARY,
            "the intent is for another tenant",
        )
        refuse_if(
            intent.principal_id != body.principal.id,
            Reason.PRINCIPAL_MISMATCH,
            "the intent names another principal",
        )
        refuse_if(
            intent.purpose != body.purpose,
            Reason.PURPOSE_MISMATCH,
            "the purpose is not the one that was delegated",
        )
        refuse_if(
            intent.purpose not in self._purpose_lines,
            Reason.UNKNOWN_PURPOSE,
            f"purpose {intent.purpose!r} is not registered",
        )
        told = retold_labels(intent, capability, state.read)
        unknown = sorted((state.labels | told) - self._labels.ids())
        refuse_if(bool(unknown), Reason.UNKNOWN_LABEL, f"labels {unknown} are not declared")
        refuse_if(
            protected_public_read(capability, self._labels),
            Reason.DATA_CLASS_OUT_OF_SCOPE,
            "R0 can read only public data",
        )
        refuse_if(
            capability.id not in body.capabilities,
            Reason.CAPABILITY_NOT_DELEGATED,
            "the delegation lacks this capability",
        )
        refuse_if(
            not body.is_live(now=state.authority_at),
            Reason.DELEGATION_EXPIRED,
            "the delegation was not live when this was proposed",
        )
        ceiling = state.constraints.max_risk_tier
        refuse_if(
            ceiling is not None and capability.risk_tier > ceiling,
            Reason.RISK_TIER_ABOVE_DELEGATION,
            f"{capability.risk_tier.label} is above the delegated tier",
        )
        refuse_if(
            capability.domain not in self._pack.owns_domains,
            Reason.DOMAIN_NOT_OWNED,
            f"no pack owns domain {capability.domain!r}",
        )

    def _apply_rules(self, state: _Evaluation) -> None:
        """Deny wins, then default deny. What is left are the demands to combine."""
        state.rules = self._matching(
            state.intent, state.delegation, state.capability, state.read
        )
        level = DecisionTier.L1_CACHED_AUTHORIZATION
        for rule in state.rules:
            if rule.effect is RuleEffect.DENY:
                raise _Denied(
                    RuleReason(rule.reason_code or f"denied_by_rule:{rule.id}"),
                    level,
                    rule.description or f"rule {rule.id} denies this action",
                    disclose=rule.disclose_reason,
                )
        if not any(rule.effect is RuleEffect.ALLOW for rule in state.rules):
            raise _Denied(
                Reason.NO_MATCHING_RULE, level, f"no rule in {self.version} allows this"
            )

        state.conditions, state.skipped = demands(
            state.rules, emergency=_may_waive(state.delegation)
        )
        state.permitted_fields = released_fields(
            state.intent, state.capability, permitted=_permitted(state.rules)
        )
        state.retention_class = self._retention(state.rules)

    def _retention(self, rules: tuple[Rule, ...]) -> str | None:
        """The longest class any rule names."""
        named = sorted({rule.retention_class for rule in rules if rule.retention_class})
        if len(named) <= 1:
            return named[0] if named else None
        if any(name not in self._retention_days for name in named):
            raise _Denied(
                Reason.RETENTION_CONFLICT,
                DecisionTier.L1_CACHED_AUTHORIZATION,
                f"cannot tell which of {named} is longest",
            )

        def length(name: str) -> float:
            days = self._retention_days[name]
            return math.inf if days is None else days

        return max(named, key=length)

    def _check_scope(self, state: _Evaluation) -> None:
        """Check each applicable bound, whoever set it."""
        intent, bounds = state.intent, state.constraints

        def refuse(reason: Reason, why: str) -> _Denied:
            return _Denied(reason, DecisionTier.L2_TRANSACTIONAL_RISK, why)

        subject = state.delegation.body.subject
        if subject is not None:
            if intent.subject is None:
                # Reading a public form names nobody and touches nobody's data.
                # A write that names nobody could still be about somebody else.
                # What could come back counts too, asked for or not: a search by ward finds
                # people, and a count of the hits answers a question about them.
                protected = state.labels or any(out.label for out in state.capability.outputs)
                if protected or state.capability.risk_tier.has_side_effect:
                    raise refuse(
                        Reason.SUBJECT_MISSING, "the run is about one subject; none is named"
                    )
            elif not same_subject(subject, intent.subject):
                raise refuse(Reason.SUBJECT_OUT_OF_SCOPE, "the action is about another subject")
        # Fixed words and reviewed public quotations refer to no record.
        speech = state.capability.compiled
        no_action = speech and "action" not in intent.arguments
        if bounds.resources is not None and not no_action:
            if intent.resource is None:
                raise refuse(Reason.RESOURCE_MISSING, "resources are limited; none is named")
            if intent.resource not in bounds.resources:
                raise refuse(Reason.RESOURCE_OUT_OF_SCOPE, "the resource was not delegated")
        if bounds.data_classes is not None:
            classes = {self._labels.get(label).min_class.value for label in state.labels}
            if not classes and speech:
                # Open slots and quotations are public. Fixed words carry no data.
                if not no_action or intent.capability == "say.quote":
                    classes.add(DataClass.PUBLIC.value)
            elif not classes:
                raise refuse(Reason.DATA_CLASS_MISSING, "data classes are limited; none is known")
            outside = sorted(classes - bounds.data_classes)
            if outside:
                raise refuse(Reason.DATA_CLASS_OUT_OF_SCOPE, f"classes {outside} not delegated")

        amount = intent.amount
        if amount is None:
            cap = state.capability
            if cap.bindings.amount is not None or Touches.MONEY in cap.touches:
                raise refuse(Reason.AMOUNT_MISSING, "the amount is not stated")
        else:
            # A negative amount passes every ceiling and may move money the other way.
            if not amount.is_finite() or amount < 0:
                raise refuse(Reason.AMOUNT_INVALID, "not an amount that can be bounded")
            if not bounds.permits_amount(amount):
                raise refuse(Reason.AMOUNT_ABOVE_BOUND, f"above the bound {bounds.max_amount:,}")
        if bounds.currencies is not None and amount is not None:
            if intent.currency is None:
                raise refuse(Reason.CURRENCY_MISSING, "the currency is not stated")
            if intent.currency not in bounds.currencies:
                raise refuse(Reason.CURRENCY_NOT_PERMITTED, "the currency is not permitted")
        if intent.destination is None:
            # A read or a booking that names no place for text has no channel to bound.
            # INSIDE names one: a note kept there can be read out again later.
            cap = state.capability
            sends = (cap.destinations is not None or cap.bindings.destination
                     or cap.touches & {Touches.MONEY, Touches.MESSAGE})
            if bounds.destinations is not None and sends:
                raise refuse(Reason.DESTINATION_MISSING, "the destination is not stated")
        elif (
            state.capability.destinations is None
            or bounds.destinations is None
            or intent.destination not in bounds.destinations
        ):
            # No allowlist means the capability said data never leaves. A run cannot add one.
            raise refuse(Reason.DESTINATION_NOT_ALLOWLISTED, "the destination is not approved")

    def _collect_obligations(self, state: _Evaluation, now: datetime) -> None:
        """Add up what the tier, the labels, the capability and the rules demand."""
        capability = state.capability
        found = set(self._pack.posture_for(capability.risk_tier).obligations)
        if capability.compiled:
            found -= ASKS
            if capability.asks_a_person:
                found.add(Obligation.REQUIRE_HUMAN_APPROVAL)
        found |= self._labels.obligations(
            state.labels | retold_labels(state.intent, capability, state.read)
        )
        for rule in state.rules:
            found |= rule.obligations
        if state.retention_class is not None:
            found.add(Obligation.RETAIN_AS_RECORD)
        if capability.risk_tier.has_side_effect:
            found |= {Obligation.REQUIRE_IDEMPOTENCY_KEY, Obligation.VERIFY_AFTER_EXECUTE}
        if capability.compensation_capability is not None:
            found.add(Obligation.REQUIRE_COMPENSATION_DECLARED)
        if capability.conflicts_with:
            found.add(Obligation.REQUIRE_SEPARATION_OF_DUTIES)
        if capability.requires_attested_workload:
            found.add(Obligation.REQUIRE_ATTESTED_WORKLOAD)
        if capability.writes_facts:
            # Otherwise an agent could create the fact it relies on next.
            found.add(Obligation.REQUIRE_HUMAN_APPROVAL)
        if capability.irreversible and capability.risk_tier >= RiskTier.R3_CUSTOMER_IMPACT:
            found.add(Obligation.EMIT_ENHANCED_EVIDENCE)
        if needs_person(capability):
            waiver = self._pack.waiver_for(capability)
            if waiver is not None and now < waiver.ends_at:
                state.waiver = waiver
            else:
                found.add(Obligation.REQUIRE_HUMAN_APPROVAL)
        if capability.risk_tier >= RiskTier.R4_HIGH_CONSEQUENCE:
            found |= {Obligation.REQUIRE_DUAL_CONTROL, Obligation.EMIT_ENHANCED_EVIDENCE}
        if state.delegation.body.break_glass is not None:
            found.add(Obligation.EMIT_ENHANCED_EVIDENCE)
        state.obligations = _closed(found)

        level = DecisionTier.L1_CACHED_AUTHORIZATION
        if Obligation.REQUIRE_SEPARATION_OF_DUTIES in found and not capability.conflicts_with:
            raise _Denied(
                Reason.SEPARATION_NOT_DECLARED, level, "no conflicting capability is declared"
            )
        if Obligation.RECORD_DISCLOSURE in found and state.intent.subject is None:
            raise _Denied(
                Reason.SUBJECT_MISSING, level, "a disclosure must say whom the data is about"
            )

    def _check_identity(self, state: _Evaluation) -> None:
        """The strongest login and workload demand from any source."""
        capability, body = state.capability, state.delegation.body
        posture = self._pack.posture_for(capability.risk_tier)
        level = DecisionTier.L1_CACHED_AUTHORIZATION
        floors = [posture.min_auth_strength, capability.required_auth_strength]
        floors += [
            rule.min_auth_strength for rule in state.rules if rule.min_auth_strength is not None
        ]
        if Obligation.REQUIRE_STEP_UP_AUTH in state.obligations:
            floors.append(AuthStrength.STEP_UP)
        needed = max(floors)
        if body.principal.auth_strength < needed:
            raise _Denied(
                Reason.INSUFFICIENT_AUTH_STRENGTH, level, f"needs {needed.name.lower()}"
            )
        held = current_auth_strength(
            body.principal, at=state.authority_at, window=self.step_up_window
        )
        if held < needed:
            raise _Denied(
                Reason.STEP_UP_STALE, level, "the step-up is too old, or its time is unknown"
            )
        if not body.workload.attested and (
            posture.requires_attested_workload
            or Obligation.REQUIRE_ATTESTED_WORKLOAD in state.obligations
        ):
            raise _Denied(Reason.WORKLOAD_NOT_ATTESTED, level, "needs an attested runtime image")

    def _check_facts(self, state: _Evaluation, facts: Mapping[str, Fact], now: datetime) -> None:
        """Every demanded fact must answer this exact question, say yes, and be fresh."""
        fields = state.permitted_fields
        needed = selected(state.conditions, facts, state.intent, fields, now)
        asked = {c.name for c in (*exceptions(state.conditions), *needed)}
        state.facts = tuple(facts[name] for name in sorted(asked) if name in facts)
        state.conditions = needed
        unmet = tuple(c for c in needed if not _met(c, facts, state.intent, fields, now))
        if unmet:
            name = min(c.name for c in unmet)
            demanding = [
                rule for rule in state.rules if any(item.name == name for item in rule.facts)
            ]
            raise _Denied(
                f"fact_missing:{name}",
                DecisionTier.L1_CACHED_AUTHORIZATION,
                f"{name} is absent, says no, is stale, or answers something else"
                + _hint(name, unmet),
                # One silent rule is enough to keep the reason private.
                disclose=all(rule.disclose_reason for rule in demanding),
            )

        state.waived = frozenset(
            skipped.name for skipped in state.skipped
            if not any(_covers(check, skipped) for check in needed)
        )

    def _check_signals(self, state: _Evaluation, signals: Mapping[str, float]) -> None:
        """Let model judgment tighten the decision. No branch here loosens anything."""
        level = DecisionTier.L2_TRANSACTIONAL_RISK
        limits, seen = self._thresholds, state.signals
        bad = []
        for name, (low, high) in SIGNAL_RANGES.items():
            if name in signals:
                value = _number(signals[name])
                if low <= value <= high:  # false for NaN
                    seen[name] = value
                else:
                    bad.append(name)
        if bad:
            raise _Denied(Reason.GUARDRAIL_MISSING, level, f"unusable signals: {bad}")
        missing = [name for name in state.signals_wanted if name not in seen]
        if missing:
            raise _Denied(Reason.GUARDRAIL_MISSING, level, f"signals not supplied: {missing}")

        if seen.get("injection_probability", 0.0) >= limits.injection_deny:
            raise _Denied(
                Reason.PROMPT_INJECTION_SUSPECTED, level, "injection is at the deny threshold"
            )
        if seen.get("egress_probability", 0.0) >= limits.egress_deny:
            raise _Denied(
                Reason.EGRESS_ABOVE_CLASSIFICATION, level, "egress is at the deny threshold"
            )

        added: set[Obligation] = set()
        # The signal is a weighted mean over levels, so a plain "2" arrives as 2.16.
        if proposed_tier(seen.get("proposed_risk_tier", 0.0)) > state.capability.risk_tier:
            added |= {Obligation.REQUIRE_HUMAN_APPROVAL, Obligation.EMIT_ENHANCED_EVIDENCE}
        # Half an opinion from the board is not reassurance: the missing half reads as
        # the worst value. No opinion at all adds nothing and clears nothing.
        board = "board_concern" in seen or "board_confidence" in seen
        if (
            (board and seen.get("board_concern", 1.0) >= limits.board_block_review)
            or (board and seen.get("board_confidence", 0.0) < limits.min_decision_confidence)
            or seen.get("groundedness", 1.0) < limits.groundedness_floor
            or seen.get("anomaly", 0.0) >= limits.anomaly_review
        ):
            added.add(Obligation.REQUIRE_HUMAN_APPROVAL)
        state.obligations = _closed(state.obligations | added)

    # -- results -------------------------------------------------------------------

    def _permit(self, state: _Evaluation, now: datetime, *, complete: bool) -> PolicyDecision:
        review = Obligation.REQUIRE_HUMAN_APPROVAL in state.obligations
        if state.signals_wanted and not complete:
            tier = DecisionTier.L1_CACHED_AUTHORIZATION
            note = "deterministic part only; signals still to come"
        elif review:
            tier = DecisionTier.L3_EXCEPTIONAL
            note = "a person has to decide"
        else:
            tier = (
                DecisionTier.L2_TRANSACTIONAL_RISK
                if state.signals_wanted
                else DecisionTier.L1_CACHED_AUTHORIZATION
            )
            note = "permitted"
        reason = Reason.APPROVAL_REQUIRED if review else Reason.ALLOWED
        waiver = None if review else state.waiver
        return replace(
            self._decision(state, now),
            complete=complete,
            effect=Effect.REVIEW if review else Effect.ALLOW,
            reason_code=reason.value,
            tier_reached=tier,
            public_code=_PUBLIC.get(reason, PublicCode.NOT_PERMITTED),
            explanation=f"{state.capability.id} at {state.capability.risk_tier.label}: {note}",
            obligations=state.obligations,
            waiver=waiver.id if waiver else None,
            waiver_ends_at=waiver.ends_at if waiver else None,
        )

    def _deny(self, state: _Evaluation, denied: _Denied, now: datetime) -> PolicyDecision:
        return replace(
            self._decision(state, now),
            reason_code=(denied.reason if isinstance(denied.reason, RuleReason)
                         else str(denied.reason)),
            tier_reached=denied.tier,
            public_code=(
                _PUBLIC.get(denied.reason, PublicCode.NOT_PERMITTED)
                if isinstance(denied.reason, Reason) else PublicCode.NOT_PERMITTED
            ),
            disclose_reason=denied.disclose,
            explanation=denied.explanation,
        )

    def _decision(self, state: _Evaluation, now: datetime) -> PolicyDecision:
        """A denial with everything known so far. ``_permit`` is the only other outcome."""
        return PolicyDecision(
            decision_id=new_id("dec"),
            action_digest=state.intent.digest,
            effect=Effect.DENY,
            complete=False,
            board=state.board,
            conditions=tuple(FactCondition(c.name, c.max_age) for c in state.conditions),
            risk_tier=state.capability.risk_tier,
            reason_code=Reason.NO_MATCHING_RULE.value,
            policy_version=self.version,
            tier_reached=DecisionTier.L0_LOCAL_INVARIANT,
            decided_at=now,
            constraints=state.constraints,
            signals=dict(state.signals),
            facts=state.facts,
            waived_facts=state.waived,
            matched_rules=tuple(rule.id for rule in state.rules),
            permitted_fields=state.permitted_fields,
            retention_class=state.retention_class,
        )


def _number(value: object) -> float:
    """``value`` as a float, or NaN for anything that is not a real number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return math.nan
    try:
        return float(value)
    except OverflowError:
        return math.nan


def _closed(obligations: set[Obligation] | frozenset[Obligation]) -> frozenset[Obligation]:
    """Add what an obligation implies. Two approvals include one approval."""
    closed = frozenset(obligations)
    if Obligation.REQUIRE_DUAL_CONTROL in closed:
        closed |= {Obligation.REQUIRE_HUMAN_APPROVAL}
    return closed


def _permitted(rules: tuple[Rule, ...]) -> frozenset[str] | None:
    """The fields every rule that names any agrees on. ``None`` if no rule does."""
    limits = [rule.permitted_fields for rule in rules if rule.permitted_fields is not None]
    return frozenset.intersection(*limits) if limits else None


def _covers(check: FactCondition, skipped: FactCondition) -> bool:
    """A looser age check cannot replace the check an emergency skipped."""
    if isinstance(skipped, Conditional) and _covers(check, skipped.unless):
        return True
    return check.name == skipped.name and (
        skipped.max_age is None
        or (check.max_age is not None and check.max_age <= skipped.max_age)
    )


def _met(
    condition: FactCondition, facts: Mapping[str, Fact], intent: ActionIntent,
    fields: frozenset[str], now: datetime,
) -> bool:
    request = fact_request(condition.name, intent, fields=fields, now=now)
    return condition.met_by(facts.get(condition.name), request)


def selected(
    conditions: tuple[FactCondition, ...], facts: Mapping[str, Fact], intent: ActionIntent,
    fields: frozenset[str], now: datetime,
) -> tuple[FactCondition, ...]:
    """Only a fresh yes for this request substitutes for a rule's demands."""
    confirmed = {c for c in exceptions(conditions) if _met(c, facts, intent, fields, now)}
    return tuple(
        c.unless if isinstance(c, Conditional) and c.unless in confirmed else c
        for c in conditions
    )


def _hint(name: str, needed: tuple[FactCondition, ...]) -> str:
    choices = set()
    for fact in needed:
        if fact.name == name:
            if not isinstance(fact, Conditional):
                return ""
            choices.add(fact.unless.name)
    return " or have the record confirm " + " and ".join(sorted(choices))
