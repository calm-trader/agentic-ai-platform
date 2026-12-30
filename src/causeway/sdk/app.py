"""``AppSpec``: everything a team declares, in one value.

A team writes one module with one function that returns this. The same value
builds the platform, feeds the linter, exports the tool schemas and is attacked by
the conformance suite. There is no second place where a control could be declared
and forgotten.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from .. import strict
from ..contracts.facts import FactProvider
from ..contracts.identity import Principal
from ..contracts.purpose import Purpose
from ..errors import check_removed
from ..evidence.events import check_identifier
from ..knowledge.retrieval import Chunk
from ..policy.pack import PolicyPack
from ..registry.capability import Capability
from ..required import UNSET, missing
from .speech import Statement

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

    def __post_init__(self) -> None:
        check_removed(self.capability)


class Many(Enum):
    """An app open to every tenant."""

    MANY = "many"


class Nobody(Enum):
    """A run about no particular person."""

    NOBODY = "nobody"


MANY: Final = Many.MANY
NOBODY: Final = Nobody.NOBODY


@dataclass(frozen=True, slots=True)
class Daily:
    """Limits per tenant and person for one UTC day."""

    runs: int = 200
    model_tokens: int = 5_000_000


def _require_scope(thing: str, capabilities: object, subject: object) -> None:
    """A session and a direct call must name the same two things."""
    if not isinstance(capabilities, frozenset) or not all(
        isinstance(name, str) and name for name in capabilities
    ):
        raise missing(thing, "say what this run may use: capabilities=frozenset({...})")
    if subject is not NOBODY and not (isinstance(subject, str) and subject.strip()):
        raise missing(thing, "say whom the run is about: subject='CUS-1001', or subject=NOBODY")


NO_OVERLAP: Final = timedelta(0)


@dataclass(frozen=True, slots=True)
class AppSpec:
    """One team's application on the platform."""

    name: str
    version: str
    """The version of your agent: code, prompts and workflows together. It has no default,
    and it is recorded at the start. Use the run id to link later events."""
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
    its card permits it. Read clear values, copy tokens exactly and never reuse [withheld]."""
    extra_outbound: Mapping[str, str] = field(default_factory=dict)
    """Your in-house client libraries, so that the linter knows them: import name to the
    lint rule to report, such as ``{"acme_core_client": "CWL101"}``. The linter cannot see
    a library that is in neither its own list nor this one."""
    roles: frozenset[str] = frozenset()
    """Every role your sign-in can give a person. The linter compares your rules with it: a
    misspelled role in a deny rule stops nobody, and nothing else would say so."""

    tenants: frozenset[str] | Many = field(kw_only=True)
    if not TYPE_CHECKING:
        tenants = UNSET
    statements: tuple[Statement, ...] = ()
    custody_role: str | None = field(default=None, kw_only=True)
    """Enable custody questions for this named ledger role."""
    daily: Daily = Daily()
    code_roots: tuple[Path, ...] = ()
    retired: tuple[str, ...] | frozenset[str] = ()
    """Ids removed without a successor, including those retired in earlier releases."""
    overlap: timedelta = NO_OVERLAP
    """Only zero is supported. Drain earlier work before switching versions."""
    prompts: tuple[Path, ...] = ()
    """Prompt and template files whose bytes belong to this build."""

    def __post_init__(self) -> None:
        if not isinstance(self.daily, Daily):
            raise missing("daily", "invalid daily limits: use Daily()")
        if self.agent_model is not None and (
            not isinstance(self.agent_model, str) or not self.agent_model.strip()
        ):
            raise missing("agent_model", "blank id: name a registered model or use None")
        if not isinstance(self.prompts, tuple) or not all(
            isinstance(path, Path) for path in self.prompts
        ):
            raise missing(
                f"app {self.name!r}", 'expected a tuple of paths: write prompts=(Path("task.md"),)'
            )
        if not isinstance(self.overlap, timedelta) or self.overlap != NO_OVERLAP:
            check_removed("overlap", kind="AppSpec")
        if self.tenants is not MANY and not (
            isinstance(self.tenants, frozenset)
            and self.tenants
            and all(isinstance(t, str) and t.strip() for t in self.tenants)
        ):
            raise missing(
                f"app {self.name!r}",
                "say which tenants may use it: tenants=frozenset({...}), or tenants=MANY",
            )
        for key in ("name", "version"):
            value = strict.identifier(getattr(self, key), f"app.{key}", public=True)
            object.__setattr__(self, key, value)
        if self.tenants is not MANY:
            object.__setattr__(self, "tenants", frozenset(
                strict.identifier(t, "app.tenant") for t in self.tenants
            ))
        check_identifier("the name of an app", self.name)
        check_identifier("the version of an app", self.version)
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
