"""The action owner's contract, independent of storage."""
import pytest

from causeway.errors import ContractViolation
from causeway.life import checked
from causeway.life.action import TABLE, State, apply


def after(*words):
    state = State()
    for word in words:
        state, fact = apply(state, word)
        assert fact == word
    return state


def test_start_once():
    with pytest.raises(ContractViolation):
        after("propose", "start", "start")


def test_pending():
    row = after("propose", "start", "interrupt", "claim", "yes", "release")
    assert row.status == "unverified" and row.delivery and row.check == "pending"


def test_dispute():
    row = after("propose", "start", "absent", "conflict")
    assert row.disputed and row.status == "unverified"


def test_table():
    row = TABLE[0]
    for table in ((), (row, row), (row._replace(sentence=""),), (row._replace(target="bad"),)):
        with pytest.raises(ValueError):
            checked(table, {"empty", "proposed"}, {"live"})


def test_boundary():
    from tools.action_boundary import check
    source = """
from dataclasses import replace as copy
from causeway.contracts.store import ActionRecord, ActionStatus as S, Store
from causeway.contracts.action import ExecutionReceipt
from causeway.gateway.transaction_guard import Attempt
from sqlite3 import Connection
from causeway.life.action import display

from causeway.runtime import RunState, RunStatus
from causeway.life.model import ModelUse
from causeway.life.release import Release

def builds(m: ModelUse, r: Release) -> None:
    print(r.rules, r.known)  # refuse
    print(m.pending)  # refuse
    print(m.tokens)  # refuse
    print(getattr(m, "pending"))  # refuse

def checkpoint(s: RunState, store: Store) -> None:
    print(s.status)  # refuse
    print(RunStatus.RUNNING)  # refuse
    raw = store.load_run("r")
    if raw:
        print(raw.get("status"))  # refuse
        print(raw["allowed"])  # refuse
        print(raw["session"])  # refuse
        print(raw.get("pending"))  # refuse

def checking(job: Attempt) -> None:
    job.verdict.verified = True  # refuse
    if job.verdict.unchecked: pass  # refuse

def sample(a: ActionRecord, r: ExecutionReceipt, db: Connection, store: Store) -> None:
    print(display(a), r.action_id, a.intent)
    print(dict(status="unknown").get("status") == "unknown")
    db.execute("SELECT status FROM actions")
    db.execute("SELECT status FROM arrivals WHERE status = 'unknown'")
    copy(a, agent_note="unrelated")
    x = display(a)[0]
    if x == S.STARTED: pass  # refuse
    if a.facts.check == "failed": pass  # refuse
    if a.delivery is False: pass  # refuse
    if (reply := a.delivery): pass  # refuse
    if (check := a.facts.check) == "pending": pass  # refuse
    if bool(r.verified): pass  # refuse
    if a.settled_by_person: pass  # refuse
    if r.verified: pass  # refuse
    copy(a, checking=None)  # refuse
    copy(r, verified=True)  # refuse
    setattr(a, "status", S.STARTED)  # refuse
    store.actions(status=S.WAITING)  # refuse
    db.execute("UPDATE actions SET status = ?")  # refuse
"""
    expected = {i for i, line in enumerate(source.splitlines(), 1) if "# refuse" in line}
    assert check(source) == {"outside": expected}


def test_failed_check():
    failed = after("propose", "start", "fail", "conflict", "settle_yes")
    assert failed.check == "failed"
    with pytest.raises(ContractViolation):
        apply(failed, "pass")


def test_columns(store):
    import sqlite3

    from store_helpers import asked, record

    item = record()
    store.create_action(item, asked(item))
    with store._transaction() as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE actions SET status = 'missing'")
        db.execute("UPDATE actions SET status = 'started'")
    with pytest.raises(ContractViolation, match="columns differ"):
        store.action(item.intent.action_id)


def test_erased():
    erased = after("propose", "start", "pass", "erase")
    with pytest.raises(ContractViolation):
        apply(erased, "conflict")


@pytest.mark.parametrize("before_start", [True, False])
def test_retry_dispute(store, before_start):
    """An older dispute stops both admission and a retry already waiting to start."""
    from dataclasses import replace

    from causeway.contracts.store import ActionStatus as S
    from causeway.errors import KeyConflict
    from causeway.evidence import events, reconstruct
    from store_helpers import asked, begin, draft, move, record

    def retry():
        item = replace(record(idempotency_key="one"), request_tag="same")
        store.create_action(item, asked(item))
        return item

    old = retry()
    begin(store, old)
    missing = move(store, old, "tool.action_unknown")
    move(store, missing, "tool.action_reconciled", payload={"landed": False})
    newer = retry()
    if not before_start:
        begin(store, newer)
    key = old.intent.action_id
    reply = draft(events.REPLY_OBSERVED, action_id=key, protected={"landed": True})
    with pytest.raises(ContractViolation, match="check changed"):
        store.observe(missing, checking=None, event=reply, landed=True)
    assert store.action(key).status is S.UNVERIFIED
    assert reconstruct(store, old.intent.run_id).actions[key]["status"] == "unverified"
    if before_start:
        with pytest.raises(KeyConflict):
            begin(store, newer)
        move(store, newer, "policy.denied")
    else:
        move(store, newer, "tool.action_not_executed")
    with pytest.raises(KeyConflict):
        retry()
    store.verify()


@pytest.mark.parametrize(("answer", "check"), [(None, "pending"), (False, "failed")])
def test_combined_answer(answer, check):
    from causeway.life.action import RECONCILED, decode
    event = decode(RECONCILED, {"landed": True, "verified": answer})
    row = after("propose", "start", "interrupt", event)
    assert row.status == "unverified" and row.delivery and row.check == check
    with pytest.raises(ContractViolation):
        apply(row, "absent")


def test_lookup_stop(store):
    from dataclasses import replace

    from causeway.errors import OutcomeUnknown
    from causeway.evidence import reconstruct
    from guard_kit import LEND, Desk, ToolLibrary, fields_only, raising

    class Stopped(BaseException):
        pass

    def check(intent, result):
        raise Stopped

    loans = ToolLibrary()
    loans.after = raising(TimeoutError())
    desk = Desk(store, loans, change=fields_only(
        "lend_tool", lambda cap: replace(cap, verifier=check, reconciler=lambda i, k: True)
    ))
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("lend_tool", LEND, key="one")
    key = lost.value.action_id
    assert store.action(key).status == "unknown"
    with pytest.raises(Stopped):
        desk.guard.reconcile(key)
    record = store.action(key)
    assert record.status == "unverified" and record.delivery and record.verification_pending
    assert record.checking is None
    assert reconstruct(store, record.intent.run_id).actions[key]["status"] == "unverified"
    store.verify()


def test_delivery_memory():
    assert after("propose", "start", "interrupt", "yes").yes_seen


def test_single_state():
    import ast

    from tools.action_boundary import owner_checks
    for body in ("r.status is S.STARTED", "r.status in {S.STARTED}",
                 "r is not None and r.status == 'started'"):
        assert owner_checks(ast.parse("def held(r): return " + body)) == {1}


def test_owner_decision():
    import ast

    from tools.action_boundary import owner_checks
    assert not owner_checks(ast.parse("def busy(r): return r.status in (S.STARTED, S.UNKNOWN)"))


def test_label_helper():
    from tools.action_boundary import check
    source = """
from causeway.contracts.store import ActionRecord, ActionStatus as S
from causeway.life.action import display

def expose(a: ActionRecord) -> S:
    return a.status  # refuse

def choose(label: S) -> bool:  # refuse
    return label == S.WAITING  # refuse

def show(a: ActionRecord) -> None:
    print(display(a))

def text(label: str) -> bool:
    return label == "started"

def hiding(a: ActionRecord) -> bool:
    return text(a.status.value)  # refuse
"""
    expected = {i for i, line in enumerate(source.splitlines(), 1) if "# refuse" in line}
    assert check(source) == {"outside": expected}


def test_reads():
    from tools.action_boundary import check
    source = """
from dataclasses import asdict as snapshot, replace
from causeway.contracts.store import ActionRecord, ActionStatus, Store
from causeway.evidence import events
WORDS = {"unknown": True, "unverified": True}
def read(r: ActionRecord, s: Store, a: str, field: str) -> None:
    print(str(r.status) == "unknown")  # refuse
    print(WORDS.get(r.status, False))  # refuse
    print(r.receipt is not None and r.delivery)  # refuse
    print(r.status is ActionStatus.SUCCEEDED)  # refuse
    print(r.reason_code == "conflicting_reply")  # refuse
    print(not (r.landed_unverified or r.accepted_by_person or r.verification_pending))  # refuse
    print(any(e.event_type == "tool.action_succeeded" for e in s.events()))  # refuse
    if r.receipt: print("paid")  # refuse
    print(r.delivery and not r.checking)  # refuse
    print(r.delivery or False)  # refuse
    print(getattr(r, "status").startswith("un"))  # refuse
    print(f"{r.status}" in "unknown unverified")  # refuse
    print(snapshot(r))  # refuse
    replace(r, reason_code="unrelated")  # refuse
    print(getattr(s.action(a), field))  # refuse
    print({events.ACTION_STARTED: "paid"})  # refuse
"""
    expected = {i for i, line in enumerate(source.splitlines(), 1) if "# refuse" in line}
    assert check(source) == {"outside": expected}


def test_display():
    from tools.action_boundary import check
    assert not check("""
from dataclasses import asdict, dataclass
from causeway.contracts.store import ActionRecord
from causeway.life.action import display
@dataclass
class Parcel:
    status: str
def show(r: ActionRecord, p: Parcel) -> None:
    print(display(r), r.intent, p.status, getattr(p, "status"), asdict(p))
""")


def test_reads_in_a_pattern_and_a_bad_return():
    from tools.action_boundary import check
    assert check("""
from causeway.contracts.store import ActionRecord
def paid(r: ActionRecord) -> bool:
    match r:
        case ActionRecord(reason_code="wrong_record"): return False
    return r.receipt is not None and r.delivery
""") == {"outside": {5, 6}}


def test_rule_imports():
    import ast

    from tools.action_boundary import owner_checks
    assert owner_checks(ast.parse("""
import threading
from ..gateway import transaction_guard
from ..stores import _sql
from ..registry import capability
import logging
from .. import stores
from ..contracts.store import Store
""")) == set(range(2, 9))


def test_contract_imports():
    import ast

    from tools.action_boundary import owner_checks
    assert not owner_checks(ast.parse("""
from . import Row, checked
from ..contracts.store import ActionRecord
from ..errors import ContractViolation
from datetime import datetime
"""))


def test_row_tag():
    import hmac

    from causeway.authority.signer import row_tag
    key, row = bytes(range(32)), b'["request", 1]'
    assert row_tag(key, row) == hmac.digest(key, row, "sha256").hex()


def test_approval_reads():
    from tools.action_boundary import check

    source = """
from dataclasses import asdict, replace
from causeway.contracts.human import ApprovalItem, Vote
from causeway.human.decisions import Tally, Standing
from causeway.contracts.store import Store
from causeway.life import approval

def other(item: ApprovalItem, v: Vote, tally: Tally, store: Store) -> None:
    snapshot = store.approval(item.approval_id)
    print(snapshot[0].tenant)
    print(snapshot[2])  # refuse
    question, votes, used = snapshot  # refuse
    print(tally.deciders)  # refuse
    print(item.action_id, v.approver_id, approval.review(item))
    print(tally.standing)  # refuse
    if tally.standing == Standing.APPROVED: pass  # refuse
    print(v.outcome, v.decided_at, v.expires_at)  # refuse
    print(item.after_the_fact, item.expires_at)  # refuse
    print(getattr(v, "outcome"), asdict(item))  # refuse
    replace(v, outcome=v.outcome)  # refuse
    print(v.bars)  # refuse
    match v:
        case Vote(outcome=o): print(o)  # refuse
"""
    expected = {i for i, line in enumerate(source.splitlines(), 1) if "# refuse" in line}
    assert check(source) == {"outside": expected}


def test_custody_and_statement():
    from tools.action_boundary import check

    probe = """
from causeway.life.custody import Answer
from causeway.sdk.speech import Said
from causeway.evidence import events
def other(answer: Answer, said: Said) -> None:
    print(answer.state)
    print(getattr(said, "sent"))
    print(events.DISCLOSURE_RECORDED)
    print(answer.words(), said.action_id)
"""
    assert check(probe) == {"outside": {6, 7, 8}}


def test_second_writer():
    import ast

    from tools.action_boundary import writers

    probe = """
def second(self, db):
    self._vaults.clear()
    self._entries.pop("run")
    self._keys["x"] = b""
    db.execute("DELETE FROM switches")
    db.execute("UPDATE run_labels SET seen = ?", (1,))
    db.execute("DELETE FROM settings")
"""
    assert {k for k, _ in writers("outside", ast.parse(probe))} == {
        "vaults", "notes", "keys", "switches", "marks", "settings",
    }


def test_advice_boundary():
    from tools.action_boundary import check

    probe = """
def send(reply: dict[str, str], words: str, error) -> None:
    print(reply["next"])
    reply["next"] = words
    reply.update({"next": words})
    dict(next=words)
    reply.update(next=words)
    reply.setdefault("next", words)
    words = "Try again with a new key"
    words = "Ask a person to settle"
    error.next_step = words
"""
    assert check(probe) == {"outside": {4, 5, 6, 7, 8, 9, 10, 11}}
