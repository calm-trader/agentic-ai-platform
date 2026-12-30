"""An operator checks one history and publishes one complete copy."""

import json
import sqlite3
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pytest

from causeway.authority import EcdsaSigner
from causeway.cli import main
from causeway.evidence import events, read_anchor
from causeway.sdk import Platform
from causeway.stores import SqliteStore
from causeway.stores._sql import SqlStore
from causeway.templates.general.app import build
from store_helpers import draft


def command(*args):
    with redirect_stdout(StringIO()) as out:
        try:
            code = main([*map(str, args), "--json"])
        except SystemExit as exc:
            return exc.code, {}
    return code, json.loads(out.getvalue())


@pytest.fixture
def path(tmp_path):
    db = tmp_path / "北?#.db"
    with SqliteStore(db) as store:
        store.append(draft(events.RUN_STARTED))
    return db


def test_plain(path):
    assert command("evidence", "verify", "--store", path)[0] == 0
    assert command("evidence", "export", path.parent / "copy", "--by", "ops",
                   "--reason", "audit", "--store", path)[0] == 0


@pytest.mark.parametrize("options", [("--public-key", "no"), ("--anchor", ""),
                                      ("--anchor", "", "--public-key", "no")])
def test_key(path, options):
    assert command("evidence", "verify", "--store", path, *options)[0] == 2


def test_snapshot(path, monkeypatch):
    with SqliteStore(path) as writer:
        verify = SqlStore.verify

        def append(store, **asked):
            verify(store, **asked)
            writer.append(draft(events.RUN_FINISHED))

        monkeypatch.setattr(SqlStore, "verify", append)
        code, reply = command("evidence", "verify", "--store", path)
        assert code == 0 and reply["events"] == 1
        assert writer.head().sequence == 2


def rotate(path, monkeypatch, replacement=None):
    connect = sqlite3.connect
    moved = path.with_suffix(".moved")

    def before_open(name, *args, **kwargs):
        if not moved.exists() and (str(name) == str(path) or "mode=rw" in str(name)):
            path.rename(moved)
            if replacement:
                replacement.rename(path)
        return connect(name, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", before_open)
    return moved


@pytest.mark.parametrize("kind", ["export", "reconcile"])
def test_rotation(path, monkeypatch, kind):
    moved = rotate(path, monkeypatch)
    out = path.parent / "copy"
    args = (["evidence", "export", out, "--by", "ops", "--reason", "audit"]
            if kind == "export" else ["reconcile", "--app", "causeway.templates.general.app:build"])
    code, _ = command(*args, "--store", path)
    assert code == 2 and moved.exists()
    assert not path.exists() and not out.exists()


def test_changed_identity(path, monkeypatch):
    other, target = path.parent / "other", path.parent / "out"
    SqliteStore(other).close()
    moved = rotate(path, monkeypatch, other)
    code, _ = command("evidence", "export", target, "--by", "ops", "--reason", "audit",
                      "--store", path)
    assert moved.exists() and code == 2 and not target.exists()


def test_link(path):
    link = path.parent / "link"
    link.symlink_to(path)
    assert command("evidence", "verify", "--store", link)[0] == 2
    journal = Path(f"{path}-journal")
    journal.symlink_to(path.parent / "missing")
    assert command("evidence", "export", path.parent / "out", "--by", "ops",
                   "--reason", "audit", "--store", path)[0] == 2


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    private, public = EcdsaSigner.generate()
    signer = EcdsaSigner(active_key_id="local", private_key=private, tag_key=b"a" * 32)
    target = tmp_path / "pair"
    with Platform.build(build(), signer=signer) as platform:
        monkeypatch.setitem(globals(), "signed", platform)
        yield target, public, ("evidence", "anchor", target, "--app", f"{__name__}:signed",
                               "--bundle")


def test_bundle(bundle):
    target, public, args = bundle
    assert command(*args)[0] == 0
    assert read_anchor(target / "anchor.json").sequence > 0
    assert (target / "key.pem").read_bytes() == public
    assert command(*args)[0] == 2


def test_partial_bundle(bundle, monkeypatch):
    target, _, args = bundle
    written = []

    def stop(file, data):
        written.append(file.name)
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", stop)
    assert command(*args)[0] == 2
    assert written == ["key.pem"] and not target.exists()


def test_incident(monkeypatch):
    with Platform.build(build()) as platform:
        monkeypatch.setitem(globals(), "desk", platform)
        original = platform.guard.stuck

        def interrupted():
            found = original()
            platform._store.append(draft(events.RUN_FINISHED))
            return found

        monkeypatch.setattr(platform.guard, "stuck", interrupted)
        code, result = command("reconcile", "--app", f"{__name__}:desk")
        assert code == 2 and "changed" in result["could_not_run"]


def test_quiet(monkeypatch):
    with Platform.build(build()) as platform:
        monkeypatch.setitem(globals(), "desk", platform)
        assert command("reconcile", "--app", f"{__name__}:desk")[0] == 0


def test_unrecorded_absence(monkeypatch):
    from causeway.errors import NotExecuted, OutcomeUnknown
    from causeway.stores import MemoryStore
    from guard_kit import LEND, Desk, raising

    with MemoryStore() as store:
        desk = Desk(store)
        desk.library.after = raising(TimeoutError())
        with pytest.raises(OutcomeUnknown):
            desk.run().act("lend_tool", LEND, key="loan")
        monkeypatch.setitem(globals(), "loans", desk.platform)
        def refused(action_id):
            raise NotExecuted("not checked")

        monkeypatch.setattr(desk.guard, "reconcile", refused)
        code, result = command("reconcile", "--app", f"{__name__}:loans")
        assert code == 1 and result["actions"][0]["result"].startswith("still unknown")


@pytest.mark.parametrize("report", ["reconstruct", "history", "package", "anchor", "export"])
def test_same_read(path, monkeypatch, report):
    from causeway.evidence import anchor, export_jsonl, forensic_package, history_for, reconstruct
    from store_helpers import SIGNER, SUBJECT, reader

    with SqliteStore(path) as db, SqliteStore(path) as writer:
        verify = SqlStore.verify

        def append(store, **asked):
            verify(store, **asked)
            writer.append(draft(events.RETRIEVAL_PERFORMED, subject_ref=SUBJECT,
                                payload={"returned": 1}))

        monkeypatch.setattr(SqlStore, "verify", append)
        if report == "reconstruct":
            assert len(reconstruct(db, "run-1").timeline) == 1
        elif report == "history":
            assert history_for(db, SUBJECT) == ()
        elif report == "package":
            package = forensic_package(db, "run-1", reader=reader(), reason="case")
            assert package["event_count"] == package["chain_head"]["sequence"] == 1
        elif report == "anchor":
            assert anchor(db, SIGNER).sequence == 1
        else:
            assert export_jsonl(db, path.parent / "copy").sequence == 1
        assert writer.events()[1].event_type == events.RETRIEVAL_PERFORMED


def test_empty_selector(monkeypatch):
    with Platform.build(build()) as platform:
        monkeypatch.setitem(globals(), "desk", platform)
        calls = []
        monkeypatch.setattr(platform.guard, "recover", lambda: calls.append(True))
        code, reply = command("reconcile", " ", "--recover", "--app", f"{__name__}:desk")
        assert not calls
        assert code == 2 and "empty action id" in reply["could_not_run"]


def test_store_opener(path, monkeypatch):
    opened = []
    original = SqliteStore.open_existing

    def observed(name, *, writable=False):
        opened.append((name, writable))
        return original(name, writable=writable)

    monkeypatch.setattr(SqliteStore, "open_existing", staticmethod(observed))
    test_plain(path)
    assert opened == [(path, False), (path, True)]


def test_select_on_summary():
    from types import SimpleNamespace

    from causeway.cli.act import _waiting
    from causeway.contracts.store import ActionStatus

    pending = SimpleNamespace(action_id="one", run_id="r", status=ActionStatus.UNVERIFIED,
                              verification_pending=True)
    done = SimpleNamespace(action_id="two", run_id="r", status=ActionStatus.SUCCEEDED,
                           verification_pending=False)
    records = {"one": pending, "two": done}
    reads = []

    def load(key):
        reads.append(key)
        return records[key]

    store = SimpleNamespace(
        overview=lambda statuses: [r for r in records.values() if r.status in statuses],
        action=load,
    )
    checks = []

    def owns(run, audience):
        checks.append((run, audience))
        return True

    store.owns_run = owns
    assert _waiting(SimpleNamespace(store=store, audience="desk"), []) == {"one": pending}
    assert reads == []
    assert checks == [("r", "desk")]
