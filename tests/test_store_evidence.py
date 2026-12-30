"""A restored copy must agree with its own history before it can act or erase."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.contracts.risk import Touches
from causeway.errors import ContractViolation, EvidenceChainBroken
from causeway.evidence import events, forensic_package
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import LEND, NOW, Desk
from store_helpers import (
    SIGNER,
    SUBJECT,
    ActionStatus,
    approval_for,
    draft,
    reader,
    record,
    review,
    vote_event,
    vote_on,
)
from test_old_and_new_release import lend
from test_old_and_new_release import release as release
from test_speech import PAID, office
from test_store_disposal import Clock, add

LONG = "tenant:" + "étage 東京 " * 30


def damage(path, sql):
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute(sql).rowcount > 0


def activate(store):
    store.set_switch("all", off=False, by="ops", reason="checked the gap")


def refused(path, sql):
    damage(path, sql)
    with SqliteStore(path) as store:
        store.verify(records=False)
        before = store.head()
        for check in (store.verify, lambda: activate(store)):
            with pytest.raises(EvidenceChainBroken, match="restore a complete backup"):
                check()
        assert store.head() == before
    with SqliteStore(path) as reopened:
        assert reopened.switched_off(["all"]) == "all"


@pytest.fixture
def backup(tmp_path):
    live, copy = tmp_path / "live", tmp_path / "copy"
    with SqliteStore(live, clock=lambda: NOW) as store:
        desk = Desk(store)
        run, pause = desk.approved()
        desk.resume(pause)
        run.end()
        for name in ("one", "two"):
            store.set_hold(run_id=run.run_id, hold_id=name, active=True, authority="ops")
        store.set_hold(run_id=run.run_id, hold_id="one", active=False, authority="ops")
        store.set_hold(subject_ref=SUBJECT, hold_id="two", active=True, authority="ops")
        for off in (True, False, True):
            store.set_switch(LONG, off=off, by="ops", reason="review")
        store.verify()
        SqliteStore.back_up(live, copy, by="ops")
    return copy


def test_intact(backup):
    with SqliteStore(backup, clock=lambda: NOW) as store:
        store.set_hold(subject_ref=SUBJECT, hold_id="two", active=False, authority="ops")
        store.set_switch(LONG, off=False, by="ops", reason="resume")
        store.verify()
        activate(store)
        assert store.switched_off(["all", LONG]) is None
        assert store.approval(store.actions()[0].approval_id)[2]
        desk = Desk(store)
        _, wait = desk.approved(key="second")
        assert not store.approval(wait.approval_id)[2]
        store.verify()


def test_delegation_without_owner(store):
    # A writer skipped the owner row entirely. No row digest would be missing.
    store.append(draft(events.DELEGATION_MINTED, payload={"delegation_id": "grant"}))
    with pytest.raises(EvidenceChainBroken, match="restore a complete backup"):
        store.verify()


def test_vote_without_record(store):
    # A partial writer recorded the event without touching an action or its digest.
    with store._transaction() as db:
        store._append(db, draft(events.VOTE_CAST), with_change=True)
    with pytest.raises(EvidenceChainBroken, match="restore a complete backup"):
        store.verify()


def test_controls(backup):
    refused(backup, "DELETE FROM run_owners")


@pytest.mark.parametrize("kind", ["run", "subject"])
def test_hold(backup, kind):
    refused(backup, f"DELETE FROM holds WHERE kind='{kind}'")


def test_stop(backup):
    refused(backup, "DELETE FROM switches WHERE scope != 'all'")


@pytest.mark.parametrize("change", [
    "DELETE FROM runs WHERE run_id IN (SELECT run_id FROM run_owners)",
    """UPDATE runs SET state='{"status":"cancelled"}'
       WHERE run_id IN (SELECT run_id FROM run_owners)""",
])
def test_end(backup, change):
    refused(backup, change)


def test_disposal(tmp_path):
    live, backup = tmp_path / "source", tmp_path / "waiting"
    clock = Clock()
    with SqliteStore(live, clock=clock) as store:
        store.use_default_retention("std", days={"std": 1})
        item = add(store, ActionStatus.SUCCEEDED, record())
        store.set_hold(run_id=item.intent.run_id, hold_id="case", active=True, authority="ops")
        SqliteStore.back_up(live, backup, by="ops")
    clock.now += timedelta(days=5)
    options = dict(before=clock.now - timedelta(days=2), retention_class="std", authority="ops")
    with SqliteStore(backup, clock=clock) as store:
        assert store.dispose(**options) == 0
    damage(backup, "DELETE FROM holds")
    with SqliteStore(backup, clock=clock) as store:
        with pytest.raises(EvidenceChainBroken, match="restore a complete backup"):
            store.dispose(**options)
        assert not store.action(item.intent.action_id).redacted


def test_end_without_status(store):
    run = Desk(store).run()
    state = store.load_run(run.run_id)
    end = draft(events.RUN_FINISHED, run_id=run.run_id, tenant=run.tenant)
    update = {**(state or {}), "run_id": run.run_id, "pending": None}
    assert store.swap_run(run.run_id, update, was=state, event=end)
    store.verify()


@pytest.mark.parametrize("change", [
    "UPDATE approvals SET body='{}'",
    "UPDATE votes SET body='{}'",
    "UPDATE approvals SET spent=0",
    "UPDATE approvals SET queue='other'",
    "UPDATE approvals SET body=json_set(body,'$.fields.requester_id','other')",
    "UPDATE approvals SET body=json_set(body,'$.fields.packet.fields.purpose','other')",
    "UPDATE approvals SET body=json_set(body,'$.fields.expires_at',NULL)",
    "UPDATE votes SET body=json_set(body,'$.fields.packet_digest','other')",
    "UPDATE votes SET body=json_set(body,'$.fields.decided_at',NULL)",
    "UPDATE votes SET body=json_set(body,'$.fields.approver_id','other')",
    """UPDATE votes SET body=json_set(body,'$.fields.outcome."$enum"[1]','DENIED')""",
])
def test_decisions(backup, change):
    refused(backup, change)


@pytest.mark.parametrize("change", [
    "settled_at=NULL", "verification_pending=1", "action_digest='other'",
    "resource_tag=NULL", "subject_tag=''", "review_scope=NULL", "retention_class='other'",
])
def test_lookup(backup, change):
    refused(backup, "UPDATE actions SET " + change)
    if change == "verification_pending=1":
        # Check the live projection directly as the row digest also protects verify().
        with SqliteStore(backup) as store, pytest.raises(ContractViolation, match="columns differ"):
            store.actions()


def test_review(store):
    item = add(store, ActionStatus.SUCCEEDED, record(principal_id="other"))
    # The requester on the packet may act for another principal.
    after = approval_for(item, after_the_fact=True)
    review(store, after)
    store.verify()
    store.add_vote(vote_on(after), vote_event(after))
    store.verify()
    assert not store.approval(after.approval_id)[2]


@pytest.mark.parametrize("column", ["idempotency_key=NULL", "principal_id='other'",
                                    "subject=NULL", "resource=NULL", "capability='other'"])
def test_erased(tmp_path, column):
    clock = Clock()
    live, copy = tmp_path / "live", tmp_path / "copy"
    with SqliteStore(live, clock=clock) as store:
        desk = office(PAID, store=store, days=1)
        run = desk.run()
        loan = run.act("lend_tool", LEND, key="loan")
        run.end()
        kind = store.action(loan.action_id).retention_class
        clock.now += timedelta(days=4)
        store.dispose(before=clock.now - timedelta(days=2), retention_class=kind, authority="ops")
        assert store.action(loan.action_id).redacted
        store.verify()
        SqliteStore.back_up(live, copy, by="ops")
    refused(copy, "UPDATE actions SET " + column)


def test_former_key(tmp_path, release):
    live, copy = tmp_path / "live", tmp_path / "copy"
    with SqliteStore(live, clock=lambda: NOW) as store:
        release(store, app="1")
        desk = release(store, ("lend_tool",), app="2", lend_tool="branch")
        lend(desk, "branch", "41")
        SqliteStore.back_up(live, copy, by="ops")
    refused(copy, "DELETE FROM former_keys")


@pytest.mark.parametrize("quote", [True, False])
def test_direct_disposal(quote):
    clock = Clock()
    with MemoryStore(clock=clock) as store:
        store.use_default_retention("std", days={"std": 1}, tag=SIGNER.tag)
        item = record()
        if quote:
            item = replace(item, touches=frozenset({Touches.MESSAGE}))
        add(store, ActionStatus.SUCCEEDED, item)
        clock.now += timedelta(days=31)
        store.dispose(before=clock.now - timedelta(days=2), retention_class="std", authority="ops")
        assert store.action(item.intent.action_id).redacted
        with store._reading() as db:
            subject, = db.execute("SELECT subject FROM actions").fetchone()
        assert subject == events.party_tag(SIGNER.tag, item.intent.tenant, item.intent.party)
        store.verify()


def test_incident(tmp_path):
    path = tmp_path / "live"
    with SqliteStore(path) as store:
        for actor in ("first", "last"):
            store.append(draft("app.note", actor=actor, protected={"note": "secret"}))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER events_no_update")
        db.execute("UPDATE events SET event_hash=CAST(x'80' AS TEXT) WHERE sequence=2")
    with SqliteStore(path) as store:
        with pytest.raises(EvidenceChainBroken):
            store.head()
        result = forensic_package(store, "run-1", reader=reader(), reason="inspect",
                                  include_protected=True)
        assert not result["chain_intact"] and "secret" not in str(result)
        assert result["chain_head"] == {"sequence": 2, "event_hash": None}
        assert result["events"][1] == {"sequence": 2, "unreadable": True}
        assert result["events"][0]["actor"] == "first"
        audit, = store.events(after=2)
        assert audit.event_type == events.EVIDENCE_EXPORTED and audit.prev_hash is None
        with pytest.raises(ContractViolation, match="another tenant"):
            forensic_package(store, "run-1", reader=reader(tenant="other"), reason="inspect")
        with pytest.raises(EvidenceChainBroken):
            store.verify()


def test_late_review():
    clock = Clock()
    with MemoryStore(clock=clock) as store:
        store.use_default_retention("std", days={"std": 1})
        item = add(store, ActionStatus.SUCCEEDED, record())
        late = approval_for(item, after_the_fact=True)
        clock.now += timedelta(days=5)
        store.dispose(before=clock.now - timedelta(days=2), retention_class="std", authority="ops")
        assert store.action(item.intent.action_id).redacted
        before = store.head()
        with pytest.raises(ContractViolation, match="disposed of"):
            review(store, late)
        assert not store.approvals() and store.head() == before
        store.verify()


def test_party_key(tmp_path):
    live, copy = tmp_path / "live", tmp_path / "copy"
    with SqliteStore(live, clock=lambda: NOW) as store:
        item = record(party_arguments=frozenset({"tags"}))
        add(store, ActionStatus.SUCCEEDED, item)
        store.verify()
        SqliteStore.back_up(live, copy, by="ops")
    refused(copy, "DELETE FROM action_parties WHERE rowid=1")
