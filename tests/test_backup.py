"""A copy of a store in use is whole, and nothing acts on it by itself."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from causeway.cli import main
from causeway.errors import ConfigurationError, EvidenceChainBroken, PolicyDenied
from causeway.evidence import anchor, verify_anchor
from causeway.stores import SqliteStore
from causeway.stores._sql import SqlStore
from causeway.stores.sqlite import open_to_read
from guard_kit import LEND, Desk

Open = Callable[[Path], SqliteStore]


def test_a_restored_copy_waits_for_a_person(tmp_path: Path, open_store: Open) -> None:
    live, copy = tmp_path / "live.db", tmp_path / "copy.db"
    desk = Desk(open_store(live))
    desk.run().act("lend_tool", LEND, key="before")
    head = SqliteStore.back_up(live, copy, by="night job")  # the store is open and in use
    assert head == desk.store.head() and stat.S_IMODE(copy.stat().st_mode) == 0o600
    assert not list(tmp_path.glob("copy.db-*"))

    late = dict(LEND, tool_id="T-043")
    desk.run().act("lend_tool", late, key="after")
    newest = anchor(desk.store, desk.platform.signer)

    back = Desk(open_store(copy), desk.library)
    # It does not know the second loan. Nothing repeats it before somebody has looked.
    assert back.refused(lambda: back.run().act("lend_tool", late, key="after")) == "kill_switch"
    assert desk.library.did("lend_tool") == 2
    with pytest.raises(EvidenceChainBroken):
        verify_anchor(back.store, newest, desk.platform.signer)
    back.platform.set_switch("all", off=False, by="ops", reason="Compared with the loan list")
    # What was on file is still known.
    receipt = back.run().act("lend_tool", LEND, key="before")
    assert receipt.result_class.value == "duplicate" and desk.library.did("lend_tool") == 2


def test_a_backup_never_writes_over_a_file(tmp_path: Path, open_store: Open) -> None:
    live = tmp_path / "live.db"
    Desk(open_store(live))
    with pytest.raises(ConfigurationError, match="new file name"):
        SqliteStore.back_up(live, live, by="ops")
    with pytest.raises(ConfigurationError, match="no store"):
        SqliteStore.back_up(tmp_path / "none.db", tmp_path / "copy.db", by="ops")
    with pytest.raises(ConfigurationError, match="who makes it"):
        SqliteStore.back_up(live, tmp_path / "copy.db", by=" ")


def test_a_job_that_is_stopped_leaves_no_backup(
    tmp_path: Path, open_store: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its name appears when it is switched off and checked, and not before."""
    live, copy = tmp_path / "live.db", tmp_path / "copy.db"
    Desk(open_store(live))
    seen = []

    def verify(store: SqliteStore) -> None:
        seen.append((copy.exists(), store.switched_off(["all"])))

    monkeypatch.setattr(SqliteStore, "verify", verify)
    SqliteStore.back_up(live, copy, by="ops")
    assert seen == [(False, "all")] and copy.exists()
    left = tmp_path / "next.db.part"
    left.touch()
    with pytest.raises(ConfigurationError, match="job that was stopped"):
        SqliteStore.back_up(live, tmp_path / "next.db", by="ops")
    assert left.exists()
    with closing(sqlite3.connect(left)) as writer:
        writer.executescript("BEGIN IMMEDIATE; CREATE TABLE busy (id INTEGER)")
        journal = Path(f"{left}-journal")
        assert journal.exists()
        with pytest.raises(ConfigurationError, match="or one is running"):
            SqliteStore.back_up(live, tmp_path / "next.db", by="ops")
        assert journal.exists()


@pytest.mark.parametrize("end", ["-wal", "-journal"])
def test_the_log_of_an_older_copy_cannot_switch_the_new_one_on(
    tmp_path: Path, open_store: Open, end: str
) -> None:
    live, copy = tmp_path / "live.db", tmp_path / "copy.db"
    Desk(open_store(live))
    (left := Path(f"{copy}{end}")).write_bytes(b"what an older copy.db left")
    with pytest.raises(ConfigurationError, match=f"{end} is left from another store"):
        SqliteStore.back_up(live, copy, by="ops")
    assert not copy.exists() and left.exists()


@pytest.mark.parametrize("end", ["-journal", "-wal", "-shm"])
@pytest.mark.parametrize("part", ["", ".part"])
def test_restore_leaves_old_side_files_alone(
    tmp_path: Path, open_store: Open, end: str, part: str, capsys: pytest.CaptureFixture[str]
) -> None:
    live, saved, target = tmp_path / "live", tmp_path / "saved", tmp_path / "desk"
    open_store(live)
    SqliteStore.back_up(live, saved, by="ops")
    left = Path(f"{target}{part}{end}")
    left.write_bytes(b"keep this")
    restore = ["backup", str(saved), str(target), "--by", "ops"]
    assert main(restore) == 2
    assert f"{left} is left from another store: move it or give a new file name" in (
        "".join(capsys.readouterr()))
    assert left.read_bytes() == b"keep this" and not target.exists()
    left.rename(tmp_path / "kept")
    assert main(restore) == 0
    assert open_store(target).switched_off(["all"]) == "all"


def test_restore_checks_again_before_publishing(
    tmp_path: Path, open_store: Open, monkeypatch: pytest.MonkeyPatch
) -> None:
    live, saved = tmp_path / "live", tmp_path / "saved"
    open_store(live)
    left = Path(f"{saved}-journal")
    monkeypatch.setattr(SqliteStore, "verify", lambda store: left.write_bytes(b"late"))
    with pytest.raises(ConfigurationError, match="-journal is left from another store"):
        SqliteStore.back_up(live, saved, by="ops")
    assert left.read_bytes() == b"late" and not saved.exists()


def test_a_waiting_copy_refuses_shared_memory(tmp_path: Path, open_store: Open) -> None:
    live, saved = tmp_path / "live", tmp_path / "saved"
    open_store(live)
    SqliteStore.back_up(live, saved, by="ops")
    left = Path(shutil.copy(f"{live}-shm", f"{saved}-shm"))
    before = left.read_bytes(), saved.read_bytes()
    with pytest.raises(ConfigurationError, match="-shm belongs to the store that was here before"):
        open_store(saved)
    assert main(["evidence", "verify", "--store", str(saved)]) == 2
    assert (left.read_bytes(), saved.read_bytes()) == before


def test_a_waiting_copy_recovers_its_own_journal(tmp_path: Path, open_store: Open) -> None:
    live, saved = tmp_path / "live", tmp_path / "saved"
    open_store(live)
    SqliteStore.back_up(live, saved, by="ops")
    before = saved.read_bytes()
    # Force dirty pages out before the writer dies, so recovery must undo a real write.
    subprocess.run([sys.executable, "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.executescript('''
    PRAGMA cache_size = 1;
    BEGIN IMMEDIATE;
    DELETE FROM switches;
    CREATE TABLE spill AS SELECT zeroblob(100000);
''')
os._exit(0)
""", str(saved)], check=True)
    journal = Path(f"{saved}-journal")
    assert journal.exists() and saved.read_bytes() != before
    assert open_store(saved).switched_off(["all"]) == "all"
    assert not journal.exists() and saved.read_bytes() == before


def test_a_backup_put_beside_the_log_of_a_dead_server_does_not_start(
    tmp_path: Path, open_store: Open
) -> None:
    """The server died and left its log. Somebody puts the backup in its place."""
    live, copy = tmp_path / "live.db", tmp_path / "copy.db"
    desk = Desk(open_store(live))
    SqliteStore.back_up(live, copy, by="ops")
    desk.run().act("lend_tool", LEND, key="late")
    place = tmp_path / "desk.db"
    shutil.copy(copy, place)
    log = Path(shutil.copy(f"{live}-wal", f"{place}-wal"))
    before = place.read_bytes()
    (link := tmp_path / "link.db").symlink_to(place)
    for use in (
        lambda: SqliteStore(place),
        lambda: SqliteStore(link),
        lambda: SqliteStore.back_up(place, tmp_path / "second.db", by="ops"),
    ):
        with pytest.raises(ConfigurationError, match="belongs to the store that was here before"):
            use()
    assert main(["evidence", "verify", "--store", str(place)]) == 2
    assert place.read_bytes() == before
    log.unlink()
    # Somebody looks into it and works in it. It waits all the same, and makes no log.
    with closing(SqliteStore(place)) as looked:
        looked.set_switch("tenant:y", off=True, by="ops", reason="test")
        assert not looked.alone() and not log.exists()
    shutil.copy(f"{live}-wal", log)
    with pytest.raises(ConfigurationError, match="belongs to the store that was here before"):
        SqliteStore(place)
    log.unlink()
    # A person turns it on. Now its own log, after a stop, is no reason to refuse.
    store, other = open_store(place), open_store(place)
    assert other.switched_off(["all"]) == "all"
    store.set_switch("all", off=False, by="ops", reason="Compared with the bank")
    other.set_switch("tenant:x", off=True, by="ops", reason="test")
    assert store.switched_off(["tenant:x"]) == "tenant:x" and log.exists()
    assert not store.alone()
    other.close()
    assert store.alone()
    store.set_switch("tenant:z", off=True, by="ops", reason="test")
    after = tmp_path / "stopped.db"
    for end in "", "-wal":
        shutil.copy(f"{place}{end}", f"{after}{end}")
    assert open_store(after).switched_off(["tenant:x"]) == "tenant:x"


def test_a_backup_that_waits_can_be_checked_while_somebody_writes(
    tmp_path: Path, open_store: Open
) -> None:
    """Steps 2 and 3 of the guide: one worker is on, and somebody holds it to the anchor."""
    live, copy = tmp_path / "live.db", tmp_path / "copy.db"
    Desk(open_store(live))
    SqliteStore.back_up(live, copy, by="ops")
    with closing(sqlite3.connect(copy, isolation_level=None)) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        # A reader that asks for no lock would read half of what is being written.
        with open_to_read(copy, wait=0) as reader, (
                pytest.raises(sqlite3.OperationalError, match="locked")):
            reader.execute("SELECT count(*) FROM events").fetchone()
        writer.execute("ROLLBACK")
    assert main(["evidence", "verify", "--store", str(copy)]) == 0


def one_job(path: Path, number: int) -> None:
    with closing(SqliteStore(path)) as store:
        store.set_switch(f"tenant:t{number}", off=True, by="job", reason="test")


def test_a_job_that_comes_and_goes_does_not_spoil_a_copy(tmp_path: Path) -> None:
    """It folds its log into the file and takes it away, so afterwards nothing tells of it."""
    live = tmp_path / "live.db"
    one_job(live, 0)
    before = live.read_bytes()
    with open_to_read(live, wait=1) as reader:
        reader.execute("BEGIN")
        old = reader.execute("SELECT count(*) FROM events").fetchone()
        one_job(live, 1)
        assert live.read_bytes() == before  # the lock holds the file as it was
        assert reader.execute("SELECT count(*) FROM events").fetchone() == old
    assert [path.name for path in tmp_path.iterdir()] == ["live.db"]


def test_what_was_read_without_a_lock_from_a_changed_file_is_worth_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live, copy = tmp_path / "live.db", tmp_path / "copy.db"
    one_job(live, 0)
    monkeypatch.setattr(os, "access", lambda path, mode: False)
    SqliteStore.back_up(live, copy, by="ops")  # nobody writes: an account may only read
    assert main(["evidence", "verify", "--store", str(live)]) == 0
    capsys.readouterr()

    def verify(store: SqlStore, **_: bool) -> None:
        one_job(live, 1)
        raise EvidenceChainBroken("half of the old and half of the new")

    monkeypatch.setattr(SqlStore, "verify", verify)
    assert main(["evidence", "verify", "--store", str(live)]) == 2
    said = "".join(capsys.readouterr())
    assert "written while it was read" in said and "BROKEN" not in said


def test_the_original_is_not_changed(tmp_path: Path) -> None:
    live = tmp_path / "a store? 50%#1.db"
    with closing(SqliteStore(live)):
        pass
    before = live.read_bytes()
    SqliteStore.back_up(live, tmp_path / "copy.db", by="ops")
    SqliteStore.back_up(tmp_path / "copy.db", tmp_path / "copy of a copy.db", by="ops")
    assert live.read_bytes() == before
    with pytest.raises(ConfigurationError, match="1 to 200"):
        SqliteStore.back_up(live, tmp_path / "third.db", by="x" * 201)


def test_a_damaged_store_is_copied_as_it_is(
    tmp_path: Path, open_store: Open, capsys: pytest.CaptureFixture[str]
) -> None:
    live, copy = tmp_path / "live.db", tmp_path / "copy.db"
    Desk(open_store(live)).run().act("lend_tool", LEND, key="k")
    with closing(sqlite3.connect(live)) as db, db:
        guards = db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall()
        for (name,) in guards:
            db.execute(f"DROP TRIGGER {name}")
        db.execute("UPDATE events SET actor = 'somebody' WHERE sequence = 2")
    assert main(["backup", str(live), str(copy), "--by", "ops"]) == 1
    assert "NOT intact" in capsys.readouterr().out
    assert open_store(copy).switched_off(["all"]) == "all"


@pytest.mark.skipif(not hasattr(os, "fork") or os.getuid() != 0, reason="needs a second account")
def test_an_account_that_may_only_read_can_make_a_backup(tmp_path: Path) -> None:
    with tempfile.TemporaryDirectory() as name:
        folder, out = Path(name, "data"), Path(name, "out")
        folder.mkdir()
        out.mkdir()
        with closing(SqliteStore(folder / "live.db")) as store:
            store.set_switch("tenant:x", off=True, by="ops", reason="test")
        (folder / "live.db").chmod(0o644)
        for place, mode in (Path(name), 0o755), (out, 0o777), (folder, 0o555):
            place.chmod(mode)
        assert os.listdir(folder) == ["live.db"]  # at rest, with no file beside it
        child = os.fork()  # not a new Python: the other account may not reach this one
        if child == 0:
            code = 1
            try:
                os.setgroups([])
                os.setgid(65534)
                os.setuid(65534)
                SqliteStore.back_up(folder / "live.db", out / "c.db", by="x")
                code = 0
            finally:
                os._exit(code)
        assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
        assert (out / "c.db").exists()


@pytest.mark.parametrize("content", [b"", b"not a database" * 100])
def test_a_file_that_is_no_store_leaves_nothing_behind(tmp_path: Path, content: bytes) -> None:
    other = tmp_path / "other"
    other.write_bytes(content)
    assert main(["backup", str(other), str(tmp_path / "copy.db"), "--by", "ops"]) == 2
    assert [path.name for path in tmp_path.iterdir()] == ["other"]
    assert other.read_bytes() == content


def test_the_command_says_what_to_do(
    tmp_path: Path, open_store: Open, capsys: pytest.CaptureFixture[str]
) -> None:
    live, copy = tmp_path / "live.db", tmp_path / "copy.db"
    Desk(open_store(live))
    assert main(["backup", str(live), str(copy), "--by", "ops"]) == 0
    assert "switched off in the copy" in capsys.readouterr().out
    with pytest.raises(PolicyDenied):
        Desk(open_store(copy)).run().act("lend_tool", LEND, key="k")


def test_link_error(tmp_path: Path, open_store: Open, monkeypatch: pytest.MonkeyPatch) -> None:
    live, saved = tmp_path / "live", tmp_path / "saved"
    open_store(live)

    def competing(source, target):
        saved.write_bytes(b"winner")
        raise OSError("link unavailable")

    monkeypatch.setattr(os, "link", competing)
    with pytest.raises(ConfigurationError, match=r"backup:.*publish"):
        SqliteStore.back_up(live, saved, by="ops")
    assert saved.read_bytes() == b"winner"


def test_no_writable_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A restricted directory must not need writable side files, even for a backup."""
    path = tmp_path / "data.db"
    with SqliteStore(path) as store:
        store.set_switch("all", off=True, by="ops", reason="maintenance")
    monkeypatch.setattr(os, "access", lambda *args: False)
    SqliteStore.back_up(path, tmp_path / "out.db", by="ops")
    assert not Path(f"{path}-wal").exists() and not Path(f"{path}-shm").exists()
