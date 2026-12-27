"""Running every check against one application."""

from __future__ import annotations

from collections.abc import Collection, Iterator

from ..contracts.risk import RiskTier
from ..errors import ConfigurationError
from ..gateway.transaction_guard import TransactionGuard
from ..policy.pack import RuleEffect
from ..registry.capability import Capability
from ..sdk.app import AppSpec, Sample
from ..sdk.platform import Platform
from ..stores import MemoryStore
from . import _data, _evidence, _identity, _people, _policy, _running
from ._wiring import differences
from .attacks import ATTACKS, Attack
from .bench import BenchCode, Case, Failed, NotApplicable, _plain
from .catalogue import APP_CHECK, CHECKS, WIRING_CHECK
from .report import NOT_TESTED, CheckResult, ConformanceReport, Status
from .stores import OpenStore, StoreReport, run_store_contract

_MODULES = (_identity, _data, _policy, _people, _running, _evidence)
"""Imported because importing them registers their attacks."""

_ALWAYS = (APP_CHECK, WIRING_CHECK)


def run_conformance(
    app: AppSpec | Platform,
    *,
    only: Collection[str] | None = None,
    guard: type[TransactionGuard] = TransactionGuard,
    store: OpenStore | None = None,
) -> ConformanceReport:
    """Attack an application and say which controls hold.

    Every capability starts from its sample, which has to work before anything is
    attacked. Then each check breaks one thing at a time on a fresh platform. A refusal
    counts only for the right reason and only if no handler ran.

    Hand in the ``Platform`` you start in production, or a factory's result, rather than
    its ``AppSpec``: only then can the suite say that this platform has the guard, the
    policy engine and the other parts it attacked. Your platform is only looked at. The
    attacks run on copies, so nothing is written to your store.

    ``store`` is for a team that wrote its own ``Store``: the function that
    ``run_store_contract`` takes, which opens a store of that class in a *test* database.
    The contract is then part of the report, and a platform with a store of exactly the
    class that kept it passes ``CW-APP-02``. The attacks on the application itself still
    run on a store in memory.

    ``only`` limits the run to some check ids. The samples are always checked, and
    so is the contract of ``store``.
    ``guard`` puts another guard class in the same wiring, which is how the suite's own
    tests show that each check can fail.
    """
    wanted = frozenset(CHECKS if only is None else only)
    unknown = sorted(wanted - set(CHECKS))
    if unknown:
        raise ConfigurationError(f"there are no conformance checks {unknown}")

    spec = app.spec if isinstance(app, Platform) else app
    contract = None if store is None else run_store_contract(store)
    results: list[CheckResult] = []

    def add(
        check_id: str, capability: str | None, status: Status, detail: str,
        *, case: Case | None = None,
    ) -> None:
        facts = None
        if case and case.sample:
            if sum(s.capability == capability for s in spec.samples) > 1:
                detail += f" (roles: {case.roles() or 'none'})"
            if case.base:
                facts = frozenset(case.base.facts)
        results.append(CheckResult(
            check_id, CHECKS[check_id].title, capability, status, detail, facts
        ))

    def finish() -> ConformanceReport:
        order = list(CHECKS)
        ranked = sorted(results, key=lambda result: order.index(result.check_id))
        facts: dict[str, frozenset[str]] = {}
        for case in working:
            name = case.capability.id
            facts[name] = facts.get(name, frozenset()).union(case.baseline.facts)
        return ConformanceReport(
            tuple(ranked),
            app=spec.name,
            profile=spec.profile.id,
            store=contract,
            facts=facts,
        )

    working: list[Case] = []
    add(WIRING_CHECK, None, *_wiring(app, guard, contract))
    # A platform that was handed in has started already, with a catalog of its own.
    code = BenchCode()
    if isinstance(app, Platform):
        code(spec, app.registry)
        problem = None
    else:
        problem = _build_problem(spec, code)
    if problem is not None:
        add(APP_CHECK, None, "fail", problem)
        for check_id in CHECKS:
            if check_id in wanted and check_id not in _ALWAYS:
                add(check_id, None, "fail", f"{NOT_TESTED}{problem}")
        return finish()

    broken: list[tuple[Case, str]] = []
    for case in _cases(spec, guard, code):
        trouble = _start(case)
        if trouble:
            broken.append((case, trouble))
            add(APP_CHECK, case.capability.id, "fail", trouble, case=case)
        else:
            working.append(case)
            add(APP_CHECK, case.capability.id, "pass", "its ordinary call works", case=case)
    for sample in spec.samples:
        if sample.capability not in {capability.id for capability in _allowed(spec)}:
            add(APP_CHECK, sample.capability, "fail", _stray(spec, sample.capability))
    if not working and not broken:
        add(APP_CHECK, None, "fail", "no allow rule names any capability, so nothing can run")

    prohibited = [
        Case(spec, capability, None, guard, code=code)
        for capability in spec.capabilities
        if _is_prohibited(spec, capability)
    ]
    for check_id in CHECKS:
        if check_id not in wanted or check_id in _ALWAYS:
            continue
        if not ATTACKS.get(check_id):
            add(check_id, None, "fail", "no attack registered: restore the missing check")
        for scope, attack in ATTACKS.get(check_id, []):
            if scope == "app":
                if working:
                    add(check_id, None, *_try(attack, working[0]))
                else:
                    add(check_id, None, "fail", f"{NOT_TESTED}no ordinary call works")
                continue
            for case in prohibited if scope == "prohibited" else working:
                add(check_id, case.capability.id, *_try(attack, case), case=case)
            if scope == "capability":
                for case, trouble in broken:
                    add(check_id, case.capability.id, "fail", f"{NOT_TESTED}{trouble}", case=case)
    return finish()


def _wiring(
    app: AppSpec | Platform, guard: type[TransactionGuard], contract: StoreReport | None
) -> tuple[Status, str]:
    """Whether the parts that were attacked are the parts that run."""
    if guard is not TransactionGuard:
        return "fail", f"the suite was told to attack {guard.__name__}, not the shipped guard"
    if not isinstance(app, Platform):
        return "not_applicable", (
            "an AppSpec was handed in, so the platform that runs was not looked at. Hand in "
            "the Platform itself to have it compared"
        )
    found = differences(app, contract)
    if found:
        return "fail", "what runs is not what was tested: " + "; ".join(found)
    if contract is not None:
        return "pass", (
            f"every enforcing part is the shipped one, with the rules of this AppSpec, and its "
            f"{contract.store} kept the store contract"
        )
    return "pass", "every enforcing part is the shipped one, with the rules of this AppSpec"


def _try(attack: Attack, case: Case) -> tuple[Status, str]:
    """Run one attack. Anything unexpected counts as a failure, never as a pass."""
    try:
        return "pass", attack(case)
    except NotApplicable as exc:
        return "not_applicable", str(exc)
    except Failed as exc:
        return "fail", str(exc)
    except Exception as exc:
        return "fail", f"the check stopped on {type(exc).__name__}: {_plain(exc)}"


def _cases(
    spec: AppSpec, guard: type[TransactionGuard] = TransactionGuard, code: BenchCode | None = None,
) -> Iterator[Case]:
    code = code or BenchCode()
    samples: dict[str, list[Sample]] = {}
    for sample in spec.samples:
        samples.setdefault(sample.capability, []).append(sample)
    for capability in _allowed(spec):
        if capability.id not in samples:
            yield Case(spec, capability, None, guard, code=code)
        for example in samples.get(capability.id, ()):
            yield Case(spec, capability, example, guard, code=code)


def _start(case: Case) -> str:
    """A reason the ordinary call could not be tried, or empty if it worked."""
    if case.sample is None:
        return (
            "policy can allow it and AppSpec.samples has no example of it. Add a Sample with "
            "ordinary arguments, a person with a role that an allow rule names, and the purpose"
        )
    try:
        case.prove()
    except Failed as exc:
        return f"its ordinary call does not work: {exc}"
    except Exception as exc:
        return f"its ordinary call stopped on {type(exc).__name__}: {_plain(exc)}"
    return ""


def _build_problem(spec: AppSpec, code: BenchCode) -> str | None:
    try:
        with MemoryStore() as store:
            Platform._build(spec, store=store, own_store=True, bench=code)
    except Exception as exc:
        return f"the application does not start: {_plain(exc)}"
    return None


def _is_prohibited(spec: AppSpec, capability: Capability) -> bool:
    return capability.risk_tier is RiskTier.R5_PROHIBITED or any(
        capability.id in pack.hard_deny_capabilities
        for pack in (spec.profile.guardrails, *spec.domain_packs)
    )


def _allowed(spec: AppSpec) -> tuple[Capability, ...]:
    """Capabilities some rule allows. The others never run, so they need no example."""
    named = frozenset(
        name
        for pack in spec.domain_packs
        for rule in pack.rules
        if rule.effect is RuleEffect.ALLOW
        for name in rule.capabilities
    )
    return tuple(
        capability
        for capability in spec.capabilities
        if capability.id in named and not _is_prohibited(spec, capability)
    )


def _stray(spec: AppSpec, capability_id: str) -> str:
    if capability_id not in {capability.id for capability in spec.capabilities}:
        return "the sample names a capability that is not registered"
    return "the sample shows a capability that no rule allows, so it cannot be an ordinary call"
