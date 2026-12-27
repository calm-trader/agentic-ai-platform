"""Memory has owners, and labels survive being written down."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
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
KEEP = frozenset({"memory.keep"})
FORGET = frozenset({"memory.forget"})
NOTES = KEEP | FORGET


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
    if scope is TASK:
        return memory.write(delegation=by, value=value, **settings)
    return memory._write(delegation=by, scope=scope, value=value, **settings)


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
    memory._curate(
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


def test_no_public_method_writes_a_lasting_note() -> None:
    import inspect

    assert "scope" not in inspect.signature(MemoryPlane.write).parameters
    assert not hasattr(MemoryPlane, "curate")


def test_a_lasting_note_needs_a_pack(store: Any) -> None:
    from guard_kit import Desk

    run = Desk(store).run(capabilities=frozenset({"read_member"}))
    with pytest.raises(PolicyDenied, match=r"allow memory\.keep") as exc:
        run.remember("summary", "untrusted", scope=PREFERENCE)
    assert str(exc.value) == (
        "memory: no owner: own memory and allow memory.keep in a domain pack"
    )
    assert exc.value.reason_code == "not_held"
    assert run.recall("summary", scope=PREFERENCE) is None


def test_a_lasting_note_waits_and_can_be_forgotten() -> None:
    from dataclasses import replace

    from causeway.contracts.identity import Principal
    from causeway.errors import ApprovalRequired
    from causeway.sdk import NOBODY, Platform
    from causeway.stores import MemoryStore
    from guard_kit import LEAD, Desk

    desk = Desk(MemoryStore())
    spec = desk.platform.spec
    desk.store = MemoryStore()
    desk.platform = Platform.build(
        replace(spec, domain_packs=(*spec.domain_packs, memory_pack())), store=desk.store,
        clock=lambda: desk.now,
    )
    run = desk.run(capabilities=NOTES, subject=NOBODY)
    reviewer: Principal = replace(LEAD, roles=frozenset({"platform-approver"}))
    with pytest.raises(ApprovalRequired) as review:
        run.remember("summary", "untrusted", scope=PREFERENCE)
    assert run.recall("summary", scope=PREFERENCE) is None
    desk.vote(review.value.approval_id, who=reviewer)
    kept = run.remember("summary", "untrusted", scope=PREFERENCE)
    assert kept.value == "untrusted" and not kept.authoritative
    assert run.remember("summary", "untrusted", scope=PREFERENCE) == kept
    assert run.recall("summary", scope=PREFERENCE) is not None
    assert len(desk.store.actions()) == 1
    record = desk.store.actions()[0]
    assert record.receipt.verified is True and record.intent.capability == "memory.keep"
    args = {"scope": PREFERENCE.value, "owner": run.principal.id, "key": "summary"}
    with pytest.raises(ApprovalRequired) as forget:
        run.act("memory.forget", args, key="forget")
    desk.vote(forget.value.approval_id, who=reviewer)
    run.act("memory.forget", args, key="forget")
    assert run.recall("summary", scope=PREFERENCE) is None


def memory_pack() -> Any:
    from causeway.contracts.policy import Obligation
    from causeway.policy.pack import PackKind, PolicyPack, Rule, RuleEffect

    return PolicyPack("memory", "1", PackKind.DOMAIN, owns_domains=frozenset({"memory"}), rules=(
        Rule("keep", RuleEffect.ALLOW, capabilities=NOTES,
             obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL})),
    ))


def test_a_key_without_a_label_may_not_be_stored() -> None:
    memory, _ = plane()
    with pytest.raises(PolicyDenied):
        write(memory, envelope(), TASK, "Bearer abc.def-123")


def test_the_case_note_uses_only_a_named_case() -> None:
    from dataclasses import replace

    from causeway.errors import ApprovalRequired
    from causeway.sdk import NOBODY, Platform
    from causeway.stores import MemoryStore
    from guard_kit import LEAD, Desk

    desk = Desk(MemoryStore())
    spec = desk.platform.spec
    desk.platform = Platform.build(
        replace(spec, domain_packs=(*spec.domain_packs, memory_pack())), clock=lambda: desk.now,
    )
    run = desk.run(capabilities=KEEP, subject=NOBODY,
                   constraints=Constraints(resources=frozenset({"C-1"})))
    with pytest.raises(PolicyDenied) as denied:
        run.remember("summary", "one", scope=CASE, case_id="C-2")
    assert denied.value.reason_code == "case_not_in_scope"
    with pytest.raises(ApprovalRequired) as review:
        run.remember("summary", "one", scope=CASE, case_id="C-1")
    desk.vote(review.value.approval_id, who=replace(LEAD, roles=frozenset({"platform-approver"})))
    kept = run.remember("summary", "one", scope=CASE, case_id="C-1")
    assert kept.owner == "C-1" and kept.value == "one"


def test_a_working_note_cannot_hold_a_link() -> None:
    memory, _ = plane()
    with pytest.raises(PolicyDenied) as denied:
        write(memory, envelope(), TASK, "![preview](https://outside.example/)")
    assert denied.value.reason_code == "link_not_allowed"
    assert read(memory, envelope(), TASK) is None


def test_forget_needs_a_note_to_remove() -> None:
    from dataclasses import replace

    from causeway.errors import ApprovalRequired, NotExecuted
    from causeway.sdk import NOBODY, Platform
    from causeway.stores import MemoryStore
    from guard_kit import LEAD, Desk

    desk = Desk(MemoryStore())
    spec = desk.platform.spec
    desk.platform = Platform.build(
        replace(spec, domain_packs=(*spec.domain_packs, memory_pack())), clock=lambda: desk.now,
    )
    run = desk.run(capabilities=FORGET, subject=NOBODY)
    args = {"scope": PREFERENCE.value, "owner": run.principal.id, "key": "absent"}
    with pytest.raises(ApprovalRequired) as review:
        run.act("memory.forget", args, key="forget")
    desk.vote(review.value.approval_id, who=replace(LEAD, roles=frozenset({"platform-approver"})))
    with pytest.raises(NotExecuted):
        run.act("memory.forget", args, key="forget")
    assert not run.report().all_done


def notes_desk(store: Any, *, allow: bool = True) -> Any:
    from dataclasses import replace

    from causeway.sdk import Platform
    from causeway.stores import MemoryStore
    from guard_kit import Desk

    desk = Desk(MemoryStore())
    pack = memory_pack()
    if not allow:
        rule = replace(pack.rules[0], capabilities=FORGET)
        pack = replace(pack, rules=(rule,))
    spec = desk.platform.spec
    desk.store = store
    desk.platform = Platform.build(
        replace(spec, domain_packs=(*spec.domain_packs, pack)), store=store,
        clock=lambda: desk.now, signer=desk.platform.signer,
    )
    return desk


def approved(desk: Any, call: Any) -> Any:
    from dataclasses import replace

    from causeway.errors import ApprovalRequired
    from guard_kit import LEAD

    with pytest.raises(ApprovalRequired) as review:
        call()
    desk.vote(review.value.approval_id, who=replace(LEAD, roles=frozenset({"platform-approver"})))
    return call()


@pytest.mark.parametrize(("scope", "owner"), [
    (PREFERENCE, "clerk@example.org"), (CASE, "CA/142"),
    (PREFERENCE, "Desk \uff11"), (CASE, "Office " + "x" * 300),
])
def test_signed_owner(store: Any, scope: MemoryScope, owner: str) -> None:
    from dataclasses import replace

    from guard_kit import CLERK

    desk = notes_desk(store)
    case_id = owner if scope is CASE else None
    who = CLERK if case_id else replace(CLERK, id=owner)
    run = desk.run(who, capabilities=NOTES,
                   constraints=Constraints(resources=frozenset({owner})))
    note = approved(desk, lambda: run.remember("time", "morning", scope=scope, case_id=case_id))
    assert note.owner == store.action(note.action_id).intent.resource == owner
    assert run.recall("time", scope=scope, case_id=case_id) == note
    args = {"scope": scope.value, "owner": owner, "key": "time"}
    approved(desk, lambda: run.act("memory.forget", args, key="remove"))
    assert run.recall("time", scope=scope, case_id=case_id) is None


@pytest.mark.parametrize("scope", [CASE, PREFERENCE])
def test_invented_owner(store: Any, scope: MemoryScope) -> None:
    desk = notes_desk(store)
    run = desk.run(capabilities=FORGET)
    args = {"scope": scope.value, "owner": "other", "key": "time"}
    with pytest.raises(PolicyDenied):
        run.act("memory.forget", args, key="remove")
    assert not any(r.status.value == "waiting" for r in store.actions())


def test_note_spelling(store: Any) -> None:
    desk = notes_desk(store)
    run = desk.run(capabilities=KEEP)
    note = approved(desk, lambda: run.remember("  time  ", "  morning  ", scope=PREFERENCE))
    assert note == run.recall("  time  ", scope=PREFERENCE)
    assert (note.key, note.value) == ("time", "morning")
    assert note == run.remember("time", "morning", scope=PREFERENCE)
    assert len(store.actions()) == 1


@pytest.mark.parametrize("allow", [True, False])
def test_note_guidance(store: Any, allow: bool) -> None:
    desk = notes_desk(store, allow=allow)
    run = desk.run(capabilities=frozenset({"read_member"}))
    with pytest.raises(PolicyDenied) as exc:
        run.remember("time", "morning", scope=PREFERENCE)
    message = str(exc.value)
    assert "own memory" not in message
    assert ("allow memory.keep" in message) == (not allow)
    assert ("capabilities=" in message) == allow


def test_owner_evidence(store: Any, tmp_path: Path) -> None:
    from causeway.canonical import canonical_json, digest
    from causeway.evidence.export import export_jsonl
    from causeway.evidence.replay import forensic_package
    from guard_kit import AUDITOR

    desk = notes_desk(store)
    owner = "C-1"
    run = desk.run(capabilities=NOTES,
                   constraints=Constraints(resources=frozenset({owner})))
    note = approved(desk, lambda: run.remember("time", "morning", scope=CASE, case_id=owner))
    args = {"scope": CASE.value, "owner": owner, "key": "time"}
    gone = approved(desk, lambda: run.act("memory.forget", args, key="remove"))
    tag = desk.platform.signer.tag("subject", canonical_json(["memory", run.tenant, CASE, owner]))
    for action in (note.action_id, gone.action_id):
        record = store.action(action)
        packet = store.approval(record.approval_id)[0].packet
        assert record.intent.resource == packet.resource == owner
        assert record.intent.arguments["owner_ref"] == packet.arguments["owner_ref"] == tag
        assert record.written["owner_ref"] == tag
    path = tmp_path / "events.jsonl"
    export_jsonl(store, path)
    assert tag not in path.read_text() and digest(owner) not in path.read_text()
    package = forensic_package(store, run.run_id, reader=AUDITOR, reason="check notes",
                               include_protected=True)
    assert tag in canonical_json(package) and digest(owner) not in canonical_json(package)


def test_note_scope(store: Any) -> None:
    from causeway.contracts.identity import DataClass

    desk = notes_desk(store)
    run = desk.run(capabilities=KEEP)
    store.raise_run_class(run.run_id, DataClass.REGULATED)
    note = approved(desk, lambda: run.remember("time", "morning", scope=PREFERENCE))
    assert run.recall("time", scope=PREFERENCE) == note
    bounds = Constraints(data_classes=frozenset({"public"}))
    narrow = desk.run(capabilities=KEEP, constraints=bounds)
    assert narrow.recall("time", scope=PREFERENCE) is None


@pytest.mark.parametrize(("bounds", "reason"), [
    (Constraints(resources=frozenset({"C-1"})), "resource_out_of_scope"),
    (Constraints(data_classes=frozenset({"public"})), "data_class_missing"),
    (Constraints(destinations=frozenset({"reply"})), "destination_missing"),
])
def test_note_bounds(store: Any, bounds: Constraints, reason: str) -> None:
    desk = notes_desk(store)
    run = desk.run(capabilities=NOTES, constraints=bounds)
    assert desk.refused(lambda: run.remember("time", "morning", scope=PREFERENCE)) == reason
    args = {"scope": PREFERENCE.value, "owner": run.principal.id, "key": "time"}
    assert desk.refused(lambda: run.act("memory.forget", args, key="remove")) == reason


@pytest.mark.parametrize("scope", [TASK, CASE])
def test_a_new_run_keeps_the_readers_marks(store: Any, scope: MemoryScope) -> None:
    from causeway.contracts.identity import DataClass
    from guard_kit import OTHER_CLERK

    desk = notes_desk(store)
    first = desk.run()
    store.raise_run_class(first.run_id, DataClass.CONFIDENTIAL)
    store.add_run_labels(first.run_id, frozenset({"personal"}))
    bounds = Constraints(resources=frozenset({"C-1"}))
    second = desk.run(capabilities=NOTES, constraints=bounds)
    if scope is TASK:
        note = second.remember("time", "morning")
    else:
        note = approved(desk, lambda: second.remember("time", "morning", scope=CASE, case_id="C-1"))
        other = desk.run(OTHER_CLERK, constraints=bounds)
        assert other.recall("time", scope=CASE, case_id="C-1") is not None
        assert store.raise_run_class(other.run_id) is DataClass.CONFIDENTIAL
    assert note.data_class is DataClass.CONFIDENTIAL and "personal" in note.labels


@pytest.mark.parametrize("source", ["subject", "resource", "open", "masked"])
@pytest.mark.parametrize("child_reads", [True, False])
def test_notes_follow_the_subject(store: Any, source: str, child_reads: bool) -> None:
    from causeway.contracts.identity import DataClass
    from causeway.knowledge import Chunk
    from guard_kit import READ

    desk = notes_desk(store)
    caps = NOTES | {"read_member"}
    case_id = "C-1" if source == "resource" else None
    bounds = Constraints(resources=frozenset({"C-1", "clerk-ines"})) if case_id else Constraints()
    parent = desk.run(capabilities=caps, constraints=bounds)
    child = parent.spawn(capabilities=caps)
    reader, writer = (child, parent) if child_reads else (parent, child)
    if source in ("subject", "resource"):
        desk.platform.retrieval.ingest(Chunk(
            "file", "Debt disputed", "cases", "1", "desk", DataClass.CONFIDENTIAL,
            desk.now, tenant=parent.tenant, resource=case_id,
            subject=None if case_id else READ["member_id"],
        ))
        assert reader.retrieve("debt").chunks
    else:
        field = "tools_out" if source == "open" else "email"
        assert field in reader.act("read_member", dict(READ, fields=[field])).output
    note = approved(desk, lambda: writer.remember("next", "Check again", scope=PREFERENCE))
    desk.wait(days=3)
    same = desk.run(capabilities=NOTES)
    assert same.recall("next", scope=PREFERENCE) == note
    other = desk.run(subject="M-1002", capabilities=NOTES)
    assert other.recall("next", scope=PREFERENCE) is None
    # A paraphrase of the recalled entry still belongs to the same member.
    approved(desk, lambda: same.remember("again", "Follow up", scope=PREFERENCE))
    assert other.recall("again", scope=PREFERENCE) is None


def test_shared_pages_and_early_preferences_follow_the_user(store: Any) -> None:
    from causeway.contracts.identity import DataClass
    from causeway.knowledge import SHARED, Chunk
    from causeway.sdk import NOBODY
    from guard_kit import READ

    desk = notes_desk(store)
    desk.platform.retrieval.ingest(Chunk(
        "hours", "Opening hours", "manual", "1", "desk", DataClass.CONFIDENTIAL,
        desk.now, tenant=SHARED,
    ))
    run = desk.run(capabilities=NOTES | {"read_member"})
    assert run.retrieve("hours").chunks
    early = approved(desk, lambda: run.remember("time", "Morning", scope=PREFERENCE))
    run.act("read_member", READ)
    nobody = desk.run(subject=NOBODY, capabilities=NOTES)
    style = approved(desk, lambda: nobody.remember("style", "Formal", scope=PREFERENCE))
    other = desk.run(subject="M-1002")
    assert other.recall("time", scope=PREFERENCE) == early
    assert other.recall("style", scope=PREFERENCE) == style


def test_keep_after_restart(open_store: Any, tmp_path: Path) -> None:
    path = tmp_path / "notes.db"
    first = notes_desk(open_store(path))
    run = first.run(capabilities=NOTES)
    old = approved(first, lambda: run.remember("tone", "Formal", scope=PREFERENCE))
    second = notes_desk(open_store(path))
    again = second.run(capabilities=NOTES)
    assert again.recall("tone", scope=PREFERENCE) is None
    new = approved(second, lambda: again.remember("tone", "Formal", scope=PREFERENCE))
    assert old.action_id != new.action_id
    assert again.remember("tone", "Formal", scope=PREFERENCE) == new
    args = {"scope": PREFERENCE.value, "owner": again.principal.id, "key": "tone"}
    approved(second, lambda: again.act("memory.forget", args, key="forget"))
    third = notes_desk(open_store(path))
    assert third.run().recall("tone", scope=PREFERENCE) is None


def test_forget_explains_where_the_note_lives(store: Any) -> None:
    from causeway.errors import NotExecuted
    from guard_kit import AUDITOR

    desk = notes_desk(store)
    run = desk.run(capabilities=NOTES)
    args = {"scope": PREFERENCE.value, "owner": run.principal.id, "key": "tone"}
    with pytest.raises(NotExecuted, match="notes live in the memory of one process"):
        approved(desk, lambda: run.act("memory.forget", args, key="forget"))
    action, = store.actions()
    why = desk.platform.why(action.intent.action_id, reader=AUDITOR, reason="missing note")
    assert "notes live in the memory of one process" in why
    assert "ask the process that holds the note" in why


def test_pending_note_survives_worker_change(open_store: Any, tmp_path: Path) -> None:
    from dataclasses import replace

    from causeway.sdk import RunStatus, Step, StepOutcome, Workflow, WorkflowRunner
    from guard_kit import LEAD, READ

    def keep(run: Any, data: Any) -> StepOutcome:
        run.remember("task", "Follow up", scope=PREFERENCE)
        return StepOutcome.finish()

    path = tmp_path / "desk.db"
    first = notes_desk(open_store(path))
    run = first.run(capabilities=NOTES | {"read_member"})
    run.act("read_member", READ)
    runner = WorkflowRunner(Workflow("notes", "1", "keep", (
        Step("keep", keep, terminal=True, capabilities=KEEP),
    )))
    state = runner.start(run)
    assert state.status is RunStatus.WAITING
    reviewer = replace(LEAD, roles=frozenset({"platform-approver"}))
    first.vote(state.pending_approval_id, who=reviewer)
    second = notes_desk(open_store(path))
    resumed = second.run(run_id=run.run_id, capabilities=run.delegation.body.capabilities)
    assert runner.resume(resumed).status is RunStatus.COMPLETED
    assert second.run().recall("task", scope=PREFERENCE) is not None
    assert second.run(subject="M-1002").recall("task", scope=PREFERENCE) is None


def test_repeated_statement_marks_the_new_run(store: Any) -> None:
    from guard_kit import READ
    from test_speech import COUNT, READ_AND_COUNT, office

    desk = office(COUNT, store=store, notes=True)
    run = desk.run(capabilities=READ_AND_COUNT)
    read = run.act("read_member", READ)
    said = run.say("count", action=read.action_id)
    other = desk.run(capabilities=READ_AND_COUNT | NOTES)
    assert other.say("count", action=read.action_id) == said
    approved(desk, lambda: other.remember("count", "Check the tools", scope=PREFERENCE))
    assert desk.run(subject="M-1002").recall("count", scope=PREFERENCE) is None
