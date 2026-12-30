"""The public store contract: the shipped stores keep it, and broken ones are caught.

Each broken store makes one mistake that real ones make. If a check stopped working, its
store would pass and the test here would fail.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import conform_kit
from causeway.authority.signer import HmacSigner
from causeway.canonical import to_rfc3339
from causeway.conformance import (
    STORE_CHECKS,
    ConformanceReport,
    StoreReport,
    run_conformance,
    run_store_contract,
)
from causeway.conformance import _store_records as make
from causeway.contracts.human import ApprovalItem, DecisionOutcome, Vote
from causeway.contracts.identity import DataClass, Principal
from causeway.contracts.store import ActionRecord, ActionStatus, ChainHead
from causeway.errors import (
    CausewayError,
    ConfigurationError,
    ContractViolation,
    KeyConflict,
    PolicyDenied,
    ReplayDetected,
)
from causeway.evidence import events
from causeway.sdk.platform import Platform
from causeway.stores import MemoryStore, SqliteStore, _rules, codec
from store_helpers import facts_for

PAUSE = 0.05  # long enough for the other caller to arrive, also on a busy machine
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
        super().create_action(record, events[:1])
        for event in events[1:]:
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
            body = SqliteStore._holder(db, tenant, capability, principal_id, key)
        return body and codec.loads(body, ActionRecord)


class MovesWhatItFinds(SqliteStore):
    """Compares outside the transaction and then moves from whatever is there."""

    def move_action(self, action_id: str, *, revision: Any, **more: Any) -> Any:
        if self.action(action_id).revision != revision:
            raise ContractViolation("moved on")
        time.sleep(PAUSE)
        with self._lock:  # as one statement: UPDATE ... WHERE id = ?, without the status
            now = self.action(action_id).revision
            while True:
                try:
                    return super().move_action(action_id, revision=now, **more)
                except ContractViolation:
                    found = self.action(action_id).revision
                    if found == now:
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

    def protected(self, ref: str, *, reader: Principal, reason: str) -> Any:
        if not reason.strip() or reader.tenant != make.TENANT:
            raise ContractViolation("who, and why?")
        return self.__dict__["kept"][ref]


class TellsAnybody(SqliteStore):
    """Hands out protected detail without asking which tenant the reader belongs to."""

    def protected(self, ref: str, *, reader: Principal, reason: str) -> Any:
        return super().protected(ref, reader=replace(reader, tenant=make.TENANT), reason=reason)


class RefusesInSilence(SqliteStore):
    """Turns a reader of another tenant away, and tells nobody."""

    def protected(self, ref: str, *, reader: Principal, reason: str) -> Any:
        if reader.tenant != make.TENANT:
            raise ContractViolation("another tenant")
        return super().protected(ref, reader=reader, reason=reason)


class KeepsLabelsToItself(SqliteStore):
    """Counts what a run has read in the memory of one server."""

    def add_run_labels(self, run_id: str, labels: frozenset[str]) -> frozenset[str]:
        mine = self.__dict__.setdefault("mine", {})
        mine[run_id] = mine.get(run_id, frozenset()) | labels
        return frozenset(mine[run_id])


class KeepsTheClassToItself(SqliteStore):
    """Knows only on one server which class a run has read."""

    def raise_run_class(
        self, run_id: str, data_class: DataClass = DataClass.PUBLIC
    ) -> DataClass:
        mine = self.__dict__.setdefault("classes", {})
        mine[run_id] = max(mine.get(run_id, data_class), data_class, key=lambda item: item.rank)
        return DataClass(mine[run_id])


class TakesTheLastClass(SqliteStore):
    """Writes the newest class over a higher one."""

    def raise_run_class(
        self, run_id: str, data_class: DataClass = DataClass.PUBLIC
    ) -> DataClass:
        if data_class is not DataClass.PUBLIC:
            with self._transaction() as db:
                db.execute("DELETE FROM run_classes WHERE run_id = ?", (run_id,))
        return super().raise_run_class(run_id, data_class)


class ForgetsSwitches(SqliteStore):
    """Comes back from a restart with every switch on again."""

    def _prepare(self, db: Any) -> None:
        super()._prepare(db)
        db.execute("DELETE FROM switches")


class FlipsSwitchesInSilence(SqliteStore):
    """Turns something off and does not say who did."""

    def set_switch(self, scope: str, *, off: bool, by: str, reason: str) -> None:
        _rules.check_switch(scope)
        sql = "INSERT OR IGNORE INTO switches VALUES (?)"
        with self._transaction() as db:
            db.execute(sql if off else "DELETE FROM switches WHERE scope = ?", (scope,))


# -- begin_action ---------------------------------------------------------------


def forgets(code: str) -> type[SqliteStore]:
    """A store that leaves out the one check that would refuse with ``code``."""

    class Forgets(SqliteStore):
        def _save_action(self, db: Any, record: ActionRecord) -> ActionRecord:
            # Forget the denial at vote time as well as at the start.
            if code == "approval_denied" and record.reason_code == code:
                return record
            return super()._save_action(db, record)

        def _still_holds(self, db: Any, record: Any, approval_id: Any, conditions: Any) -> Any:
            try:
                return super()._still_holds(db, record, approval_id, conditions)
            except CausewayError as exc:
                if exc.reason_code != code:
                    raise
                return conditions.clock(), ()

    Forgets.__name__ = f"Forgets_{code}"
    return Forgets


def misreads(
    *,
    record: Callable[[Any, Any], Any] = lambda record, approval_id: record,
    item: Callable[[Any], Any] = lambda item: item,
    votes: Callable[[Any], Any] = lambda votes: votes,
    conditions: Callable[[Any], Any] = lambda conditions: conditions,
) -> type[SqliteStore]:
    """A store that makes every check, and has one thing wrong in what it checks."""

    class Misreads(SqliteStore):
        starting = False

        def _still_holds(self, db: Any, stored: Any, approval_id: Any, asked: Any) -> Any:
            self.starting = True
            try:
                seen = record(stored, approval_id)
                return super()._still_holds(db, seen, approval_id, conditions(asked))
            finally:
                self.starting = False

        def _load_approval(self, db: Any, approval_id: str) -> Any:  # type: ignore[override]
            found, spent = SqliteStore._load_approval(db, approval_id)
            return (item(found) if self.starting else found), spent

        def _votes(self, db: Any, approval_id: str) -> Any:  # type: ignore[override]
            found = SqliteStore._votes(db, approval_id)
            return votes(found) if self.starting else found

    return Misreads


def quorum(number: int) -> Callable[[Any], Any]:
    return lambda item: replace(item, requirement=replace(item.requirement, quorum=number))


ANY_VOTE_IS_FRESH = misreads(
    votes=lambda votes: [replace(v, expires_at=v.expires_at + timedelta(days=1)) for v in votes]
)
A_REVIEW_WILL_DO = misreads(item=lambda item: replace(item, after_the_fact=False))
NO_APPROVAL_NEEDED = misreads(
    record=lambda record, approval_id: record
    if approval_id
    else replace(record, approval_id=None, facts=facts_for(ActionStatus.PROPOSED))
)
ONE_SWITCH_ONLY = misreads(conditions=lambda asked: replace(asked, switches=asked.switches[:1]))
ONE_TICK_TOO_LONG = misreads(
    conditions=lambda asked: replace(
        asked,
        facts_expire_at=asked.facts_expire_at and asked.facts_expire_at + timedelta(microseconds=1),
    )
)


class LooksBeforehand(SqliteStore):
    """Checks everything, and then starts in a transaction that checks nothing."""

    def begin_action(self, action_id: str, *, revision: Any, approval_id: Any, **more: Any) -> Any:
        conditions, event = more.pop("conditions"), more.pop("event")
        with self._reading() as db:
            record = self._load_action(db, action_id)
            if record.reason_code == "approval_denied":
                raise PolicyDenied("denied", reason_code=record.reason_code)
            if record.revision != revision:
                raise ReplayDetected("moved on")
            now, _ = self._still_holds(db, record, approval_id, conditions)
        time.sleep(PAUSE)
        begun = replace(record, facts=facts_for(ActionStatus.STARTED), updated_at=now, **more)
        if approval_id is not None:
            begun = replace(begun, approval_id=approval_id)
        with self._transaction() as db:
            db.execute("UPDATE approvals SET spent = 1 WHERE approval_id = ?", (approval_id,))
            begun = self._save_action(db, begun)
            sql = "UPDATE actions SET started_at = ? WHERE action_id = ?"
            db.execute(sql, (to_rfc3339(now), action_id))
            self._append(db, event, by_store=True)
        return begun


class ReadsTheTimeFirst(SqliteStore):
    """Asks for the time, and then for the lock."""

    def begin_action(self, action_id: str, *, conditions: Any, **more: Any) -> Any:
        now = conditions.clock()
        conditions = replace(conditions, clock=lambda: now)
        return super().begin_action(action_id, conditions=conditions, **more)


class ChecksTheEventAfterwards(SqliteStore):
    """Commits the start first and looks at its event after."""

    def begin_action(self, action_id: str, *, event: Any, **more: Any) -> Any:
        begun = super().begin_action(action_id, event=replace(event, payload={}), **more)
        events.check_draft(event)
        return begun


class WritesNoStart(SqliteStore):
    """Starts an action and tells the evidence nothing."""

    def begin_action(self, action_id: str, **more: Any) -> Any:
        self.__dict__["quiet"] = True
        try:
            return super().begin_action(action_id, **more)
        finally:
            self.__dict__["quiet"] = False

    def _append(self, db: Any, draft: Any, **how: Any) -> Any:
        if self.__dict__.get("quiet"):
            events.check_draft(draft)
            return None
        return super()._append(db, draft, **how)


class SpendsNothing(SqliteStore):
    """Starts an action and leaves its approval as it was."""

    def begin_action(self, action_id: str, **more: Any) -> Any:
        begun = super().begin_action(action_id, **more)
        with self._transaction() as db:
            db.execute("UPDATE approvals SET spent = 0")
        return begun


class TakesAnyEvent(SqliteStore):
    """Puts the right action on whatever event it is given, instead of refusing it."""

    def begin_action(self, action_id: str, *, event: Any, **more: Any) -> Any:
        return super().begin_action(action_id, event=replace(event, action_id=action_id), **more)


class DropsWhatItDoesNotKnow(SqliteStore):
    """Leaves out a change that is not allowed, and says nothing."""

    def begin_action(self, action_id: str, **more: Any) -> Any:
        more.pop("intent", None)
        return super().begin_action(action_id, **more)


class StartsByMoving(SqliteStore):
    """Has a second way to start an action, with none of the checks."""

    def move_action(self, action_id: str, **more: Any) -> Any:
        if not any(e.event_type == events.ACTION_STARTED for e in more["events"]):
            return super().move_action(action_id, **more)
        with self._transaction() as db:
            record = self._load_action(db, action_id)
            return self._save_action(db, replace(record, facts=facts_for(ActionStatus.STARTED)))


class BelievesAnybody(SqliteStore):
    """Lets anyone write that an action started."""

    def append(self, event: Any) -> Any:
        with self._transaction() as db:
            return self._append(db, event, by_store=True)


class StartsFromAnyState(SqliteStore):
    """Does not compare the state that the caller saw."""

    def begin_action(self, action_id: str, *, revision: Any, **more: Any) -> Any:
        return super().begin_action(action_id, revision=self.action(action_id).revision, **more)


class AsksOnlyAboutTheRequester(SqliteStore):
    """Compares the person who asks, and not the one who approves."""

    @staticmethod
    def _people_behind(db: Any, record: Any, capabilities: Any) -> frozenset[str]:
        behind = SqliteStore._people_behind(db, record, capabilities)
        return behind & {record.intent.principal_id}


class HoldsRefusalsAgainstPeople(SqliteStore):
    """Counts a step that was refused."""

    @staticmethod
    def _people_behind(db: Any, record: Any, capabilities: Any) -> frozenset[str]:
        if not capabilities:
            return frozenset()
        rows = db.execute(
            "SELECT principal_id FROM actions WHERE resource = ? AND tenant = ? AND capability = ?",
            (record.intent.resource, record.intent.tenant, *capabilities),
        ).fetchall()
        found = {row[0] for row in rows}
        return SqliteStore._people_behind(db, record, capabilities) | found


def counts(sql: str) -> type[SqliteStore]:
    """A store that adds up what this query finds: ``currency, amount, started_at``."""

    class Counts(SqliteStore):
        @staticmethod
        def _spent(db: Any, check: Any, now: Any, undo_names: Any) -> Any:
            column = _rules.SCOPE_FIELD[check.limit.scope]
            values = {
                "tenant": check.tenant,
                "capability": check.capability,
                "key": check.key,
                "currency": check.currency,
                "since": to_rfc3339(now - check.limit.window),
                "now": to_rfc3339(now),
            }
            rows = db.execute(sql.format(column=column), values).fetchall()
            amounts = [Decimal(a) for c, a in rows if a is not None and c == check.currency]
            return _rules.total(amounts), len(rows)

    return Counts


COUNT = (
    "SELECT currency, amount FROM actions WHERE tenant = :tenant AND capability = :capability"
    " AND {column} = :key AND started_at > :since AND status IN "
)
COUNTED = "('started', 'succeeded', 'unverified', 'unknown')"


class AddsInFloatingPoint(SqliteStore):
    """Keeps money as a binary fraction, as a REAL column does."""

    def _spent(self, db: Any, check: Any, now: Any, undo_names: Any) -> Any:
        amount, count = super()._spent(db, check, now, undo_names)
        return Decimal(float(amount)), count


class ReportsNoSpending(SqliteStore):
    """Has nothing to say to a dashboard."""

    def spend(self, checks: Any, *, now: Any, **names: Any) -> Any:
        return {check.key: (Decimal(0), 0) for check in checks}


# -- runs, approvals, starts, disposal, lists -------------------------------------


class SavesAnyRun(SqliteStore):
    """Writes over the end of a run."""

    def swap_run(self, run_id: str, state: Any, *, was: Any, **how: Any) -> bool:
        if how.get("event") is not None:
            return super().swap_run(run_id, state, was=was, **how)
        with self._transaction() as db:
            self._put_run(db, run_id, codec.dumps(dict(state)))
        return True


class LooksForTheEndFirst(SavesAnyRun):
    """Reads whether the run has ended, and then writes."""

    def swap_run(self, run_id: str, state: Any, *, was: Any, **how: Any) -> bool:
        if (self.load_run(run_id) or {}).get("status") in {"completed", "failed", "cancelled"}:
            raise ContractViolation("ended")
        if state.get("step") == 2 and not how.get("event"):
            time.sleep(PAUSE)
        return super().swap_run(run_id, state, was=was, **how)


class ListsWhatIsOver(SqliteStore):
    """Shows people questions that nobody waits for any more."""

    def approvals(self, *, queue: str | None = None) -> Any:
        with self._reading() as db:
            rows = db.execute("SELECT body FROM approvals WHERE spent = 0 ORDER BY n").fetchall()
        items = [codec.loads(row[0], ApprovalItem) for row in rows]
        return tuple(item for item in items if queue in (None, item.requirement.queue))


class CountsLateVotes(SqliteStore):
    """Takes a vote on an item that closed."""

    def add_vote(self, vote: Any, event: Any) -> None:
        with self._transaction() as db:
            db.execute(
                "INSERT INTO votes (approval_id, approver_id, body) VALUES (?, ?, ?)",
                (vote.approval_id, vote.approver_id, codec.dumps(vote)),
            )
            self._append(db, event, with_change=True)


class StartsOnAnyRules(SqliteStore):
    """Files a platform's start like any other event."""

    def append(self, event: Any) -> Any:
        with self._transaction() as db:
            return self._append(db, event)


class ComparesRulesFirst(StartsOnAnyRules):
    """Compares the rules with the evidence, and then writes."""

    def append(self, event: Any) -> Any:
        starts = [e.payload for e in self.events() if e.event_type == events.PLATFORM_STARTED]
        _rules.check_start(event, starts)
        time.sleep(PAUSE)
        return super().append(event)


class DisposesOfWhatIsHeld(SqliteStore):
    """Does not know what a legal hold is for."""

    def _inventory(self, *args: Any, **kwargs: Any) -> Any:
        from unittest.mock import patch

        from causeway.life import custody

        decide = custody.standing
        with patch.object(custody, "standing",
                          lambda *a, **kw: decide(*a, **{**kw, "holds": ()})):
            yield from super()._inventory(*args, **kwargs)


class DisposesOfEveryClass(SqliteStore):
    """Goes by the date alone."""

    def dispose(self, *, retention_class: str, **how: Any) -> int:
        removed = super().dispose(retention_class="long", **how)
        return removed + super().dispose(retention_class=retention_class, **how)


class ReadsCapitalsAsAnother(SqliteStore):
    """Compares ids letter by letter."""

    def _spent(self, db: Any, check: Any, now: Any, undo_names: Any) -> Any:
        same = db.execute(
            "SELECT 1 FROM actions WHERE started_at IS NOT NULL"
            " AND ? IN (principal_id, subject, resource, tenant)",
            (check.key,),
        ).fetchone()
        return super()._spent(db, check, now, undo_names) if same else (Decimal(0), 0)


class ForgetsTheShortestTime(SqliteStore):
    """Takes the days of a class and does nothing with them."""

    def use_default_retention(
        self, class_id: str, *, days: Any = None, start: Any = None,
        shares_with: frozenset[str] = frozenset(), build: str = "",
    ) -> None:
        super().use_default_retention(class_id, days={k: 1 for k in (days or {})},
                                      start=start, shares_with=shares_with, build=build)


class KeepsTheRun(SqliteStore):
    """Blanks the action and forgets that the run's checkpoint has the same text."""

    def _inventory(self, *args: Any) -> Any:
        for entry in super()._inventory(*args):
            if entry[1].answer.kind != "run":
                yield entry


class ForgetsWhoSetItUp(SqliteStore):
    """Looks only for the original resource, ignoring its tag after disposal."""

    @staticmethod
    def _people_behind(db: Any, record: ActionRecord, capabilities: Any) -> frozenset[str]:
        return SqliteStore._people_behind(db, replace(record, resource_tag=""), capabilities)


class ForgetsTheWindows(SqliteStore):
    """Does not remember how far back a limit looks."""

    def _note_windows(self, db: Any, limits: Any) -> None:
        return None


class ListsTheNewestFirst(SqliteStore):
    """Orders a list for a screen."""

    def actions(self, **filters: Any) -> Any:
        return super().actions(**filters)[::-1]


class SaysNothingWhenItKnowsNothing(SqliteStore):
    """Returns ``None`` for an id it does not have, which a caller may not notice."""

    def action(self, action_id: str) -> Any:
        try:
            return super().action(action_id)
        except ContractViolation:
            return None


def drops(name: str, empty: Any) -> type[SqliteStore]:
    """A store with no column for one field of an action."""

    class Drops(SqliteStore):
        def create_action(self, record: Any, events: Any) -> None:
            super().create_action(replace(record, **{name: empty}), events)

    return Drops


class LosesTheWordsAtTheStart(SqliteStore):
    """Writes the record anew when it starts, without what the agent wrote."""

    def _save_action(self, db: Any, record: Any) -> Any:
        return super()._save_action(db, replace(record, written={}))


class LosesWhatItMayRelease(SqliteStore):
    """Has no column for the fields that an action may give out."""

    def _save_action(self, db: Any, record: Any) -> Any:
        return super()._save_action(db, replace(record, permitted=None))


class NamesEveryVoter(SqliteStore):
    """Names all who ever said yes, also when their yes had lapsed."""

    def _save_action(self, db: Any, record: Any) -> Any:
        if record.approvers:
            votes = self._votes(db, record.approval_id)
            record = replace(record, approvers=tuple(sorted({v.approver_id for v in votes})))
        return super()._save_action(db, record)


class ForgetsHowLongToKeepIt(SqliteStore):
    """Gives an action the default class when it is refused."""

    def move_action(self, action_id: str, **how: Any) -> Any:
        if any(e.event_type == events.POLICY_DENIED for e in how["events"]):
            how["retention_class"] = "standard"
        return super().move_action(action_id, **how)


class KeepsWhatWasWritten(SqliteStore):
    """Blanks the arguments and overlooks the copy in the agent's own words."""

    def _blank_action(self, db: Any, key: str, *args: Any) -> None:
        written = self._load_action(db, key).written
        super()._blank_action(db, key, *args)
        self._save_action(db, replace(self._load_action(db, key), written=written))


class SwapsWithoutLooking(SavesAnyRun):
    """Saves whatever it is given."""

    def swap_run(self, run_id: str, state: Any, *, was: Any, **how: Any) -> bool:
        super().swap_run(run_id, state, was=was, **how)
        return True


class SwapsAnythingForNone(SqliteStore):
    """Takes ``None`` for "I do not care"."""

    def swap_run(self, run_id: str, state: Any, *, was: Any, **how: Any) -> bool:
        found = self.load_run(run_id) if was is None else was
        return super().swap_run(run_id, state, was=found, **how)


class SavesAndSaysNo(SavesAnyRun):
    """Writes first and compares after, without taking it back."""

    def swap_run(self, run_id: str, state: Any, *, was: Any, **how: Any) -> bool:
        found = self.load_run(run_id)
        super().swap_run(run_id, state, was=was, **how)
        return found == was


class SwapsAfterTheEnd(SavesAnyRun):
    """Compares, and does not ask whether the run is over."""

    def swap_run(self, run_id: str, state: Any, *, was: Any, **how: Any) -> bool:
        if self.load_run(run_id) != was:
            return False
        super().swap_run(run_id, state, was=was, **how)
        return True


class ComparesAndThenSwaps(SavesAnyRun):
    """Compares, and then saves in a transaction of its own."""

    def swap_run(self, run_id: str, state: Any, *, was: Any, **how: Any) -> bool:
        found = self.load_run(run_id)
        if found != was and (found or {}).get("status") not in {"completed", "failed", "cancelled"}:
            return False
        time.sleep(PAUSE)
        SqliteStore.swap_run(self, run_id, state, was=self.load_run(run_id), **how)
        return True


class DropsTheRequestTag(SqliteStore):
    """A different request under an old key could look like a repeat."""

    def _blank_action(self, db: Any, key: str, *args: Any) -> None:
        super()._blank_action(db, key, *args)
        self._save_action(db, replace(self._load_action(db, key), request_tag=""))


def votes_again(
    stands: Callable[[Any, Any, Any], bool], *, beforehand: bool = False, final: bool = False
) -> type[SqliteStore]:
    """A store with its own idea of when an earlier vote still ``stands`` in the way."""

    class VotesAgain(CountsLateVotes):
        def add_vote(self, vote: Any, event: Any) -> None:
            with self._lock:
                self._compare(vote)
                if not beforehand:
                    return super().add_vote(vote, event)
            time.sleep(PAUSE)
            return super().add_vote(vote, event)

        def _compare(self, vote: Any) -> None:
            item, votes, _ = self.approval(vote.approval_id)
            mine = [earlier for earlier in votes if earlier.approver_id == vote.approver_id]
            if vote.outcome is DecisionOutcome.DENIED and not final:  # a yes can be taken back
                mine = [each for each in mine if each.outcome is DecisionOutcome.DENIED]
            if any(stands(earlier, item, vote.decided_at) for earlier in mine):
                raise ContractViolation("voted already")

    return VotesAgain


class KeepsTheLastVoteOnly(SqliteStore):
    """Writes a renewal over the yes that somebody gave before."""

    def add_vote(self, vote: Any, event: Any) -> None:
        super().add_vote(vote, event)
        with self._transaction() as db:
            db.execute(
                "DELETE FROM votes WHERE approver_id = ? AND approval_id = ?"
                " AND n < (SELECT max(n) FROM votes)",
                (vote.approver_id, vote.approval_id),
            )


class ReturnsTheNewestVoteFirst(SqliteStore):
    """Turns the order of the votes around."""

    def approval(self, approval_id: str) -> Any:
        item, votes, spent = super().approval(approval_id)
        return item, votes[::-1], spent


class VotesWithoutCounting(SqliteStore):
    """Does not look whether the person voted in the meantime."""

    def add_vote(self, vote: Any, event: Any, *, cast_before: Any = None) -> None:
        super().add_vote(vote, event)


class KeepsAReviewOfNothing(SqliteStore):
    """Lists every review, also of an action that was called off."""

    def approvals(self, **filters: Any) -> Any:
        found = super().approvals(**filters)
        with self._reading() as db:
            rows = db.execute("SELECT approval_id FROM approvals WHERE after_the_fact").fetchall()
        every = [self.approval(row[0])[0] for row in rows]
        cancelled = [item for item in every
                     if self.action(item.action_id).status is ActionStatus.DENIED]
        return (*found, *cancelled)


class StartsInTwoWrites(SqliteStore):
    """Sets the retention first, and writes the start after."""

    def use_default_retention(
        self, class_id: str, *, days: Any = None, start: Any = None,
        shares_with: frozenset[str] = frozenset(), build: str = "",
    ) -> None:
        super().use_default_retention(class_id, days=days)
        if start is not None:
            super().use_default_retention(
                class_id, start=start, shares_with=shares_with, build=build
            )


class WritesTheEndLater(SqliteStore):
    """Swaps, and adds the event in a transaction of its own."""

    def swap_run(self, run_id: str, state: Any, *, was: Any, event: Any = None) -> bool:
        if event is not None and not event.payload:
            return super().swap_run(run_id, state, was=was, event=event)
        done = super().swap_run(run_id, state, was=was)
        if done and event is not None:
            self.append(event)
        return done


class MovesInSilence(SqliteStore):
    """Changes the state of an action when nobody brought an event."""

    def move_action(self, action_id: str, *, events: Any, **how: Any) -> Any:
        if events:
            return super().move_action(action_id, events=events, **how)
        with self._transaction() as db:
            record = self._load_action(db, action_id)
            return self._save_action(db, replace(record, facts=facts_for(ActionStatus.WAITING)))


class BelievesTheOpposite(SqliteStore):
    """Does not compare what the event says with where the action goes."""

    def move_action(self, action_id: str, *, events: Any, **how: Any) -> Any:
        events = [replace(e, payload={"landed": True, "verified": True})
                  if e.payload.get("landed") is False and e.payload.get("verified") else e
                  for e in events]
        return super().move_action(action_id, events=events, **how)


class FilesAnOutcomeAlone(SqliteStore):
    """Lets anyone write that an action succeeded."""

    def append(self, event: Any) -> Any:
        with self._transaction() as db:
            return self._append(db, event, with_change=True)


class GivesThePageTooMuch(SqliteStore):
    """Takes the limit for a hint."""

    def events(self, *, limit: Any = None, **how: Any) -> Any:
        _rules.check_page(None, limit)
        return super().events(**how)


class RepeatsTheLastOne(SqliteStore):
    """Reads ``after`` as "from here on"."""

    def events(self, *, after: Any = None, **how: Any) -> Any:
        _rules.check_page(after, None)
        return super().events(after=after and after - 1, **how)


class ThinksItIsAlone(SqliteStore):
    """Never looks whether another server has the data open."""

    def alone(self) -> bool:
        return True


class ListsTheYoungestFirst(SqliteStore):
    """Puts what is stuck longest at the end."""

    def overview(self, statuses: Any) -> Any:
        return super().overview(statuses)[::-1]


COUNTS_VOTES_NOT_PEOPLE = misreads(
    # Count each unexpired row, even a renewal dated after the start.
    votes=lambda votes: [
        replace(vote, approver_id=f"row-{n}", decided_at=votes[0].decided_at)
        for n, vote in enumerate(votes)
    ]
)


BROKEN: tuple[tuple[str, type[SqliteStore], str], ...] = (
    ("CW-STO-01", StoresInTwoSteps, "left something behind"),
    ("CW-STO-01", drops("written", {}), "does not come back as it was stored"),
    ("CW-STO-01", drops("request_tag", ""), "does not come back as it was stored"),
    ("CW-STO-02", ChecksKeysOutside, "two live actions with one key"),
    ("CW-STO-03", MovesWhatItFinds, "both moved one action"),
    ("CW-STO-04", CountsAnyVote, "a vote about something else was accepted"),
    ("CW-STO-05", RemembersTheHead, "head() does not name the last event"),
    ("CW-STO-06", ReadsInSilence, "left no event"),
    ("CW-STO-06", TellsAnybody, "somebody of another tenant was accepted"),
    ("CW-STO-06", RefusesInSilence, "left no event"),
    ("CW-STO-07", KeepsLabelsToItself, "a label added at the same moment"),
    ("CW-STO-07", KeepsTheClassToItself, "forgot the highest class"),
    ("CW-STO-07", TakesTheLastClass, "forgot the highest class"),
    ("CW-STO-15", ReadsCapitalsAsAnother, "in capitals"),
    ("CW-STO-19", ForgetsTheShortestTime, "before its shortest time was accepted"),
    ("CW-STO-07", FlipsSwitchesInSilence, "no event says by whom"),
    ("CW-STO-08", ForgetsSwitches, "a switch"),
    ("CW-STO-09", ChecksTheEventAfterwards, "left something behind"),
    ("CW-STO-09", WritesNoStart, "the evidence does not say so"),
    ("CW-STO-09", LosesTheWordsAtTheStart, "lost what the agent wrote"),
    ("CW-STO-09", LosesWhatItMayRelease, "does not say what it may give out"),
    ("CW-STO-11", NamesEveryVoter, "does not name exactly those"),
    ("CW-STO-09", SpendsNothing, "its approval is not spent"),
    ("CW-STO-09", TakesAnyEvent, "the event of another action was accepted"),
    ("CW-STO-09", DropsWhatItDoesNotKnow, "swaps what was judged was accepted"),
    ("CW-STO-09", StartsByMoving, "without begin_action"),
    ("CW-STO-09", BelievesAnybody, "only written into the evidence was accepted"),
    ("CW-STO-10", LooksBeforehand, "so it ran twice"),
    ("CW-STO-10", StartsFromAnyState, "from a state the action is not in was accepted"),
    ("CW-STO-10", NO_APPROVAL_NEEDED, "without the approval that the action waits for"),
    ("CW-STO-10", forgets("digest_mismatch"), "an approval of another action was accepted"),
    ("CW-STO-10", A_REVIEW_WILL_DO, "a review after the fact"),
    ("CW-STO-11", LooksBeforehand, "a denial was on file before"),
    ("CW-STO-11", forgets("approval_required"), "no vote was accepted"),
    ("CW-STO-11", misreads(item=quorum(1)), "one vote of two was accepted"),
    ("CW-STO-11", ANY_VOTE_IS_FRESH, "a vote that has run out was accepted"),
    ("CW-STO-11", forgets("approval_denied"), "somebody said no to was accepted"),
    ("CW-STO-11", forgets("approval_expired"), "after the time to decide was accepted"),
    ("CW-STO-12", LooksBeforehand, "the end of the run was on file before"),
    ("CW-STO-12", forgets("kill_switch"), "while all is switched off was accepted"),
    ("CW-STO-12", ONE_SWITCH_ONLY, "while tenant:tenant-1 is switched off was accepted"),
    ("CW-STO-12", forgets("run_ended"), "in a run that is cancelled was accepted"),
    ("CW-STO-13", ReadsTheTimeFirst, "reads the clock before it holds its lock"),
    ("CW-STO-13", forgets("delegation_expired"), "an envelope that has run out was accepted"),
    ("CW-STO-13", forgets("fact_unavailable"), "facts_expire_at in the past was accepted"),
    ("CW-STO-13", ONE_TICK_TOO_LONG, "facts_expire_at in the past was accepted"),
    ("CW-STO-13", forgets("credential_unavailable"), "grant_expires_at in the past was accepted"),
    ("CW-STO-14", LooksBeforehand, "a conflicting step of the approver was on file before"),
    ("CW-STO-14", forgets("separation_of_duties"), "done by the person who asks was accepted"),
    ("CW-STO-14", AsksOnlyAboutTheRequester, "done by the person who approves was accepted"),
    ("CW-STO-14", HoldsRefusalsAgainstPeople, "counts against somebody"),
    ("CW-STO-15", LooksBeforehand, "under a limit of 100 for both"),
    ("CW-STO-15", forgets("limit_reached"), "one cent too much"),
    ("CW-STO-15", AddsInFloatingPoint, "exactly up to it"),
    ("CW-STO-15", ReportsNoSpending, "spend does not report"),
    ("CW-STO-15", counts(COUNT + "('started', 'succeeded')"), "an unknown outcome counts"),
    ("CW-STO-15", counts(COUNT + COUNTED[:-1] + ", 'not_executed')"), "did not happen"),
    ("CW-STO-15", counts(COUNT + COUNTED + " AND started_at <= :now"), "clock is ahead"),
    ("CW-STO-15", counts(COUNT + COUNTED + " AND currency = :currency"), "in any currency"),
    ("CW-STO-15", counts(COUNT.format(column="principal_id") + COUNTED), "per subject"),
    ("CW-STO-15", counts(COUNT.replace("{column} = :key", "1") + COUNTED), "start inside a limit"),
    ("CW-STO-15", forgets("contract_violation"), "a limit check with another amount"),
    ("CW-STO-16", SavesAnyRun, "a checkpoint of a run that is cancelled was accepted"),
    ("CW-STO-16", LooksForTheEndFirst, "brought it back"),
    ("CW-STO-17", ListsWhatIsOver, "lists an item whose action is over"),
    ("CW-STO-17", CountsLateVotes, "closed with its action was accepted"),
    ("CW-STO-17", KeepsAReviewOfNothing, "its action was called off before it started"),
    ("CW-STO-18", StartsInTwoWrites, "kept its label was refused, but it left something behind"),
    ("CW-STO-18", StartsOnAnyRules, "kept its label was accepted"),
    ("CW-STO-18", ComparesRulesFirst, "two platforms started with one label"),
    ("CW-STO-19", ForgetsHowLongToKeepIt, "lost the class that it was stored with"),
    ("CW-STO-19", DisposesOfWhatIsHeld, "in a run on hold"),
    ("CW-STO-19", DisposesOfEveryClass, "kept under another class"),
    ("CW-STO-19", KeepsTheRun, "is still there"),
    ("CW-STO-19", ForgetsWhoSetItUp, "set up a payee is forgotten"),
    ("CW-STO-19", ForgetsTheWindows, "inside the longest limit window"),
    ("CW-STO-19", KeepsWhatWasWritten, "still has the arguments as the agent wrote them"),
    ("CW-STO-19", DropsTheRequestTag, "lost the tag of what the agent wrote"),
    ("CW-STO-20", ListsTheNewestFirst, "oldest first"),
    ("CW-STO-20", SaysNothingWhenItKnowsNothing, "an unknown action was accepted"),
    ("CW-STO-21", SwapsWithoutLooking, "a checkpoint that does not exist was accepted"),
    ("CW-STO-21", SwapsAnythingForNone, "a first checkpoint where there is one was accepted"),
    ("CW-STO-21", SavesAndSaysNo, "left something behind"),
    ("CW-STO-21", SwapsAfterTheEnd, "a swap in a run that is cancelled was accepted"),
    ("CW-STO-21", ComparesAndThenSwaps, "2 of two connections were told that they saved"),
    ("CW-STO-21", WritesTheEndLater,
     "a swap with an event that cannot be recorded was refused, but it left something behind"),
    ("CW-STO-22", VotesWithoutCounting, "who voted since the caller looked was accepted"),
    ("CW-STO-22", votes_again(lambda *_: False), "a second yes while the first one stands"),
    ("CW-STO-22", votes_again(Vote.stands, final=True), "takes back a yes"),
    ("CW-STO-22", votes_again(lambda *_: True), "a renewal from the moment the first yes lapsed"),
    (
        "CW-STO-22",
        votes_again(lambda vote, item, now: vote.stands(item, now - timedelta(microseconds=1))),
        "a renewal from the moment the first yes lapsed",
    ),
    ("CW-STO-22", KeepsTheLastVoteOnly, "do not both come back"),
    ("CW-STO-22", ReturnsTheNewestVoteFirst, "in the order cast"),
    ("CW-STO-22", COUNTS_VOTES_NOT_PEOPLE, "one person who renewed, where two people are needed"),
    (
        "CW-STO-22",
        votes_again(lambda vote, item, now: now < vote.expires_at),
        "a yes after a no was accepted",
    ),
    (
        "CW-STO-22",
        votes_again(
            lambda vote, item, now: vote.stands(replace(item, after_the_fact=False), now)
        ),
        "a second answer to a review after the fact was accepted",
    ),
    (
        "CW-STO-22",
        votes_again(lambda vote, item, now: vote.stands(item, now), beforehand=True),
        "2 of two renewals of one yes were kept",
    ),
    ("CW-STO-23", MovesInSilence, "with no event was accepted"),
    ("CW-STO-23", BelievesTheOpposite, "says the opposite was accepted"),
    ("CW-STO-23", FilesAnOutcomeAlone, "alone, with no change behind it, was accepted"),
    ("CW-STO-24", GivesThePageTooMuch, "as many events as its limit allows"),
    ("CW-STO-24", RepeatsTheLastOne, "double or out of order"),
    ("CW-STO-25", ThinksItIsAlone, "told that it is alone"),
    ("CW-STO-25", ListsTheYoungestFirst, "the longest in it first"),
)
"""The check, a store with one mistake, and what the check has to say about it."""


def _only(check_id: str, store: Callable[[Path], Any], folder: Path) -> StoreReport:
    return run_store_contract(lambda name: store(folder / f"{name}.db"), only=[check_id])


@pytest.mark.parametrize(
    ("check_id", "store", "words"),
    BROKEN,
    ids=[f"{check_id}-{store.__name__}" for check_id, store, _ in BROKEN],
)
def test_each_check_catches_a_store_that_breaks_it(
    check_id: str, store: type[SqliteStore], words: str, tmp_path: Path
) -> None:
    report = _only(check_id, store, tmp_path)
    (failed,) = report.failures
    assert words in failed.detail, failed.detail
    assert "stopped on" not in failed.detail  # found by the check, not by an accident
    assert not report.ok


def test_no_check_is_without_a_store_that_it_caught() -> None:
    assert {check_id for check_id, *_ in BROKEN} == set(STORE_CHECKS)


def test_a_store_that_checks_beforehand_passes_until_somebody_acts_in_between(
    tmp_path: Path,
) -> None:
    """The mistake a review would miss: every rule is there, only not in the transaction."""
    report = run_store_contract(lambda name: LooksBeforehand(tmp_path / f"{name}.db"))
    broken = {result.check_id for result in report.failures}
    assert {"CW-STO-10", "CW-STO-11", "CW-STO-12", "CW-STO-14", "CW-STO-15"} <= broken


def test_part_of_the_contract_is_not_the_contract(tmp_path: Path) -> None:
    report = _only("CW-STO-01", SqliteStore, tmp_path)
    assert not report.failures and not report.ok
    with pytest.raises(ConfigurationError, match="CW-NOPE"):
        _only("CW-NOPE", SqliteStore, tmp_path)


def test_two_classes_share_no_verdict(tmp_path: Path) -> None:
    """Otherwise the good one could be tested and the bad one be named, or the reverse."""

    class Other(SqliteStore):
        pass

    turn = iter(range(10**6))

    def now_and_then(name: str) -> SqliteStore:
        return (SqliteStore, Other)[next(turn) % 2](tmp_path / f"{name}.db")

    report = run_store_contract(now_and_then)
    assert not report.ok and "different classes" in report.as_text()

    class Another(MemoryStore):
        pass

    report = run_store_contract(lambda name: (MemoryStore, Another)[next(turn) % 2]())
    assert report.kind is None and not report.ok
    assert "Another or MemoryStore" in report.as_text()


def test_memory_that_says_it_is_durable_is_caught() -> None:
    class Pretends(MemoryStore):
        durable = True  # type: ignore[assignment]

    report = run_store_contract(lambda name: Pretends())
    assert {"CW-STO-05", "CW-STO-07", "CW-STO-08"} <= {r.check_id for r in report.failures}


def test_a_factory_that_hands_out_one_object_is_not_two_connections(tmp_path: Path) -> None:
    held: dict[str, SqliteStore] = {}

    def same(name: str) -> SqliteStore:
        if name not in held:
            held[name] = SqliteStore(tmp_path / f"{name}.db")
        return held[name]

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


# -- in the conformance suite ---------------------------------------------------


class OurStore(SqliteStore):
    """Stands for a store that a team wrote."""

    lasts = True

    @property
    def durable(self) -> bool:
        return self.lasts


class OurBrokenStore(LooksBeforehand):
    """Stands for one that nobody tried."""


def _verdict(
    running: Any, tested: Callable[[str], Any] | None, **options: Any
) -> tuple[ConformanceReport, str, str]:
    signer = HmacSigner({"k": b"k" * 32}, "k")
    with Platform.build(conform_kit.build(), store=running, signer=signer) as platform:
        report = run_conformance(platform, only=(), store=tested, **options)
    (wiring,) = [r for r in report.results if r.check_id == "CW-APP-02"]
    return report, wiring.status, wiring.detail


def test_a_store_of_your_own_passes_only_with_its_contract(tmp_path: Path) -> None:
    def ours(name: str) -> OurStore:
        return OurStore(tmp_path / f"{name}.db")

    report, status, said = _verdict(ours("live"), None)
    assert (report.ok, status, report.store) == (False, "fail", None)
    assert "nothing here tested it" in said and "store=" in said

    report, status, said = _verdict(ours("live2"), ours)
    assert report.ok and status == "pass", said
    assert "OurStore kept the store contract" in said
    assert report.store is not None and report.store.kind is OurStore
    assert "Store contract of OurStore" in report.as_text()
    document = json.loads(report.as_json())["store_contract"]
    assert document["ok"] and len(document["checks"]) == len(STORE_CHECKS)


def test_the_contract_of_another_class_counts_for_nothing(tmp_path: Path) -> None:
    class Later(OurStore):
        """The same store with one change since it was tested."""

    report, status, said = _verdict(
        Later(tmp_path / "live.db"), lambda name: OurStore(tmp_path / f"{name}.db")
    )
    assert report.store is not None and report.store.ok
    assert status == "fail" and "is a Later" in said and "run on OurStore" in said


def test_a_store_that_breaks_its_contract_fails_the_application(tmp_path: Path) -> None:
    def ours(name: str) -> OurBrokenStore:
        return OurBrokenStore(tmp_path / f"{name}.db")

    report, status, said = _verdict(ours("live"), ours)
    assert not report.ok and status == "fail"
    assert "breaks the store contract" in said and "CW-STO-10" in said
    # An AppSpec has no store to compare. The broken contract still counts.
    alone = run_conformance(conform_kit.build(), only=(), store=ours)
    assert alone.failures == () and not alone.ok


def test_what_was_tested_is_what_runs(tmp_path: Path) -> None:
    class Forgetful(OurStore):
        lasts = False

    def quick(name: str) -> Forgetful:
        return Forgetful(tmp_path / f"{name}.db")

    # Tested as a store that forgets, and then run as one that does not.
    live = quick("live")
    live.lasts = True
    _, status, said = _verdict(live, quick)
    assert status == "fail" and "says that it is durable" in said

    # Tested as a class, and then one object was changed.
    patched = OurStore(tmp_path / "patched.db")
    patched.begin_action = lambda *_, **__: None  # type: ignore[method-assign, assignment, return-value]
    _, status, said = _verdict(patched, lambda name: OurStore(tmp_path / f"{name}.db"))
    assert status == "fail" and "replaced 'begin_action'" in said
