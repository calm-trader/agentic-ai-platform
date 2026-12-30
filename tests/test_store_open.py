"""Stop the creator while the next worker opens the same file."""

import os
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event

import pytest

import causeway.stores.sqlite as sql
from causeway.errors import ConfigurationError, StoreUnavailable
from causeway.stores import SqliteStore
from store_helpers import draft

CREATOR = """
import sys
from causeway.stores import SqliteStore

def pause():
    print("ready", flush=True)
    sys.stdin.readline()

class Creator(SqliteStore):
    def _prepare(self, db):
        if point == "empty":
            pause()
        if point == "spill":
            db.execute("PRAGMA cache_size = 1")
        super()._prepare(db)

    def _create_schema(self, db):
        if point == "locked":
            pause()
        super()._create_schema(db)
        if point in ("schema", "spill"):
            pause()

    def _journal(self, db):
        if point == "committed":
            pause()
        return super()._journal(db)

point = sys.argv[2]
with Creator(sys.argv[1]) as store:
    store.set_switch("tenant:t", off=True, by="ops", reason="maintenance")
"""


@contextmanager
def creator(path, point):
    env = dict(os.environ, PYTHONPATH=str(Path(sql.__file__).resolve().parents[2]))
    with subprocess.Popen(
        [sys.executable, "-c", CREATOR, path, point], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, text=True, env=env,
    ) as child:
        try:
            assert child.stdout.readline() == "ready\n"
            yield child
        finally:
            if child.poll() is None:
                child.kill()


@pytest.mark.parametrize("point", ["locked", "schema", "spill"])
@pytest.mark.parametrize("kind", ["worker", "writable", "reader"])
def test_peer(tmp_path, monkeypatch, point, kind):
    path = tmp_path / "café.db"
    with creator(path, point) as child:
        if point == "spill":
            assert path.stat().st_size and Path(f"{path}-journal").exists()
        connect = sqlite3.connect

        def join(name, **options):
            # Release the creator only when the peer asks SQLite for a lock.
            db = connect(name, **options)
            if "immutable" in str(name):
                return db

            def trace(statement):
                if statement.startswith(("BEGIN", "PRAGMA application_id")):
                    db.set_trace_callback(None)
                    child.stdin.write("go\n")
                    child.stdin.flush()

            db.set_trace_callback(trace)
            return db

        if kind == "reader":
            monkeypatch.setattr(os, "access", lambda *args: False)
        monkeypatch.setattr(sqlite3, "connect", join)
        with (SqliteStore(path) if kind == "worker" else
              SqliteStore.open_existing(path, writable=kind == "writable")) as peer:
            assert child.wait(timeout=30) == 0
            assert peer.switched_off(["tenant:t"]) == "tenant:t"
            peer.verify()


@pytest.mark.parametrize("point", ["empty", "locked", "schema", "spill", "committed"])
def test_restart(tmp_path, point):
    path = tmp_path / "new.db"
    with creator(path, point) as child:
        child.kill()
    with SqliteStore(path) as store:
        store.append(draft("app.note"))
    with SqliteStore.open_existing(path) as reader:
        assert reader.head().sequence == 1
        reader.verify()


def test_first_creator_is_last(tmp_path):
    path = tmp_path / "new.db"
    with creator(path, "empty") as child, SqliteStore(path) as peer:
        peer.append(draft("app.note"))
        child.communicate("go\n", timeout=30)
        assert child.returncode == 0
        assert peer.switched_off(["tenant:t"]) == "tenant:t"
        assert peer.head().sequence == 2
        peer.verify()


def test_late_peer(tmp_path, monkeypatch):
    path = tmp_path / "new.db"
    check = sql._check_destination
    workers = []

    def delayed(name):
        monkeypatch.setattr(sql, "_check_destination", check)
        workers.append(SqliteStore(path))
        workers[0].append(draft("app.note"))
        check(name)

    monkeypatch.setattr(sql, "_check_destination", delayed)
    try:
        with SqliteStore(path) as peer:
            assert peer.head().sequence == 1
    finally:
        for worker in workers:
            worker.close()


@pytest.mark.parametrize("exists", [False, True])
def test_claim(tmp_path, exists):
    path = tmp_path / "new.db"
    if exists:
        path.touch(mode=0o600)
    claim = Path(f"{path}.part")
    claim.write_bytes(b"private")
    for use in (SqliteStore, SqliteStore.open_existing):
        with pytest.raises(ConfigurationError, match=r"unfinished backup.*part"):
            use(path).close()
    assert path.exists() == exists and claim.read_bytes() == b"private"


@pytest.mark.parametrize("writable", [False, True])
def test_only_a_worker_creates(tmp_path, writable):
    path = tmp_path / "empty"
    path.touch(mode=0o600)
    with pytest.raises(ConfigurationError):
        SqliteStore.open_existing(path, writable=writable)
    assert not path.read_bytes()


def test_public_empty_file(tmp_path):
    path = tmp_path / "other"
    path.touch()
    path.chmod(0o640)
    with pytest.raises(ConfigurationError):
        SqliteStore(path).close()
    assert path.stat().st_mode & 0o777 == 0o640 and not path.read_bytes()


@pytest.mark.parametrize("kind", ["worker", "writable", "reader"])
def test_foreign_journal(tmp_path, kind):
    path = tmp_path / "other"
    path.touch(mode=0o600)
    subprocess.run([sys.executable, "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.executescript('''
    CREATE TABLE notes (body);
    PRAGMA cache_size = 1;
    BEGIN IMMEDIATE;
    INSERT INTO notes VALUES (zeroblob(100000));
''')
os._exit(0)
""", path], check=True)
    journal = Path(f"{path}-journal")
    before = path.read_bytes(), journal.read_bytes()
    with pytest.raises(ConfigurationError):
        if kind == "worker":
            SqliteStore(path).close()
        else:
            SqliteStore.open_existing(path, writable=kind == "writable").close()
    assert journal.exists() and (path.read_bytes(), journal.read_bytes()) == before


def test_late_journal(tmp_path, monkeypatch):
    path = tmp_path / "new"
    journal = Path(f"{path}-journal")
    check = sql._check_destination

    def arrive(name):
        check(name)
        journal.write_bytes(b"unrelated" * 1000)

    monkeypatch.setattr(sql, "_check_destination", arrive)
    with pytest.raises(ConfigurationError, match="left from another store"):
        SqliteStore(path).close()
    assert journal.read_bytes() == b"unrelated" * 1000


def test_old_journal(tmp_path):
    other = tmp_path / "other"
    with closing(sqlite3.connect(other)) as db:
        db.executescript("""
            PRAGMA journal_mode = PERSIST;
            CREATE TABLE notes (body);
            INSERT INTO notes VALUES ('paid');
            DELETE FROM notes;
        """)
    path = tmp_path / "new"
    path.touch(mode=0o600)
    journal = (tmp_path / "other-journal").rename(tmp_path / "new-journal")
    before = journal.read_bytes()
    assert b"paid" in before
    with pytest.raises(ConfigurationError, match="left from another store"):
        SqliteStore(path).close()
    assert journal.read_bytes() == before


def test_recovery_locks_out_readers(tmp_path):
    path = tmp_path / "new"
    with creator(path, "spill") as child:
        child.kill()
    assert path.stat().st_size
    with (
        creator(path, "locked"),
        closing(sqlite3.connect(path, timeout=0)) as reader,
        pytest.raises(sqlite3.OperationalError, match="locked"),
    ):
        reader.execute("PRAGMA application_id")


@pytest.mark.parametrize("new_journal", [False, True])
def test_rollback_before_journal_check(tmp_path, monkeypatch, new_journal):
    path = tmp_path / "new"
    with creator(path, "spill") as child:
        child.kill()
    original = Path.open

    def recover(file, *args, **kwargs):
        if file == Path(f"{path}-journal"):
            monkeypatch.setattr(Path, "open", original)
            with closing(sqlite3.connect(path)) as other:
                other.execute("BEGIN EXCLUSIVE")
            assert not path.stat().st_size
            if new_journal:
                file.touch(mode=0o600)
        return original(file, *args, **kwargs)

    monkeypatch.setattr(Path, "open", recover)
    with SqliteStore(path) as store:
        store.verify()


def test_partial_checkpoint(tmp_path):
    source, copy = tmp_path / "live", tmp_path / "partly folded.db"
    SqliteStore(source).close()
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        size = writer.execute("PRAGMA page_size").fetchone()[0]
        # Grow the schema tree beyond the end of the main file in one commit.
        writer.execute("BEGIN")
        for i in range(150):
            writer.execute(f"CREATE TABLE extra{i} (x, y, z)")
        writer.commit()
        shutil.copyfile(source, copy)
        log = Path(shutil.copyfile(f"{source}-wal", f"{copy}-wal"))
    # WAL header (32), then frames with a 24-byte header and one database page.
    with log.open("rb") as frames, copy.open("r+b") as main:
        frames.seek(32)
        assert int.from_bytes(frames.read(24)[:4], "big") == 1
        main.write(frames.read(size))
    with SqliteStore(copy) as recovered:
        with recovered._reading() as db:
            assert db.execute("SELECT count(*) FROM extra149").fetchone() == (0,)
        recovered.verify()


def test_busy_writer(tmp_path):
    path = tmp_path / "busy.db"
    stop, ready = Event(), Event()

    def write():
        with SqliteStore(path) as worker:
            worker._db.execute("PRAGMA wal_autocheckpoint = 1")
            while not stop.is_set():
                worker.append(draft("app.note"))
                ready.set()
                stop.wait(0.001)

    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(write)
        try:
            assert ready.wait(10)
            for _ in range(500):
                SqliteStore(path).close()
        finally:
            stop.set()
            writer.result()
    with SqliteStore(path) as store:
        assert len(store.events()) > 1
        store.verify()


def test_full_disk(tmp_path):
    with SqliteStore(tmp_path / "full") as store:
        count = store._db.execute("PRAGMA page_count").fetchone()[0]
        store._db.execute(f"PRAGMA max_page_count = {count}")
        with pytest.raises(StoreUnavailable, match="disk full: free space and start again"):
            store.append(draft("app.note", protected={"note": "x" * 50000}))
        assert not store.events()
        store._db.execute(f"PRAGMA max_page_count = {count + 100}")
        store.append(draft("app.note"))
        store.verify()


def test_read_only(tmp_path):
    with SqliteStore(tmp_path / "read-only") as store:
        store._db.execute("PRAGMA query_only = ON")
        with pytest.raises(StoreUnavailable, match="read-only: fix permissions and start again"):
            store.append(draft("app.note"))
        assert not store.events()


def test_unreadable(tmp_path):
    path = tmp_path / "broken"
    SqliteStore(path).close()
    with path.open("r+b") as main:
        main.seek(100)  # Destroy the schema page type, keeping the application mark.
        main.write(b"\x00")
    with pytest.raises(StoreUnavailable, match=r"unreadable store: keep.*again.*backup") as why:
        SqliteStore(path)
    assert why.value.__cause__.sqlite_errorcode & 0xff == sqlite3.SQLITE_CORRUPT


def test_header_keeps_peer_lock(tmp_path):
    path = tmp_path / "live"
    with SqliteStore(path):
        SqliteStore(path).close()
        # Another process must still see the first worker's shared file lock.
        result = subprocess.run([sys.executable, "-c", """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1], timeout=0)
try:
    db.execute("PRAGMA journal_mode = DELETE")
except sqlite3.OperationalError as exc:
    if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
        print("busy")
    else:
        raise
""", path], capture_output=True, check=True, text=True)
        assert result.stdout.strip() == "busy"
