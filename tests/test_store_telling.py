"""A state and the event that tells it go together, and both can be watched.

``CW-STO-23`` to ``25`` attack any store with this. Here is what they cannot see: how the
shipped stores do it, and what a person reads in the event of a switch.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

from causeway.conformance import run_store_contract
from causeway.contracts.store import ONLY_WITH_ITS_CHANGE, TELLS_STATE, ActionStatus
from causeway.errors import ContractViolation
from causeway.evidence import events
from causeway.stores import MemoryStore, SqliteStore, _sql
from store_helpers import NOW, asked, begin, draft, move, record, told

S = ActionStatus


@pytest.mark.parametrize("kind", [MemoryStore, SqliteStore])
def test_a_state_cannot_change_without_its_event(kind: Any, tmp_path: Path) -> None:
    def opened(name: str) -> Any:
        return kind() if kind is MemoryStore else kind(tmp_path / f"{name}.db")

    checks = ["CW-STO-03", "CW-STO-09", "CW-STO-23"]
    report = run_store_contract(opened, only=checks)
    assert not report.failures, report.as_text()


def test_the_table_of_moves_names_real_events() -> None:
    """``contracts.store`` cannot import the names, so it spells them."""
    assert set(events.OPEN_FIELDS) >= ONLY_WITH_ITS_CHANGE | TELLS_STATE


def test_a_success_cannot_be_written_down_by_itself(store: Any) -> None:
    item = record()
    store.create_action(item, asked(item))
    before = store.head()
    for alone in (
        told(item, S.STARTED, S.SUCCEEDED),
        told(item, S.STARTED, S.UNKNOWN),
        draft(events.VOTE_CAST, action_id=item.intent.action_id),
    ):
        with pytest.raises(ContractViolation):
            store.append(alone)
        with pytest.raises(ContractViolation):
            store.swap_run("run-1", {"status": "running"}, was=None, event=alone)
    assert store.head() == before and store.load_run("run-1") is None


# -- paging ------------------------------------------------------------------------


def test_a_page_starts_where_it_should_and_reads_nothing_before(store: Any) -> None:
    for number in range(20):
        store.append(draft(events.RUN_STARTED, f"run-{number % 2}"))
    for filters in ({}, {"run_id": "run-1"}):
        asked_for: list[str] = []
        store._db.set_trace_callback(asked_for.append)
        page = store.events(after=15, limit=2, **filters)
        store._db.set_trace_callback(None)
        assert [e.sequence for e in page] == ([16, 17] if not filters else [16, 18])
        (query,) = [text for text in asked_for if "FROM events" in text]
        (plan,) = [row[3] for row in store._db.execute(f"EXPLAIN QUERY PLAN {query}")]
        assert plan.startswith("SEARCH") and "rowid>?" in plan, plan


def test_a_list_of_open_actions_does_not_load_their_content(
    store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    items = [record(), record()]
    for item in items:
        store.create_action(item, asked(item))
    begin(store, items[0])

    def loads(*_: Any) -> Any:
        raise AssertionError("the content was loaded")

    monkeypatch.setattr(_sql.codec, "loads", loads)
    (line,) = store.overview({S.STARTED})
    assert (line.action_id, line.since, line.capability_version) == (
        items[0].intent.action_id,
        NOW,
        "1.0.0",
    )


# -- who else is there -------------------------------------------------------------


def test_a_store_knows_whether_it_is_alone(tmp_path: Path) -> None:
    path = tmp_path / "s.db"
    with SqliteStore(path) as one:
        assert one.alone() and one.alone()
        with SqliteStore(path) as other:  # which has done nothing yet
            assert not one.alone() and not other.alone()
            other.append(draft(events.RUN_STARTED))
        assert one.alone()
        assert one._db is not None
        assert one._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        one.append(draft(events.RUN_STARTED))
        one.verify()


# -- switches ----------------------------------------------------------------------

LOOK_ALIKE = (
    "tenant:North West",
    "tenant:North_West",
    "tenant:North%20West",
    "tenant:North  West",
    "tenant:North\u00a0West",
    "tenant:North\tWest",
    "tenant:NorthWest",
    "tenant:North\u200bWest",
    "tenant:Zu\u0308rich",
    "tenant:Z\u00fcrich",
)


def test_no_two_switches_read_the_same_in_the_evidence(store: Any) -> None:
    for scope in LOOK_ALIKE:
        store.set_switch(scope, off=True, by="on-call", reason="drill")
        assert store.switched_off([scope]) == scope
    shown = [str(event.payload["scope"]) for event in store.events()]
    assert len(set(shown)) == len(LOOK_ALIKE)
    assert all(scope.isascii() and scope.isprintable() and " " not in scope for scope in shown)
    assert [unquote(scope) for scope in shown] == list(LOOK_ALIKE)
    assert shown[1] == "tenant:North_West", "an ordinary scope is written as it is"


def test_an_old_switch_with_a_space_can_still_be_lifted(store: Any) -> None:
    """It was set by a version that wrote another name into the event. The table had it right."""
    old = ("tenant:North West", "tenant:" + "\u00e9 " * 90)
    with store._transaction() as db:
        db.executemany("INSERT INTO switches VALUES (?)", [(scope,) for scope in old])
    for scope in old:
        store.set_switch(scope, off=False, by="on-call", reason="over")
        assert store.switched_off([scope]) is None
    assert str(store.events()[-1].payload["scope"]).startswith("sha256:")


def test_a_move_can_still_bring_other_events_of_its_own(store: Any) -> None:
    item = record()
    store.create_action(item, asked(item))
    begin(store, item)
    extra = draft(events.DISCLOSURE_RECORDED, action_id=item.intent.action_id)
    store.move_action(
        item.intent.action_id,
        expected=S.STARTED,
        to=S.UNKNOWN,
        events=[told(item, S.STARTED, S.UNKNOWN), extra],
    )
    move(store, item, S.NOT_EXECUTED, was=S.UNKNOWN)
    assert store.action(item.intent.action_id).status is S.NOT_EXECUTED


def test_a_count_cannot_stand_in_for_a_settlement(store: Any) -> None:
    item = record(items_argument="tags")
    store.create_action(item, asked(item))
    begin(store, item)
    move(store, item, S.UNKNOWN, was=S.STARTED)
    claim = told(item, S.UNKNOWN, S.SUCCEEDED,
                 payload={"items_done": 2, "landed": True, "verified": False})
    with pytest.raises(ContractViolation, match=r"count.*settle"):
        store.move_action(item.intent.action_id, expected=S.UNKNOWN, to=S.SUCCEEDED, events=[claim])
    assert store.action(item.intent.action_id).status is S.UNKNOWN


def test_reconciliation_counts_match_the_outcome(store: Any) -> None:
    from dataclasses import replace

    from store_helpers import receipt_for

    item = replace(record(items_argument="tags"), item_tags=("one", "two"))
    store.create_action(item, asked(item))
    begin(store, item)
    move(store, item, S.UNKNOWN, was=S.STARTED)
    receipt = replace(receipt_for(item), items=2, items_done=1, verified=True)
    with pytest.raises(ContractViolation, match=r"counts.*receipt"):
        move(store, item, S.SUCCEEDED, was=S.UNKNOWN, receipt=receipt)
    assert store.action(item.intent.action_id).status is S.UNKNOWN
