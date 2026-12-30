"""Anchors, export, and reading the ledger back."""

from __future__ import annotations

import json
import stat
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from causeway.authority import HmacSigner
from causeway.contracts.evidence import EventDomain
from causeway.contracts.store import ActionRecord
from causeway.errors import ContractViolation, EvidenceChainBroken, SignatureInvalid
from causeway.evidence import (
    anchor,
    events,
    export_jsonl,
    forensic_package,
    history_for,
    reconstruct,
    verify_anchor,
    verify_jsonl,
)
from causeway.stores import MemoryStore
from store_helpers import (
    KEY,
    SIGNER,
    SUBJECT,
    approval_for,
    asked,
    begin,
    draft,
    move,
    proposed,
    reader,
    record,
    vote_event,
    vote_on,
)


@pytest.fixture
def store() -> Iterator[MemoryStore]:
    with MemoryStore() as made:
        yield made


def fill(store: MemoryStore, count: int = 5, note: str = "a") -> None:
    for number in range(count):
        store.append(
            draft(events.RUN_FINISHED, payload={"steps": number}, protected={"note": note})
        )


def truncate(store: MemoryStore, keep: int) -> None:
    """Cut the end off, the way someone with write access would."""
    with store._transaction() as db:
        db.execute("DROP TRIGGER events_no_delete")
        db.execute(
            "DELETE FROM protected WHERE ref IN"
            " (SELECT protected_ref FROM events WHERE sequence > ?)",
            (keep,),
        )
        db.execute("DELETE FROM events WHERE sequence > ?", (keep,))


# -- anchors ------------------------------------------------------------------


def test_an_anchor_holds_while_the_chain_grows(store: MemoryStore) -> None:
    empty = anchor(store, SIGNER)
    fill(store)
    held = anchor(store, SIGNER)
    fill(store)
    for item in (empty, held):
        verify_anchor(store, item, SIGNER)


def test_an_anchor_detects_a_cut(store: MemoryStore) -> None:
    fill(store)
    held = anchor(store, SIGNER)
    truncate(store, 3)
    store.verify(records=False)  # The remaining chain alone sees nothing wrong.
    with pytest.raises(EvidenceChainBroken):
        store.verify()  # The omitted detail still has a minimum on file.
    with pytest.raises(EvidenceChainBroken, match="ends before"):
        verify_anchor(store, held, SIGNER)
    fill(store, 5, "filled up again")
    with pytest.raises(EvidenceChainBroken, match="rewritten"):
        verify_anchor(store, held, SIGNER)


def test_an_anchor_detects_a_full_rewrite(store: MemoryStore) -> None:
    fill(store)
    held = anchor(store, SIGNER)
    with MemoryStore() as forged:
        fill(forged, note="nicer")
        forged.verify()
        with pytest.raises(EvidenceChainBroken, match="rewritten"):
            verify_anchor(forged, held, SIGNER)


def test_a_cut_after_the_anchor_is_not_detected(store: MemoryStore) -> None:
    """The limit the docstring states, kept true by a test."""
    fill(store)
    held = anchor(store, SIGNER)
    fill(store)
    truncate(store, 5)
    verify_anchor(store, held, SIGNER)


def test_a_changed_anchor_is_refused(store: MemoryStore) -> None:
    fill(store)
    held = anchor(store, SIGNER)
    for change in ({"sequence": 1}, {"event_hash": "x"}, {"algorithm": "none"}, {"key_id": "z"}):
        with pytest.raises(SignatureInvalid):
            verify_anchor(store, replace(held, **change), SIGNER)
    with pytest.raises(SignatureInvalid):
        verify_anchor(store, held, HmacSigner({"k1": KEY[::-1]}, "k1"))


def test_a_broken_chain_is_not_anchored(store: MemoryStore) -> None:
    fill(store)
    with store._transaction() as db:
        db.execute("DELETE FROM protected")
    with pytest.raises(EvidenceChainBroken):
        anchor(store, SIGNER)


# -- export -------------------------------------------------------------------


def test_an_export_verifies_without_the_store(store: MemoryStore, tmp_path: Path) -> None:
    fill(store, note="secret-note")
    path = tmp_path / "out.jsonl"
    assert export_jsonl(store, path) == store.head() == verify_jsonl(path)
    assert verify_jsonl(path, held=anchor(store, SIGNER), signer=SIGNER) == store.head()
    assert "secret-note" not in path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [path]


def test_an_empty_export_verifies(store: MemoryStore, tmp_path: Path) -> None:
    export_jsonl(store, tmp_path / "e")
    assert verify_jsonl(tmp_path / "e").sequence == 0


def test_a_changed_export_is_detected(store: MemoryStore, tmp_path: Path) -> None:
    fill(store)
    path = tmp_path / "out.jsonl"
    export_jsonl(store, path)
    lines = path.read_text().splitlines(keepends=True)
    last = lines[-1]
    changed: dict[str, list[str]] = {
        "last event edited": [*lines[:-1], last.replace('"steps":4', '"steps":9')],
        "end cut off": lines[:-1],
        "middle removed": lines[:2] + lines[3:],
        "order changed": [lines[0], lines[2], lines[1], *lines[3:]],
        "no header": lines[1:],
        "key given twice": [*lines[:-1], last.replace('"steps":4', '"steps":9,"steps":4')],
        "extra field": [*lines[:-1], last.replace('"event":', '"note":1,"event":')],
        "not json": [*lines, "oops\n"],
        "empty": [],
    }
    for name, content in changed.items():
        assert content != lines, name
        path.write_text("".join(content))
        with pytest.raises(EvidenceChainBroken):
            verify_jsonl(path)


def test_a_rebuilt_export_needs_an_anchor_to_expose_it(tmp_path: Path) -> None:
    with MemoryStore() as real, MemoryStore() as forged:
        fill(real)
        fill(forged)
        export_jsonl(forged, tmp_path / "f")
        verify_jsonl(tmp_path / "f")
        with pytest.raises(EvidenceChainBroken, match="rewritten"):
            verify_jsonl(tmp_path / "f", held=anchor(real, SIGNER), signer=SIGNER)
        with pytest.raises(SignatureInvalid):
            verify_jsonl(tmp_path / "f", held=anchor(real, SIGNER))


# -- replay -------------------------------------------------------------------


def about(event_type: str, item: Any, **changes: Any) -> Any:
    return draft(
        event_type,
        item.intent.run_id,
        action_id=item.intent.action_id,
        subject_ref=SUBJECT,
        **changes,
    )


def payment() -> ActionRecord:
    return record(build="payments-1")


def settle(store: MemoryStore, item: Any, landed: bool) -> None:
    """Start ``item``, lose sight of it, and learn what became of it."""
    start = draft(events.ACTION_STARTED, action_id=item.intent.action_id)
    begin(store, item, event=start)
    move(store, item, "tool.action_unknown")
    store.move_action(
        item.intent.action_id, revision=store.action(item.intent.action_id).revision,
        events=[about(events.ACTION_RECONCILED, item, payload=(
            {"landed": True, "verified": True} if landed else {"landed": False}
        ))],
    )


@pytest.fixture
def lived(store: MemoryStore) -> Any:
    """One run: an approved payment that succeeded, and one that broke off."""
    store.append(
        draft(events.RUN_STARTED, actor="agent-service", payload={"workflow": "w"})
    )
    paid, broken = payment(), payment()
    for item in (paid, broken):
        store.create_action(item, proposed(item))
    approval = approval_for(paid)
    store.move_action(
        paid.intent.action_id, revision=store.action(paid.intent.action_id).revision,
        approval=approval,
        events=[
            about(
                events.APPROVAL_REQUESTED,
                paid,
                payload={"queue": "payments", "approval_id": approval.approval_id},
            )
        ],
    )
    store.add_vote(vote_on(approval), vote_event(approval))
    begin(store, paid, revision=1, approval_id=approval.approval_id)
    store.move_action(
        paid.intent.action_id, revision=store.action(paid.intent.action_id).revision,
        events=[
            about(events.ACTION_SUCCEEDED, paid, payload={"capability": "pay", "verified": True}),
            about(
                events.DISCLOSURE_RECORDED,
                paid,
                payload={"purpose": "refund", "certain": True},
                protected={"recipient": "Example Bank"},
            ),
        ],
    )
    begin(store, broken)
    store.append(
        draft(events.POLICY_DENIED, action_id="act-denied", subject_ref=SUBJECT, actor="guard")
    )
    return paid, broken


def test_a_run_can_be_told_from_its_evidence(store: MemoryStore, lived: Any) -> None:
    paid, broken = (item.intent.action_id for item in lived)
    run = reconstruct(store, "run-1")
    assert run.principal_id == "p.moreau"  # the person, not the agent's service
    assert run.status == "running"
    assert {k: v["status"] for k, v in run.actions.items()} == {
        paid: "succeeded",
        broken: "started",
        "act-denied": "denied",
    }
    assert run.possible_side_effects == (paid, broken)
    assert run.to_reconcile == (broken,)
    assert [a["event_type"] for a in run.approvals] == [
        events.APPROVAL_REQUESTED,
        events.VOTE_CAST,
    ]
    assert len(run.disclosures) == len(run.decisions) == 1


@pytest.mark.parametrize(("landed", "status"), [(True, "succeeded"), (False, "not_executed")])
def test_reconciliation_settles_the_story(
    store: MemoryStore, lived: Any, landed: bool, status: str
) -> None:
    broken = lived[1]
    move(store, broken, "tool.action_unknown")
    store.move_action(
        broken.intent.action_id, revision=store.action(broken.intent.action_id).revision,
        events=[about(events.ACTION_RECONCILED, broken, payload=(
            {"landed": True, "verified": True} if landed else {"landed": False}
        ))],
    )
    run = reconstruct(store, "run-1")
    assert run.actions[broken.intent.action_id]["status"] == status
    assert run.to_reconcile == ()
    unsure = [
        e for e in history_for(store, SUBJECT)
        if e.event_type == events.ACTION_STARTED and e.action_id == broken.intent.action_id
    ]
    assert bool(unsure) is landed


def test_no_story_is_told_from_a_broken_chain(store: MemoryStore, lived: Any) -> None:
    with store._transaction() as db:
        db.execute("DELETE FROM protected")
    for read in (lambda: reconstruct(store, "run-1"), lambda: history_for(store, SUBJECT)):
        with pytest.raises(EvidenceChainBroken):
            read()
    package = forensic_package(
        store, "run-1", reader=reader(), reason="incident", include_protected=True
    )
    assert package["chain_intact"] is False
    assert package["integrity_error"]
    assert "protected_unavailable" in package["events"][1]


def test_making_a_package_is_recorded(store: MemoryStore, lived: Any) -> None:
    before = store.head()
    package = forensic_package(store, "run-1", reader=reader(), reason="audit sample 12")
    assert package["chain_intact"] is True
    assert package["chain_head"]["event_hash"] == before.event_hash
    assert "Example Bank" not in json.dumps(package, default=str)
    last = store.events()[-1]
    assert (last.event_type, last.actor) == (events.EVIDENCE_EXPORTED, "a.diallo")
    assert "audit sample" not in repr(last)
    for who, reason in ((reader(), ""), (reader(tenant="southwind"), "x")):
        with pytest.raises(ContractViolation):
            forensic_package(store, "run-1", reader=who, reason=reason)
    with pytest.raises(ContractViolation):
        forensic_package(store, "no-such-run", reader=reader(), reason="b")


def test_a_package_with_protected_detail_records_every_read(
    store: MemoryStore, lived: Any
) -> None:
    sizes = []
    for _ in range(3):
        before = store.head().sequence
        package = forensic_package(
            store, "run-1", reader=reader(), reason="incident", include_protected=True
        )
        shown = [e for e in package["events"] if "protected" in e]
        assert "Example Bank" in json.dumps(shown, default=str)
        sizes.append(store.head().sequence - before)
        assert sizes[-1] == 1 + len(shown)
    assert len(set(sizes)) == 1  # earlier reads are not read again, or this would double
    store.verify()


def test_who_saw_this_persons_data(store: MemoryStore, lived: Any) -> None:
    paid, broken = lived
    history = history_for(store, SUBJECT)
    told = {(e.kind, e.on_behalf_of, e.action_id) for e in history}
    assert ("accessed", "p.moreau", paid.intent.action_id) in told
    assert ("disclosed", "p.moreau", paid.intent.action_id) in told
    assert ("may_have_accessed", "p.moreau", broken.intent.action_id) in told
    # Whoever works the queue could open the item. The person who asked is not the reader.
    assert ("may_have_accessed", "queue:payments", paid.intent.action_id) in told
    assert ("may_have_accessed", "p.moreau", paid.intent.action_id) not in told
    # The vote event has no subject reference, but its action is about this person.
    assert ("reviewed", "s.okafor", paid.intent.action_id) in told
    assert not any(e.action_id == "act-denied" for e in history)
    assert not any(e.event_type == events.ACTION_PROPOSED for e in history)
    assert [e.sequence for e in history] == sorted(e.sequence for e in history)

    ref = next(e.protected_ref for e in history if e.kind == "disclosed")
    assert ref is not None
    assert store.protected(ref, reader=reader(), reason="request by the person") == {
        "recipient": "Example Bank"
    }
    assert history_for(store, SUBJECT)[-1].on_behalf_of == "a.diallo"
    other = events.subject_ref(SIGNER, tenant="northwind", subject="cust-2")
    assert history_for(store, other) == ()


@pytest.mark.parametrize(
    ("landed", "kinds"),
    [(None, ["may_have_been_disclosed"]), (True, ["may_have_been_disclosed"]), (False, [])],
)
def test_an_uncertain_disclosure_says_so_until_it_is_settled(
    store: MemoryStore, landed: bool | None, kinds: list[str]
) -> None:
    item = payment()
    store.create_action(item, asked(item))
    store.append(about(events.DISCLOSURE_RECORDED, item, payload={"certain": False}))
    if landed is not None:
        settle(store, item, landed)
    assert [e.kind for e in history_for(store, SUBJECT)] == kinds


@pytest.mark.parametrize("first_was_certain", [True, False])
def test_one_release_is_one_line_after_it_was_reconciled(
    store: MemoryStore, first_was_certain: bool
) -> None:
    """Settling an unclear release writes a second record of the same release."""
    item = payment()
    store.create_action(item, asked(item))
    first = store.append(
        about(events.DISCLOSURE_RECORDED, item, payload={"certain": first_was_certain})
    )
    settle(store, item, True)
    store.append(about(events.DISCLOSURE_RECORDED, item, payload={"certain": True}))
    (told,) = history_for(store, SUBJECT)
    assert (told.kind, told.sequence) == ("disclosed", first.sequence)


def test_a_run_that_only_read_documents_still_has_someone_behind_it(store: MemoryStore) -> None:
    store.append(draft(events.RUN_STARTED, "r9", actor="p.moreau"))
    store.append(
        draft(
            events.RETRIEVAL_PERFORMED,
            "r9",
            domain=EventDomain.RETRIEVAL,
            actor="agent",
            subject_ref=SUBJECT,
        )
    )
    assert [e.on_behalf_of for e in history_for(store, SUBJECT)] == ["p.moreau"]


@pytest.mark.parametrize("field", ["payload", "domain", "recorded_at"])
def test_unreadable(store: MemoryStore, field: str) -> None:
    fill(store, 2)
    with store._transaction() as db:
        db.execute("DROP TRIGGER events_no_update")
        db.execute(f"UPDATE events SET {field} = 'cut' WHERE sequence=1")
    package = forensic_package(store, "run-1", reader=reader(), reason="audit",
                               include_protected=True)
    assert package["chain_intact"] is False
    assert package["events"][0] == {"sequence": 1, "unreadable": True}
    assert package["events"][1]["sequence"] == 2
    assert "protected" not in package["events"][1]
    assert "cut" not in package["integrity_error"]


def test_long(store: MemoryStore) -> None:
    fill(store, 10_000)
    assert len(reconstruct(store, "run-1").timeline) == 10_000


def reconciled(**payload: Any) -> str:
    from causeway.contracts.evidence import EvidenceEvent
    from causeway.life.action import State, replay
    from store_helpers import NOW

    event = EvidenceEvent(1, None, NOW, EventDomain.TOOL, events.ACTION_RECONCILED,
                          "run-1", "northwind", "review", payload, "act-1")
    return replay(State("observed"), event).status.value


def test_no_verification() -> None:
    assert reconciled(landed=True) == "unverified"
    assert reconciled(landed=True, verified=True) == "succeeded"


@pytest.mark.parametrize("value", [None, 0, "", "yes"])
def test_uncertain(value: Any) -> None:
    assert reconciled(landed=value, verified=True) == "unknown"
    assert reconciled(landed=False) == "not_executed"


def test_no_overwrite(store: MemoryStore, tmp_path: Path) -> None:
    path = tmp_path / "other"
    path.write_text("earlier copy")
    with pytest.raises(FileExistsError):
        export_jsonl(store, path)
    assert path.read_text() == "earlier copy"


def test_export_count(store: MemoryStore, tmp_path: Path) -> None:
    path = tmp_path / "copy"
    head = export_jsonl(store, path, reader="desk", reason="case")
    assert head == verify_jsonl(path)
    done = store.events()[-1]
    assert done.payload["event_count"] == head.sequence
    assert done.payload["head"] == head.event_hash
    assert done.event_type == events.EVIDENCE_EXPORTED
    assert done.sequence == head.sequence + 1
    assert store.events()[0].event_type == "evidence.export_requested"
    assert done.payload["request_sequence"] == 1


def test_export_failed(store: MemoryStore, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        export_jsonl(store, tmp_path / "absent" / "copy", reader="desk", reason="case")
    assert [e.event_type for e in store.events()] == ["evidence.export_requested"]


def test_single(store: MemoryStore, tmp_path: Path) -> None:
    from causeway.evidence import read_anchor, write_anchor

    held, path = anchor(store, SIGNER), tmp_path / "note"
    write_anchor(held, path)
    assert read_anchor(path) == held


def test_sync(store: MemoryStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.evidence import write_anchor

    held, path = anchor(store, SIGNER), tmp_path / "note"

    def fail(fd: int) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr("os.fsync", fail)
        with pytest.raises(OSError, match="disk full"):
            write_anchor(held, path)
    assert not path.exists()
    write_anchor(held, path)
    with pytest.raises(FileExistsError):
        write_anchor(held, path)


def test_naive(store: MemoryStore, tmp_path: Path) -> None:
    from causeway.canonical import CanonicalEncodingError, canonical_json

    path = tmp_path / "copy"
    fill(store, 1)
    export_jsonl(store, path)
    head, event = path.read_text().splitlines()
    body = json.loads(event)
    body["event"]["recorded_at"] = body["event"]["recorded_at"].rstrip("Z")
    path.write_text(f"{head}\n{canonical_json(body)}\n")
    try:
        with pytest.raises(EvidenceChainBroken):
            verify_jsonl(path)
    except CanonicalEncodingError:
        pytest.fail("a missing time zone escaped the evidence reader")


@pytest.mark.parametrize("n", [0, 1])
def test_boolean_count(store: MemoryStore, tmp_path: Path, n: int) -> None:
    from causeway.canonical import canonical_json

    path = tmp_path / "copy"
    fill(store, n)
    export_jsonl(store, path)
    assert verify_jsonl(path).sequence == n
    first, records = path.read_text().split("\n", 1)
    head = json.loads(first)
    head["events"] = bool(n)
    path.write_text(f"{canonical_json(head)}\n{records}")
    with pytest.raises(EvidenceChainBroken):
        verify_jsonl(path)


def test_disclosure_without_answer(store: MemoryStore) -> None:
    item = payment()
    store.create_action(item, asked(item))
    store.append(about(events.DISCLOSURE_RECORDED, item, payload={}))
    (entry,) = history_for(store, SUBJECT)
    assert entry.kind == "may_have_been_disclosed"


def test_interrupted(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    import causeway

    target = tmp_path / "anchor"
    script = """
import os, sys
from causeway.authority import HmacSigner
from causeway.evidence import anchor, write_anchor
from causeway.stores import MemoryStore
with MemoryStore() as store:
    held = anchor(store, HmacSigner())
    os.fsync = lambda fd: os._exit(32)
    write_anchor(held, sys.argv[1])
"""
    source = str(Path(causeway.__file__).parents[1])
    proc = subprocess.run([sys.executable, "-B", "-c", script, str(target)], check=False,
                          cwd=tmp_path, env=os.environ | {"PYTHONPATH": source}, timeout=20)
    assert proc.returncode == 32
    assert not target.exists()
