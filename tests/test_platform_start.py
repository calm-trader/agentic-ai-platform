"""What a platform writes down when it starts, and when it refuses to."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from causeway.contracts.evidence import EventDomain
from causeway.contracts.store import EventDraft
from causeway.errors import ConfigurationError, ContractViolation, ProfileViolation
from causeway.evidence import events
from causeway.policy.pack import compose
from causeway.registry.capability import CapabilityRegistry
from causeway.sdk import Platform
from causeway.sdk.app import AppSpec
from causeway.stores import MemoryStore, SqliteStore
from causeway.templates.general.app import build

SOURCE = str(Path(__file__).parents[1] / "src")


def starts(store: Any) -> list[dict[str, Any]]:
    return [
        dict(e.payload) for e in store.events() if e.event_type == events.PLATFORM_STARTED
    ]


def repacked(spec: AppSpec, **changes: Any) -> AppSpec:
    first, *rest = spec.domain_packs
    return replace(spec, domain_packs=(replace(first, **changes), *rest))


def test_a_start_says_what_is_in_force() -> None:
    store, spec = MemoryStore(), build()
    platform = Platform.build(spec, store=store)
    (event,) = store.events()
    pack = compose(spec.profile.guardrails, *spec.domain_packs)
    assert (event.event_type, event.run_id) == (events.PLATFORM_STARTED, events.PLATFORM)
    assert event.payload["profile"] == spec.profile.id
    assert event.payload["profile_version"] == spec.profile.version
    assert event.payload["environment"] == "sandbox"
    assert event.payload["policy_version"] == platform.policy.version == pack.label
    assert event.payload["policy_digest"] == pack.artifact_digest
    assert event.payload["policy_packs"] == [
        f"{p.label}={p.artifact_digest}" for p in (spec.profile.guardrails, *spec.domain_packs)
    ]
    assert event.payload["registry_digest"] == platform.registry.digest
    assert event.payload["judge_offline"] is True
    store.verify()


def test_each_start_is_on_the_record_also_after_a_restart(tmp_path: Path) -> None:
    for expected in (1, 2):
        store = SqliteStore(tmp_path / "store.db")
        Platform.build(build(), store=store)
        assert len(starts(store)) == expected
        store.close()


@pytest.mark.parametrize("extra_pack", [False, True])
def test_a_changed_pack_needs_a_new_version(tmp_path: Path, extra_pack: bool) -> None:
    """Also when another pack comes along with it, so that the joined label is new."""
    store, spec = SqliteStore(tmp_path / "store.db"), build()
    Platform.build(spec, store=store)
    before = store.head()
    changed = repacked(spec, description="other words")
    if extra_pack:
        more = replace(spec.domain_packs[0], name="more", rules=(), owns_domains=frozenset({"x"}))
        changed = replace(changed, domain_packs=(*changed.domain_packs, more))
    with pytest.raises(ConfigurationError, match="needs a new version"):
        Platform.build(changed, store=store)
    assert store.head() == before, "a start that was refused did not happen"
    Platform.build(repacked(changed, version="2099.1"), store=store)
    # Going back is allowed: the old label still means the old rules.
    Platform.build(spec, store=store)
    assert len(starts(store)) == 3


def test_the_store_itself_holds_the_label_to_its_rules() -> None:
    """So two processes that start at once cannot both pass the check."""
    store = MemoryStore()

    def start(*packs: str) -> None:
        store.append(
            EventDraft(
                domain=EventDomain.POLICY,
                event_type=events.PLATFORM_STARTED,
                run_id=events.PLATFORM,
                tenant=events.PLATFORM,
                actor="platform",
                payload={"policy_packs": list(packs)},
            )
        )

    start("a@1=aa", "b@1=bb")
    start("a@1=aa")
    start("a@2=cc", "b@1=bb")
    with pytest.raises(ContractViolation):
        start("c@1=dd", "b@1=xx")
    assert len(store.events()) == 3


def test_a_platform_that_does_not_meet_its_profile_records_no_start() -> None:
    store = MemoryStore()
    with pytest.raises(ProfileViolation):
        Platform.build(build(), store=store, environment="production")
    assert store.events() == ()


CHANGES: dict[str, Callable[[Any], Any]] = {
    "version": lambda c: replace(c, version="99"),
    "summary": lambda c: replace(c, summary="Something else"),
    "labels": lambda c: replace(c, labels=c.labels | {"another"}),
    "handler": lambda c: replace(c, handler=lambda intent, grant: None),
    "arguments": lambda c: replace(c, arguments=(replace(c.arguments[0], description="x"),
                                                 *c.arguments[1:])),
}


@pytest.mark.parametrize("change", CHANGES)
def test_the_registry_digest_sees_a_changed_declaration(change: str) -> None:
    first, *rest = build().capabilities
    given = CapabilityRegistry([first, *rest]).digest
    assert CapabilityRegistry([*rest, first]).digest == given, "order means nothing"
    assert CapabilityRegistry([CHANGES[change](first), *rest]).digest != given


def test_the_registry_digest_is_the_same_in_every_process() -> None:
    """Sets and callbacks differ from process to process when they are printed as is."""
    code = (
        "from causeway.templates.general.app import build\n"
        "from causeway.registry.capability import CapabilityRegistry\n"
        "print(CapabilityRegistry(build().capabilities).digest)"
    )
    told = {
        subprocess.run(
            [sys.executable, "-c", code],
            env=os.environ | {"PYTHONHASHSEED": seed, "PYTHONPATH": SOURCE},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for seed in ("1", "2", "3")
    }
    assert told == {CapabilityRegistry(build().capabilities).digest}


def test_the_registry_digest_keeps_amounts_exact() -> None:
    bounded = [c for c in build().capabilities if c.max_amount is not None]
    for capability in bounded:
        other = replace(capability, max_amount=Decimal(str(capability.max_amount)) + 1)
        assert CapabilityRegistry([other]).digest != CapabilityRegistry([capability]).digest
