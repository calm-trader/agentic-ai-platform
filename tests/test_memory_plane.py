"""Memory has owners, and labels survive being written down."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from tests.protect_support import LABELS, NOW, FakeStore, envelope, principal, vault

from causeway.authority import HmacSigner
from causeway.contracts.delegation import Constraints, SignedDelegation
from causeway.errors import (
    ConfigurationError,
    ContractViolation,
    DelegationExpired,
    PolicyDenied,
    ValidationFailed,
)
from causeway.knowledge import MemoryEntry, MemoryPlane, MemoryScope

SSN = "219-09-9999"
TASK, PREFERENCE = MemoryScope.TASK, MemoryScope.USER_PREFERENCE
CASE, ENTERPRISE = MemoryScope.CASE, MemoryScope.ENTERPRISE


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


def case(*names: str, **options: Any) -> SignedDelegation:
    return envelope(constraints=Constraints(resources=frozenset(names)), **options)


def test_working_notes_belong_to_one_run() -> None:
    memory, _ = plane()
    other = envelope(run_id="run_2")
    write(memory, envelope(), TASK)
    assert read(memory, envelope(), TASK) == "hello"
    assert read(memory, other, TASK) is None
    assert not memory.forget(delegation=other, scope=TASK, key="summary", now=NOW)
    assert read(memory, envelope(), TASK) == "hello"


def test_preferences_follow_the_person_and_nobody_else() -> None:
    memory, _ = plane()
    write(memory, envelope(), PREFERENCE)
    assert read(memory, envelope(run_id="run_2"), PREFERENCE) == "hello"
    assert read(memory, envelope(principal("omar")), PREFERENCE) is None
    assert read(memory, envelope(principal("dana", "south")), PREFERENCE) is None


def test_case_notes_need_an_envelope_that_names_the_case() -> None:
    memory, store = plane()
    write(memory, case("case-1"), CASE, case_id="case-1")
    assert read(memory, case("case-1", run_id="run_2"), CASE, case_id="case-1") == "hello"
    for outsider in (case("case-2"), envelope()):
        with pytest.raises(PolicyDenied):
            read(memory, outsider, CASE, case_id="case-1")
        with pytest.raises(PolicyDenied):
            write(memory, outsider, CASE, "changed", case_id="case-1")
        with pytest.raises(PolicyDenied):
            memory.forget(
                delegation=outsider, scope=CASE, key="summary", case_id="case-1", now=NOW
            )
    assert store.drafts[-1].payload["public_code"] == "not_permitted"
    assert read(memory, case("case-1"), CASE, case_id="case-1") == "hello"


def test_a_case_id_goes_with_case_memory_only() -> None:
    memory, _ = plane()
    with pytest.raises(ContractViolation):
        write(memory, case("case-1"), CASE)
    with pytest.raises(ContractViolation):
        write(memory, case("case-1"), TASK, case_id="case-1")


def test_a_run_cannot_write_or_delete_enterprise_memory() -> None:
    memory, _ = plane()
    memory.curate(
        tenant="north", curator="lee", key="summary", value="policy", provenance="P", now=NOW
    )
    with pytest.raises(PolicyDenied):
        write(memory, envelope(), ENTERPRISE, "new policy")
    with pytest.raises(PolicyDenied):
        memory.forget(delegation=envelope(), scope=ENTERPRISE, key="summary", now=NOW)
    assert read(memory, envelope(), ENTERPRISE) == "policy"
    assert read(memory, envelope(principal("dana", "south")), ENTERPRISE) is None


def test_a_token_written_down_keeps_its_label_in_the_next_run() -> None:
    memory, _ = plane()
    box = vault()
    kept = write(memory, envelope(), PREFERENCE, f"ref {box.protect(SSN, 'ssn')}", vault=box)
    assert kept.labels == {"ssn"}
    assert SSN not in kept.value  # writing a token down does not reveal its value
    later = vault("run_2")
    shown = read(memory, envelope(run_id="run_2"), PREFERENCE, vault=later)
    assert shown is not None and SSN not in shown
    assert later.resolve_tree({"a": shown})[0] == {"a": f"ref {SSN}"}


def test_a_note_carries_what_its_run_had_read() -> None:
    """The model restated it in its own words. The label goes along anyway."""
    memory, store = plane()
    store.add_run_labels("run_1", frozenset({"phi"}))
    write(memory, envelope(), PREFERENCE, "the lady in bed four is unwell")
    shown = read(memory, envelope(run_id="run_2"), PREFERENCE)
    assert shown is not None and shown.startswith("[PHI:")


def test_one_persons_labelled_note_stays_out_of_anothers_run() -> None:
    memory, _ = plane()
    write(memory, envelope(subject="pat-1"), PREFERENCE, labels=frozenset({"phi"}))
    assert read(memory, envelope(subject="pat-1"), PREFERENCE) is not None
    assert read(memory, envelope(subject="pat-2"), PREFERENCE) is None
    assert read(memory, envelope(), PREFERENCE) is None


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
