"""Disposal, default retention and legal holds.

Each test plants a canary in every place content is kept and then looks for it in the
whole database, so a place nobody thought of would show.
"""

from __future__ import annotations

import sqlite3
import stat
import subprocess
from collections.abc import Iterator
from dataclasses import fields, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from causeway.contracts.action import ActionIntent
from causeway.contracts.human import EvidencePacket
from causeway.contracts.store import SETTLED, ActionRecord, ActionStatus
from causeway.errors import ContractViolation, DigestMismatch, EvidenceChainBroken, LimitReached
from causeway.evidence import events
from causeway.stores import MemoryStore, SqliteStore
from store_helpers import (
    EMERGENCY,
    NOW,
    PERSON,
    SIGNER,
    approval_for,
    begin,
    check,
    draft,
    reader,
    receipt_for,
    record,
    vote_event,
    vote_on,
)

AnyStore = MemoryStore | SqliteStore
CANARY = "canary-5521"
LATER = NOW + timedelta(days=400)
REF = events.subject_ref(SIGNER, tenant="northwind", subject=CANARY)
LIVE = [s for s in ActionStatus if s not in SETTLED]


class Clock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path, clock: Clock) -> Iterator[AnyStore]:
    made: AnyStore = (
        MemoryStore(clock=clock)
        if request.param == "memory"
        else SqliteStore(tmp_path / "s.db", clock=clock)
    )
    with made:
        made.use_default_retention("std")
        yield made


def dump(store: AnyStore) -> str:
    with store._reading() as db:
        return "\n".join(db.iterdump())


def dispose(store: AnyStore, kind: str = "std", before: datetime = LATER) -> int:
    return store.dispose(before=before, retention_class=kind, authority="schedule-3")


def full(run_id: str = "run-1", **changes: Any) -> ActionRecord:
    """An action with the canary everywhere it fits."""
    changes.setdefault("break_glass", replace(EMERGENCY, reason=CANARY))
    item = record(
        run_id,
        **{
            "arguments": {"note": CANARY, "amount": Decimal("5521.77")},
            "amount": Decimal("5521.77"),
            "subject": CANARY,
            "resource": CANARY,
            "destination": CANARY,
            "salt": f"salt-{CANARY}",
            "requested_fields": frozenset({CANARY}),
            "labels": frozenset({CANARY}),
            **changes,
        },
    )
    body = replace(
        item.delegation.body,
        subject=CANARY,
        labels=frozenset({CANARY}),
        principal=replace(PERSON, roles=frozenset({CANARY}), session_id=CANARY),
    )
    return replace(item, delegation=replace(item.delegation, body=body), agent_note=CANARY)


def live_to(store: AnyStore, status: ActionStatus, item: ActionRecord, **last: Any) -> None:
    """Take ``item``, already created, to ``status`` by legal moves."""
    path = {
        ActionStatus.PROPOSED: [],
        ActionStatus.WAITING: [ActionStatus.WAITING],
        ActionStatus.STARTED: [ActionStatus.STARTED],
        ActionStatus.DENIED: [ActionStatus.DENIED],
        ActionStatus.STALE: [ActionStatus.WAITING, ActionStatus.STALE],
    }.get(status, [ActionStatus.STARTED, status])
    now = ActionStatus.PROPOSED
    for step in path:
        changes = last if step is status else {}
        if step is ActionStatus.STARTED:
            begin(store, item, **changes)
        else:
            store.move_action(item.intent.action_id, expected=now, to=step, **changes)
        now = step


def add(
    store: AnyStore, status: ActionStatus, item: ActionRecord | None = None, **last: Any
) -> ActionRecord:
    item = item or full()
    store.create_action(
        item,
        [
            draft(
                events.ACTION_PROPOSED,
                item.intent.run_id,
                action_id=item.intent.action_id,
                subject_ref=REF,
                protected={"arguments": item.intent.arguments},
            )
        ],
    )
    live_to(store, status, item, **last)
    return item


def test_nothing_about_the_person_is_left(store: AnyStore) -> None:
    item = full(idempotency_key="k")
    store.create_action(
        item,
        [
            draft(
                events.ACTION_PROPOSED,
                action_id=item.intent.action_id,
                subject_ref=REF,
                protected={"arguments": item.intent.arguments},
            )
        ],
    )
    packet = EvidencePacket(
        title="Pay",
        capability="pay@1.0.0",
        risk_tier=approval_for(item).packet.risk_tier,
        arguments=dict(item.intent.arguments),
        purpose="refund",
        requested_by="p.moreau",
        policy_rationale=CANARY,
        resource=CANARY,
        subject=CANARY,
        destination=CANARY,
        amount_display="5521.77",
        facts=(CANARY,),
        signals=(CANARY,),
        rollback=CANARY,
        releases=(CANARY,),
        preview={"letter": CANARY},
        agent_note=CANARY,
    )
    approval = approval_for(
        item, packet=packet, packet_digest=packet.digest, excluded=frozenset({CANARY})
    )
    store.save_approval(approval)
    store.move_action(
        item.intent.action_id,
        expected=ActionStatus.PROPOSED,
        to=ActionStatus.WAITING,
        approval_id=approval.approval_id,
    )
    store.add_vote(vote_on(approval, rationale=CANARY), vote_event(approval))
    begin(
        store,
        item,
        expected=ActionStatus.WAITING,
        approval_id=approval.approval_id,
        signals={CANARY: 0.5},
        obligations=frozenset({CANARY}),
    )
    store.move_action(
        item.intent.action_id,
        expected=ActionStatus.STARTED,
        to=ActionStatus.SUCCEEDED,
        reason_code=CANARY,
        receipt=replace(
            receipt_for(item), output={"x": CANARY}, external_ref=CANARY, notes=(CANARY,)
        ),
    )
    store.save_run("run-1", {"status": "completed", "state": CANARY})
    intent, effect = item.intent, item.intent.effect_digest
    assert CANARY in dump(store) and "5521.77" in dump(store)

    assert dispose(store) == 4  # the action, two details and the run

    left = dump(store)
    assert CANARY not in left and "5521.77" not in left
    assert effect not in left
    store.verify()
    back = store.action(intent.action_id)
    assert back.redacted and back.status is ActionStatus.SUCCEEDED
    assert back.action_digest == intent.digest
    assert back.intent.salt == ""
    assert (back.created_at, back.updated_at) == (NOW, NOW)
    assert (back.intent.capability, back.intent.principal_id) == ("pay", "p.moreau")
    assert back.receipt is not None and back.receipt.output == {}
    body = back.delegation
    assert not SIGNER.verify("delegation", body.body, body.signature, body.key_id)
    assert store.load_run("run-1") == {"status": "completed"}
    disposal = store.events()[-1]
    assert disposal.payload["action_ids"] == [intent.action_id]
    assert disposal.payload["run_ids"] == ["run-1"]

    # The vote still proves who approved which action.
    kept, (vote,), spent = store.approval(approval.approval_id)
    assert spent and kept.packet_digest == approval.packet_digest
    assert vote.approver_id == "s.okafor" and vote.rationale == ""
    assert SIGNER.verify("vote", vote.signed_body(), vote.signature, vote.key_id)
    assert not SIGNER.verify(
        "vote", replace(vote, approver_id="x").signed_body(), vote.signature, vote.key_id
    )

    # The key still answers, and still blocks a second effect.
    found = store.action_by_key(
        tenant="northwind", capability="pay", principal_id="p.moreau", key="k"
    )
    assert found is not None and found.redacted
    with pytest.raises(ContractViolation):
        store.create_action(full(idempotency_key="k"), [])
    assert dispose(store) == 0


def test_a_new_intent_field_must_be_considered_here() -> None:
    """Disposal builds the blank by hand. A new field stops this test, not a release."""
    assert {f.name for f in fields(ActionIntent)} == {
        *("action_id", "run_id", "tenant", "capability", "capability_version", "arguments"),
        *("purpose", "principal_id", "salt", "resource", "subject", "destination", "amount"),
        *("currency", "requested_fields", "labels", "idempotency_key"),
    }


@pytest.mark.parametrize("status", sorted(SETTLED))
def test_every_settled_action_is_disposed_of(store: AnyStore, status: ActionStatus) -> None:
    item = add(store, status)
    assert dispose(store) == 2
    assert CANARY not in dump(store)
    assert store.action(item.intent.action_id).status is status
    store.verify()


@pytest.mark.parametrize("status", LIVE)
def test_an_open_action_is_never_touched(store: AnyStore, status: ActionStatus) -> None:
    add(store, status)
    store.save_run("run-1", {"status": "completed", "x": 1})
    before = dump(store)
    assert dispose(store) == 0
    assert dump(store) == before


def test_the_period_runs_from_settlement(store: AnyStore, clock: Clock) -> None:
    """A proposal older than the cutoff stays while its action is younger."""
    item = add(store, ActionStatus.STARTED)
    clock.now = NOW + timedelta(days=10)
    live_to_end = {"expected": ActionStatus.STARTED, "to": ActionStatus.SUCCEEDED}
    store.move_action(item.intent.action_id, **live_to_end)
    assert dispose(store, before=NOW + timedelta(days=10)) == 0
    assert dispose(store, before=NOW + timedelta(days=11)) == 2


def test_a_rule_class_governs_all_of_the_actions_evidence(store: AnyStore) -> None:
    """The proposal was stamped with the default before any rule was known."""
    item = add(store, ActionStatus.SUCCEEDED, retention_class="7y")
    assert store.events()[0].retention_class == "std"
    assert dispose(store, "std") == 0
    assert store.action(item.intent.action_id).retention_class == "7y"
    assert dispose(store, "7y") == 2


def test_a_class_given_at_the_start_survives_a_crash_and_reconciliation(store: AnyStore) -> None:
    item = add(store, ActionStatus.STARTED, retention_class="7y")
    move = store.move_action
    move(item.intent.action_id, expected=ActionStatus.STARTED, to=ActionStatus.UNKNOWN)
    settled = move(
        item.intent.action_id,
        expected=ActionStatus.UNKNOWN,
        to=ActionStatus.SUCCEEDED,
        retention_class=None,
    )
    assert settled.retention_class == "7y"


def test_the_default_is_stamped_on_every_event_without_a_class(tmp_path: Path) -> None:
    with SqliteStore(tmp_path / "s.db") as store:
        assert store.append(draft(events.RUN_STARTED)).retention_class is None
        store.use_default_retention("std")
        with SqliteStore(tmp_path / "s.db") as other:  # another process would see it too
            assert other.append(draft(events.RUN_STARTED)).retention_class == "std"
        store.set_switch("all", off=True, by="ops", reason="x")
        store.set_hold(run_id="r", hold_id="h", active=True, authority="counsel")
        assert {e.retention_class for e in store.events()[1:]} == {"std"}
        kept = store.append(draft(events.RUN_STARTED, retention_class="7y"))
        assert kept.retention_class == "7y"
        for bad in ("", "two words"):
            with pytest.raises(ContractViolation):
                store.use_default_retention(bad)
        store.verify()


def test_a_denial_before_an_action_exists_follows_its_own_class(store: AnyStore) -> None:
    store.append(draft(events.POLICY_DENIED, action_id="act-x", protected={"d": CANARY}))
    assert dispose(store) == 1
    assert CANARY not in dump(store)


# -- holds --------------------------------------------------------------------


@pytest.mark.parametrize("scope", [{"run_id": "run-1"}, {"subject_ref": REF}])
def test_a_hold_stops_everything_about_the_run(store: AnyStore, scope: dict[str, str]) -> None:
    add(store, ActionStatus.SUCCEEDED)
    store.append(draft(events.MODEL_CALLED, protected={"prompt": CANARY}))  # names nobody
    store.save_run("run-1", {"status": "completed", "x": CANARY})
    store.set_hold(hold_id="h", active=True, authority="counsel", **scope)
    before = dump(store)
    assert dispose(store) == 0
    assert dump(store) == before
    store.set_hold(hold_id="h", active=False, authority="counsel", **scope)
    assert dispose(store) == 4
    assert CANARY not in dump(store)
    store.verify()


def test_a_hold_on_a_person_covers_runs_that_start_later_and_no_one_else(
    store: AnyStore,
) -> None:
    store.set_hold(subject_ref=REF, hold_id="h", active=True, authority="counsel")
    mine = add(store, ActionStatus.SUCCEEDED, full("run-later"))
    other = record("run-other")
    store.create_action(other, [])
    live_to(store, ActionStatus.SUCCEEDED, other)
    # The platform's events are not one run: holding one must not hold them all.
    about_me, about_nobody = (
        draft(events.MODEL_CALLED, events.PLATFORM, protected={"x": 1}, subject_ref=ref)
        for ref in (REF, None)
    )
    held = store.append(about_me).protected_ref
    free = store.append(about_nobody).protected_ref
    dispose(store)
    assert not store.action(mine.intent.action_id).redacted
    assert store.action(other.intent.action_id).redacted
    assert held is not None and free is not None
    assert store.protected(held, reader=reader(), reason="t") == {"x": 1}
    with pytest.raises(ContractViolation, match="disposed"):
        store.protected(free, reader=reader(), reason="t")


def test_a_hold_that_would_hold_nothing_is_refused(store: AnyStore) -> None:
    before = dump(store)
    wrong: list[dict[str, Any]] = [
        {},
        {"run_id": "r", "subject_ref": REF},
        {"subject_ref": CANARY},
        {"run_id": "r", "active": False},
        {"subject_ref": REF, "active": False},
    ]
    for case in wrong:
        with pytest.raises(ContractViolation):
            store.set_hold(**{"hold_id": "h", "active": True, "authority": "c", **case})
    assert dump(store) == before


# -- what disposal must not make possible -------------------------------------


def lasting(item: Any) -> Any:
    """The same action under an envelope that a test about months does not outlive."""
    body = replace(item.delegation.body, expires_at=NOW + timedelta(days=400))
    return replace(item, delegation=replace(item.delegation, body=body))


def test_disposal_cannot_create_headroom(store: AnyStore, clock: Clock) -> None:
    def pay(amount: int) -> None:
        item = lasting(record(amount=Decimal(amount)))
        store.create_action(item, [])
        limit = check(item, window=timedelta(days=30), max_amount=Decimal(100))
        begin(store, item, limits=[limit], now=clock.now)
        store.move_action(
            item.intent.action_id, expected=ActionStatus.STARTED, to=ActionStatus.SUCCEEDED
        )

    pay(90)
    clock.now = NOW + timedelta(days=20)
    with pytest.raises(ContractViolation, match="window"):
        dispose(store, before=NOW + timedelta(days=1))
    with pytest.raises(LimitReached):
        pay(20)
    clock.now = NOW + timedelta(days=31)
    assert dispose(store, before=NOW + timedelta(days=1)) == 1
    pay(90)


def test_an_emergency_nobody_reviewed_is_kept(store: AnyStore) -> None:
    item = add(store, ActionStatus.SUCCEEDED)
    review = approval_for(item, after_the_fact=True)
    store.save_approval(review)
    assert dispose(store) == 0
    store.add_vote(vote_on(review), vote_event(review))
    assert dispose(store) == 3


def test_a_disposed_item_can_no_longer_be_decided(store: AnyStore) -> None:
    item = add(store, ActionStatus.PROPOSED)
    approval = approval_for(item)
    store.save_approval(approval)
    assert store.approvals() == (approval,)
    store.move_action(
        item.intent.action_id, expected=ActionStatus.PROPOSED, to=ActionStatus.DENIED
    )
    dispose(store)
    assert store.approvals() == store.approvals(queue="payments") == ()
    before = dump(store)
    with pytest.raises(ContractViolation):
        store.add_vote(vote_on(approval), vote_event(approval))
    with pytest.raises((ContractViolation, DigestMismatch)):
        store.save_approval(approval_for(item))
    assert dump(store) == before


def test_blanking_an_action_by_hand_is_detected(store: AnyStore) -> None:
    add(store, ActionStatus.SUCCEEDED)
    with store._transaction() as db:
        db.execute("UPDATE actions SET redacted = 1")
    with pytest.raises(EvidenceChainBroken, match="without a disposal"):
        store.verify()


def test_a_failed_disposal_removes_nothing(
    store: AnyStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(store, ActionStatus.SUCCEEDED)
    before = dump(store)
    monkeypatch.setattr(events, "MAX_OPEN_STRING", 1)
    with pytest.raises(ContractViolation):
        dispose(store)
    monkeypatch.undo()
    assert dump(store) == before


def test_a_run_id_with_a_space_can_be_disposed_of(store: AnyStore) -> None:
    """An app may use the ids of its case system. One of them stopped every later disposal."""
    store.save_run("case 42", {"status": "completed", "x": 1})
    dispose(store)
    assert store.load_run("case 42") == {"status": "completed"}  # only that it ended
    store.verify()


def test_a_run_waits_for_its_last_action(store: AnyStore) -> None:
    add(store, ActionStatus.SUCCEEDED)
    waiting = add(store, ActionStatus.WAITING)
    store.save_run("run-1", {"status": "completed", "x": 1})
    store.save_run("run-idle", {"status": "completed", "x": 1})  # never acted
    dispose(store)
    assert store.load_run("run-1") is not None
    assert store.load_run("run-idle") == {"status": "completed"}
    store.move_action(
        waiting.intent.action_id,
        expected=ActionStatus.WAITING,
        to=ActionStatus.DENIED,
        retention_class="7y",
    )
    dispose(store, "7y")
    assert store.load_run("run-1") == {"status": "completed"}


def test_a_vote_cannot_carry_text_that_was_not_signed(store: AnyStore) -> None:
    vote = vote_on(approval_for(record()), rationale="fine")
    gone = replace(
        vote,
        rationale="",
        rationale_salt="",
        rationale_digest=vote.signed_body()["rationale_digest"],
    )
    assert SIGNER.verify("vote", gone.signed_body(), gone.signature, gone.key_id)
    for lie in (
        {"rationale": "not fine"},
        {"rationale_digest": ""},
        {"rationale_salt": "s", "rationale": "not fine"},
    ):
        with pytest.raises(ContractViolation):
            replace(gone, **lie)
    changed = replace(vote, rationale="not fine")
    assert not SIGNER.verify("vote", changed.signed_body(), vote.signature, vote.key_id)


def test_the_text_is_gone_from_the_files_too(tmp_path: Path) -> None:
    with SqliteStore(tmp_path / "s.db") as store:
        store.use_default_retention("std")
        add(store, ActionStatus.SUCCEEDED)
        assert any(CANARY.encode() in f.read_bytes() for f in tmp_path.iterdir())
        dispose(store, before=NOW + timedelta(days=36500))
        assert not any(CANARY.encode() in f.read_bytes() for f in tmp_path.iterdir())


@pytest.mark.parametrize("status", ["running", "waiting", "blocked"])
def test_a_run_that_can_go_on_keeps_its_state(store: AnyStore, status: str) -> None:
    state = {"status": status, "data": {"case": CANARY}}
    store.save_run("run-1", state)
    dispose(store)
    assert store.load_run("run-1") == state
    store.save_run("run-1", {**state, "status": "cancelled"})
    assert dispose(store) == 1
    assert store.load_run("run-1") == {"status": "cancelled"}  # and nobody starts it again
    assert dispose(store) == 0


# -- the shortest time of a class ------------------------------------------------


def test_a_class_is_kept_for_its_shortest_time(store: AnyStore, clock: Clock) -> None:
    store.use_default_retention("std", days={"std": 30, "open": None})
    store.append(draft("app.note"))
    clock.now = NOW + timedelta(days=30, hours=1)
    with pytest.raises(ContractViolation, match="kept for 30 days"):
        dispose(store, before=clock.now - timedelta(days=29))
    for kind in ("open", "stdd"):
        with pytest.raises(ContractViolation, match="nobody has said"):
            dispose(store, kind, before=NOW)
    # Another application on this store, with classes of its own, takes nothing away.
    store.use_default_retention("other", days={"other": 1})
    with pytest.raises(ContractViolation, match="kept for 30 days"):
        dispose(store, before=clock.now)
    dispose(store, before=clock.now - timedelta(days=30))


# -- what is left in the files -----------------------------------------------------


def _copies(path: Path) -> int:
    # In another process: opening the file in this one would drop SQLite's locks.
    found = subprocess.run(["grep", "-aoc", CANARY, str(path)], capture_output=True, text=True)
    return int(found.stdout or 0)


def test_text_that_a_reader_kept_in_the_file_goes_with_the_next_write(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("causeway.stores.sqlite.LOCK_TIMEOUT_SECONDS", 0.2)
    path = tmp_path / "s.db"
    with SqliteStore(path, clock=clock) as first:
        first.use_default_retention("std")
        first.append(replace(draft("app.note"), protected={"text": CANARY}))
    with SqliteStore(path, clock=clock) as store:
        reader = sqlite3.connect(path, isolation_level=None)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM events").fetchone()
        with pytest.warns(RuntimeWarning, match="still in the file"):
            assert dispose(store) == 1
        assert _copies(path)
        store.append(draft("app.note"))  # not stopped by the reader
        assert _copies(path)
        reader.execute("COMMIT")
        store.append(draft("app.note"))
        assert not _copies(path)
        assert not _copies(Path(f"{path}-wal"))
        reader.close()


def test_the_next_write_of_another_process_finishes_what_a_disposal_job_left(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job that disposes is warned and exits. The worker that stays has to finish it."""
    monkeypatch.setattr("causeway.stores.sqlite.LOCK_TIMEOUT_SECONDS", 0.2)
    path = tmp_path / "s.db"
    log = Path(f"{path}-wal")
    with SqliteStore(path, clock=clock) as worker:
        worker.use_default_retention("std")
        worker.append(replace(draft("app.note"), protected={"text": CANARY}))
        worker.append(draft("app.note"))
        reader = sqlite3.connect(path, isolation_level=None)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM events").fetchone()
        with SqliteStore(path, clock=clock) as job, pytest.warns(RuntimeWarning, match="still in"):
            assert dispose(job) == 1
        reader.execute("COMMIT")
        reader.close()
        assert _copies(path) + _copies(log)
        worker.append(draft("app.note"))
        assert not _copies(path) + _copies(log)
        # Done once. Later writes do not pay for it again.
        monkeypatch.setattr(SqliteStore, "_fold_log", lambda *_: pytest.fail("folded again"))
        worker.append(draft("app.note"))


def test_a_log_that_came_with_a_copy_is_made_private(tmp_path: Path, clock: Clock) -> None:
    with SqliteStore(tmp_path / "live.db", clock=clock) as live:
        live.append(draft("app.note"))
        for end in ("", "-wal", "-shm"):
            copy = tmp_path / f"copy.db{end}"
            subprocess.run(["cp", str(tmp_path / f"live.db{end}"), str(copy)], check=True)
            copy.chmod(0o644)
    with SqliteStore(tmp_path / "copy.db", clock=clock) as store:
        store.append(draft("app.note"))
        modes = {stat.S_IMODE(part.stat().st_mode) for part in tmp_path.glob("copy.db*")}
        assert modes == {0o600}
