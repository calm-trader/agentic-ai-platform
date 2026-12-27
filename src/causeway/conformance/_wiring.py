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
from ..gateway.store_watch import behind
from ..gateway.transaction_guard import COMMIT_STEPS, ENTRY_STEPS, TransactionGuard
from ..human.decisions import HumanDecisionService
from ..knowledge.memory import MemoryPlane
from ..knowledge.retrieval import RetrievalGateway
from ..policy.engine import PolicyEngine
from ..policy.pack import compose
from ..registry.capability import CapabilityRegistry
from ..registry.code import _Sources
from ..sdk.platform import Platform
from ..stores import MemoryStore, SqliteStore
from .stores import StoreReport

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


def differences(platform: Platform, contract: StoreReport | None = None) -> tuple[str, ...]:
    """What is not as shipped, in words. Empty when everything is.

    A store of your own is as good as a shipped one if ``contract`` was run on that very
    class, in this run, and held.
    """
    return tuple(_differences(platform, contract))


def _differences(platform: Platform, contract: StoreReport | None) -> Iterator[str]:
    if type(platform) is not Platform:
        yield f"the platform is a {type(platform).__name__}, not the shipped Platform"
    yield from _changed_methods("platform", platform)
    for name, shipped in _SHIPPED.items():
        part = _part(platform, name)
        if name == "store" and (contract is not None or type(part) not in shipped):
            yield from _untested_store(part, contract)
            continue
        if type(part) not in shipped:
            yield (
                f"its {name} is a {type(part).__name__}, not the shipped "
                f"{' or '.join(cls.__name__ for cls in shipped)}, and nothing here tested it"
            )
        yield from _changed_methods(name, part)
        for held in _SHARED.get(name, ()):
            if behind(getattr(part, f"_{held}", None)) is not _part(platform, held):
                yield f"its {name} uses another {held} than the platform does"
    yield from _missing_steps(platform.guard)
    yield from _other_rules(platform)


def _part(platform: Platform, name: str) -> Any:
    """The store itself, not the view of it that an application gets."""
    return platform._store if name == "store" else getattr(platform, name)


def _untested_store(store: Any, contract: StoreReport | None) -> Iterator[str]:
    """Why the contract that was run, if one was, says nothing about this store."""
    kind, lasts = type(store).__name__, bool(store.durable)
    if contract is None:
        yield (
            f"its store is a {kind}, not a shipped one, and nothing here tested it. Give "
            "store= (--open-store on the command line) to test it in the same run"
        )
        return
    if contract.kind is not type(store):
        yield f"its store is a {kind}, and the store contract was run on {contract.store}"
    elif not contract.ok:
        broken = ", ".join(result.check_id for result in contract.failures)
        yield f"its store is a {kind}, which breaks the store contract: {broken}"
    elif lasts and not contract.durable:
        yield (
            f"its store says that it is durable, and the {kind} that was tested said that it "
            "is not, so a second connection and a restart were not tested"
        )
    # A store may keep values under the name of a class attribute. A method that was put
    # on this one object is another matter: the class was tested without it.
    methods = {name for name in dir(type(store)) if callable(getattr(type(store), name, None))}
    for name in sorted(methods & set(getattr(store, "__dict__", {}))):
        yield f"its store has a replaced {name!r}"
    yield from _changed_methods("store", type(store))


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
    cls = part if isinstance(part, type) else type(part)
    own = {} if part is cls else getattr(part, "__dict__", {})
    shadowed = [attribute for attribute in own if hasattr(cls, attribute)]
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
    declarations = _Sources(platform.environment).declarations(spec, platform.registry)
    if declarations != platform.code_digest.declarations:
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
