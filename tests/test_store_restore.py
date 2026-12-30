"""Only a complete copy can start. A broken event cannot grant access."""

import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from causeway.errors import ConfigurationError, ContractViolation, EvidenceChainBroken
from causeway.evidence import forensic_package
from causeway.stores import SqliteStore
from store_helpers import (
    approval_for,
    begin,
    draft,
    move,
    proposed,
    reader,
    record,
    vote_event,
    vote_on,
)


def test_foreign(tmp_path):
    path = tmp_path / "other"
    with closing(sqlite3.connect(path)) as other:
        other.execute("CREATE TABLE notes (body TEXT)")
    path.chmod(0o640)
    before = path.read_bytes()
    with pytest.raises(ConfigurationError, match="belongs to another program"):
        SqliteStore(path).close()
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert path.read_bytes() == before


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_orphan(tmp_path, suffix):
    path = tmp_path / "missing"
    with SqliteStore(tmp_path / "live") as store:
        store.append(draft("app.note", protected={"note": "keep"}))
        log = (tmp_path / "live-wal").read_bytes()
    side = Path(f"{path}{suffix}")
    side.write_bytes(log)
    with pytest.raises(ConfigurationError, match="left from another store"):
        SqliteStore(path).close()
    assert not path.exists() and side.read_bytes() == log


def kill_copy(tmp_path, stop):
    src, dst = tmp_path / "live", tmp_path / "copié"
    with SqliteStore(src) as store:
        store.append(draft("app.note"))
    import causeway

    env = dict(os.environ, PYTHONPATH=str(Path(causeway.__file__).resolve().parents[1]))
    code = """
import errno, os, shutil, sys
from causeway.stores import SqliteStore
def fail(*args):
    raise OSError(errno.ENOTSUP, "no links")
def cut(reader, writer):
    if sys.argv[3] == 'page':
        writer.write(reader.read(4096))
        writer.flush()
    os._exit(21)
os.link, shutil.copyfileobj = fail, cut
SqliteStore.back_up(sys.argv[1], sys.argv[2], by="ops")
"""
    assert subprocess.run([sys.executable, "-c", code, src, dst, stop], env=env).returncode == 21
    return dst


@pytest.mark.parametrize("stop", ["empty", "page"])
def test_interrupted_copy(tmp_path, stop):
    dst = kill_copy(tmp_path, stop)
    before = dst.read_bytes()
    for use in (SqliteStore, SqliteStore.open_existing):
        with pytest.raises(ConfigurationError, match="part"):
            use(dst).close()
    assert dst.read_bytes() == before


def test_claim(tmp_path):
    dst = kill_copy(tmp_path, "empty")
    claim = Path(f"{dst}.part")
    private = Path(os.fsdecode(claim.read_bytes()))
    assert private.is_file() and private.stat().st_size and private != dst
    assert private.name == dst.name


def copy_store(tmp_path):
    live, copy = tmp_path / "db", tmp_path / "copy"
    with SqliteStore(live) as store:
        item = record(idempotency_key="payment")
        store.create_action(item, proposed(item))
        approval = approval_for(item)
        move(store, item, "human.approval_requested", approval=approval)
        store.add_vote(vote_on(approval), vote_event(approval))
        begin(store, item, revision=1, approval_id=approval.approval_id)
        store.verify()
        SqliteStore.back_up(live, copy, by="ops")
    return copy


@pytest.mark.parametrize("change", [
    "DELETE FROM votes; DELETE FROM approvals; DELETE FROM nonces; DELETE FROM actions",
    "DELETE FROM nonces; DELETE FROM actions",
    "DELETE FROM nonces",
    "DELETE FROM votes",
    "INSERT INTO nonces VALUES('extra', 'bad')",
    "UPDATE actions SET amount=NULL",
    "DELETE FROM approvals",
    "UPDATE actions SET status='proposed'",
])
def test_restore_gap(tmp_path, change):
    copy = copy_store(tmp_path)
    with closing(sqlite3.connect(copy)) as db:
        db.executescript(change)
    with SqliteStore(copy) as store, pytest.raises(EvidenceChainBroken, match="restore"):
        store.verify()


def test_activation(tmp_path):
    copy = copy_store(tmp_path)
    with SqliteStore(copy) as store:
        with store._transaction() as db:
            db.execute("DELETE FROM nonces")
        before = store.head()
        with pytest.raises(EvidenceChainBroken, match="restore"):
            store.set_switch("all", off=False, by="ops", reason="review")
        assert store.head() == before
    with SqliteStore(copy) as store:
        assert store.switched_off(["all"]) == "all"


def test_missing_stop(tmp_path):
    copy = copy_store(tmp_path)
    with closing(sqlite3.connect(copy)) as db, db:
        db.execute("DELETE FROM switches")
    with pytest.raises(ConfigurationError, match="stop"):
        SqliteStore(copy).close()


def damage(store, change):
    for actor in ("hidden", "kept"):
        store.append(draft("app.note", actor=actor, protected={"note": "private"}))
    with store._transaction() as db:
        db.execute("DROP TRIGGER events_no_update")
        db.execute(f"UPDATE events SET {change} WHERE sequence=1")


def package(store):
    report = forensic_package(store, "run-1", reader=reader(), reason="audit",
                              include_protected=True)
    assert not report["chain_intact"]
    assert report["events"][0] == {"sequence": 1, "unreadable": True}
    assert report["events"][1]["actor"] == "kept"
    assert "hidden" not in str(report) and "private" not in str(report)


@pytest.mark.parametrize("column", ["payload", "actor", "tenant", "event_hash"])
def test_bad_text(store, column):
    damage(store, f"{column}=CAST(x'80' AS TEXT)")
    package(store)


def test_changed_tenant(store):
    damage(store, "tenant='other'")
    with pytest.raises(ContractViolation, match="another tenant"):
        forensic_package(store, "run-1", reader=reader(tenant="other"), reason="audit")
    package(store)


def test_changed_owner(store):
    damage(store, "tenant='other'")
    ref = store.events()[0].protected_ref
    with pytest.raises(EvidenceChainBroken):
        store.protected(ref, reader=reader(tenant="other"), reason="audit")


def test_empty_main(tmp_path):
    empty = tmp_path / "empty"
    empty.touch()
    with SqliteStore(tmp_path / "live") as store:
        store.append(draft("app.note"))
        log = (tmp_path / "live-wal").read_bytes()
    side = tmp_path / "empty-wal"
    side.write_bytes(log)
    with pytest.raises(ConfigurationError):
        SqliteStore(empty).close()
    assert side.read_bytes() == log and not empty.read_bytes()


def test_rotation_under_lock(tmp_path, monkeypatch):
    live, other = tmp_path / "live", tmp_path / "other"
    SqliteStore(live).close()
    other.write_bytes(b"foreign")
    other.chmod(0o640)
    connect = sqlite3.connect

    def rotate(name, **kwargs):
        db = connect(name, **kwargs)

        def trace(statement):
            if statement == "BEGIN IMMEDIATE":
                live.rename(tmp_path / "saved")
                other.rename(live)

        if "mode=rw" in str(name):
            db.set_trace_callback(trace)
        return db

    monkeypatch.setattr(sqlite3, "connect", rotate)
    with pytest.raises(ConfigurationError, match="store changed"):
        SqliteStore(live).close()
    assert live.read_bytes() == b"foreign" and stat.S_IMODE(live.stat().st_mode) == 0o640


def test_claim_replaced(tmp_path, monkeypatch):
    import causeway.stores.sqlite as sql

    live, dest = tmp_path / "live", tmp_path / "copy"
    SqliteStore(live).close()
    claim = tmp_path / "copy.part"
    publish = sql.publish

    def rotate(target, build, **kwargs):
        claim.rename(tmp_path / "saved")
        claim.write_bytes(b"foreign")
        return publish(target, build, **kwargs)

    monkeypatch.setattr(sql, "publish", rotate)
    with pytest.raises(ConfigurationError, match="claim"):
        SqliteStore.back_up(live, dest, by="ops")
    assert claim.read_bytes() == b"foreign" and not dest.exists()


def test_lost_start(tmp_path):
    path = copy_store(tmp_path)
    with SqliteStore(path) as store:
        with store._transaction() as db:
            db.execute("UPDATE actions SET started_at=NULL")
        with pytest.raises(EvidenceChainBroken, match="restore"):
            store.set_switch("all", off=False, by="ops", reason="review")


def test_denial_while_proposed(store):
    from causeway.evidence import events

    item = record()
    store.create_action(item, proposed(item))
    store.append(draft(events.POLICY_DENIED, action_id=item.intent.action_id,
                       payload={"retryable": True}))
    store.verify()


def test_stop_missing_after_open(tmp_path):
    with SqliteStore(copy_store(tmp_path)) as store:
        with store._transaction() as db:
            db.execute("DELETE FROM switches")
        assert store.switched_off(["all"]) == "all"
        with pytest.raises(EvidenceChainBroken, match="restore"):
            store.set_switch("all", off=False, by="ops", reason="review")


def test_raw_copy(tmp_path, monkeypatch):
    live, dst = tmp_path / "db", tmp_path / "copy"
    SqliteStore(live).close()
    copy = SqliteStore._copy

    def inspect(path, private):
        copy(path, private)
        with pytest.raises(ConfigurationError, match="part"):
            SqliteStore(private).close()

    monkeypatch.setattr(SqliteStore, "_copy", staticmethod(inspect))
    SqliteStore.back_up(live, dst, by="ops")
    with SqliteStore(dst) as store:
        assert store.switched_off(["all"]) == "all"


@pytest.mark.parametrize("field", ["currency", "principal_key", "resource", "idempotency_key"])
def test_lost_index(tmp_path, field):
    path = copy_store(tmp_path)
    with SqliteStore(path) as store:
        with store._transaction() as db:
            db.execute(f"UPDATE actions SET {field}=NULL")
        with pytest.raises(EvidenceChainBroken, match="restore"):
            store.verify()


def test_late_log(tmp_path, monkeypatch):
    import causeway.stores.sqlite as sql

    with SqliteStore(tmp_path / "source") as store:
        store.append(draft("app.note"))
        log = (tmp_path / "source-wal").read_bytes()
    target = tmp_path / "copy"
    side = tmp_path / "copy-wal"
    check = sql._check_destination

    def arrive(path):
        check(path)
        if path == target:
            side.write_bytes(log)

    monkeypatch.setattr(sql, "_check_destination", arrive)
    with pytest.raises(ConfigurationError, match="left from another store"):
        SqliteStore(target).close()
    assert side.read_bytes() == log


def test_new_file_rotated(tmp_path, monkeypatch):
    path = tmp_path / "new"
    connect = sqlite3.connect

    def rotate(name, **kwargs):
        if "mode=rw" in str(name):
            path.rename(tmp_path / "saved")
            with closing(connect(path)) as other:
                other.execute("CREATE TABLE notes (body TEXT)")
        return connect(name, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", rotate)
    with pytest.raises(ConfigurationError, match="store changed"):
        SqliteStore(path).close()
    with closing(connect(path)) as other:
        assert list(other.execute("SELECT name FROM sqlite_master")) == [("notes",)]


def test_no_action_left(tmp_path):
    path = tmp_path / "store"
    with SqliteStore(path) as store:
        item = record()
        store.create_action(item, proposed(item))
        with store._transaction() as db:
            db.execute("DELETE FROM nonces")
            db.execute("DELETE FROM actions")
        with pytest.raises(EvidenceChainBroken, match="restore"):
            store.verify()
