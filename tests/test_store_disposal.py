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

from causeway.contracts.action import ActionIntent, ResultClass
from causeway.contracts.human import EvidencePacket
from causeway.contracts.store import SETTLED, ActionRecord, ActionStatus
from causeway.errors import (
    ContractViolation,
    DigestMismatch,
    EvidenceChainBroken,
    LimitReached,
    PolicyDenied,
)
from causeway.evidence import events
from causeway.stores import MemoryStore, SqliteStore
from store_helpers import (
    EMERGENCY,
    NOW,
    PERSON,
    SIGNER,
    approval_for,
    asked,
    begin,
    check,
    draft,
    move,
    reader,
    receipt_for,
    record,
    review,
    vote_event,
    vote_on,
)
from store_helpers import checkpoint as run_checkpoint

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
        made.use_default_retention("std", days={"std": 1, "7y": 1})
        yield made


def dump(store: AnyStore) -> str:
    with store._reading() as db:
        return "\n".join(db.iterdump())


def dispose(store: AnyStore, kind: str = "std", before: datetime = LATER) -> int:
    return store.dispose(before=before, retention_class=kind, authority="schedule-3")


def test_future_cutoff(store: AnyStore, clock: Clock) -> None:
    store.append(draft("app.note", protected={"text": CANARY}))
    with pytest.raises(ContractViolation, match="kept for 1 days"):
        dispose(store)
    assert clock.now == NOW and CANARY in dump(store)
    clock.now = LATER + timedelta(days=1)
    assert dispose(store) == 1
    assert store.events()[-1].recorded_at == clock.now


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
            "build": CANARY,
            "non_party_arguments": frozenset({CANARY}),
            "party_arguments": frozenset({CANARY}),
            "destination_argument": CANARY,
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
    kinds = {
        ActionStatus.SUCCEEDED: events.ACTION_SUCCEEDED,
        ActionStatus.DENIED: events.POLICY_DENIED,
        ActionStatus.STALE: events.ACTION_STALE,
        ActionStatus.UNKNOWN: events.ACTION_UNKNOWN,
        ActionStatus.UNVERIFIED: events.ACTION_UNVERIFIED,
        ActionStatus.WAITING: events.APPROVAL_REQUESTED,
        ActionStatus.NOT_EXECUTED: events.ACTION_NOT_EXECUTED,
    }
    for step in path:
        changes = last if step is status else {}
        if step is ActionStatus.STARTED:
            begin(store, item, **changes)
        else:
            question = approval_for(item) if step is ActionStatus.WAITING else None
            move(store, item, kinds[step], approval=question, **changes)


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


def test_nothing_about_the_person_is_left(store: AnyStore, clock: Clock) -> None:
    from causeway.contracts.risk import Touches

    base = full(idempotency_key="k")
    item = replace(base, touches=frozenset({Touches.MESSAGE}), undo_tags=frozenset({"first"}),
                   intent=replace(base.intent, arguments={**base.intent.arguments, CANARY: ["a"]}))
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
    move(store, item, "human.approval_requested", approval=approval)
    store.add_vote(vote_on(approval, rationale=CANARY), vote_event(approval))
    item = begin(
        store,
        item,
        revision=1,
        approval_id=approval.approval_id,
        signals={CANARY: 0.5},
        obligations=frozenset({CANARY}),
    )
    move(
        store,
        item,
        "tool.action_succeeded",
        reason_code=CANARY,
        receipt=replace(
            receipt_for(item), output={}, external_ref=CANARY, notes=(CANARY,),
        ),
    )
    run_checkpoint(store, "run-1", {"state": CANARY}, "run.finished")
    intent, effect = item.intent, item.intent.effect_digest
    assert CANARY in dump(store) and "5521.77" in dump(store)

    clock.now = LATER + timedelta(days=1)
    assert dispose(store) == 4  # the action, two details and the run

    left = dump(store)
    assert CANARY not in left and "5521.77" not in left
    assert effect not in left
    store.verify()
    back = store.action(intent.action_id)
    assert back.redacted and back.status is ActionStatus.SUCCEEDED
    assert back.action_digest == intent.digest
    assert back.intent.salt == "" and back.intent.party is None
    assert (back.created_at, back.updated_at) == (NOW, NOW)
    assert (back.intent.capability, back.intent.principal_id) == ("pay", "p.moreau")
    assert back.receipt is not None and back.receipt.output == {}
    body = back.delegation
    assert not SIGNER.verify("delegation", body.body, body.signature, body.key_id)
    assert store.load_run("run-1") == {"status": "completed"}
    disposal, = (e for e in store.events() if e.event_type == events.PROTECTED_DISPOSED)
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
        again = full("run-retry", idempotency_key="k")
        store.create_action(again, asked(again))
    assert dispose(store) == 0


def test_a_new_intent_field_must_be_considered_here() -> None:
    """Disposal builds the blank by hand. A new field stops this test, not a release."""
    assert {f.name for f in fields(ActionIntent)} == {
        *("action_id", "run_id", "tenant", "capability", "capability_version", "arguments"),
        *("purpose", "principal_id", "salt", "resource", "subject", "destination", "amount"),
        *("currency", "requested_fields", "labels", "idempotency_key"),
        "build", "non_party_arguments", "party",
        "party_arguments", "destination_argument",
    }


@pytest.mark.parametrize("status", sorted(SETTLED))
def test_every_settled_action_is_disposed_of(
    store: AnyStore, clock: Clock, status: ActionStatus,
) -> None:
    item = add(store, status)
    clock.now = LATER + timedelta(days=1)
    assert dispose(store) == 2
    assert CANARY not in dump(store)
    assert store.action(item.intent.action_id).status is status
    store.verify()


@pytest.mark.parametrize("status", LIVE)
def test_an_open_action_is_never_touched(
    store: AnyStore, clock: Clock, status: ActionStatus,
) -> None:
    add(store, status)
    with pytest.raises(PolicyDenied, match="work still open"):
        run_checkpoint(store, "run-1", {"x": 1}, "run.finished")
    run_checkpoint(store, "run-1", {"x": 1}, "run.cancel")
    before = dump(store)
    clock.now = LATER + timedelta(days=1)
    assert dispose(store) == 0
    assert dump(store) == before


def test_the_period_runs_from_settlement(store: AnyStore, clock: Clock) -> None:
    """A proposal older than the cutoff stays while its action is younger."""
    item = add(store, ActionStatus.STARTED)
    clock.now = NOW + timedelta(days=10)
    move(store, item, "tool.action_succeeded")
    clock.now += timedelta(days=2)
    assert dispose(store, before=NOW + timedelta(days=10)) == 0
    assert dispose(store, before=NOW + timedelta(days=11)) == 2


def test_a_rule_class_governs_all_of_the_actions_evidence(store: AnyStore, clock: Clock) -> None:
    """The proposal was stamped with the default before any rule was known."""
    item = add(store, ActionStatus.SUCCEEDED, retention_class="7y")
    assert store.events()[0].retention_class == "std"
    clock.now = LATER + timedelta(days=1)
    assert dispose(store, "std") == 0
    assert store.action(item.intent.action_id).retention_class == "7y"
    assert dispose(store, "7y") == 2


def test_a_class_given_at_the_start_survives_a_crash_and_reconciliation(store: AnyStore) -> None:
    item = add(store, ActionStatus.STARTED, retention_class="7y")
    move(store, item, "tool.action_unknown")
    settled = move(
        store, item, "tool.action_reconciled",
        payload={"landed": True, "verified": True}, retention_class=None
    )
    assert settled.retention_class == "7y"


def test_the_default_is_stamped_on_every_event_without_a_class(tmp_path: Path) -> None:
    with SqliteStore(tmp_path / "s.db") as store:
        assert store.append(draft(events.RUN_STARTED)).retention_class is None
        store.use_default_retention("std")
        with SqliteStore(tmp_path / "s.db") as other:  # another process would see it too
            assert other.append(draft(events.RUN_STARTED)).retention_class == "std"
        store.set_switch("all", off=True, by="ops", reason="x")
        store.set_hold(run_id="run-1", hold_id="h", active=True, authority="counsel")
        assert {e.retention_class for e in store.events()[1:]} == {"std"}
        kept = store.append(draft(events.RUN_STARTED, retention_class="7y"))
        assert kept.retention_class == "7y"
        for bad in ("", "two words"):
            with pytest.raises(ContractViolation):
                store.use_default_retention(bad)
        store.verify()


def test_a_denial_before_an_action_exists_follows_its_own_class(
    store: AnyStore, clock: Clock,
) -> None:
    store.append(draft(events.POLICY_DENIED, action_id="act-x", protected={"d": CANARY}))
    clock.now = LATER + timedelta(days=1)
    assert dispose(store) == 1
    assert CANARY not in dump(store)


# -- holds --------------------------------------------------------------------


@pytest.mark.parametrize("scope", [{"run_id": "run-1"}, {"subject_ref": REF}])
def test_a_hold_stops_everything_about_the_run(
    store: AnyStore, clock: Clock, scope: dict[str, str],
) -> None:
    add(store, ActionStatus.SUCCEEDED)
    store.append(draft(events.MODEL_CALLED, protected={"prompt": CANARY}))  # names nobody
    run_checkpoint(store, "run-1", {"x": CANARY}, "run.finished")
    store.set_hold(hold_id="h", active=True, authority="counsel", **scope)
    before = dump(store)
    clock.now = LATER + timedelta(days=1)
    assert dispose(store) == 0
    assert dump(store) == before
    store.set_hold(hold_id="h", active=False, authority="counsel", **scope)
    assert dispose(store) == 4
    assert CANARY not in dump(store)
    store.verify()


def test_a_hold_on_a_person_covers_runs_that_start_later_and_no_one_else(
    store: AnyStore, clock: Clock,
) -> None:
    store.set_hold(subject_ref=REF, hold_id="h", active=True, authority="counsel")
    mine = add(store, ActionStatus.SUCCEEDED, full("run-later"))
    other = record("run-other")
    store.create_action(other, asked(other))
    live_to(store, ActionStatus.SUCCEEDED, other)
    # The platform's events are not one run: holding one must not hold them all.
    about_me, about_nobody = (
        draft(events.MODEL_CALLED, events.PLATFORM, protected={"x": 1}, subject_ref=ref)
        for ref in (REF, None)
    )
    held = store.append(about_me).protected_ref
    free = store.append(about_nobody).protected_ref
    clock.now = LATER + timedelta(days=1)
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
        store.create_action(item, asked(item))
        limit = check(item, window=timedelta(days=30), max_amount=Decimal(100))
        begin(store, item, limits=[limit], now=clock.now)
        move(store, item, "tool.action_succeeded")

    pay(90)
    clock.now = NOW + timedelta(days=20)
    with pytest.raises(ContractViolation, match="window"):
        dispose(store, before=NOW + timedelta(days=1))
    with pytest.raises(LimitReached):
        pay(20)
    clock.now = NOW + timedelta(days=31)
    assert dispose(store, before=NOW + timedelta(days=1)) == 1
    pay(90)


def test_an_emergency_nobody_reviewed_is_kept(store: AnyStore, clock: Clock) -> None:
    from functools import partial

    from causeway.human.decisions import reviewed

    item = add(store, ActionStatus.SUCCEEDED)
    check = (item.delegation.body.audience, partial(reviewed, SIGNER))
    store.use_default_retention("std", reviewed=check)
    later = approval_for(item, after_the_fact=True)
    review(store, later)
    clock.now = LATER + timedelta(days=1)
    assert dispose(store) == 0
    store.add_vote(vote_on(later), vote_event(later))
    clock.now += timedelta(days=2)  # The vote has its own retention period.
    assert dispose(store, before=clock.now - timedelta(days=1)) == 3


def test_a_disposed_item_can_no_longer_be_decided(store: AnyStore, clock: Clock) -> None:
    item = add(store, ActionStatus.PROPOSED)
    approval = approval_for(item)
    move(store, item, "human.approval_requested", approval=approval)
    assert store.approvals() == (approval,)
    move(store, item, "policy.denied")
    clock.now = LATER + timedelta(days=1)
    dispose(store)
    assert store.approvals() == store.approvals(queue="payments") == ()
    before = dump(store)
    with pytest.raises(ContractViolation):
        store.add_vote(vote_on(approval), vote_event(approval))
    with pytest.raises((ContractViolation, DigestMismatch)):
        review(store, approval_for(item, after_the_fact=True))
    assert dump(store) == before


def test_blanking_an_action_by_hand_is_detected(store: AnyStore) -> None:
    add(store, ActionStatus.SUCCEEDED)
    with store._transaction() as db:
        db.execute("UPDATE actions SET redacted = 1")
    with pytest.raises(EvidenceChainBroken, match="without a disposal"):
        store.verify()


def test_a_failed_disposal_removes_nothing(
    store: AnyStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(store, ActionStatus.SUCCEEDED)
    before = dump(store)
    monkeypatch.setattr(events, "MAX_OPEN_STRING", 1)
    with pytest.raises(ContractViolation):
        clock.now = LATER + timedelta(days=1)
        dispose(store)
    monkeypatch.undo()
    assert dump(store) == before


def test_a_run_id_with_a_space_can_be_disposed_of(store: AnyStore, clock: Clock) -> None:
    """A case number with spaces belongs in the facts, outside the open event id."""
    with pytest.raises(ContractViolation, match="use an identifier"):
        run_checkpoint(store, "case 42", {"x": 1}, "run.finished")
    run_checkpoint(store, "case-42", {"case": "case 42"}, "run.finished")
    clock.now = LATER + timedelta(days=1)
    dispose(store)
    assert store.load_run("case-42") == {"status": "completed"}  # only that it ended
    store.verify()


def test_a_run_waits_for_its_last_action(store: AnyStore, clock: Clock) -> None:
    add(store, ActionStatus.SUCCEEDED)
    waiting = add(store, ActionStatus.WAITING)
    with pytest.raises(PolicyDenied, match="work still open"):
        run_checkpoint(store, "run-1", {"x": 1}, "run.finished")
    run_checkpoint(store, "run-1", {"x": 1}, "run.cancel")
    run_checkpoint(store, "run-idle", {"x": 1}, "run.finished")  # never acted
    clock.now = LATER + timedelta(days=1)
    dispose(store)
    assert store.load_run("run-1") is not None
    assert store.load_run("run-idle") == {"status": "completed"}
    move(store, waiting, "policy.denied", retention_class="7y")
    clock.now += timedelta(days=2)
    dispose(store, "7y", before=clock.now - timedelta(days=1))
    assert store.load_run("run-1") == {"status": "cancelled"}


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


def test_the_text_is_gone_from_the_files_too(tmp_path: Path, clock: Clock) -> None:
    with SqliteStore(tmp_path / "s.db", clock=clock) as store:
        store.use_default_retention("std", days={"std": 1})
        add(store, ActionStatus.SUCCEEDED)
        assert any(CANARY.encode() in f.read_bytes() for f in tmp_path.iterdir())
        clock.now = LATER + timedelta(days=1)
        dispose(store)
        assert not any(CANARY.encode() in f.read_bytes() for f in tmp_path.iterdir())


@pytest.mark.parametrize("status", ["running", "waiting", "blocked"])
def test_a_run_that_can_go_on_keeps_its_state(store: AnyStore, clock: Clock, status: str) -> None:
    state = {"status": status, "data": {"case": CANARY}, "workflow_id": "flow"}
    run_checkpoint(store, "run-1", {"data": state["data"], "workflow_id": "flow"}, "run.started")
    if status != "running":
        run_checkpoint(store, "run-1", {"data": state["data"], "workflow_id": "flow"},
                   "run.paused" if status == "waiting" else "run.block")
    clock.now = LATER + timedelta(days=1)
    dispose(store)
    assert store.load_run("run-1") == state
    run_checkpoint(store, "run-1", {"data": state["data"]}, "run.cancel")
    clock.now += timedelta(days=2)
    assert dispose(store, before=clock.now - timedelta(days=1)) == 1
    assert store.load_run("run-1") == {"status": "cancelled"}  # and nobody starts it again
    assert dispose(store, before=clock.now - timedelta(days=1)) == 0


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
        first.use_default_retention("std", days={"std": 1})
        first.append(replace(draft("app.note"), protected={"text": CANARY}))
    with SqliteStore(path, clock=clock) as store:
        reader = sqlite3.connect(path, isolation_level=None)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM events").fetchone()
        with pytest.warns(RuntimeWarning, match="still in the file"):
            clock.now = LATER + timedelta(days=1)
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
        worker.use_default_retention("std", days={"std": 1})
        worker.append(replace(draft("app.note"), protected={"text": CANARY}))
        worker.append(draft("app.note"))
        reader = sqlite3.connect(path, isolation_level=None)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM events").fetchone()
        with SqliteStore(path, clock=clock) as job, pytest.warns(RuntimeWarning, match="still in"):
            clock.now = LATER + timedelta(days=1)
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


def test_a_disposed_return_does_not_prove_the_whole_amount(store: AnyStore, clock: Clock) -> None:
    from causeway.contracts.store import undo_states

    tags = frozenset({"order"})
    first = replace(record(amount=Decimal(40)), compensation="return", undo_tags=tags)
    back = replace(record(capability="return", amount=Decimal(5)), undo_tags=tags,
                   return_of=first.intent.action_id)
    for payment in (first, back):
        add(store, ActionStatus.SUCCEEDED, payment, receipt=receipt_for(payment))
    assert undo_states(store.actions())[first.intent.action_id] == "part"
    run_checkpoint(store, first.intent.run_id, {}, "run.finished")
    clock.now = LATER + timedelta(days=1)
    dispose(store)
    assert all(r.redacted and not r.intent.arguments for r in store.actions())
    assert undo_states(store.actions())[first.intent.action_id] == "part"


def test_an_operator_releases_an_abandoned_checkpoint(store: AnyStore, clock: Clock) -> None:
    from causeway.contracts.human import DecisionOutcome
    from causeway.profiles import load_profile
    from guard_kit import LEAD, REFUND, Desk

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=365)
    desk = Desk(store, profile=replace(profile, retention=(schedule,)))
    run = desk.run()
    run.keep_budget()
    _, waiting = desk.waiting(arguments=REFUND, run=run)
    desk.vote(waiting.approval_id, outcome=DecisionOutcome.DENIED)
    desk.platform.end_run(run.run_id, person=LEAD, reason="The clerk left the library")
    clock.now += timedelta(days=4000)
    dispose(store, schedule.id, clock.now - timedelta(days=500))
    assert desk.store.load_run(run.run_id) == {"status": "cancelled"}


@pytest.mark.parametrize("answer", [False, None])
def test_dispose_after_a_person_confirmed_delivery(
    store: AnyStore, clock: Clock, answer: bool | None,
) -> None:
    from causeway.errors import OutcomeUnknown
    from causeway.profiles import load_profile
    from guard_kit import LEAD, REFUND, Desk, ToolLibrary

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=365)
    loans = ToolLibrary()
    desk = Desk(store, loans, profile=replace(profile, retention=(schedule,)))

    clock.now = desk.now
    name, args = "refund_deposit", REFUND
    run, pause = desk.approved(name, args, key="paid", note=CANARY)
    loans.confirms = answer
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    action = pause.action_id
    desk.platform.approvals.settle(action_id=action, person=LEAD, happened=True,
                                   reason="I checked the original record", now=desk.now)
    run.end()
    original = store.action(action)
    assert original.receipt and original.receipt.verified is answer
    assert original.status == ActionStatus.UNVERIFIED
    assert original.retention_class == schedule.id
    clock.now += timedelta(days=400)
    before = desk.now + timedelta(days=2)
    for held in (True, False):
        store.set_hold(run_id=run.run_id, hold_id="case", active=held, authority="counsel")
        dispose(store, schedule.id, before)
        if held:
            assert store.action(action) == original
            assert original.verification_pending is (answer is None)
            assert store.overview({original.status})[0].verification_pending is (answer is None)
            assert CANARY in dump(store)
        else:
            assert store.action(action).redacted
            assert not store.overview({original.status})[0].verification_pending
    blank = store.action(action)
    assert blank.status == original.status and blank.settled_by_person
    assert blank.receipt and blank.receipt.verified is answer
    assert not blank.intent.arguments and not blank.written and not blank.receipt.output
    assert blank.undo_tags == original.undo_tags and blank.subject_tag == original.subject_tag
    assert store.load_run(run.run_id) == {"status": "completed"}
    item, (vote,), spent = store.approval(pause.approval_id)
    assert spent and not item.packet.arguments and not vote.rationale_salt
    assert desk.platform.signer.verify("vote", vote.signed_body(), vote.signature, vote.key_id)
    assert CANARY not in dump(store)
    with store._reading() as db:
        assert not db.execute(
            "SELECT 1 FROM protected p JOIN events e ON e.protected_ref = p.ref"
            " WHERE e.action_id = ?", (action,),
        ).fetchone()
    with pytest.raises(OutcomeUnknown, match=r"disposed.*check the original record"):
        desk.guard.reconcile(action)
    again = desk.run().act(name, args, key="paid")
    assert again.action_id == action and again.verified is answer and not again.output
    assert loans.did(name) == 1
    store.verify()


def test_noes_outlive_the_reasons(store: AnyStore, clock: Clock) -> None:
    from causeway.profiles import load_profile
    from guard_kit import CLERK, REFUND, Desk
    from test_people import refuse_refund

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=1)
    desk = Desk(store, profile=replace(profile, retention=(schedule,)))
    clock.now = desk.now
    run = desk.run()
    refuse_refund(desk, run, "40", CANARY)
    clock.now += timedelta(days=2)
    assert dispose(store, schedule.id, desk.now + timedelta(hours=1))
    assert CANARY not in dump(store)
    desk.wait(days=2)

    later = desk.run(replace(CLERK, authenticated_at=desk.now))
    _, pause = desk.waiting(arguments=REFUND, run=later)
    facts = str(store.approval(pause.approval_id)[0].packet.facts)
    assert "1 earlier no" in facts and "disposed" in facts
    assert CANARY not in facts and "changed" not in facts


def test_a_short_schedule_keeps_the_total_without_the_details(
    store: AnyStore, clock: Clock,
) -> None:
    from causeway.contracts.limits import Limit, LimitCheck, LimitScope
    from causeway.errors import OutcomeUnknown
    from causeway.profiles import load_profile
    from guard_kit import LEAD, REFUND, Desk

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=1)
    desk = Desk(store, profile=replace(profile, retention=(schedule,)))
    clock.now = desk.now
    run, pause = desk.approved(note=CANARY)
    desk.library.confirms = False
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    desk.platform.approvals.settle(action_id=pause.action_id, person=LEAD, happened=True,
                                   reason="I checked the bank statement", now=desk.now)
    run.end()
    clock.now += timedelta(days=3)
    assert dispose(store, schedule.id, desk.now + timedelta(days=2))
    assert CANARY not in dump(store) and REFUND["member_id"] not in dump(store)
    for scope, key in ((LimitScope.RESOURCE, "m-01001"), (LimitScope.SUBJECT, "m-1001")):
        limit = Limit(scope, timedelta(days=365), max_amount=Decimal(60))
        cap = "refund_deposit" if scope == LimitScope.SUBJECT else None
        total = LimitCheck(limit, run.tenant, cap, key, Decimal(30), "EUR")
        assert store.spend([total], now=clock.now)[key] == (Decimal(40), 1)


@pytest.mark.parametrize("happened", [False, True])
def test_a_certain_outcome_stays_certain_after_disposal(
    store: AnyStore, clock: Clock, happened: bool,
) -> None:
    from causeway.errors import NotExecuted, OutcomeUnknown
    from causeway.profiles import load_profile
    from guard_kit import LEAD, Desk, raising

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=365)
    desk = Desk(store, profile=replace(profile, retention=(schedule,)))
    clock.now = desk.now
    run, pause = desk.approved()
    if happened:
        desk.library.after = raising(TimeoutError())
    else:
        desk.library.before = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    action = pause.action_id
    desk.platform.approvals.settle(action_id=action, person=LEAD, happened=happened,
                                   reason="I checked the bank statement", now=desk.now)
    if happened:
        assert desk.guard.reconcile(action).verified is True
    run.end()
    clock.now += timedelta(days=400)
    dispose(store, schedule.id, desk.now + timedelta(days=1))
    assert store.action(action).redacted
    if happened:
        assert desk.guard.reconcile(action).verified is True
    else:
        with pytest.raises(NotExecuted):
            desk.guard.reconcile(action)


@pytest.mark.parametrize("answer", [False, None])
def test_settlement_still_waits_for_the_emergency_review(
    store: AnyStore, clock: Clock, answer: bool | None,
) -> None:
    from causeway.contracts.delegation import BreakGlass
    from causeway.errors import OutcomeUnknown
    from causeway.profiles import load_profile
    from guard_kit import AUTHORITY, CLERK, LEAD, LEND, SECOND_LEAD, Desk, fields_only

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=365)
    desk = Desk(store, profile=replace(profile, retention=(schedule,)),
                change=fields_only("lend_tool", lambda c: replace(c, approval=AUTHORITY)))
    clock.now = desk.now
    desk.library.facts["member_in_good_standing"] = False
    desk.library.confirms = answer
    flood = BreakGlass("the cellar is flooding", CLERK.id, desk.now + timedelta(days=1))
    run = desk.run(emergency=flood)
    with pytest.raises(OutcomeUnknown) as caught:
        run.act("lend_tool", LEND, key="k")
    action = caught.value.action_id
    assert action
    desk.platform.approvals.settle(action_id=action, person=LEAD, happened=True,
                                   reason="I checked the loan book", now=desk.now)
    run.end()
    entry, = desk.queue()
    assert entry.after_the_fact
    clock.now += timedelta(days=400)
    before = desk.now + timedelta(days=1)
    dispose(store, schedule.id, before)
    assert not store.action(action).redacted
    desk.vote(entry.approval_id, SECOND_LEAD)
    dispose(store, schedule.id, before)
    assert not store.action(action).redacted  # The vote and the action go together.
    clock.now += timedelta(days=366)
    dispose(store, schedule.id, clock.now - timedelta(days=365))
    assert store.action(action).redacted


def test_a_message_quoting_an_amount_is_not_a_payment(store: AnyStore, clock: Clock) -> None:
    from causeway.contracts.risk import Touches

    item = replace(full(), touches=frozenset({Touches.MESSAGE}), undo_tags=frozenset({"record"}))
    add(store, ActionStatus.SUCCEEDED, item, receipt=receipt_for(item))
    clock.now = LATER + timedelta(days=1)
    dispose(store)
    assert store.action(item.intent.action_id).redacted
    assert "5521.77" not in dump(store)


def test_disposed_key_still_knows_the_request(store: AnyStore, clock: Clock) -> None:
    from causeway.errors import PolicyDenied
    from causeway.profiles import load_profile
    from guard_kit import AUDITOR, REFUND, Desk

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=30)
    desk = Desk(store, profile=replace(profile, retention=(schedule,)))
    clock.now = desk.now
    run, pause = desk.approved()
    desk.resume(pause)
    run.end()
    clock.now += timedelta(days=45)
    dispose(store, schedule.id, desk.now + timedelta(days=1))
    assert store.action(pause.action_id).redacted
    again = desk.run().act("refund_deposit", REFUND, key="k-1")
    assert again.action_id == pause.action_id and again.result_class is ResultClass.DUPLICATE
    assert not again.output
    with pytest.raises(PolicyDenied) as refused:
        desk.run().act("refund_deposit", dict(REFUND, amount="10"), key="k-1")
    assert refused.value.action_id != pause.action_id
    why = desk.platform.why(refused.value.action_id, reader=AUDITOR, reason="review")
    assert why == (
        "idempotency_key_conflict: The request differs. "
        "Check the original request with a person."
    )
    _, other = desk.waiting(arguments=dict(REFUND, member_id="M-1002"),
                            run=desk.run(subject="M-1002"), key="k-1")
    assert other.action_id != pause.action_id
    assert desk.library.did("refund_deposit") == 1


def test_same_words_do_not_share_a_key_between_subjects(store: AnyStore, clock: Clock) -> None:
    from test_speech import FIXED, office

    desk = office(FIXED, store=store, days=30)
    clock.now = desk.now
    caps = frozenset({"say.hours"})
    run = desk.run(capabilities=caps)
    said = run.say("hours", key="reply")
    run.end()
    schedule = desk.platform.spec.profile.default_retention
    clock.now += timedelta(days=45)
    dispose(store, schedule, desk.now + timedelta(days=1))
    assert store.action(said.action_id).redacted
    other = desk.run(subject="M-1002", capabilities=caps)
    assert other.say("hours", key="reply").action_id != said.action_id


def test_former_keys_survive_disposal(store: AnyStore, clock: Clock) -> None:
    payment = replace(full(idempotency_key="key"), request_tag="asked",
                      former_tags={"old.pay": ("old-key", "old-request")},
                      undoes=frozenset({"charge"}))
    add(store, ActionStatus.SUCCEEDED, payment,
        receipt=replace(receipt_for(payment), output={"x": CANARY}))
    clock.now = LATER + timedelta(days=1)
    dispose(store)
    old = store.action_by_key(tenant=payment.intent.tenant, capability="old.pay",
                              principal_id=payment.intent.principal_id, key="old-key")
    assert old and old.redacted and not old.written
    assert old.former_tags == payment.former_tags and old.undoes == payment.undoes
    assert old.request_tag == payment.request_tag
    assert CANARY not in dump(store)


def test_hold_drill_counts_actions(
    store: AnyStore, clock: Clock, capsys: pytest.CaptureFixture[str],
) -> None:
    from causeway.profiles import load_profile
    from guard_kit import LEND, READ, Desk

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=365)
    desk = Desk(store,
                profile=replace(profile, retention=(schedule,)))
    clock.now = desk.now
    run = desk.run()
    loan = run.act("lend_tool", LEND, key="loan")
    read = run.act("read_member", READ)
    run.end()
    page = Path(__file__).parents[1] / "docs/guides/operate-and-handle-incidents.md"
    _, marker, example = page.read_text().partition("# Count before placing a hold\n")
    assert marker, "show how many actions a run hold keeps"
    drill = example.split("```")[0]
    exec(drill, {"store": desk.platform.store, "run_id": run.run_id})
    output = capsys.readouterr().out
    assert "2 actions" in output
    clock.now += timedelta(days=400)
    for held in (True, False):
        store.set_hold(run_id=run.run_id, hold_id="case", active=held, authority="counsel")
        dispose(store, schedule.id, before=desk.now + timedelta(days=2))
        assert store.action(read.action_id).redacted is not held
        arguments = store.action(loan.action_id).intent.arguments
        assert bool(arguments) is held


def test_disposed_payments(store: AnyStore, clock: Clock) -> None:
    from causeway.profiles import load_profile
    from guard_kit import CLERK, REFUND
    from test_limits import give_back, pay, returns

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=1)
    desk = returns(store, "1000", profile=replace(profile, retention=(schedule,)))
    clock.now = desk.now
    first = pay(desk, "one")
    partial = give_back(desk, first, "20", "part")
    second = pay(desk, "two")
    for run in desk._asking.values():
        run.end()
    clock.now += timedelta(days=3)
    assert dispose(store, schedule.id, desk.now + timedelta(days=2))
    desk.now = clock.now
    for key in (first, partial, second):
        assert store.action(key).redacted

    def refund(target: str, amount: str, key: str) -> None:
        run = desk.run(replace(CLERK, authenticated_at=desk.now))
        args = dict(REFUND, amount=amount, return_of=target)
        _, pause = desk.approved("take_back", args, run=run, key=key, signed_in=desk.now)
        assert desk.resume(pause).verified

    assert desk.refused(lambda: refund(first, "30.01", "too-much")) == "limit_reached"
    refund(second, "50", "second")
    refund(first, "30", "rest")
    assert store.action_history(store.action(first)).undo == "all"
    run = desk.run(replace(CLERK, authenticated_at=desk.now))
    _, pause = desk.approved(run=run, key="new", signed_in=desk.now)
    third = desk.resume(pause)
    refund(third.action_id, "40", "new-return")
    store.verify()


def test_disposal_keeps_only_the_units_for_a_return(store: AnyStore, clock: Clock) -> None:
    from causeway.profiles import load_profile
    from guard_kit import Desk
    from test_limits import quantity

    profile = load_profile("general")
    schedule = replace(profile.retention[0], days=1)
    desk = Desk(store, profile=replace(profile, retention=(schedule,)), change=quantity)
    clock.now = desk.now
    run = desk.run()
    args = dict(member_id="M-1001", tool_id="T-042", quantity=20)
    first = run.act("lend_tool", args, key="one")
    run.act("take_back", dict(args, quantity=5, return_of=first.action_id), key="back")
    run.act("lend_tool", args, key="two")
    assert "later undone in part" in run.report().text()
    run.end()
    clock.now += timedelta(days=3)
    assert dispose(store, schedule.id, desk.now + timedelta(days=2))
    desk.now = clock.now
    assert store.action(first.action_id).intent.arguments == {}
    assert "T-042" not in dump(store)
    assert desk.refused(lambda: desk.run().act("lend_tool", args, key="extra")) == "limit_reached"
    desk.run().act("lend_tool", dict(args, quantity=5), key="edge")


def test_missing_quantity_stops_start(store: Any, clock: Any) -> None:
    from causeway.errors import ConfigurationError
    from causeway.profiles import load_profile
    from guard_kit import SELL, Desk
    from test_limits import count_only, quantity

    profile = load_profile("general")
    profile = replace(profile, retention=(replace(profile.retention[0], days=1),))
    old = Desk(store, change=count_only, profile=profile)
    clock.now = old.now
    first = old.run().act("lend_tool", dict(SELL, quantity=20), key="first")
    clock.now += timedelta(days=3)
    old.now = clock.now
    store.dispose(before=old.now - timedelta(days=1), retention_class=profile.retention[0].id,
                  authority="test")
    assert store.action(first.action_id).redacted
    before = store.head()
    with pytest.raises(ConfigurationError, match="quantity: missing history: wait"):
        Desk(store, change=quantity, profile=profile, now=clock.now)
    assert store.head() == before
    clock.now += timedelta(days=27)
    old.now = clock.now
    new = Desk(store, change=quantity, profile=profile, now=clock.now)
    assert new.run().act("lend_tool", dict(SELL, quantity=20), key="new").verified


def test_untyped_payment_after_disposal(store: AnyStore, clock: Clock) -> None:
    item = add(store, ActionStatus.SUCCEEDED, record())
    clock.now = LATER + timedelta(days=1)
    dispose(store)
    kept = store.action(item.intent.action_id)
    assert kept.redacted and not kept.intent.arguments
    assert kept.intent.amount == item.intent.amount and kept.intent.currency == "EUR"
