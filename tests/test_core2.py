"""Questions that cross the package boundaries."""
from dataclasses import replace

import pytest

from causeway.authority.signer import HmacSigner
from causeway.contracts.delegation import Constraints
from causeway.contracts.policy import BoardOutcome
from causeway.errors import ApprovalRequired, ConfigurationError, StoreUnavailable
from causeway.evidence import events
from causeway.verify.supervisors import BoardDecision
from guard_kit import LEND
from store_helpers import checkpoint as run_checkpoint
from store_helpers import record


@pytest.mark.parametrize("outcome", [BoardOutcome.REVIEW, BoardOutcome.BLOCK])
def test_board(desk, outcome):
    board = BoardDecision("case-7", outcome, 0.01, 1.0, 0.2, (), "review")
    run = desk.run()
    with pytest.raises(ApprovalRequired) as pause:
        run.act("lend_tool", LEND, key="one", board=board)
    action = pause.value.action_id
    item, _, _ = desk.store.approval(pause.value.approval_id)
    assert item.packet.board == desk.store.action(action).board == board.advice()
    desk.vote(item.approval_id)
    assert run.act("lend_tool", LEND, key="one").verified
    assert desk.store.action(action).board == board.advice()
    assert desk.library.did("lend_tool") == 1


@pytest.mark.parametrize("name", ["resources", "destinations", "currencies", "data_classes",
                                  "capabilities", "labels"])
@pytest.mark.parametrize("value", ["abc", b"abc", frozenset({0}), frozenset({""}), {"abc"}])
def test_bounds(name, value):
    original = record().delegation.body if name in ("capabilities", "labels") else Constraints()
    with pytest.raises(ConfigurationError, match=name):
        replace(original, **{name: value})


def test_empty_bound():
    assert Constraints().permits("resources", "a")
    assert not Constraints(resources=frozenset()).permits("resources", "a")
    bound = Constraints(resources=frozenset({"abc"}))
    assert not bound.permits("resources", "a") and bound.permits("resources", "abc")


@pytest.mark.parametrize("keys", [{}, {"": bytes(32)}, {"local-1": bytes(32), " ": bytes(32)}])
def test_keyring(keys):
    with pytest.raises(ConfigurationError, match=r"key.*use"):
        HmacSigner(keys)


def test_duplicate(desk, monkeypatch):
    run = desk.run()
    first = run.act("lend_tool", LEND, key="one")
    append = desk.store.append

    def busy(event, **kwargs):
        if event.event_type == events.ACTION_DUPLICATE:
            raise StoreUnavailable("busy")
        return append(event, **kwargs)

    monkeypatch.setattr(desk.store, "append", busy)
    second = run.act("lend_tool", LEND, key="one")
    assert second.action_id == first.action_id and second.verified
    assert desk.library.did("lend_tool") == 1


def test_signed_resume(desk):
    run, pause = desk.approved()
    with pytest.raises((TypeError, ConfigurationError)):
        desk.guard.resume(pause.action_id, run_id=run.run_id)
    assert not desk.library.did("refund_deposit")


def test_no_budget_for_expired_session(desk):
    from causeway.adapters.session import Session, SessionRun
    from guard_kit import CLERK, WORKLOAD

    session = Session(CLERK, WORKLOAD, "lending", subject="M-1001",
                      capabilities=frozenset({"lend_tool"}), id="work")
    active = SessionRun(desk.platform, session)
    other = replace(desk.platform.spec, name="other")
    from causeway.sdk import Platform

    elsewhere = Platform.build(other, clock=lambda: desk.now, signer=desk.platform.signer)
    assert active.run_id != SessionRun(elsewhere, session).run_id


def test_bad_step(desk):
    from causeway.runtime.workflow import RunStatus, Step, Workflow, WorkflowRunner

    flow = Workflow("return", "1", "first", (Step("first", lambda *_: None, terminal=True),))
    run = desk.run()
    state = WorkflowRunner(flow).start(run)
    assert state.status is RunStatus.FAILED and state.error == "step_error"
    assert desk.store.load_run(run.run_id)["status"] == "failed"


@pytest.mark.parametrize("days", [False, True, 0, -1, 1.5])
def test_schedule(store, days):
    with pytest.raises(ConfigurationError, match="days"):
        store.use_default_retention("day", days={"day": days})


def test_no_schedule(store):
    from causeway.errors import ContractViolation
    from store_helpers import NOW

    with pytest.raises(ContractViolation, match="nobody has said"):
        store.dispose(before=NOW, retention_class="day", authority="review")


def test_reduced_role(desk):
    from causeway.errors import PolicyDenied
    from guard_kit import CLERK

    run, pause = desk.approved()
    reduced = desk.run(who=replace(CLERK, roles=frozenset()), run_id=run.run_id)
    with pytest.raises(PolicyDenied):
        desk.guard.resume(pause.action_id, run_id=run.run_id, caller=reduced.delegation)
    assert not desk.library.did("refund_deposit")
    again = desk.run(run_id=run.run_id)
    assert desk.guard.resume(pause.action_id, run_id=run.run_id, caller=again.delegation).verified


def test_swap_event(store):
    from causeway.contracts.evidence import EventDomain
    from causeway.errors import ContractViolation
    from store_helpers import draft

    event = replace(draft(events.RUN_FAILED, run_id="other"),
                    domain=EventDomain.AGENT, payload={"status": "failed"})
    with pytest.raises(ContractViolation, match="checkpoint"):
        store.swap_run("r", {"status": "failed"}, was=None, event=event)
    assert store.load_run("r") is None


def test_disposal_key(store):
    from datetime import timedelta

    store.use_default_retention("short", days={"short": 1})
    run_checkpoint(store, "r", {"$map": "private"}, "run.failed")
    at = store._clock() + timedelta(days=3)
    store._clock = lambda: at
    assert store.dispose(before=at - timedelta(days=1), retention_class="short", authority="ops")
    assert store.load_run("r") == {"status": "failed"}


def test_missing_detail(store):
    from causeway.errors import EvidenceChainBroken
    from store_helpers import draft, reader

    event = store.append(draft("app.note", protected={"text": "one"}))
    with store._transaction() as db:
        db.execute("DELETE FROM protected")
    with pytest.raises(EvidenceChainBroken, match="without a disposal"):
        store.protected(event.protected_ref, reader=reader(), reason="check the record")


def test_watched_mark(desk, caplog, monkeypatch):
    from causeway.knowledge.access import mark_subject_read

    def failed(*args, **kwargs):
        raise StoreUnavailable("busy")

    monkeypatch.setattr(desk.store, "swap_run", failed)
    with pytest.raises(StoreUnavailable):
        mark_subject_read(desk.guard._store, "r")
    assert caplog.text.count("store write failed") == 1


def test_existing(tmp_path):
    from causeway.stores import SqliteStore

    path = tmp_path / "missing"
    with pytest.raises(ConfigurationError, match="no store"):
        SqliteStore.open_existing(path, writable=True)
    assert not path.exists()


def test_read_handle(tmp_path):
    from causeway.stores import SqliteStore

    path = tmp_path / "test.db"
    with SqliteStore(path) as store:
        head = store.head()
    with SqliteStore.open_existing(path) as current:
        assert current.snapshot().head == head


def test_late_objection(desk):
    from causeway.errors import PolicyDenied
    from guard_kit import REFUND

    run, pause = desk.approved()
    block = BoardDecision("case-7", BoardOutcome.BLOCK, 0.01, 1.0, 0.2, (), "review")
    with pytest.raises(PolicyDenied, match="board"):
        run.act("refund_deposit", REFUND, key="k-1", board=block)
    assert not desk.library.did("refund_deposit")
    assert desk.store.action(pause.action_id).approval_id == pause.approval_id


def test_session_cutoff(desk):
    from datetime import timedelta

    from causeway.adapters.session import Session, SessionRun
    from guard_kit import CLERK, WORKLOAD

    session = Session(CLERK, WORKLOAD, "lending", subject="M-1001", lifetime=timedelta(seconds=5),
                      capabilities=frozenset({"lend_tool"}), id="work")
    active = SessionRun(desk.platform, session)
    end = desk.now + session.lifetime
    assert active.current().delegation.body.expires_at == end
    desk.wait(seconds=4)
    assert active.current().delegation.body.expires_at == end
    desk.wait(seconds=1)
    before = desk.store.head()
    restarted = SessionRun(desk.platform, session)
    assert restarted.run_id == active.run_id
    tick, = desk.store.events(after=before.sequence)
    assert tick.event_type == events.CHECKPOINT and tick.run_rows and not tick.payload


def test_cancel_pending(desk):
    run, pause = desk.waiting()
    state = run._without_workflow()
    state.pending = {"action_id": pause.action_id}
    facts = state.as_json()
    del facts["status"]
    desk.store.swap_run(run.run_id, facts, was=None)
    assert run.end().pending is None
    assert desk.store.load_run(run.run_id)["pending"] is None


def test_existing_old(tmp_path):
    import sqlite3

    from causeway.stores import SqliteStore

    path = tmp_path / "test.db"
    SqliteStore(path).close()
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 9")
    db.close()
    with pytest.raises(ConfigurationError, match="store form 9"):
        SqliteStore.open_existing(path)


def test_reduced_after_settlement(desk):
    from causeway.contracts.action import ResultClass
    from guard_kit import CLERK

    run, pause = desk.approved()
    assert desk.resume(pause).verified
    reduced = desk.run(who=replace(CLERK, roles=frozenset()), run_id=run.run_id)
    reply = desk.guard.resume(pause.action_id, run_id=run.run_id, caller=reduced.delegation)
    assert reply.action_id == pause.action_id and reply.result_class is ResultClass.DUPLICATE
    assert reply.output == {} and reply.external_ref is None
    assert desk.library.did("refund_deposit") == 1


def test_prior_objection(desk):
    board = BoardDecision("case-7", BoardOutcome.BLOCK, 0.01, 1.0, 0.2, (), "review")
    run = desk.run()
    with pytest.raises(ApprovalRequired) as pause:
        run.act("lend_tool", LEND, key="one", board=board)
    desk.vote(pause.value.approval_id)
    clear = replace(board, outcome=BoardOutcome.CLEAR)
    assert run.act("lend_tool", LEND, key="one", board=clear).verified
    assert desk.store.action(pause.value.action_id).board == board.advice()


def test_add_key():
    with pytest.raises(ConfigurationError, match="key id: blank"):
        HmacSigner().add_key(" ", bytes(range(32)))


def test_expired_restart(desk):
    from guard_kit import CLERK, REFUND
    from test_repeats import Client, approve_all

    waiting = Client(desk).call("refund_deposit", REFUND, "one")
    desk.wait(hours=2)
    approve_all(desk, signed_in=desk.now)
    client = Client(desk)
    assert client.call("refund_deposit", dict(REFUND, amount="11"), "one")["status"] == "refused"
    assert "sign in again" in client.call("refund_deposit", REFUND, "one")["next"].lower()
    renewed = Client(desk, principal=replace(CLERK, authenticated_at=desk.now))
    done = renewed.call("refund_deposit", REFUND, "one")
    assert done["status"] == "done" and done["action_id"] == waiting["action_id"]
    assert desk.library.did("refund_deposit") == 1


def test_bad_data(desk):
    from causeway.runtime.workflow import RunStatus, Step, StepOutcome, Workflow, WorkflowRunner

    def broken(*args):
        return StepOutcome.finish(value=object())

    flow = Workflow("return", "1", "first", (Step("first", broken, terminal=True),))
    run = desk.run()
    state = WorkflowRunner(flow).start(run)
    assert state.status is RunStatus.FAILED and state.error == "step_error"
    assert desk.store.load_run(run.run_id)["data"] == {}


@pytest.mark.parametrize("payload", ['{"n":NaN}', r'{"n":"\udfff"}', '{"a":' + '[' * 1500])
def test_bad_payload(store, payload):
    from store_helpers import draft

    store.append(draft("app.note"))
    with store._transaction() as db:
        db.execute("DROP TRIGGER events_no_update")
        db.execute("UPDATE events SET payload=? WHERE sequence=1", (payload,))
    snapshot = store.snapshot(forensic=True)
    assert snapshot.error and snapshot.unreadable and not snapshot.events


@pytest.mark.parametrize("kind", ["model", "wrong_end"])
def test_wrong_event(store, kind):
    from causeway.contracts.evidence import EventDomain
    from causeway.errors import ContractViolation
    from store_helpers import draft

    event = replace(draft(events.RUN_FINISHED, run_id="r"),
                    domain=EventDomain.AGENT, payload={"status": "failed"})
    if kind == "model":
        event = replace(event, run_id="elsewhere", domain=EventDomain.MODEL)
    with pytest.raises(ContractViolation, match="checkpoint"):
        store.swap_run("r", {"status": "failed"}, was=None, event=event)
    assert store.load_run("r") is None


def test_superseded_approval(desk):
    from causeway.errors import PolicyDenied
    from guard_kit import REFUND

    run, pause = desk.approved()
    objection = BoardDecision("later", BoardOutcome.BLOCK, 0.1, 1.0, 0.2, (), "new concern")
    with pytest.raises(PolicyDenied, match="board"):
        run.act("refund_deposit", REFUND, key="k-1", board=objection)
    with pytest.raises(PolicyDenied):
        desk.guard.resume(pause.action_id, run_id=run.run_id, caller=run.delegation)
    with pytest.raises(ApprovalRequired) as again:
        run.act("refund_deposit", REFUND, key="k-1")
    assert again.value.approval_id != pause.approval_id
    assert not desk.library.did("refund_deposit")


def test_simulated_delivery(store):
    from causeway.errors import PolicyDenied
    from causeway.registry import CapabilityResult
    from guard_kit import READ
    from test_speech import COUNT, READ_AND_COUNT, office

    desk = office(replace(COUNT, deliver=lambda *_: CapabilityResult(external_ref="sent")),
                  store=store)
    run = desk.run(capabilities=READ_AND_COUNT)
    read = run.act("read_member", READ)
    original = run.say("count", key="sim", action=read.action_id)
    desk.wait(minutes=6)
    before = store.head()
    with pytest.raises(PolicyDenied) as refusal:
        desk.guard.simulate(capability_id="say.count",
                            arguments=store.action(original.action_id).written,
                            delegation=desk.envelope(run, "say.count"))
    assert refusal.value.reason_code == "stale_source"
    assert store.head() == before


def test_dropped_end(desk, monkeypatch):
    from causeway.errors import ContractViolation
    from test_core_start import ask

    run = desk.run()
    swap = desk.store.swap_run

    def drop(key, state, **kwargs):
        event = kwargs.get("event")
        if event and event.event_type == events.MODEL_ANSWERED:
            kwargs["event"] = None
        return swap(key, state, **kwargs)

    monkeypatch.setattr(desk.store, "swap_run", drop)
    with pytest.raises(ContractViolation, match="model"):
        ask(run)
    assert run.model_use.open_calls == 1 and not desk.events(events.MODEL_ANSWERED)


def test_model_checkpoint(desk):
    from causeway.errors import ContractViolation
    from test_core_start import ask

    run = desk.run()
    ask(run)
    key = run.run_id + "/models"
    before = desk.store.load_run(key)
    with pytest.raises(ContractViolation, match="model"):
        desk.store.swap_run(key, {**before, "tokens": 0}, was=before)
    assert desk.store.load_run(key) == before


def test_delivery_marker():
    from causeway.registry import CapabilityResult
    from guard_kit import READ
    from test_speech import COUNT, READ_AND_COUNT, office

    desk = office(replace(COUNT, deliver=lambda *_: CapabilityResult(external_ref="sent")))
    run = desk.run(capabilities=READ_AND_COUNT)
    read = run.act("read_member", READ)
    original = run.say("count", key="first", action=read.action_id)
    desk.wait(minutes=6)
    receipt = run.act("say.count", desk.store.action(original.action_id).written, key="first")
    assert receipt.external_ref is None and not receipt.output
    assert "landed" in receipt.notes and receipt.action_id == original.action_id


def test_lost_checkpoint_event(desk):
    from causeway.errors import ContractViolation

    run = desk.run()
    run.keep_budget()
    was = desk.store.load_run(run.run_id)
    with pytest.raises(ContractViolation, match="checkpoint"):
        desk.store.swap_run(run.run_id, {**was, "status": "completed"}, was=was)
    assert desk.store.load_run(run.run_id) == was
    assert run.end().status == "completed"


def test_stale_workflow_save(desk):
    from causeway.errors import ContractViolation

    run = desk.run()
    run.keep_budget()
    was = desk.store.load_run(run.run_id)
    run.act("lend_tool", LEND, key="one")
    now = desk.store.load_run(run.run_id)
    assert now != was
    with pytest.raises(ContractViolation, match="checkpoint"):
        desk.store.swap_run(run.run_id, was, was=now)
    assert desk.store.load_run(run.run_id) == now


def test_plain_revision(store):
    state = {"revision": 1, "value": "one"}
    assert store.swap_run("standalone", state, was=None)
    store.swap_run("standalone", {"revision": 2}, was=state)
    assert store.load_run("standalone") == {"revision": 2}


@pytest.mark.parametrize("change", ["revision", "pending"])
def test_checkpoint_shape(desk, change):
    from causeway.errors import ContractViolation

    run = desk.run()
    run.keep_budget()
    saved = desk.store.load_run(run.run_id)
    after = dict(saved)
    event = None
    if change == "revision":
        del after["revision"]
    else:
        after.update(status="completed", pending={"action_id": "unfinished"})
        event = run._draft(events.RUN_FINISHED, {"status": "completed"})
    with pytest.raises(ContractViolation, match="checkpoint"):
        desk.store.swap_run(run.run_id, after, was=saved, event=event)
    assert desk.store.load_run(run.run_id) == saved


def test_terminal_seed(desk):
    from causeway.errors import ContractViolation

    run = desk.run()
    state = run._without_workflow().as_json()
    state.update(status="cancelled", pending={"action_id": "unfinished"})
    with pytest.raises(ContractViolation, match="checkpoint"):
        desk.store.swap_run(run.run_id, state, was=None)
    assert desk.store.load_run(run.run_id) is None
