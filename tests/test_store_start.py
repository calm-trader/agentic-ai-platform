"""Rules shared by both stores, including decisions made by another worker."""

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from causeway.contracts.identity import DataClass
from causeway.contracts.limits import LimitScope
from causeway.contracts.store import ActionStatus, Store
from causeway.errors import ContractViolation, LimitReached, PolicyDenied
from causeway.evidence import events
from causeway.stores import SqliteStore
from store_helpers import NOW, SUBJECT, begin, check, draft, move, proposed, record

S = ActionStatus


@pytest.mark.parametrize("stored,current", [("one", "two"), ("", "two"), ("one", ""), ("", "")])
def test_only_the_proposed_build_can_start(store: Store, stored: str, current: str) -> None:
    item = record(build=stored)
    store.create_action(item, proposed(item))
    before = store.head()
    with pytest.raises(PolicyDenied, match="ask again") as caught:
        begin(store, item, build=current)
    assert caught.value.reason_code == "stale_code"
    assert store.head() == before


def test_shared_money_total(store: Store) -> None:
    first = record(capability="refund", build="one")
    second = record(resource="ACCT-9", build="one")
    for item in (first, second):
        store.create_action(item, proposed(item))
    begin(store, first, build="one")
    limit = check(second, LimitScope.RESOURCE, max_amount=Decimal(60))
    with pytest.raises(LimitReached, match="resource amount"):
        begin(store, second, limits=[replace(limit, capability=None)], build="one")
    begin(store, second, limits=[limit], build="one")


@pytest.mark.parametrize("via", [S.STARTED, S.UNKNOWN, S.UNVERIFIED])
def test_part_done_holds_the_key_and_counts(store: Store, via: S) -> None:
    item = record(idempotency_key="one", build="one")
    store.create_action(item, proposed(item))
    begin(store, item, build="one")
    if via is not S.STARTED:
        move(store, item, via, was=S.STARTED)
    done = move(store, item, S.PART_DONE, was=via)
    assert store.action_by_key(
        tenant="northwind", capability="pay", principal_id="p.moreau", key="one"
    ) == done
    assert store.spend([check(item, max_count=1)], now=NOW)["p.moreau"] == (item.intent.amount, 1)


def test_a_live_run_is_needed_to_reserve(store: Store) -> None:
    assert store.swap_run("person/day", {"used": 1}, was=None, alive="r")
    store.save_run("r", {"status": "completed"})
    with pytest.raises(PolicyDenied, match="ended") as caught:
        store.swap_run("person/day", {"used": 2}, was={"used": 1}, alive="r")
    assert caught.value.reason_code == "run_ended"
    assert store.load_run("person/day") == {"used": 1}


def test_marks_follow_the_first_owner_and_the_time_of_each_read(store: Store) -> None:
    store.append(draft(events.DELEGATION_MINTED, subject_ref=SUBJECT))
    store.add_run_labels("run-1", frozenset({"old"}))
    store.raise_run_class("run-1", DataClass.REGULATED)
    store.append(draft(events.DELEGATION_MINTED, actor="other"))
    since = store.events()[-1].recorded_at
    store.add_run_labels("run-1", frozenset({"new"}))
    store.raise_run_class("run-1", DataClass.INTERNAL)
    store.append(draft(events.DELEGATION_MINTED, run_id="other"))
    store.add_run_labels("other", frozenset({"any"}))
    store.save_run("run-1", {"status": "completed"})
    nobody = store.marks_since("northwind", "p.moreau", None, since)
    assert nobody == ({"new", "any"}, DataClass.INTERNAL)
    assert store.marks_since("northwind", "p.moreau", SUBJECT, since) == nobody
    assert store.marks_since("northwind", "p.moreau", "a" * 64, since)[0] == {"any"}
    assert store.marks_since("northwind", "other", None, since) == (set(), DataClass.PUBLIC)
    assert store.marks_since("south", "p.moreau", None, since) == (set(), DataClass.PUBLIC)


def test_stamp_never_shares_environments(store: Store) -> None:
    store.stamp("first", "production", frozenset())
    store.stamp("second", "production", frozenset({"first"}))
    for app, env in (("second", "production"), ("first", "sandbox")):
        with pytest.raises(ContractViolation, match="belongs to first in production"):
            store.stamp(app, env, frozenset({app}))


def test_another_connection_sees_the_marks_and_stamp(tmp_path: Path) -> None:
    path = tmp_path / "shared.db"
    with SqliteStore(path, clock=lambda: NOW) as first, SqliteStore(path) as other:
        first.stamp("first", "sandbox", frozenset())
        with pytest.raises(ContractViolation, match="use a separate store"):
            other.stamp("second", "sandbox", frozenset())
        first.append(draft(events.DELEGATION_MINTED))
        first.add_run_labels("run-1", frozenset({"name"}))
        first.raise_run_class("run-1", DataClass.REGULATED)
        assert other.marks_since("northwind", "p.moreau", SUBJECT, NOW) == (
            {"name"}, DataClass.REGULATED
        )
        assert other.marks_since("northwind", "p.moreau", None, NOW + timedelta(seconds=1)) == (
            set(), DataClass.PUBLIC
        )


def test_store_sharing_needs_an_exact_name(store: Store) -> None:
    store.stamp("orders", "sandbox", frozenset())
    with pytest.raises(ContractViolation, match="frozenset"):
        store.stamp("other", "sandbox", "orders-test")


def test_a_failed_first_start_does_not_take_the_store(store: Store) -> None:
    start = draft(
        events.PLATFORM_STARTED, run_id=events.PLATFORM,
        payload={"app": "orders", "environment": "sandbox", "extra": "wrong"},
    )
    with pytest.raises(ContractViolation, match="extra"):
        store.use_default_retention("default", start=start)
    store.stamp("other", "production", frozenset())


def test_an_old_worker_cannot_start_after_a_build_was_recorded(store: Store) -> None:
    item = record(build="")
    store.create_action(item, proposed(item))
    store.append(draft(
        events.PLATFORM_STARTED, run_id=events.PLATFORM,
        payload={"app": "orders", "environment": "sandbox", "code": ["a", "b", "c"]},
    ))
    with pytest.raises(PolicyDenied, match="ask again") as caught:
        begin(store, item, build="")
    assert caught.value.reason_code == "stale_code"


def test_second_read_refreshes_marks(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    now = NOW
    monkeypatch.setattr(store, "_clock", lambda: now)
    store.append(draft(events.DELEGATION_MINTED, subject_ref=SUBJECT))
    for hour in (0, 23):
        now = NOW + timedelta(hours=hour)
        store.add_run_labels("run-1", frozenset({"personal"}))
        store.raise_run_class("run-1", DataClass.REGULATED)
    now = NOW + timedelta(hours=46)
    since = now - timedelta(hours=24)
    assert store.marks_since("northwind", "p.moreau", SUBJECT, since) == (
        {"personal"}, DataClass.REGULATED
    )


def test_new_file_has_the_current_version(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    path = tmp_path / "new.db"
    SqliteStore(path).close()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (10,)


def test_statement_rechecks_an_open_return(store: Store) -> None:
    tags = frozenset({"order"})
    source = replace(record(), compensation="return", undo_tags=tags)
    undo = replace(record(capability="return"), undo_tags=tags)
    say = record(capability="say.paid", arguments={"action": source.intent.action_id})
    for item in (source, undo, say):
        store.create_action(item, proposed(item))
    begin(store, source)
    move(store, source, S.SUCCEEDED, was=S.STARTED)
    begin(store, undo)
    with pytest.raises(PolicyDenied, match=r"undo is still open.*cite a current action"):
        begin(store, say)
    assert store.action(say.intent.action_id).status is S.PROPOSED


@pytest.mark.parametrize("new_first", [True, False])
def test_retry_across_names_and_subjects(store: Store, new_first: bool) -> None:
    old = replace(record(idempotency_key="old-key", subject="one"), subject_tag="a" * 64)
    new = replace(record(capability="repay", idempotency_key="new-key", subject="two"),
                  former_tags={"pay": ("old-key", "written")}, subject_tag="b" * 64)
    first, later = (new, old) if new_first else (old, new)
    store.create_action(first, proposed(first))
    move(store, first, S.DENIED)
    say = record(capability="say.failed", arguments={"action": first.intent.action_id})
    store.create_action(say, proposed(say))
    store.create_action(later, proposed(later))
    with pytest.raises(PolicyDenied, match="cite the later action"):
        begin(store, say)
    assert store.action_history(store.action(first.intent.action_id)).retried


@pytest.mark.parametrize("old", ["pay", "$pay"])
def test_another_family_cannot_retry_the_same_words(
    monkeypatch: pytest.MonkeyPatch, old: str,
) -> None:
    from causeway.contracts.store import ActionRecord
    from causeway.stores import MemoryStore, codec

    store = MemoryStore()
    first = replace(record(capability=old), subject_tag=SUBJECT, written_tag="same")
    store.create_action(first, proposed(first))
    denied = move(store, first, S.DENIED)
    other = replace(record(capability="lend"), subject_tag=SUBJECT, written_tag="same")
    store.create_action(other, proposed(other))
    loads = codec.loads
    read = []

    def counted(text: str, kind: type[ActionRecord]) -> ActionRecord:
        item = loads(text, kind)
        if kind is ActionRecord:
            read.append(item.intent.capability)
        return item

    monkeypatch.setattr(codec, "loads", counted)
    assert not store.action_history(denied).retried
    retry = replace(record(capability="repay"), subject_tag=SUBJECT, written_tag="same",
                    former_tags={old: (None, "old")})
    store.create_action(retry, proposed(retry))
    assert store.action_history(denied).retried
    assert "lend" not in read


def test_a_report_can_finish_while_an_open_action_closes(store: Store) -> None:
    first = replace(record(), compensation="return")
    later = record(capability="return")
    other = replace(record(), compensation="return")
    for item in (first, later, other):
        store.create_action(item, proposed(item))
    snapshot = begin(store, first)
    begin(store, other)
    begin(store, later)
    move(store, first, S.NOT_EXECUTED, was=S.STARTED)
    # The report read the open action before the other worker closed it.
    assert store.action_history(snapshot).undo == "open"


def test_quick_answers_match_the_full_history() -> None:
    from random import Random

    from causeway.contracts.risk import Touches
    from causeway.contracts.store import asked_again, undo_states
    from causeway.stores import MemoryStore
    from causeway.stores._rules import check_payment
    from store_helpers import SIGNER, receipt_for, started

    def names(name: str, recorded: str | None) -> frozenset[str]:
        declared = {"pay": {"back"}, "send": {"back", "restore"}, "back": {"undo_back"}}
        return frozenset(declared.get(name, set()) | ({recorded} if recorded else set()))

    def answer(call: Callable[..., None], *args: object) -> str:
        try:
            call(*args)
        except PolicyDenied as why:
            return why.reason_code
        return ""

    seen: set[object] = set()
    stopped = 0
    for seed in range(40):
        rng = Random(seed)
        store = MemoryStore(clock=lambda: NOW)
        store.use_default_retention("short", tag=SIGNER.tag)
        for n in range(24):
            subject = rng.randrange(3)
            tag = f"{subject:064x}"
            resource = rng.choice(["a", "b", "A", None])
            capability = rng.choice(["pay", "send", "back", "restore", "undo_back", "other"])
            item = replace(
                record(subject=f"member-{subject}", capability=capability, resource=resource,
                       amount=Decimal(rng.choice([5, 10])), idempotency_key=None),
                subject_tag=tag, touches=frozenset({Touches.MONEY}),
                resource_tag=f"tag-{str(resource).lower()}" if resource else "",
                written_tag=rng.choice(["w1", "w2", ""]),
                former_tags={"pay": (None, "tag")} if capability == "send" else {},
                compensation="restore" if capability == "pay" and rng.random() < 0.3 else None,
                undo_tags=frozenset({str(resource).lower()}) if resource else frozenset(),
            )
            store.create_action(item, proposed(item))
            history = store.actions()

            open_now = [r for r in history if r.status is S.STARTED]
            full = answer(check_payment, item.intent, open_now)
            assert answer(store.check_payment, item.intent) == full, (seed, n)
            stopped += bool(full)
            if full or rng.random() < 0.15:
                move(store, item, S.DENIED, was=S.PROPOSED)
                continue
            begin(store, item, now=NOW - timedelta(hours=30 - n),
                  event=replace(started(item), subject_ref=tag))
            after = rng.choice([S.SUCCEEDED] * 5 + [S.NOT_EXECUTED, None])
            if after is not None:
                move(store, item, after, was=S.STARTED,
                     receipt=receipt_for(item) if after is S.SUCCEEDED else None)
        history = store.actions()
        states = undo_states(history, names)
        for source in history:
            got, name = store.action_history(source, names), source.intent.action_id
            if source.status in (S.DENIED, S.NOT_EXECUTED):
                assert got.retried == asked_again(source, history), (seed, name)
                seen.add(got.retried)
            else:
                assert (got.undo, got.shared_return) == (
                    states[name], name in states.shared), (seed, name)
                seen.add(got.undo)
    assert len(seen) >= 5 and stopped > 20, (seen, stopped)
