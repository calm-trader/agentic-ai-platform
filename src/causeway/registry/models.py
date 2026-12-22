"""The approved model catalog.

A model endpoint is a place data goes, so it is approved like one. A card says who
runs the model, which kinds of data it may see in clear, which agreements cover
that, and whether anyone has validated it. ``ModelGateway`` consults the card on
every call. In 0.1 the catalog existed and nothing consulted it.

Fallback is the subtle part. Falling back to any available model on an error moves a
workload onto an endpoint with other terms, in another region, perhaps never
validated. So fallbacks are declared, and one is used only if it meets the same bar
as the model it replaces.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from ..contracts.identity import DataClass
from ..contracts.labels import DataLabel, LabelScheme
from ..contracts.policy import PublicCode
from ..contracts.risk import RiskTier
from ..errors import ConfigurationError, PolicyDenied


class ModelKind(StrEnum):
    """What role a model plays in the platform."""

    SYSTEM_ONE = "system_one"
    """Typed judgment: Choice, Score, Noul. Used by guardrails, falsifiers and
    model supervisors."""

    SYSTEM_TWO = "system_two"
    """Open-ended reasoning and drafting. Proposes; never authorizes."""

    EMBEDDING = "embedding"


class ModelStatus(StrEnum):
    """Where a model sits in the model-risk lifecycle."""

    UNVALIDATED = "unvalidated"
    IN_VALIDATION = "in_validation"
    VALIDATED = "validated"
    RETIRED = "retired"


@dataclass(frozen=True, slots=True)
class ModelCard:
    """One approved model version and the terms it may be used under."""

    id: str
    version: str
    provider: str
    kind: ModelKind | None = None
    allowed_data_classes: frozenset[DataClass] | None = None
    """Sensitivity classes this model may see. ``None`` means internal material and
    whatever its ``permitted_labels`` need, so a new card starts with no protected data."""
    max_risk_tier: RiskTier = RiskTier.R4_HIGH_CONSEQUENCE
    """The highest-tier decision this model's output may inform. It never
    authorizes at any tier; this bounds what it may be consulted about."""
    status: ModelStatus = ModelStatus.UNVALIDATED
    residency: str = "unspecified"
    retains_data: bool = False
    trains_on_data: bool = False
    fallbacks: tuple[str, ...] = field(default_factory=tuple)
    notes: str = ""
    permitted_labels: frozenset[str] = frozenset()
    """Labels this model may see in clear. Everything else reaches it as a token."""
    agreements: frozenset[str] = frozenset()
    """Contracts in force with the provider, such as a business associate agreement."""

    @property
    def keeps_data(self) -> bool:
        """Whether what is sent outlives the call. Such a model never sees a label."""
        return self.retains_data or self.trains_on_data

    def informs(self, risk_tier: RiskTier) -> bool:
        """Whether this model may be consulted about a decision at ``risk_tier``.

        From R2 upward the decision changes something, so the model must have been
        validated. "In validation" is not validated.
        """
        if self.status is ModelStatus.RETIRED or risk_tier > self.max_risk_tier:
            return False
        return not risk_tier.has_side_effect or self.status is ModelStatus.VALIDATED

    def allows_class(self, data_class: DataClass, labels: frozenset[str]) -> bool:
        """Whether ``data_class`` is within the card, given the labels that caused it."""
        if self.allowed_data_classes is not None:
            return data_class in self.allowed_data_classes
        return data_class.rank <= DataClass.INTERNAL.rank or bool(labels)

    def permits(
        self,
        *,
        data_class: DataClass,
        risk_tier: RiskTier,
        labels: frozenset[str] = frozenset(),
    ) -> bool:
        """Whether this model may be consulted on this data, shown in clear."""
        return (
            self.informs(risk_tier)
            and self.allows_class(data_class, labels)
            and labels <= self.permitted_labels
            and not (labels and self.keeps_data)
        )

    def meets_bar_of(self, other: ModelCard) -> bool:
        """Whether this model could stand in for ``other`` with no term weakened."""
        return (
            self.kind is other.kind
            and self.residency == other.residency
            and self.agreements >= other.agreements
            and self.permitted_labels >= other.permitted_labels
            and _at_least(self.allowed_data_classes, other.allowed_data_classes)
            and self.max_risk_tier >= other.max_risk_tier
            and (not self.retains_data or other.retains_data)
            and (not self.trains_on_data or other.trains_on_data)
            and (self.status is ModelStatus.VALIDATED or other.status is not ModelStatus.VALIDATED)
        )


def _at_least(mine: frozenset[DataClass] | None, theirs: frozenset[DataClass] | None) -> bool:
    if mine is None or theirs is None:
        return mine is theirs
    return mine >= theirs


class ModelRefused(PolicyDenied):
    """No approved model may be used for this call. Nothing was sent.

    ``str()`` is the public code. ``detail`` is for operators.
    """

    reason_code = "model_refused"

    def __init__(self, detail: str, *, reason_code: str) -> None:
        super().__init__(PublicCode.NOT_PERMITTED.value, reason_code=reason_code)
        self.detail = detail


class ModelCatalog:
    """The approved catalog, plus the clearance and fallback rules over it."""

    def __init__(
        self,
        cards: Iterable[ModelCard] | None = None,
        *,
        required_agreements: Mapping[str, frozenset[str]] | None = None,
    ) -> None:
        """``required_agreements`` maps a label id to agreements a provider must have
        signed before a model may see that label in clear. A profile supplies it."""
        self._cards: dict[str, ModelCard] = {}
        self._required = dict(required_agreements or {})
        for card in cards or []:
            self.register(card)

    def require_agreements(self, by_label: Mapping[str, frozenset[str]]) -> None:
        """Add a profile's demands to those already set. They only accumulate."""
        for label_id, needed in by_label.items():
            self._required[label_id] = self._required.get(label_id, frozenset()) | needed

    def register(self, card: ModelCard) -> None:
        """Add an approved model version to the catalog."""
        if card.id in self._cards:
            raise ConfigurationError(f"model {card.id!r} is already in the catalog")
        self._cards[card.id] = card

    def get(self, model_id: str) -> ModelCard:
        """Fetch a model card, refusing unknown endpoints."""
        try:
            return self._cards[model_id]
        except KeyError:
            raise ModelRefused(
                f"model {model_id!r} is not in the approved catalog",
                reason_code="model_not_approved",
            ) from None

    def clears(self, card: ModelCard, label: DataLabel) -> bool:
        """Whether ``card`` may see values with ``label`` in clear."""
        return (
            label.storable
            and label.id in card.permitted_labels
            and card.allows_class(label.min_class, frozenset({label.id}))
            and not card.keeps_data
            and self._required.get(label.id, frozenset()) <= card.agreements
        )

    def cleared_labels(self, card: ModelCard, labels: LabelScheme) -> frozenset[str]:
        """Every label in the scheme that ``card`` may see in clear."""
        return frozenset(label.id for label in labels.all() if self.clears(card, label))

    def resolve(
        self,
        model_id: str,
        *,
        data_class: DataClass,
        risk_tier: RiskTier,
        labels: frozenset[str] = frozenset(),
        available: Callable[[str], bool] = lambda _: True,
    ) -> ModelCard:
        """Return the model to use, following declared fallbacks if needed.

        ``labels`` are those the model would see in clear. ``available`` reports kill
        switches. If neither the requested model nor a fallback that meets its bar
        qualifies, this raises. It never returns the nearest thing.
        """
        requested = self.get(model_id)

        def usable(card: ModelCard) -> bool:
            return (
                available(card.id)
                and card.permits(data_class=data_class, risk_tier=risk_tier, labels=labels)
                and all(
                    self._required.get(label, frozenset()) <= card.agreements for label in labels
                )
            )

        if usable(requested):
            return requested
        for fallback_id in requested.fallbacks:
            fallback = self.get(fallback_id)
            if fallback.meets_bar_of(requested) and usable(fallback):
                return fallback
        raise ModelRefused(
            f"no approved model for data class {data_class.value!r} at "
            f"{risk_tier.label}; requested {model_id!r}",
            reason_code="no_approved_model",
        )

    def check(self, labels: LabelScheme) -> None:
        """Raise ``ConfigurationError`` for cards that promise what cannot be given.

        The calls would be refused or tokenised anyway. Saying so when the platform is
        built saves someone a day of wondering why the model only sees tokens.
        """
        problems: list[str] = []
        for card in self._cards.values():
            for label_id in sorted(card.permitted_labels):
                if label_id not in labels.ids():
                    problems.append(f"{card.id!r} permits unknown label {label_id!r}")
                elif not self.clears(card, labels.get(label_id)):
                    problems.append(
                        f"{card.id!r} permits {label_id!r} but its class, data use or "
                        "agreements do not allow that"
                    )
            for fallback_id in card.fallbacks:
                fallback = self._cards.get(fallback_id)
                if fallback is None:
                    problems.append(f"{card.id!r} falls back to unknown {fallback_id!r}")
                elif not fallback.meets_bar_of(card):
                    problems.append(f"{fallback_id!r} does not meet the bar of {card.id!r}")
        if problems:
            raise ConfigurationError("model catalog: " + "; ".join(problems))

    def all(self) -> tuple[ModelCard, ...]:
        """Every card in the catalog."""
        return tuple(self._cards.values())
