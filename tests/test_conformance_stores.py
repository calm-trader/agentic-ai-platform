"""The public store contract: the shipped stores keep it, and broken ones are caught.

Each broken store makes one mistake that real ones make. If a check stopped working, its
store would pass and the test here would fail.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from causeway.conformance import STORE_CHECKS, StoreReport, run_store_contract
from causeway.contracts.store import ChainHead
from causeway.errors import ContractViolation, KeyConflict
from causeway.stores import MemoryStore, SqliteStore

PAUSE = 0.01
"""What a network adds between two statements. It makes every race happen here."""


def test_the_shipped_stores_keep_every_promise(tmp_path: Path) -> None:
    report = run_store_contract(lambda name: SqliteStore(tmp_path / f"{name}.db"))
    assert report.ok, report.as_text()
    assert {result.status for result in report.results} == {"pass"}
    assert (report.store, report.kind, report.durable) == ("SqliteStore", SqliteStore, True)


def test_a_store_in_memory_is_asked_for_no_restart() -> None:
    report = run_store_contract(lambda name: MemoryStore())
    assert report.ok, report.as_text()
    left_out = [r.check_id for r in report.results if r.status == "not_applicable"]
    assert left_out == ["CW-STO-08"]
    assert "not durable" in report.as_text()


# -- stores with one mistake each -----------------------------------------------


class StoresInTwoSteps(SqliteStore):
    """Commits the action first and its events after."""

    def create_action(self, record: Any, events: Any) -> None:
        super().create_action(record, [])
        for event in events:
            self.append(event)


class ChecksKeysOutside(SqliteStore):
    """Looks for the key, then writes, and has no unique index behind it."""

    def _prepare(self, db: Any) -> None:
        super()._prepare(db)
        db.execute("DROP INDEX IF EXISTS actions_live_key")

    def create_action(self, record: Any, events: Any) -> None:
        intent = record.intent
        if intent.idempotency_key and self.action_by_key(
            tenant=intent.tenant,
            capability=intent.capability,
            principal_id=intent.principal_id,
            key=intent.idempotency_key,
        ):
            raise KeyConflict("held")
        time.sleep(PAUSE)
        super().create_action(record, events)

    def _holder(self, *_: Any) -> None:  # used inside the transaction
        return None

    def action_by_key(self, *, tenant: str, capability: str, principal_id: str, key: str) -> Any:
        with self._reading() as db:
            return SqliteStore._holder(db, tenant, capability, principal_id, key)


class MovesWhatItFinds(SqliteStore):
    """Compares outside the transaction and then moves from whatever is there."""

    def move_action(self, action_id: str, *, expected: Any, to: Any, **more: Any) -> Any:
        if self.action(action_id).status is not expected:
            raise ContractViolation("moved on")
        time.sleep(PAUSE)
        with self._lock:  # as one statement: UPDATE ... WHERE id = ?, without the status
            now = self.action(action_id).status
            while True:
                try:
                    return super().move_action(action_id, expected=now, to=to, **more)
                except ContractViolation:
                    found = self.action(action_id).status
                    if found is now:
                        raise
                    now = found


class CountsAnyVote(SqliteStore):
    """Files a vote under an item without comparing what was shown."""

    def add_vote(self, vote: Any, event: Any) -> None:
        item = self.approval(vote.approval_id)[0]
        same = {"action_digest": item.action_digest, "packet_digest": item.packet_digest}
        super().add_vote(replace(vote, **same), event)


class RemembersTheHead(SqliteStore):
    """Keeps the end of the chain in memory, where another server cannot change it."""

    _seen: ChainHead | None = None

    def append(self, event: Any) -> Any:
        stored = super().append(event)
        self._seen = ChainHead(stored.sequence, stored.event_hash)
        return stored

    def head(self) -> ChainHead:
        return self._seen or super().head()


class ReadsInSilence(SqliteStore):
    """Hands out protected detail and tells nobody."""

    def append(self, event: Any) -> Any:
        stored = super().append(event)
        self.__dict__.setdefault("kept", {})[stored.protected_ref] = event.protected
        return stored

    def protected(self, ref: str, *, reader: str, reason: str) -> Any:
        if not reader.strip() or not reason.strip():
            raise ContractViolation("who, and why?")
        return self.__dict__["kept"][ref]


class KeepsLabelsToItself(SqliteStore):
    """Counts what a run has read in the memory of one server."""

    def add_run_labels(self, run_id: str, labels: frozenset[str]) -> frozenset[str]:
        mine = self.__dict__.setdefault("mine", {})
        mine[run_id] = mine.get(run_id, frozenset()) | labels
        return frozenset(mine[run_id])


class ForgetsSwitches(SqliteStore):
    """Comes back from a restart with every switch on again."""

    def _prepare(self, db: Any) -> None:
        super()._prepare(db)
        db.execute("DELETE FROM switches")


BROKEN = {
    "CW-STO-01": StoresInTwoSteps,
    "CW-STO-02": ChecksKeysOutside,
    "CW-STO-03": MovesWhatItFinds,
    "CW-STO-04": CountsAnyVote,
    "CW-STO-05": RemembersTheHead,
    "CW-STO-06": ReadsInSilence,
    "CW-STO-07": KeepsLabelsToItself,
    "CW-STO-08": ForgetsSwitches,
}


def _broken(store: Callable[[Path], Any], folder: Path) -> StoreReport:
    return run_store_contract(lambda name: store(folder / f"{name}.db"))


@pytest.mark.parametrize("check_id", STORE_CHECKS)
def test_each_check_catches_a_store_that_breaks_it(check_id: str, tmp_path: Path) -> None:
    report = _broken(BROKEN[check_id], tmp_path)
    failed = {result.check_id: result.detail for result in report.failures}
    assert check_id in failed, report.as_text()
    assert "stopped on" not in failed[check_id]  # found by the check, not by an accident
    assert not report.ok


def test_memory_that_says_it_is_durable_is_caught() -> None:
    class Pretends(MemoryStore):
        durable = True  # type: ignore[assignment]

    report = run_store_contract(lambda name: Pretends())
    assert {"CW-STO-05", "CW-STO-07", "CW-STO-08"} <= {r.check_id for r in report.failures}


def test_a_factory_that_hands_out_one_object_is_not_two_connections(tmp_path: Path) -> None:
    held: dict[str, SqliteStore] = {}

    def same(name: str) -> SqliteStore:
        return held.setdefault(name, SqliteStore(tmp_path / f"{name}.db"))

    report = run_store_contract(same)
    assert not report.ok
    assert "same object twice" in report.as_text()


def test_a_store_that_does_not_open_passes_nothing() -> None:
    def down(name: str) -> Any:
        raise ConnectionError("no route")

    report = run_store_contract(down)
    assert not report.ok
    assert report.kind is None
    assert len(report.failures) == len(STORE_CHECKS)
