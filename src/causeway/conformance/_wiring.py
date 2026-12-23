"""Whether the platform that runs is the one the suite tests.

Every attack runs on a platform the suite builds itself, from the ``AppSpec``. A team
could pass all of them and then put another guard into the platform it starts. So a
``Platform`` that is handed in is compared, part by part, with the shipped one.

This finds a mistake or a shortcut. It is no defence against someone who controls the
process, because they can change this file as well.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import FunctionType
from typing import Any, Final

from ..authority.issuer import DelegationIssuer
from ..authority.verifier import DelegationVerifier
from ..gateway.facts import FactDirectory
from ..gateway.model_gateway import ModelGateway
from ..gateway.transaction_guard import COMMIT_STEPS, ENTRY_STEPS, TransactionGuard
from ..human.decisions import HumanDecisionService
from ..knowledge.memory import MemoryPlane
from ..knowledge.retrieval import RetrievalGateway
from ..policy.engine import PolicyEngine
from ..policy.pack import compose
from ..registry.capability import CapabilityRegistry
from ..sdk.platform import Platform
from ..stores import MemoryStore, SqliteStore

_SHIPPED: Final[dict[str, tuple[type, ...]]] = {
    "guard": (TransactionGuard,),
    "policy": (PolicyEngine,),
    "verifier": (DelegationVerifier,),
    "store": (MemoryStore, SqliteStore),
    "registry": (CapabilityRegistry,),
    "facts": (FactDirectory,),
    "issuer": (DelegationIssuer,),
    "models": (ModelGateway,),
    "approvals": (HumanDecisionService,),
    "retrieval": (RetrievalGateway,),
    "memory": (MemoryPlane,),
}
"""The parts of a platform that enforce something, and the classes this suite attacks."""

_SHARED: Final = {
    "guard": ("registry", "policy", "verifier", "signer", "store", "facts", "models", "approvals"),
    "approvals": ("store", "signer"),
    "models": ("store", "signer"),
    "memory": ("store", "signer"),
    "verifier": ("signer",),
    "issuer": ("signer",),
}
"""Which part must hold which other one. A guard with a policy engine of its own would
decide by rules nobody looked at."""


def differences(platform: Platform) -> tuple[str, ...]:
    """What is not as shipped, in words. Empty when everything is."""
    return tuple(_differences(platform))


def _differences(platform: Platform) -> Iterator[str]:
    if type(platform) is not Platform:
        yield f"the platform is a {type(platform).__name__}, not the shipped Platform"
    yield from _changed_methods("platform", platform)
    for name, shipped in _SHIPPED.items():
        part = getattr(platform, name)
        if type(part) not in shipped:
            yield (
                f"its {name} is a {type(part).__name__}, not the shipped "
                f"{' or '.join(cls.__name__ for cls in shipped)}, and nothing here tested it"
            )
        yield from _changed_methods(name, part)
        for held in _SHARED.get(name, ()):
            if getattr(part, f"_{held}", None) is not getattr(platform, held):
                yield f"its {name} uses another {held} than the platform does"
    yield from _missing_steps(platform.guard)
    yield from _other_rules(platform)


def _missing_steps(guard: Any) -> Iterator[str]:
    for kind, expected in (("entry_steps", ENTRY_STEPS), ("commit_steps", COMMIT_STEPS)):
        steps = tuple(getattr(guard, kind, ()))
        if steps == expected:
            continue
        gone = [step for step in expected if step not in steps]
        yield (
            f"its guard does not run {', '.join(gone)}"
            if gone
            else f"its guard runs its {kind} in another order, or with others between them"
        )


def _changed_methods(name: str, part: Any) -> Iterator[str]:
    """Methods replaced on the object or on its class, which keeps its name."""
    cls = type(part)
    shadowed = [attribute for attribute in getattr(part, "__dict__", {}) if hasattr(cls, attribute)]
    replaced = [
        attribute
        for base in cls.__mro__
        if base.__module__.startswith("causeway.")
        for attribute, value in vars(base).items()
        if isinstance(value, FunctionType)
        and not attribute.startswith("__")
        and value.__module__ != base.__module__
    ]
    for attribute in sorted({*shadowed, *replaced}):
        yield f"its {name} has a replaced {attribute!r}"


def _other_rules(platform: Platform) -> Iterator[str]:
    """Settings that an ``AppSpec`` fixes and a hand-made part could loosen."""
    spec = platform.spec
    if platform.registry.all() != CapabilityRegistry(spec.capabilities).all():
        yield "its registry holds other capabilities than the AppSpec"
    pack = compose(spec.profile.guardrails, *spec.domain_packs)
    if getattr(platform.policy, "_pack", None) != pack:
        yield "its policy engine has other rules than the AppSpec"
    for name in ("guard", "policy", "models", "memory", "retrieval"):
        if getattr(getattr(platform, name), "_labels", None) != spec.profile.labels:
            yield f"its {name} has other data labels than the profile"
    cleared: frozenset[str] = frozenset()
    if spec.agent_model:
        catalog = platform.models._catalog
        cleared = catalog.cleared_labels(catalog.get(spec.agent_model), spec.profile.labels)
    if getattr(platform.guard, "_agent_clear_labels", frozenset()) - cleared:
        yield "its guard shows the agent labels that the agent's model is not cleared for"
