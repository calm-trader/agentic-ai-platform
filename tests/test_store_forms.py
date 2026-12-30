"""A different stored form needs a fresh file. Keep the original for checks."""

from argparse import Namespace
from pathlib import Path
from zipfile import ZipFile

import pytest

from causeway.cli import main
from causeway.cli.check import _verify
from causeway.errors import ConfigurationError
from causeway.stores import SqliteStore

FIXTURES = Path(__file__).parent / "fixtures" / "store_forms"
WRITERS = {"form7": 7, "form8a": 8, "form8b": 8, "form9": 9, "form10": 10}


@pytest.fixture(params=WRITERS)
def writer(request):
    return request.param


def make(writer, path, case):
    """Each reader gets its own database, backup and SQLite side files."""
    name = f"{case}.db"
    with ZipFile(FIXTURES / f"{writer}.zip") as files:
        path.write_bytes(files.read(name))
        for member in files.namelist():
            if member != name and member.startswith(name):
                Path(f"{path}{member.removeprefix(name)}").write_bytes(files.read(member))


def message(path, form):
    return (
        f"{path}: store form {form} is older: with the Causeway that made it, "
        "settle what is open, export the evidence, keep the file and start on a new file"
    )


def refused(path, form):
    before = path.read_bytes()
    with pytest.raises(ConfigurationError) as why:
        SqliteStore(path).close()
    assert str(why.value) == message(path, form)
    assert path.read_bytes() == before


@pytest.mark.parametrize("form", [5, 6], ids=["form5", "form6"])
def test_earlier_forms(tmp_path, form):
    path = tmp_path / "old.db"
    make(f"form{form}", path, "empty")
    refused(path, form)


def test_backup_source(writer, tmp_path):
    path, target = tmp_path / "old.db", tmp_path / "backup.db"
    make(writer, path, "waiting")
    form = WRITERS[writer]
    before = path.read_bytes()
    with pytest.raises(ConfigurationError) as why:
        SqliteStore.back_up(path, target, by="ops")
    assert str(why.value) == message(path, form)
    assert path.read_bytes() == before and not target.exists()


def test_old_work(writer, tmp_path):
    path = tmp_path / "old.db"
    make(writer, path, "waiting")
    form = WRITERS[writer]
    refused(path, form)


@pytest.mark.parametrize("case", ["reversal", "address", "refusal", "progress"])
def test_disposed(case, tmp_path):
    path = tmp_path / "old.db"
    make("form8a", path, case)
    assert main(["evidence", "verify", "--store", str(path)]) == 2
    refused(path, 8)


def test_form_in_log(tmp_path):
    path = tmp_path / "live.db"
    make("form8a", path, "upgrade")
    log = Path(f"{path}-wal")
    before = log.read_bytes()
    refused(path, 8)
    assert log.read_bytes() == before


def test_old_log(writer, tmp_path):
    path = tmp_path / "stopped.db"
    make(writer, path, "log")
    form = WRITERS[writer]
    # SQLite readers can update the shared lock index. Check both durable files.
    log = Path(f"{path}-wal")
    before = log.read_bytes()
    assert before
    refused(path, form)
    assert log.read_bytes() == before


def test_restore(writer, tmp_path):
    path = tmp_path / "live.db"
    make(writer, path, "waiting")
    form = WRITERS[writer]
    restored = tmp_path / "é.db"
    source = Path(f"{path}.copy") if form >= 8 else path
    restored.write_bytes(source.read_bytes())
    assert main(["evidence", "verify", "--store", str(restored)]) == 2
    with pytest.raises(ConfigurationError, match=f"form {form} is older"):
        SqliteStore.open_existing(restored).close()
    refused(restored, form)
    assert restored.read_bytes() == source.read_bytes()


def test_checks(writer, tmp_path):
    path = tmp_path / "check.db"
    make(writer, path, "waiting")
    before = path.read_bytes()
    assert main(["evidence", "verify", "--store", str(path)]) == 2
    form = WRITERS[writer]
    with pytest.raises(ConfigurationError, match=f"form {form} is older"):
        _verify(Namespace(store=path, file=None, anchor=None, public_key=None), None, "build")
    assert path.read_bytes() == before


def test_current(tmp_path):
    path = tmp_path / "current.db"
    with SqliteStore(path) as first, SqliteStore(path) as second:
        first.set_switch("all", off=True, by="ops", reason="test")
        assert second.switched_off(["all"]) == "all"
