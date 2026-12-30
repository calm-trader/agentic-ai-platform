"""Break one store answer at a time and require the corresponding promise to say why."""

from pathlib import Path
from types import MethodType

import pytest

from causeway.conformance import run_store_contract
from causeway.contracts.identity import DataClass
from causeway.contracts.store import ActionHistory, Store
from causeway.stores import MemoryStore, SqliteStore


def test_every_method(tmp_path: Path) -> None:
    """A future addition to Store must get an exercise, even if all old promises pass."""
    called = set()

    class Traced:
        def __init__(self, name):
            self.store = SqliteStore(tmp_path / name)

        def __getattr__(self, name):
            method = getattr(self.store, name)
            if not callable(method):
                return method

            def call(target, *args, **kwargs):
                called.add(name)
                return method(*args, **kwargs)

            return MethodType(call, self.store)

    report = run_store_contract(Traced)
    assert report.ok, report.as_text()
    methods = {k for k, v in vars(Store).items() if not k.startswith("_") and callable(v)}
    assert not methods - called


def ignore(*args, **kwargs):
    pass


BROKEN = {
    "action_history": (2, lambda *_: ActionHistory(), "action_history"),
    "approval_snapshot": (4, ignore, "approval_snapshot"),
    "denials": (4, lambda *_: (), "denials"),
    "refusal": (4, ignore, "refusal"),
    "snapshot": (5, ignore, "snapshot"),
    "begin_run": (7, ignore, "begin_run"),
    "owns_run": (7, lambda *_: True, "owns_run"),
    "commit_read": (7, ignore, "commit_read"),
    "bind_clock": (7, ignore, "bound clock"),
    "marks_since": (7, lambda *_: (frozenset(), DataClass.PUBLIC), "marks_since"),
    "check_payment": (14, ignore, "an open payment was accepted"),
    "address_links": (14, lambda *_: (), "address_links"),
    "address_warnings": (14, lambda *_: (), "address_warnings"),
    "stamp": (18, ignore, "another app was accepted"),
    "settle_action": (23, ignore, "settle_action"),
    "observe": (23, lambda self, record, **kwargs: record, "observe"),
}


@pytest.mark.parametrize("method", BROKEN)
def test_broken(method):
    number, broken, words = BROKEN[method]
    kind = type("Broken", (MemoryStore,), {method: broken})
    result, = run_store_contract(lambda name: kind(), only=[f"CW-STO-{number:02}"]).results
    assert result.status == "fail" and words in result.detail, result
    assert "stopped on" not in result.detail


@pytest.mark.parametrize("number", sorted({number for number, _, _ in BROKEN.values()}))
def test_keeps(number):
    result, = run_store_contract(lambda name: MemoryStore(), only=[f"CW-STO-{number:02}"]).results
    assert result.status == "pass", result


def restart(opener):
    result, = run_store_contract(opener, only=["CW-STO-08"]).results
    return result


def test_reopens(tmp_path):
    assert restart(lambda name: SqliteStore(tmp_path / name)).status == "pass"


def test_reused(tmp_path):
    class Pooled(SqliteStore):
        def close(self):
            pass

    store = Pooled(tmp_path / "pooled")
    try:
        result = restart(lambda name: store)
        assert result.status == "fail" and "same object twice" in result.detail, result
    finally:
        SqliteStore.close(store)


def test_failed_close(tmp_path):
    class FlushFailed(SqliteStore):
        closes = 0

        def close(self):
            super().close()
            FlushFailed.closes += 1
            if FlushFailed.closes == 1:
                raise OSError("cannot flush")

    result = restart(lambda name: FlushFailed(tmp_path / name))
    assert result.status == "fail" and "close failed" in result.detail, result


def test_last_close(tmp_path):
    class NoFlush(SqliteStore):
        def close(self):
            super().close()
            raise OSError("cannot flush")

    result, = run_store_contract(lambda name: NoFlush(tmp_path / name), only=["CW-STO-04"]).results
    assert result.status == "fail" and "close failed" in result.detail, result


@pytest.mark.parametrize("change", ["clock", "subject"])
def test_neighbour(change):
    class LastClock(MemoryStore):
        def bind_clock(self, audience, clock):
            self._clocks[audience] = (clock,)

    class AllSubjects(MemoryStore):
        def marks_since(self, tenant, principal_id, subject, since):
            return super().marks_since(tenant, principal_id, None, since)

    kind, check, words = {
        "clock": (LastClock, "CW-STO-07", "bound clock was accepted"),
        "subject": (AllSubjects, "CW-STO-07", "marks_since"),
    }[change]
    result, = run_store_contract(lambda name: kind(), only=[check]).results
    assert result.status == "fail" and words in result.detail, result
