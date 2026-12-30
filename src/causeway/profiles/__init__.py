"""Industry profiles: everything that differs between industries, as data.

A hospital, a bank and an agency use the same engine. They differ in which data is
protected, which purposes exist, what must always hold, and how long things are kept.
A profile holds those answers in three files:

* ``profile.json``: labels, purposes, retention and what a real deployment needs;
* ``guardrails.json``: a guardrail policy pack, which can refuse and demand only;
* ``controls.json``: which outside requirement each mechanism helps with.

``load_profile("general")`` reads one that ships with the package.
``load_profile(Path("our-profile"))`` reads a directory of your own. Both are read
strictly, and the parts are checked against each other, so a rule cannot name a label,
purpose, retention class or control that the profile does not have.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from datetime import date
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .. import strict
from ..contracts.identity import DataClass
from ..contracts.labels import DataLabel, Fallback, LabelScheme
from ..contracts.policy import Obligation
from ..contracts.purpose import Purpose, PurposeRegistry
from ..errors import ConfigurationError
from ..policy.engine import PolicyEngine
from ..policy.pack import PackKind, PolicyPack, compose, read_pack
from ..registry.models import ModelCard, ModelStatus
from ..runtime.budgets import RunBudget
from .controls import Control, ControlStatus, Coverage, read_controls, refuse_claims

__all__ = [
    "Control",
    "ControlStatus",
    "Coverage",
    "DeploymentRequirements",
    "Profile",
    "RetentionRule",
    "available_profiles",
    "load_profile",
]

RUN_LIMITS = tuple(f.name for f in fields(RunBudget) if f.name != "max_active_time")
"""What ``run_limits`` may hold."""

_FILES = ("profile.json", "guardrails.json", "controls.json")


@dataclass(frozen=True, slots=True)
class RetentionRule:
    """How long one class of record is kept."""

    id: str
    title: str
    days: int | None
    """The minimum in days. ``None`` means nobody has set a period, so nothing is
    disposed of and it counts as the longest."""
    source: str
    minimum: str = ""
    """The period as the source words it, such as "6 years"."""
    note: str = ""

    def __post_init__(self) -> None:
        strict.name(self.id, "retention.id")
        strict.optional(strict.integer(1))(self.days, f"retention[{self.id}].days")


@dataclass(frozen=True, slots=True)
class DeploymentRequirements:
    """What has to be true before a real deployment may start.

    A profile states every one of these. None has a default, because a requirement
    left out by accident would read as "not required".
    """

    durable_store: bool
    asymmetric_signer: bool
    validated_models: bool
    model_agreements: frozenset[str]
    """Agreements every model needs on file. When the profile lists them per label,
    this is all of them together, which is the stricter reading."""
    model_residency: frozenset[str]
    """Where a model may run. Empty means anywhere."""
    forbid_offline_judge: bool
    agreements_by_label: Mapping[str, frozenset[str]] = field(default_factory=dict)
    """The same agreements by the label they protect, for a profile that says so."""

    def __post_init__(self) -> None:
        for name in ("durable_store", "asymmetric_signer", "validated_models",
                     "forbid_offline_judge"):
            strict.boolean(getattr(self, name), f"requirements.{name}")
        for name in ("model_residency", "model_agreements"):
            strict.members(getattr(self, name), f"requirements.{name}", strict.name,
                           kind=frozenset, empty=True)
        path = "requirements.agreements_by_label"
        if not isinstance(self.agreements_by_label, Mapping):
            strict.fail(path, "invalid mapping: give the agreements for each label")
        required = dict(self.agreements_by_label)
        for label, names in required.items():
            strict.name(label, path)
            strict.members(names, f"{path}.{label}", strict.name, kind=frozenset, empty=False)
            if not names <= self.model_agreements:
                strict.fail(path, "missing agreements: include each in model_agreements")
        object.__setattr__(self, "agreements_by_label", MappingProxyType(required))

    def model_problems(self, card: ModelCard, *, day: date) -> tuple[str, ...]:
        """Why this model may not be used in a real deployment. Empty means that it may.

        The build freezes the catalogue. Add cards before building a platform.
        """
        problems = []
        if self.validated_models and card.status_on(day) is not ModelStatus.VALIDATED:
            problems.append("is not validated")
        if self.model_residency and card.residency not in self.model_residency:
            problems.append(f"runs in {card.residency!r}, which is not allowed")
        missing = sorted(self.model_agreements - card.agreements)
        if missing:
            problems.append(f"has no {missing} agreement on file")
        return tuple(problems)


@dataclass(frozen=True, slots=True)
class Profile:
    """One industry's answers."""

    id: str
    title: str
    version: str
    effective_from: date
    labels: LabelScheme
    purposes: PurposeRegistry
    guardrails: PolicyPack
    retention: tuple[RetentionRule, ...]
    default_retention: str
    """The class for evidence no rule classified. Always one of ``retention``."""
    requirements: DeploymentRequirements
    impact_classes: tuple[str, ...]
    controls: tuple[Control, ...] = ()
    run_limits: Mapping[str, int] = field(default_factory=dict)
    """The most any run may use, by the names in ``RUN_LIMITS``. A run gets these where the
    caller asks for nothing, and never more."""
    notes: tuple[str, ...] = ()
    general_facts: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        owner = f"profile {self.id!r}"
        limits = strict.map_of(strict.integer(1))(self.run_limits, f"{owner}.run_limits")
        for name in limits:
            if name not in RUN_LIMITS:
                strict.fail(f"{owner}.run_limits", f"unknown {name!r}: use {', '.join(RUN_LIMITS)}")
        object.__setattr__(self, "run_limits", MappingProxyType(limits))
        for name, kind in (("retention", RetentionRule), ("controls", Control)):
            values = getattr(self, name)
            if type(values) is not tuple or not all(isinstance(v, kind) for v in values):
                strict.fail(f"{owner}.{name}", f"invalid list: use a tuple of {kind.__name__}")
        strict.members(self.general_facts, f"{owner}.general_facts", strict.name,
                       kind=frozenset, empty=True)
        strict.members(self.impact_classes, f"{owner}.impact_classes", strict.name,
                       kind=tuple, empty=False)
        if self.guardrails.kind is not PackKind.GUARDRAIL:
            raise ConfigurationError(f"{owner}: its policy pack must be a guardrail pack")
        classes = [rule.id for rule in self.retention]
        problems: list[str] = []
        if len(set(classes)) != len(classes):
            problems.append("a retention class is declared twice")
        if self.default_retention not in classes:
            problems.append(f"default_retention {self.default_retention!r} is not a declared class")
        unknown = sorted(set(self.requirements.agreements_by_label) - self.labels.ids())
        if unknown:
            problems.append(f"model_agreements names unknown labels {unknown}")
        known = {control.id for control in self.controls}
        if len(known) != len(self.controls):
            problems.append("control declared twice: give each control a unique id")
        cited = {f"label {label.id!r}": label.source for label in self.labels.all()}
        cited |= {f"rule {rule.id!r}": rule.source for rule in self.guardrails.rules}
        problems += [
            f"{place} cites {source!r}, which is not in the controls"
            for place, source in cited.items()
            if source and source not in known
        ]
        if problems:
            raise ConfigurationError(f"{owner}: " + "; ".join(problems))
        # The engine already refuses rules that use unknown labels, purposes or classes.
        try:
            PolicyEngine(
                compose(self.guardrails),
                labels=self.labels,
                purposes=self.purposes,
                retention_days=self.retention_days,
            )
        except ConfigurationError as exc:
            raise ConfigurationError(f"{owner}: {exc}") from exc

    @property
    def default_budget(self) -> RunBudget:
        """What a run gets when nobody asks for less."""
        return replace(RunBudget(), **dict(self.run_limits))  # type: ignore[arg-type]

    def capped(self, budget: RunBudget | None) -> RunBudget:
        """``budget``, or less where this profile allows less."""
        if budget is None:
            return self.default_budget
        lower: dict[str, Any] = {
            name: min(getattr(budget, name), most) for name, most in self.run_limits.items()
        }
        return replace(budget, **lower)

    @property
    def retention_days(self) -> Mapping[str, int | None]:
        """Days per retention class, as :class:`~causeway.policy.PolicyEngine` takes it."""
        return MappingProxyType({rule.id: rule.days for rule in self.retention})


def available_profiles() -> tuple[str, ...]:
    """The profiles that ship with the package."""
    root = resources.files(__name__)
    return tuple(
        sorted(
            item.name
            for item in root.iterdir()
            if item.is_dir() and item.joinpath("profile.json").is_file()
        )
    )


def load_profile(source: str | Path) -> Profile:
    """Load a packaged profile by id, or your own from a directory given as a ``Path``.

    A string is only ever an id. It cannot reach outside the package.
    """
    if isinstance(source, Path):
        return _load(source, expected_id=None)
    if re.fullmatch(r"[a-z][a-z0-9_-]*", source) is None or source not in available_profiles():
        raise ConfigurationError(
            f"no packaged profile {source!r}; there is {', '.join(available_profiles())}. "
            "For your own, pass a Path to its directory"
        )
    return _load(resources.files(__name__).joinpath(source), expected_id=source)


def _load(folder: Path | Traversable, *, expected_id: str | None) -> Profile:
    documents: dict[str, Any] = {}
    for name in _FILES:
        try:
            text = folder.joinpath(name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigurationError(f"{folder}: {name} cannot be read: {exc}") from exc
        documents[name] = strict.parse_json(text, name)
        refuse_claims(documents[name], name)

    with strict.StrictObject(documents["profile.json"], "profile.json") as obj:
        profile_id = obj.need("id", strict.name)
        if expected_id is not None and profile_id != expected_id:
            strict.fail("profile.json.id", f"{profile_id!r} is in the folder {expected_id!r}")
        labels = obj.need("labels", strict.list_of(_read_label))
        detectors = obj.get("detectors", strict.map_of(strict.name), {})
        purposes = obj.need("purposes", strict.list_of(_read_purpose))
        values: dict[str, Any] = {
            "id": profile_id,
            "general_facts": obj.get(
                "general_facts", strict.set_of(strict.name, allow_empty=True), frozenset()
            ),
            "title": obj.need("title", strict.text),
            "version": obj.need("version", strict.name),
            "effective_from": obj.need("effective_from", strict.day),
            "labels": strict.build(
                "profile.json.labels", lambda: LabelScheme(labels, detectors=detectors)
            ),
            "purposes": strict.build("profile.json.purposes", lambda: PurposeRegistry(purposes)),
            "guardrails": read_pack(documents["guardrails.json"], "guardrails.json"),
            "retention": obj.need("retention", strict.list_of(_read_retention)),
            "default_retention": obj.need("default_retention", strict.name),
            "requirements": obj.need("requirements", _read_requirements),
            "impact_classes": obj.need("impact_classes", strict.list_of(strict.name)),
            "controls": read_controls(
                documents["controls.json"], "controls.json", profile_id=profile_id
            ),
            "run_limits": obj.get("run_limits", strict.map_of(strict.integer(1)), {}),
            "notes": obj.get("notes", strict.list_of(strict.text, allow_empty=True), ()),
        }
    return Profile(**values)


def _read_label(raw: Any, path: str) -> DataLabel:
    duties = strict.set_of(strict.enumeration(Obligation), allow_empty=True)
    with strict.StrictObject(raw, path) as obj:
        return DataLabel(
            id=obj.need("id", strict.name),
            title=obj.need("title", strict.text),
            min_class=obj.need("min_class", strict.enumeration(DataClass)),
            fallback=obj.get("fallback", strict.enumeration(Fallback), Fallback.TOKEN),
            storable=obj.get("storable", strict.boolean, True),
            obligations=obj.get("obligations", duties, frozenset()),
            marking=obj.get("marking", strict.text, ""),
            source=obj.get("source", strict.optional_text, ""),
        )


def _read_purpose(raw: Any, path: str) -> Purpose:
    with strict.StrictObject(raw, path) as obj:
        return Purpose(
            id=obj.need("id", strict.name),
            title=obj.need("title", strict.text),
            parent=obj.get("parent", strict.name, None),
            basis=obj.get("basis", strict.optional_text, ""),
        )


def _read_retention(raw: Any, path: str) -> RetentionRule:
    with strict.StrictObject(raw, path) as obj:
        return RetentionRule(
            id=obj.need("id", strict.name),
            title=obj.need("title", strict.text),
            days=obj.need("days", strict.optional(strict.integer(1))),
            source=obj.need("source", strict.text),
            minimum=obj.get("minimum", strict.optional_text, ""),
            note=obj.get("note", strict.optional_text, ""),
        )


def _read_requirements(raw: Any, path: str) -> DeploymentRequirements:
    names = strict.set_of(strict.name, allow_empty=True)
    with strict.StrictObject(raw, path) as obj:
        per_label: dict[str, frozenset[str]] = {}

        def agreements(value: Any, place: str) -> frozenset[str]:
            if not isinstance(value, dict):
                return names(value, place)
            per_label.update(strict.map_of(strict.set_of(strict.name))(value, place))
            return frozenset().union(*per_label.values())

        return DeploymentRequirements(
            durable_store=obj.need("durable_store", strict.boolean),
            asymmetric_signer=obj.need("asymmetric_signer", strict.boolean),
            validated_models=obj.need("validated_models", strict.boolean),
            model_agreements=obj.need("model_agreements", agreements),
            model_residency=obj.need("model_residency", names),
            forbid_offline_judge=obj.need("forbid_offline_judge", strict.boolean),
            agreements_by_label=per_label,
        )
