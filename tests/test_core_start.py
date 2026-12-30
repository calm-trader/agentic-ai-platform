"""The last decision and the work it admits must win together."""

from contextlib import suppress
from dataclasses import replace
from decimal import Decimal

import pytest

from causeway.contracts.delegation import Constraints
from causeway.contracts.judgment import Noul
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionStatus
from causeway.errors import ConfigurationError, ContractViolation, PolicyDenied, StoreUnavailable
from causeway.evidence import events
from causeway.sdk import Platform, RunStatus, StepOutcome, WorkflowRunner
from causeway.stores import SqliteStore
from guard_kit import CLERK, LEAD, REFUND, WORKLOAD, Desk
from store_helpers import NOW, proposed, record
from store_helpers import checkpoint as run_checkpoint
from test_guard_run import workflow
from test_retrieval_gateway import chunk


def test_same_owner(desk):
    run = desk.run(subject="é")
    run.keep_budget()
    assert desk.run(subject="é", run_id=run.run_id).identity() == run.identity()


@pytest.mark.parametrize("change", [{"subject": "e\u0301"}, {"purpose": "lending_phone"},
                                    {"capabilities": frozenset({"lend_tool"})}])
def test_wrong_owner(desk, change):
    run = desk.run(subject="é")
    head = desk.store.head()
    with pytest.raises(ContractViolation) as error:
        desk.run(run_id=run.run_id, **{"subject": "é", **change})
    assert str(error.value) == (
        "run id: original details differ: reopen with the original app, tenant, "
        "person, subject, purpose, tools and limits or start a new run for new work"
    )
    assert desk.store.head() == head


def test_two_apps(desk):
    p = desk.platform
    key = p.run_id_for("case", principal=CLERK)
    desk.run(run_id=key).keep_budget()
    other = Platform.build(replace(p.spec, name="south"), store=desk.store, signer=p.signer,
                           shares_store_with=frozenset({p.spec.name}), clock=p.clock)
    assert key != other.run_id_for("case", principal=CLERK)
    with pytest.raises(ContractViolation):
        other.rejoin(key, principal=CLERK, workload=WORKLOAD)


def test_early_hold(desk):
    key = desk.platform.run_id_for("case", principal=CLERK)
    with pytest.raises(ContractViolation, match="unknown run"):
        desk.store.set_hold(run_id=key, hold_id="case", authority="ops", active=True)
    assert not desk.store.events(run_id=key)
    desk.run(run_id=key)
    desk.store.set_hold(run_id=key, hold_id="case", authority="ops", active=True)


def test_nested_read(store, monkeypatch):
    def start(now):
        with suppress(StoreUnavailable):
            store.head()
        from store_helpers import draft
        return draft(events.PLATFORM_STARTED, run_id=events.PLATFORM, payload={"app": "desk"})

    # Invalid schedules now fail before the write. Fail after the event instead.
    def broken(*args):
        raise TypeError("cannot save the schedule")

    monkeypatch.setattr(store, "_set", broken)
    with pytest.raises(TypeError, match="schedule"):
        store.use_default_retention("test", start=start, days={"test": 1})
    assert not store.events()


def test_missing_touches(desk):
    store = desk.store
    head = store.head()
    item = replace(record(), touches=None)
    with pytest.raises(ContractViolation, match="touches"):
        store.create_action(item, proposed(item))
    assert not store.actions() and store.head() == head


def test_closed_proposal(store):
    item = record()
    run_checkpoint(store, item.intent.run_id, {}, "run.finished")
    head = store.head()
    with pytest.raises(PolicyDenied, match="ended"):
        store.create_action(item, proposed(item))
    assert not store.actions() and store.head() == head


def retry(desk, amount):
    def step(run, state):
        if run.pending:
            run = run.spawn(capabilities=frozenset({"refund_deposit"}),
                            constraints=Constraints(max_amount=Decimal(amount)))
        run.act("refund_deposit", REFUND, part="request")
        return StepOutcome.finish()

    flow = WorkflowRunner(workflow(step, "refund_deposit"))
    run = desk.run()
    wait = flow.start(run, initial={"case": "A"})
    desk.vote(wait.pending_approval_id)
    return flow.resume(run)


def test_small_helper(desk):
    assert retry(desk, 5).status is RunStatus.FAILED
    assert desk.library.did("refund_deposit") == 0


def test_wide_helper(desk):
    assert retry(desk, 50).status is RunStatus.COMPLETED
    assert desk.library.did("refund_deposit") == 1


def finish(run, data):
    return StepOutcome.finish()


def test_step_stop(desk):
    called = []

    def step(run, data):
        called.append(True)
        return StepOutcome.finish()

    run = desk.run()
    desk.store.set_switch("all", off=True, by="ops", reason="wait")
    with pytest.raises(PolicyDenied):
        WorkflowRunner(workflow(step)).start(run, initial={"case": "A"})
    assert desk.store.load_run(run.run_id) is None
    assert desk.store.load_run(f"{run.run_id}/tools")["steps"] == 0
    assert not called and not desk.events(events.RUN_STARTED)


def test_changed_graph(desk):
    def pause(run, data):
        run.act("refund_deposit", REFUND, part="payment")

    run = desk.run()
    WorkflowRunner(workflow(pause, "refund_deposit")).start(run, initial={"case": "A"})
    with pytest.raises(ConfigurationError, match="graph"):
        WorkflowRunner(workflow(finish)).resume(run)


def test_duplicate_graph(desk):
    flow = workflow(finish)
    with pytest.raises(ConfigurationError, match="duplicate"):
        Platform.build(replace(desk.platform.spec, workflows=(flow, flow)))


def test_finish_race(desk, monkeypatch):
    run = desk.run()
    swap = desk.store.swap_run

    def late(key, state, **kwargs):
        if key == run.run_id and getattr(kwargs.get("event"), "event_type", "") == "run.finished":
            from causeway.runtime.budgets import BudgetLedger
            from causeway.sdk.run import AgentRun

            # A call by this entry raced the finish, after the last checkpoint.
            ledger = BudgetLedger(run.budget.budget)
            desk.waiting(run=AgentRun(desk.platform, run.delegation, ledger), key=None, part="late")
        return swap(key, state, **kwargs)

    monkeypatch.setattr(desk.store, "swap_run", late)
    result = WorkflowRunner(workflow(finish, "refund_deposit")).start(run, initial={"case": "A"})
    assert result.status is RunStatus.BLOCKED
    assert desk.store.actions()[0].status is ActionStatus.WAITING
    assert not desk.events(events.RUN_FINISHED)


def ask(run):
    return run.ask("ordinary", {"q": Noul("Read?")}, risk_tier=RiskTier.R1_INTERNAL_READ)


def test_live_model(desk):
    run = desk.run()
    ask(run)
    assert run.model_use.calls == 1


def test_expired_model(desk):
    run = desk.run()
    desk.now = run.delegation.body.expires_at
    with pytest.raises(PolicyDenied):
        ask(run)
    assert not run.model_use.calls and not desk.events("model.called")


def test_model_stop(desk, monkeypatch):
    run = desk.run()
    swap = desk.store.swap_run

    def stop(key, state, **kwargs):
        event = kwargs.get("event")
        if event and event.event_type == "model.called":
            desk.store.set_switch(f"model:{event.payload['model_id']}", off=True,
                                  by="ops", reason="wait")
        return swap(key, state, **kwargs)

    monkeypatch.setattr(desk.store, "swap_run", stop)
    with pytest.raises(PolicyDenied):
        ask(run)
    assert not run.model_use.calls and not desk.events("model.called")


def test_live_reader(desk):
    run = desk.run()
    desk.platform.retrieval.ingest(chunk(tenant=run.tenant))
    assert len(run.retrieve("asthma").chunks) == run.budget.retrieved_chunks == 1


def test_withdrawal_needs_an_operator(desk):
    pages = desk.platform.retrieval
    page = chunk(tenant=CLERK.tenant, subject="M-1001", read_via="read_member")
    pages.ingest(page)
    with pytest.raises(ContractViolation, match="does not hold a required authority"):
        pages.withdraw(page.citation(), person=LEAD, reason="page is too old now")
    assert desk.run().retrieve("asthma").chunks == (page,)


def test_withdrawn_read(tmp_path, monkeypatch):
    from causeway.knowledge import RetrievalGateway

    path = tmp_path / "s.db"
    with SqliteStore(path) as store, SqliteStore(path) as other:
        desk = Desk(store)
        run = desk.run()
        page = chunk(tenant=run.tenant, subject="M-1001", updated_at=NOW, read_via="read_member")
        desk.platform.retrieval.ingest(page)
        second = Desk(other).platform.retrieval
        second.ingest(page)
        query = RetrievalGateway._prepare

        def withdraw(self, *args, **kwargs):
            result = query(self, *args, **kwargs)
            editor = replace(LEAD, roles=frozenset({"platform-approver"}))
            second.withdraw(page.citation(), person=editor, reason="page is too old now")
            return result

        monkeypatch.setattr(RetrievalGateway, "_prepare", withdraw)
        with pytest.raises(PolicyDenied, match="withdrawn"):
            run.retrieve("asthma")
        assert not run.budget.retrieved_chunks and not desk.events(events.RETRIEVAL_PERFORMED)
        assert store.load_run(f"{run.run_id}/subject-read") is None


def test_retired_reader(desk):
    from causeway.registry.models import ModelCatalog
    from causeway.sdk.platform import offline_catalog

    spec = desk.platform.spec
    cards = offline_catalog(spec).all()
    reader = replace(cards[0], id="reader", retired=True)
    page = chunk(tenant=CLERK.tenant, subject="M-1001", label="personal", read_via="read_member",
                 purposes=frozenset({"lending"}))
    with Platform.build(replace(spec, agent_model="reader", knowledge=(page,)),
                        catalog=ModelCatalog([*cards, reader])) as platform:
        run = platform.begin(principal=CLERK, workload=WORKLOAD, purpose="lending",
                             subject="M-1001", capabilities=frozenset({"lend_tool"}))
        with pytest.raises(PolicyDenied, match="reader"):
            run.retrieve("asthma", allowed_labels=frozenset({"personal"}))
        assert not run.budget.retrieved_chunks


def test_open_payment(store):
    from store_helpers import begin

    first, other = record(), record()
    for item in (first, other):
        store.create_action(item, proposed(item))
    begin(store, first)
    head = store.head()
    with pytest.raises(PolicyDenied, match="outcome still open"):
        begin(store, other)
    assert store.head() == head and store.action(other.intent.action_id) == other


def test_end_with_open_work(desk):
    run, pause = desk.waiting()
    assert run.end().status is RunStatus.CANCELLED
    assert desk.status(pause.action_id) is ActionStatus.STALE
    assert not desk.events(events.RUN_FINISHED)


def test_one_step_wins(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / "race.db"
    with SqliteStore(path) as first, SqliteStore(path) as second:
        desks = Desk(first), Desk(second)
        one = desks[0].run()
        two = desks[1].run(run_id=one.run_id)
        entered = []
        ready = Barrier(2)

        def step(run, state):
            entered.append(run)
            return StepOutcome.finish()

        def start(run):
            store = run.platform._store
            swap = store.swap_run

            def together(key, state, **kwargs):
                if key == run.run_id and kwargs.get("step") is not None:
                    ready.wait(timeout=5)
                return swap(key, state, **kwargs)

            store.swap_run = together
            try:
                return WorkflowRunner(workflow(step)).start(run, initial={"case": "A"}).status
            except (ContractViolation, PolicyDenied) as exc:
                assert "another worker holds" in str(exc) or "run ended" in str(exc)
                return "refused"

        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(start, (one, two))) == ["completed", "refused"]
        assert len(entered) == len(desks[0].events(events.RUN_STARTED)) == 1
        assert first.load_run(f"{one.run_id}/tools")["steps"] == 1
        assert first.load_run(one.run_id)["status"] == "completed"


def test_reopen_owner(tmp_path):
    path = tmp_path / "owner.db"
    with SqliteStore(path) as store:
        run = Desk(store).run(subject="é")
        run.keep_budget()
    with SqliteStore(path) as store:
        desk = Desk(store)
        with pytest.raises(ContractViolation):
            desk.run(run_id=run.run_id, subject="e\u0301")
        assert desk.run(run_id=run.run_id, subject="é").identity() == run.identity()


def test_plain_connection(tmp_path):
    path = tmp_path / "other.db"
    with SqliteStore(path) as store, SqliteStore(path) as other:
        run = Desk(store).run()
        item = record(run_id=run.run_id)
        with pytest.raises(ContractViolation):
            other.create_action(item, proposed(item))
        assert not store.actions()


def test_other_clock(desk):
    p = desk.platform
    run = desk.run()
    body = run.delegation.body
    Platform.build(replace(p.spec, name="south"), store=desk.store, signer=p.signer,
                   shares_store_with=frozenset({p.spec.name}), clock=lambda: body.issued_at)
    desk.now = body.expires_at
    with pytest.raises(PolicyDenied):
        ask(run)
    assert not run.model_use.calls


def test_other_guard(desk):
    run, wait = desk.waiting()
    desk.vote(wait.approval_id)
    desk.guard.resume(wait.action_id, run_id=run.run_id, caller=run.delegation)
    p = desk.platform
    other = Platform.build(replace(p.spec, name="south"), store=desk.store, signer=p.signer,
                           shares_store_with=frozenset({p.spec.name}), clock=p.clock)
    with pytest.raises(ContractViolation):
        other.guard.resume(wait.action_id, run_id=run.run_id, caller=run.delegation)


def test_recall_stop(desk, monkeypatch):
    run = desk.run()
    run.remember("test", "open")
    assert run.recall("test") is not None
    commit = desk.store.commit_read

    def stop(admission, event, **kwargs):
        if event.event_type == events.MEMORY_READ:
            desk.store.set_switch("all", off=True, by="ops", reason="wait")
        return commit(admission, event, **kwargs)

    monkeypatch.setattr(desk.store, "commit_read", stop)
    with pytest.raises(PolicyDenied):
        run.recall("test")
    assert len(desk.events(events.MEMORY_READ)) == 1


def test_bound_handler():
    from functools import partial

    def handler(run, data, value):
        return StepOutcome.finish()

    assert workflow(partial(handler, value=1)).fingerprint() != workflow(
        partial(handler, value=2)
    ).fingerprint()


def test_handler_setting():
    def handler(value):
        def step(run, data):
            return StepOutcome.finish(answer=value)

        return workflow(step).fingerprint()

    assert handler("yes") != handler("no")
    assert handler(("yes", 1)) != handler(("yes", True))
    assert handler("yes") == handler("yes")


def test_handler_counter():
    count = 0

    def step(run, data):
        nonlocal count
        count += 1
        return StepOutcome.finish()

    flow = workflow(step)
    before = flow.fingerprint()
    step(None, {})
    assert count == 1 and flow.fingerprint() == before


def test_graph_snapshot():
    edges = set()
    allowed = set()
    step = replace(workflow(finish).steps[0], edges=edges, capabilities=allowed)
    steps = [step]
    flow = replace(workflow(finish), steps=steps)
    steps.clear()
    allowed.add("refund_deposit")
    edges.add("other")
    assert len(flow.steps) == 1
    assert not flow.steps[0].edges and not flow.capabilities


def test_ordinary_reservation(store, monkeypatch):
    from test_true_numbers import SAY, Writer, begin, library, of

    platform = library(store)
    run = begin(platform)
    client = Writer(2, 3)
    run.complete("writer", client, SAY)
    before = run.model_use
    called = of(platform, "model.called")
    assert before.calls == client.calls == len(called) == 1
    swap = store.swap_run
    expires_at = run.delegation.body.expires_at

    def expire(key, state, **kwargs):
        event = kwargs.get("event")
        if event and event.event_type == "model.called":
            store.bind_clock(platform.audience, lambda: expires_at)
        return swap(key, state, **kwargs)

    monkeypatch.setattr(store, "swap_run", expire)
    with pytest.raises(PolicyDenied, match="expired"):
        run.complete("writer", client, SAY)
    assert run.model_use == before and client.calls == 1
    assert of(platform, "model.called") == called


def test_direct_call(desk):
    from causeway.gateway.model_gateway import RunContext

    run = desk.run()
    context = run._context(desk.platform.registry.get("read_member").risk_tier)
    untrusted = RunContext(context.run_id, context.tenant, context.actor, context.purpose,
                           context.risk_tier, context.subject, context.principal_id)
    judge = desk.platform.models.judge_for(untrusted, desk.guard.vault(run.run_id), {})
    with pytest.raises(PolicyDenied, match="signed"):
        judge.ask("ordinary", {"q": Noul("Read?")})
    assert not run.model_use.calls


def test_locked_day(desk, monkeypatch):
    from datetime import timedelta

    desk.now = NOW.replace(hour=23, minute=59)
    run = desk.run()
    swap = desk.store.swap_run

    def midnight(key, state, **kwargs):
        event = kwargs.get("event")
        if event and event.event_type == "model.called":
            desk.now += timedelta(minutes=1)
        return swap(key, state, **kwargs)

    monkeypatch.setattr(desk.store, "swap_run", midnight)
    with pytest.raises(PolicyDenied, match="day"):
        ask(run)
    assert not run.model_use.calls and not desk.events("model.called")


def test_settle_once(desk, monkeypatch):
    budgets = desk.platform.models._budgets
    close, sent = budgets.settle, []
    run = desk.run()

    def twice(key, **kwargs):
        close(key, **kwargs)
        sent.append((key, kwargs))

    monkeypatch.setattr(budgets, "settle", twice)
    ask(run)
    before = run.model_use
    key, kwargs = sent[0]
    with pytest.raises(ContractViolation, match="already closed"):
        close(key, **kwargs)
    assert run.model_use == before and len(desk.events("model.answered")) == 1


def test_late_note(desk, monkeypatch):
    from datetime import timedelta

    run = desk.run()
    run.remember("note", "old", ttl=timedelta(seconds=1))
    commit = desk.store.commit_read

    def late(*args, **kwargs):
        desk.now += timedelta(seconds=1)
        return commit(*args, **kwargs)

    monkeypatch.setattr(desk.store, "commit_read", late)
    with pytest.raises(PolicyDenied, match="expired"):
        run.recall("note")
    assert not desk.events(events.MEMORY_READ)


def test_sibling_read(store, monkeypatch):
    from test_true_numbers import SAY, Writer, begin, library

    platform = library(store)
    first, second = begin(platform), begin(platform)
    swap = store.swap_run

    def late(key, state, **kwargs):
        event = kwargs.get("event")
        if event and event.event_type == events.MODEL_CALLED:
            store.add_run_labels(second.run_id, frozenset({"personal"}))
        return swap(key, state, **kwargs)

    monkeypatch.setattr(store, "swap_run", late)
    client = Writer()
    with pytest.raises(PolicyDenied, match="clearance"):
        first.complete("writer", client, SAY)
    assert first.model_use.calls == client.calls == 0


def test_read_midnight(desk, monkeypatch):
    from datetime import timedelta

    from guard_kit import NOW

    desk = Desk(desk.store, agent_model="offline-judge", now=NOW.replace(hour=23, minute=59))
    run = desk.run()
    desk.platform.retrieval.ingest(chunk(tenant=run.tenant))
    commit = desk.store.commit_read

    def late(*args, **kwargs):
        desk.now += timedelta(minutes=1)
        return commit(*args, **kwargs)

    monkeypatch.setattr(desk.store, "commit_read", late)
    with pytest.raises(PolicyDenied, match="day"):
        run.retrieve("asthma")
    assert not run.budget.retrieved_chunks and not desk.events(events.RETRIEVAL_PERFORMED)


@pytest.mark.parametrize("reason", ["expired", "off"])
def test_reader_terms(store, reason):
    from guard_kit import READ
    from test_guard_obligations import plain_profile

    desk = Desk(store, profile=plain_profile(), agent_model="offline-judge")
    run = desk.run()
    assert run.act("read_member", READ).output["email"] == "wil@example.org"
    if reason == "off":
        store.set_switch("model:offline-judge", off=True, by="ops", reason="wait")
    else:
        desk.platform.models._approved = lambda card: False
    assert run.act("read_member", READ).output["email"].startswith("[PERSONAL:")


@pytest.mark.parametrize("stage", ["model.called", "model.answered"])
def test_atomic_bill(store, monkeypatch, stage):
    from test_true_numbers import SAY, Writer, begin, library, of

    platform = library(store, most=20)
    run = begin(platform)
    client = Writer(2, 3)
    day = platform.models._budgets._day(run.model_use.person)
    update = store._account_call

    def crash(db, event, *args):
        update(db, event, *args)
        if event.event_type == stage:
            raise StoreUnavailable("lost write")

    monkeypatch.setattr(store, "_account_call", crash)
    with pytest.raises(StoreUnavailable, match="lost write"):
        run.complete("writer", client, SAY)
    sent = int(stage == "model.answered")
    assert run.model_use.open_calls == run.model_use.calls == client.calls == sent
    assert store.load_run(day)["tokens"] == run.model_use.tokens == 20 * sent
    assert len(of(platform, events.MODEL_CALLED)) == sent
    assert not of(platform, events.MODEL_ANSWERED)


@pytest.mark.parametrize("change", ["card", "reader"])
def test_reader_release(desk, change):
    from causeway.registry.models import ModelCatalog
    from causeway.sdk.platform import offline_catalog

    old = desk.platform
    run = desk.run()
    ask(run)
    spec = old.spec
    judge, = offline_catalog(spec).all()
    if change == "reader":
        spec = replace(spec, agent_model=judge.id)
    else:
        judge = replace(judge, version="2")
    other = Platform.build(spec, store=desk.store, signer=old.signer, clock=old.clock,
                           catalog=ModelCatalog([judge]))
    with pytest.raises(PolicyDenied):
        ask(run)
    assert run.model_use.calls == 1
    desk.platform = other
    ask(desk.run())


def test_missing_call(desk, monkeypatch):
    run = desk.run()
    swap = desk.store.swap_run

    def lost(key, state, **kwargs):
        event = kwargs.get("event")
        if event and event.event_type == events.MODEL_CALLED:
            payload = dict(event.payload)
            payload.pop("call_id")
            kwargs["event"] = replace(event, payload=payload)
        return swap(key, state, **kwargs)

    monkeypatch.setattr(desk.store, "swap_run", lost)
    with pytest.raises(ContractViolation, match="missing call id"):
        ask(run)
    assert run.model_use.calls == 0 and not desk.events(events.MODEL_CALLED)
