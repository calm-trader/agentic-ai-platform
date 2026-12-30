"""Proofs of progress, coverage and scope in the store checks."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

import conform_kit
from causeway.conformance import STORE_CHECKS, CheckResult, run_store_contract
from causeway.conformance import _store_bench as bench
from causeway.conformance._evidence import disposal
from causeway.conformance.bench import Case, Failed
from causeway.errors import ConfigurationError, StoreUnavailable
from causeway.evidence import events
from causeway.stores import MemoryStore, SqliteStore


def _check(number: int, kind: type[MemoryStore] = MemoryStore) -> CheckResult:
    report = run_store_contract(lambda name: kind(), only=[f"CW-STO-{number:02}"])
    (result,) = report.results
    return result


def _busy() -> None:
    raise StoreUnavailable("busy")


def test_one_winner() -> None:
    assert bench.winners("race", [_busy, lambda: None]) == 1


def test_no_winner() -> None:
    with pytest.raises(Failed, match="no winner"):
        bench.winners("race", [_busy, _busy])


@pytest.mark.parametrize(("number", "operation"), [
    (1, "create_action"), (2, "create_action"), (3, "move_action"),
    (10, "begin_action"), (15, "begin_action"), (18, "append"),
])
def test_all_workers_busy(number: int, operation: str, monkeypatch: pytest.MonkeyPatch) -> None:
    operation_fn = getattr(MemoryStore, operation)
    owner = threading.current_thread()

    def busy(*args: Any, **kwargs: Any) -> Any:
        if threading.current_thread() is not owner:
            _busy()
        return operation_fn(*args, **kwargs)

    monkeypatch.setattr(MemoryStore, operation, busy)
    result = _check(number)
    assert result.status == "fail" and "no winner" in result.detail


def test_normal_pages() -> None:
    assert _check(24).status == "pass"


@pytest.mark.parametrize("change", ["missing", "wrong"])
def test_short_pages(change: str) -> None:
    class Short(MemoryStore):
        count = 0

        def append(self, draft: Any) -> Any:
            self.count += 1
            if self.count > 20:
                if change == "missing":
                    return self.events()[-1]
                draft = replace(draft, actor="other")
            return super().append(draft)

    result = _check(24, Short)
    assert result.status == "fail" and "missing, double or out of order" in result.detail


@pytest.mark.parametrize("change", ["missing", "duplicate", "reordered"])
def test_partial_overview(change: str) -> None:
    class Partial(MemoryStore):
        def overview(self, statuses: Any) -> Any:
            rows = super().overview(statuses)
            if len(statuses) <= 2:
                return rows
            if change == "missing":
                return ()
            if change == "duplicate":
                return (*rows, rows[-1])
            return rows[::-1]

    result = _check(25, Partial)
    assert result.status == "fail" and "overview()" in result.detail


def test_memory_scope() -> None:
    result = _check(25)
    assert result.status == "pass" and "one connection was tested" in result.detail
    assert "second connection" not in result.detail
    for number in (2, 7):
        assert "connections" not in _check(number).detail


def test_durable_scope(tmp_path: Path) -> None:
    report = run_store_contract(lambda name: SqliteStore(tmp_path / name), only=["CW-STO-25"])
    (result,) = report.results
    assert result.status == "pass" and "second connection was noticed" in result.detail


def test_normal_swap() -> None:
    assert _check(21).status == "pass"


@pytest.mark.parametrize("change", ["saved", "stale", "event", "state", "race"])
def test_swap_result(change: str) -> None:
    class Wrong(MemoryStore):
        def swap_run(self, run_id: str, state: Any, *, was: Any, event: Any = None) -> Any:
            if event is not None and change == "event":
                event = replace(event, event_type=events.RUN_STARTED)
            if event is not None and change == "state":
                state = {"status": "running"}
            saved = super().swap_run(run_id, state, was=was, event=event)
            if change == "race" and run_id.startswith("run-raced"):
                return int(saved)
            if event is not None and change == ("saved" if saved else "stale"):
                return False if saved else None
            return saved

    result = _check(21, Wrong)
    assert result.status == "fail" and "swap" in result.detail


def test_public_inventory() -> None:
    with patch.dict(bench.STORE_CHECKS), pytest.raises(TypeError):
        STORE_CHECKS["CW-STO-01"] = STORE_CHECKS["CW-STO-02"]


def test_registration() -> None:
    with patch.dict(bench.STORE_CHECKS, clear=True):
        bench.promise("CW-STO-01", "first")(lambda place: "worked")
        assert STORE_CHECKS["CW-STO-01"][0] == "first"


def test_duplicate_promise() -> None:
    with patch.dict(bench.STORE_CHECKS, clear=True):
        bench.promise("CW-STO-01", "first")(lambda place: "worked")
        with pytest.raises(ConfigurationError, match="CW-STO-01: duplicate"):
            bench.promise("CW-STO-01", "second")(lambda place: "worked")
        assert STORE_CHECKS["CW-STO-01"][0] == "first"


@pytest.mark.parametrize("change", ["empty", "missing", "extra"])
def test_incomplete_inventory(change: str) -> None:
    with patch.dict(bench.STORE_CHECKS):
        if change == "empty":
            bench.STORE_CHECKS.clear()
        elif change == "missing":
            bench.STORE_CHECKS.pop("CW-STO-03")
        else:
            bench.STORE_CHECKS["other"] = STORE_CHECKS["CW-STO-03"]
        with pytest.raises(ConfigurationError, match=r"store checks: .*register"):
            run_store_contract(lambda name: MemoryStore(), only=())


def test_observed_inventory() -> None:
    report = run_store_contract(lambda name: MemoryStore())
    assert report.ok
    first, *rest = report.results
    for results in (
        (first, first, *rest),
        tuple(rest),
        (replace(first, status="not_applicable"), *rest),
        (replace(first, detail=""), *rest),
    ):
        partial = replace(report, results=results)
        assert not partial.ok and not partial.as_document()["ok"]


def test_stuck_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(bench, "WAIT_SECONDS", 0.1, raising=False)
    try:
        with pytest.raises(Failed, match="deadline"):
            bench.together([lambda: release.wait(2), lambda: None])
    finally:
        release.set()


class Busy(MemoryStore):
    permanent = False

    def __init__(self) -> None:
        super().__init__()
        self.writer = threading.local()

    def append(self, draft: Any) -> Any:
        self.writer.count = getattr(self.writer, "count", 0) + 1
        if self.writer.count > 5000:
            raise RuntimeError("fixture stopped retries")
        if self.permanent or self.writer.count <= 2:
            _busy()
        return super().append(draft)


def test_transient_busy() -> None:
    result = _check(5, Busy)
    assert result.status == "pass" and "24 events" in result.detail


def test_busy_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bench, "WAIT_SECONDS", 0.1, raising=False)
    monkeypatch.setattr(Busy, "permanent", True)
    result = _check(5, Busy)
    assert result.status == "fail" and "deadline" in result.detail


def _member() -> Case:
    spec = conform_kit.build()
    return Case(spec, spec.capabilities[0], spec.samples[0])


def test_dated_disposal() -> None:
    result = disposal(_member())
    assert "cutoff " in result and "on hold" in result


def test_missing_proposal(monkeypatch: pytest.MonkeyPatch) -> None:
    read = MemoryStore.events

    def hidden(self: MemoryStore, **kwargs: Any) -> Any:
        rows = read(self, **kwargs)
        if kwargs.get("run_id"):
            return tuple(row for row in rows if row.event_type != events.ACTION_PROPOSED)
        return rows

    monkeypatch.setattr(MemoryStore, "events", hidden)
    with pytest.raises(Failed, match="one proposal"):
        disposal(_member())


def test_no_changed_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    start = MemoryStore.use_default_retention

    def once(self: Any, *args: Any, **kwargs: Any) -> None:
        if getattr(self, "started", False):
            raise RuntimeError("a fixture changed a live schedule")
        start(self, *args, **kwargs)
        self.started = True

    monkeypatch.setattr(MemoryStore, "use_default_retention", once)
    assert _check(19).status == "pass"
    assert "cutoff " in disposal(_member())


def test_two_state_overview() -> None:
    class Double(MemoryStore):
        def overview(self, statuses: Any) -> Any:
            rows = super().overview(statuses)
            return (*rows, *rows) if len(statuses) == 2 else rows

    result = _check(25, Double)
    assert result.status == "fail" and "two states" in result.detail


def test_busy_without_a_commit() -> None:
    class Lied(MemoryStore):
        claimed = threading.Event()

        def move_action(self, *args: Any, **kwargs: Any) -> Any:
            if threading.current_thread() is threading.main_thread():
                return super().move_action(*args, **kwargs)
            with self._lock:
                if self.claimed.is_set():
                    _busy()
                self.claimed.set()
                return self.action(args[0])

    result = _check(3, Lied)
    assert result.status == "fail" and "winner" in result.detail


def test_date_with_a_period() -> None:
    case = _member()
    profile = case.spec.profile
    planned = tuple(replace(row, days=5) for row in profile.retention)
    scheduled = replace(case.spec, profile=replace(profile, retention=planned))
    words = disposal(replace(case, spec=scheduled))
    assert "cutoff " in words and "on hold" in words and "test schedule" not in words


def test_before_disposal(monkeypatch: pytest.MonkeyPatch) -> None:
    read = MemoryStore.protected

    def unreadable(self: MemoryStore, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("reason") == "check disposal" and not any(
            row.event_type == events.PROTECTED_DISPOSED for row in self.events()
        ):
            from causeway.errors import ContractViolation

            raise ContractViolation("missing detail")
        return read(self, *args, **kwargs)

    monkeypatch.setattr(MemoryStore, "protected", unreadable)
    with pytest.raises(Failed, match="before disposal"):
        disposal(_member())


def test_forwarded_disposal() -> None:
    class Forward:
        __slots__ = ("target",)

        def __init__(self) -> None:
            self.target = MemoryStore()

        def __getattr__(self, key: str) -> Any:
            if key.startswith("_"):
                raise AttributeError(key)
            return getattr(self.target, key)

    result, = run_store_contract(lambda _: Forward(), only=["CW-STO-19"]).results
    assert result.status == "pass", result.detail


@pytest.mark.parametrize("number", [17, 19, 20])
def test_real_history(number: int) -> None:
    assert _check(number).status == "pass"


@pytest.mark.parametrize("fault", ["last", "reversed", "duplicate"])
def test_subject_history(fault: str) -> None:
    class Short(MemoryStore):
        def events(self, **filters: Any) -> Any:
            rows = super().events(**filters)
            if not filters.get("subject_ref"):
                return rows
            if fault == "last":
                return rows[-1:]
            return rows[::-1] if fault == "reversed" else (*rows, *rows)

    result = _check(20, Short)
    assert result.status == "fail" and "events()" in result.detail


@pytest.mark.parametrize("include", [True, False])
def test_review_history(include: bool) -> None:
    class Wrong(MemoryStore):
        def approvals(self, **filters: Any) -> Any:
            return super().approvals(**(filters | {"include_answered": include}))

    result = _check(17, Wrong)
    assert result.status == "fail" and "answered" in result.detail


@pytest.mark.parametrize("period", [2, None])
@pytest.mark.parametrize("fault", ["detail", "action"])
def test_damaged_refusal(period: int | None, fault: str) -> None:
    from causeway.errors import ContractViolation

    class Damaged(MemoryStore):
        damage = False

        def use_default_retention(self, name: str, **kwargs: Any) -> None:
            self.minimum = kwargs["days"][name]
            super().use_default_retention(name, **kwargs)

        def dispose(self, **kwargs: Any) -> int:
            try:
                return super().dispose(**kwargs)
            except ContractViolation:
                if self.minimum == period and self.actions():
                    self.damage = True
                raise

        def protected(self, *args: Any, **kwargs: Any) -> Any:
            content = super().protected(*args, **kwargs)
            return {} if self.damage and fault == "detail" else content

        def action(self, action_id: str) -> Any:
            row = super().action(action_id)
            return replace(row, written={}) if self.damage and fault == "action" else row

    result = _check(19, Damaged)
    assert result.status == "fail" and "disposal" in result.detail


def test_vote_before_next_write() -> None:
    class Stale(MemoryStore):
        voted = None

        def add_vote(self, *args: Any, **kwargs: Any) -> None:
            super().add_vote(*args, **kwargs)
            self.voted = self.head()

        def approvals(self, **filters: Any) -> Any:
            if self.head() == self.voted:
                filters["include_answered"] = True
            return super().approvals(**filters)

    result = _check(17, Stale)
    assert result.status == "fail" and "answered" in result.detail


def test_short_run_history() -> None:
    class Short(MemoryStore):
        def events(self, **filters: Any) -> Any:
            rows = super().events(**filters)
            return rows[:1] if filters.get("run_id") else rows

    result = _check(20, Short)
    assert result.status == "fail" and "events()" in result.detail


@pytest.mark.parametrize("empty", [True, False])
def test_unreadable_payment(empty: bool) -> None:
    from causeway.errors import ContractViolation

    class Unreadable(MemoryStore):
        def protected(self, *args: Any, **kwargs: Any) -> Any:
            if len(self.actions()) == 1:
                if empty:
                    return {}
                raise ContractViolation("not available")
            return super().protected(*args, **kwargs)

    result = _check(19, Unreadable)
    assert result.status == "fail" and "before disposal" in result.detail
