"""``AppSpec``: everything a team declares, in one value.

A team writes one module with one function that returns this. The same value
builds the platform, feeds the linter, exports the tool schemas and is attacked by
the conformance suite. There is no second place where a control could be declared
and forgotten.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from typing import TYPE_CHECKING, Any

from ..contracts.facts import FactProvider
from ..contracts.identity import Principal
from ..contracts.purpose import Purpose
from ..knowledge.retrieval import Chunk
from ..policy.pack import PolicyPack
from ..registry.capability import Capability

if TYPE_CHECKING:  # pragma: no cover
    from ..profiles import Profile
    from ..runtime.workflow import Workflow


@dataclass(frozen=True, slots=True)
class UseCase:
    """The accountable description of what this AI is for.

    Some regulators require an inventory entry like this. Everyone else needs it
    the first time something goes wrong and nobody knows who owns the agent.
    """

    id: str
    title: str
    owner: str
    """A named role that answers for it. Not a team alias nobody reads."""
    impact: str
    """The profile's impact class, such as ``high-impact``."""
    review_by: date


@dataclass(frozen=True, slots=True)
class Sample:
    """One ordinary, permitted use of a capability.

    ``subject`` may be left out. It is then the argument the capability binds as subject.

    The conformance suite starts from this and breaks one thing at a time. Without a
    known-good call, a check could pass because everything was refused.
    """

    capability: str
    arguments: Mapping[str, Any]
    principal: Principal
    purpose: str
    subject: str | None = None


@dataclass(frozen=True, slots=True)
class AppSpec:
    """One team's application on the platform."""

    name: str
    profile: Profile
    use_case: UseCase
    capabilities: tuple[Capability, ...]
    domain_packs: tuple[PolicyPack, ...]
    fact_providers: tuple[FactProvider, ...] = ()
    workflows: tuple[Workflow, ...] = ()
    knowledge: tuple[Chunk, ...] = ()
    purposes: tuple[Purpose, ...] = ()
    """Narrower purposes of your own. Each needs a parent the profile declares."""
    samples: tuple[Sample, ...] = ()
    """One per capability that policy can allow. Conformance fails if one is missing."""
    agent_model: str | None = None
    """Catalog id of the model that reads tool output. It sees a label in clear only if
    its card permits it. Leave it out and every protected value arrives as a token."""
    extra_outbound: Mapping[str, str] = field(default_factory=dict)
    """Your in-house client libraries, so that the linter knows them: import name to the
    lint rule to report, such as ``{"acme_core_client": "CWL101"}``. The linter cannot see
    a library that is in neither its own list nor this one."""
    roles: frozenset[str] = frozenset()
    """Every role your sign-in can give a person. The linter compares your rules with it: a
    misspelled role in a deny rule stops nobody, and nothing else would say so."""

    def __post_init__(self) -> None:
        named = {c.id: c.bindings.subject for c in self.capabilities}
        samples = tuple(_about_someone(sample, named) for sample in self.samples)
        object.__setattr__(self, "samples", samples)


def _about_someone(sample: Sample, bound: Mapping[str, str | None]) -> Sample:
    """The sample with its subject filled in from the bound argument."""
    name = bound.get(sample.capability)
    given = sample.arguments.get(name) if name else None
    if sample.subject is not None or given is None:
        return sample
    return replace(sample, subject=str(given))


AppFactory = Callable[[], AppSpec]
"""What ``--app module:function`` points at."""
