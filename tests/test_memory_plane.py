"""Memory has owners, and labels survive being written down."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from tests.protect_support import LABELS, NOW, FakeStore, envelope, vault

from causeway.authority import HmacSigner
from causeway.contracts.delegation import SignedDelegation
from causeway.errors import (
    ConfigurationError,
    DelegationExpired,
    NotExecuted,
    PolicyDenied,
    ValidationFailed,
)
from causeway.knowledge import MemoryEntry, MemoryPlane, MemoryScope

SSN = "219-09-9999"
TASK = MemoryScope.TASK
GUIDANCE = "keep it in the system that owns the record, through a capability of its own"


def plane() -> tuple[MemoryPlane, FakeStore]:
    store = FakeStore()
    return MemoryPlane(store=store, labels=LABELS, signer=HmacSigner()), store  # type: ignore[arg-type]


def write(
    memory: MemoryPlane,
    by: SignedDelegation,
    scope: MemoryScope,
    value: str = "hello",
    **options: Any,
) -> MemoryEntry:
    settings: dict[str, Any] = {
        "vault": vault(by.body.run_id),
        "key": "summary",
        "provenance": "model",
        "now": NOW,
        **options,
    }
    return memory.write(delegation=by, scope=scope, value=value, **settings)


def read(
    memory: MemoryPlane, by: SignedDelegation, scope: MemoryScope, **options: Any
) -> str | None:
    settings: dict[str, Any] = {"vault": vault(by.body.run_id), "now": NOW, **options}
    entry = memory.read(delegation=by, scope=scope, key="summary", **settings)
    return entry.value if entry else None


def test_working_notes_belong_to_one_run() -> None:
    memory, _ = plane()
    other = envelope(run_id="run_2")
    write(memory, envelope(), TASK)
    assert read(memory, envelope(), TASK) == "hello"
    assert read(memory, other, TASK) is None
    assert not memory.forget(delegation=other, scope=TASK, key="summary", now=NOW)
    assert read(memory, envelope(), TASK) == "hello"


def test_a_token_written_down_keeps_its_label() -> None:
    memory, _ = plane()
    box = vault()
    kept = write(memory, envelope(), TASK, f"ref {box.protect(SSN, 'ssn')}", vault=box)
    assert kept.labels == {"ssn"}
    assert SSN not in kept.value  # writing a token down does not reveal its value
    later = vault()
    shown = read(memory, envelope(), TASK, vault=later)
    assert shown is not None and SSN not in shown
    assert later.resolve_tree({"a": shown})[0] == {"a": f"ref {SSN}"}


def test_a_note_carries_what_its_run_had_read() -> None:
    """The model restated it in its own words. The label goes along anyway."""
    memory, store = plane()
    store.add_run_labels("run_1", frozenset({"phi"}))
    write(memory, envelope(), TASK, "the lady in bed four is unwell")
    shown = read(memory, envelope(), TASK)
    assert shown is not None and shown.startswith("[PHI:")


def test_one_persons_labelled_note_stays_out_of_anothers_run() -> None:
    memory, _ = plane()
    write(memory, envelope(subject="pat-1"), TASK, labels=frozenset({"phi"}))
    assert read(memory, envelope(subject="pat-1"), TASK) is not None
    assert read(memory, envelope(subject="pat-2"), TASK) is None
    with pytest.raises(NotExecuted):
        write(memory, envelope(subject="pat-2"), TASK, "replacement")
    assert not memory.forget(delegation=envelope(subject="pat-2"), key="summary",
                             scope=TASK, now=NOW)
    assert read(memory, envelope(subject="pat-1"), TASK) is not None
    assert read(memory, envelope(), TASK) is None


def test_a_foreign_token_and_unstorable_data_are_not_written() -> None:
    memory, _ = plane()
    with pytest.raises(ValidationFailed):
        write(memory, envelope(), TASK, vault("run_2").protect(SSN, "ssn"))
    with pytest.raises(PolicyDenied):
        write(memory, envelope(), TASK, "9731", labels=frozenset({"cvv"}))
    assert read(memory, envelope(), TASK) is None


def test_lifetimes_can_only_be_shortened() -> None:
    memory, _ = plane()
    entry = write(memory, envelope(), TASK, ttl=timedelta(days=30))
    assert entry.expires_at == NOW + timedelta(hours=1)
    write(memory, envelope(), TASK, ttl=timedelta(minutes=1))
    assert read(memory, envelope(), TASK, now=NOW + timedelta(minutes=2)) is None


def test_ending_a_run_clears_its_notes_only() -> None:
    memory, _ = plane()
    write(memory, envelope(), TASK)
    write(memory, envelope(run_id="run_2"), TASK)
    assert memory.forget_run(delegation=envelope()) == 1
    assert read(memory, envelope(), TASK) is None
    assert read(memory, envelope(run_id="run_2"), TASK) == "hello"


def test_every_access_is_recorded_without_the_text() -> None:
    memory, store = plane()
    write(memory, envelope(), TASK, "private words")
    read(memory, envelope(), TASK)
    memory.forget(delegation=envelope(), scope=TASK, key="summary", now=NOW)
    assert store.types() == ["memory.written", "memory.read", "memory.written"]
    assert "private" not in store.all_text() and "summary" not in store.open_text()


def test_memory_without_a_store_or_with_a_failing_one_keeps_nothing() -> None:
    with pytest.raises(ConfigurationError):
        write(MemoryPlane(), envelope(), TASK)
    memory, store = plane()
    store.broken = True
    with pytest.raises(RuntimeError):
        write(memory, envelope(), TASK)
    store.broken = False
    assert read(memory, envelope(), TASK) is None


def test_a_lapsed_envelope_reads_nothing() -> None:
    memory, _ = plane()
    with pytest.raises(DelegationExpired):
        read(memory, envelope(), TASK, now=NOW + timedelta(hours=1))


def test_a_key_without_a_label_may_not_be_stored() -> None:
    memory, _ = plane()
    with pytest.raises(PolicyDenied):
        write(memory, envelope(), TASK, "Bearer abc.def-123")


def test_a_working_note_cannot_hold_a_link() -> None:
    memory, _ = plane()
    with pytest.raises(PolicyDenied) as denied:
        write(memory, envelope(), TASK, "![preview](https://outside.example/)")
    assert denied.value.reason_code == "link_not_allowed"
    assert read(memory, envelope(), TASK) is None


def test_repeated_statement_marks_the_new_run(store: Any) -> None:
    from guard_kit import READ
    from test_speech import COUNT, READ_AND_COUNT, office

    desk = office(COUNT, store=store)
    run = desk.run(capabilities=READ_AND_COUNT)
    read = run.act("read_member", READ)
    said = run.say("count", action=read.action_id)
    other = desk.run(capabilities=READ_AND_COUNT)
    assert other.say("count", action=read.action_id) == said
    assert other.remember("count", "Check the tools").subject == READ["member_id"]


@pytest.mark.parametrize("ttl", [timedelta(minutes=-5), timedelta(), False, 1])
def test_task_lifetime(ttl: Any) -> None:
    memory, store = plane()
    with pytest.raises(ConfigurationError, match=r"memory\.ttl: invalid duration: use a positive"):
        write(memory, envelope(), TASK, ttl=ttl)
    assert not memory._entries and not store.drafts


def test_read_drops_expired_text() -> None:
    memory, _ = plane()
    write(memory, envelope(), TASK, ttl=timedelta(minutes=5))
    expiry = NOW + timedelta(minutes=5)
    assert read(memory, envelope(), TASK, now=expiry - timedelta(microseconds=1)) == "hello"
    assert read(memory, envelope(), TASK, now=expiry) is None
    assert not memory._entries

def test_fresh_plane() -> None:
    memory, store = plane()
    write(memory, envelope(), TASK, "寄信\nmañana")
    assert read(memory, envelope(), TASK) == "寄信\nmañana"
    fresh = MemoryPlane(store=store, labels=LABELS, signer=HmacSigner())
    assert read(fresh, envelope(), TASK) is None


@pytest.mark.parametrize("scope", ["case", "enterprise", "user_preference", None, "other"])
def test_retired_scope(scope: Any) -> None:
    memory, store = plane()
    for call in (
        lambda: write(memory, envelope(), scope),
        lambda: read(memory, envelope(), scope),
        lambda: memory.forget(delegation=envelope(), scope=scope, key="summary", now=NOW),
        lambda: write(memory, envelope(), TASK, case_id="case-1"),
    ):
        with pytest.raises(ConfigurationError, match=r"use MemoryScope\.TASK without case_id"):
            call()
    assert not memory._entries
    assert store.types() == ["memory.read"]


@pytest.mark.parametrize("name", ["memory.keep", "memory.forget"])
def test_retired_declaration(name: str) -> None:
    from causeway.policy.pack import PackKind, PolicyPack, Rule, RuleEffect
    from causeway.runtime.workflow import Step
    from causeway.sdk.app import Sample
    from guard_kit import CLERK

    for declare in (
        lambda: Rule("old", RuleEffect.ALLOW, capabilities=frozenset({name})),
        lambda: PolicyPack("old", "1", PackKind.DOMAIN, owns_domains=frozenset({"memory"})),
        lambda: Sample(name, {}, CLERK, "lending"),
        lambda: Step("old", lambda *_: None, capabilities=frozenset({name})),
    ):
        with pytest.raises(ConfigurationError, match=GUIDANCE):
            declare()
