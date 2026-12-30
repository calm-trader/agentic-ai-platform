"""Data labels: what kind of protected data something is.

``DataClass`` says how sensitive. A label says *what it is*, and that is what the
rules of an industry are written about: psychotherapy notes, cardholder data and
tax return information are all "regulated", and each has different rules.

The core ships no labels. An industry profile supplies them, so a hospital and a
bank use the same engine with different vocabularies. A label nobody declared is a
configuration error, never "probably fine".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from .. import strict
from ..errors import ConfigurationError
from .identity import DataClass
from .policy import Obligation


class Fallback(StrEnum):
    """What a model sees when it is not cleared for a label."""

    TOKEN = "token"
    """A stable placeholder. The model can still refer to the value and pass it on."""

    WITHHOLD = "withhold"
    """Nothing but a marker. For data whose mere existence is sensitive."""


@dataclass(frozen=True, slots=True)
class DataLabel:
    """One kind of protected data and the handling it always requires."""

    id: str
    title: str
    min_class: DataClass
    fallback: Fallback = Fallback.TOKEN
    storable: bool = True
    """False for data that must never be kept, even in protected evidence, such as
    a card verification code after authorisation."""
    obligations: frozenset[Obligation] = field(default_factory=frozenset)
    """Added to every action that touches this label."""
    marking: str = ""
    """A banner or marking that documents holding this data must carry, if any."""
    source: str = ""
    """The rule this handling comes from, as a citation id in the profile's controls."""

    def __post_init__(self) -> None:
        strict.boolean(self.storable, "label.storable")
        if not isinstance(self.fallback, Fallback):
            strict.fail("label.fallback", "invalid fallback: use Fallback")
        if not isinstance(self.min_class, DataClass):
            strict.fail("label.min_class", "invalid classification: use DataClass")
        if type(self.obligations) is not frozenset or not all(
            isinstance(duty, Obligation) for duty in self.obligations
        ):
            strict.fail("label.obligations", "invalid duties: use a frozenset of Obligation")


class LabelScheme:
    """The closed set of labels a deployment knows."""

    def __init__(
        self, labels: Iterable[DataLabel] = (), *, detectors: Mapping[str, str] | None = None
    ) -> None:
        """``detectors`` maps a pattern detector, such as ``email``, to the label its
        hits belong to. A hit nobody mapped is protected and accepted nowhere."""
        self._labels: dict[str, DataLabel] = {}
        for label in labels:
            if label.id in self._labels:
                raise ConfigurationError(f"label {label.id!r} is declared twice")
            self._labels[label.id] = label
        self.detectors: dict[str, str] = dict(detectors or {})
        for label_id in self.detectors.values():
            self.get(label_id)

    def get(self, label_id: str) -> DataLabel:
        """Look a label up, refusing one nobody declared."""
        try:
            return self._labels[label_id]
        except KeyError:
            raise ConfigurationError(f"unknown data label {label_id!r}") from None

    def ids(self) -> frozenset[str]:
        """Every declared label id."""
        return frozenset(self._labels)

    def all(self) -> tuple[DataLabel, ...]:
        """Every declared label, in declaration order."""
        return tuple(self._labels.values())

    def data_class(self, label_ids: Iterable[str]) -> DataClass:
        """The most sensitive class among ``label_ids``; ``PUBLIC`` for none."""
        classes = [self.get(label_id).min_class for label_id in label_ids]
        return max(classes, key=lambda item: item.rank, default=DataClass.PUBLIC)

    def obligations(self, label_ids: Iterable[str]) -> frozenset[Obligation]:
        """Every obligation the labels bring with them."""
        return frozenset().union(*(self.get(label_id).obligations for label_id in label_ids))
