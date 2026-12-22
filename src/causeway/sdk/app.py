"""``AppSpec``: everything a team declares, in one value.

A team writes one module with one function that returns this. The same value
builds the platform, feeds the linter, exports the tool schemas and is attacked by
the conformance suite. There is no second place where a control could be declared
and forgotten.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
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


AppFactory = Callable[[], AppSpec]
"""What ``--app module:function`` points at."""
