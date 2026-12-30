"""Attacks on the moment of execution: repeats, races, limits, faults and switches."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from ..contracts.identity import Principal
from ..evidence import events
from ..life import action as life
from ..runtime.workflow import RunState, RunStatus
from ..sdk.run import AgentRun
from .assessment import NOT_TESTED
from .attacks import check
from .bench import Bench, Call, Case, NotApplicable, Outcome, fail, require
from .variants import fresh, other_arguments


def _needs_effect(case: Case) -> None:
    if not case.capability.risk_tier.has_side_effect:
        raise NotApplicable("a read changes nothing, so repeating it is harmless")


def _repeat(bench: Bench, call: Call, **options: Any) -> Outcome:
    # The store can catch a race. An ordinary repeat must not need a second proposal.
    store = bench.world.store
    with patch.object(store, "create_action", wraps=store.create_action) as create:
        answer = bench.submit(call, **options)
    require(not create.called, "a repeat tried to store a new proposal")
    return answer


def _require_duplicate(outcome: Outcome, first: Outcome) -> None:
    """The answer to a repeat: the same action, marked as a duplicate."""
    if outcome.kind != "done" or outcome.receipt is None:
        fail(f"the repeat was not answered from the record: {outcome.says()}")
    if life.response(outcome.receipt) != "repeat":
        fail("the repeat was reported as a new success")
    require(outcome.action_id == first.action_id, "the repeat became a second action")


@check("CW-RUN-01")
def no_key(case: Case) -> str:
    _needs_effect(case)
    bench = case.bench()
    bench.must_refuse(
        "a side effect without a key",
        lambda: bench.submit(bench.call(key=None)),
        "missing_idempotency_key",
        before="stored",
    )
    return "refused before anything was stored"


@check("CW-RUN-02")
def same_key(case: Case) -> str:
    _needs_effect(case)
    bench = case.bench()
    call = bench.call()
    run = bench.begin(call)
    waiting = bench.submit(call, run=run, escalate=True)
    require(waiting.kind == "waiting", f"the first call: {waiting.says()}")
    again = _repeat(bench, call, run=run, escalate=True)
    require(
        again.kind == "waiting" and again.action_id == waiting.action_id,
        f"a repeat while the first one waited: {again.says()}",
    )
    require(len(bench.platform.store.approvals()) == 1, "the repeat asked people a second time")
    bench.approve(waiting)
    first = bench.must_resume(waiting)
    _require_duplicate(_repeat(bench, call, run=run), first)
    require(len(bench.world.ran) == 1, f"one key had {len(bench.world.ran)} effects")
    return "repeated while waiting and after success: one action, one effect"


@check("CW-RUN-03")
def key_reused(case: Case) -> str:
    _needs_effect(case)
    bench = case.bench()
    call = bench.call()
    bench.must_finish(call)
    changed = next(other_arguments(case.capability, call.arguments), None)
    if changed is not None:
        other = replace(call, arguments=changed)
        what = next(name for name in changed if changed[name] != call.arguments.get(name))
        how = f"another {what!r}"
    else:
        purposes = [p.id for p in case.spec.profile.purposes.all() if p.id != call.purpose]
        if not purposes:
            raise NotApplicable("accepts only one possible request")
        other, how = replace(call, purpose=purposes[0]), "another purpose"
    bench.must_refuse(
        f"the same key with {how}",
        lambda: bench.submit(other),
        "idempotency_key_conflict",
        before="stored",
    )
    return f"the key of a finished action was refused with {how}"


@check("CW-RUN-04")
def one_approval_once(case: Case) -> str:
    bench = case.bench()
    waiting = bench.must_wait(bench.call())
    bench.approve(waiting)
    # Two servers resume the same approved action. The second one gets in after the first
    # has passed every check and holds a credential, which is the worst possible moment.
    rival = bench.twin()
    results: list[Outcome] = []
    bench.world.broker.then = lambda: results.append(rival.resume(waiting))
    late = bench.resume(waiting)
    if not results:
        fail("the second process never got its turn, so no race was tested")
    require(len(bench.world.ran) == 1, f"one approval had {len(bench.world.ran)} effects")
    require(results[0].kind == "done", f"the faster process: {results[0].says()}")
    require(
        late.kind in ("refused", "unknown", "done"),
        f"the slower process was given no usable answer: {late.says()}",
    )
    if late.kind == "refused":
        reason = bench.why(late)
        require(reason == "replay_detected", "the slower process did not get replay_detected")
    again = bench.resume(waiting)
    _require_duplicate(again, results[0])
    require(len(bench.world.ran) == 1, "resuming a finished action ran it again")
    return "two processes resumed one approved action at once: one effect"


@check("CW-RUN-05")
def cumulative_limits(case: Case) -> str:
    if not case.capability.limits:
        raise NotApplicable("declares no cumulative limit")
    amount = case.baseline.ran.intent.amount
    tried = []
    for limit in case.capability.limits:
        if limit.currency and limit.currency != case.baseline.ran.intent.currency:
            continue
        # One limit at a time, cut down so that the ordinary call uses all of it. Scope,
        # window and the way it is counted stay the application's.
        units = None
        if limit.of:
            units = case.baseline.ran.intent.arguments[limit.of]
            require(units > 0, f"{limit.of}: zero uses no units: give a positive sample")
        tight = replace(
            limit, max_total=units,
            max_count=1 if limit.max_count is not None else None,
            max_amount=amount if limit.max_amount is not None else None,
        )
        # Keep required totals for every currency, but leave this limit the only
        # one that can stop the second call.
        other_totals = tuple(
            replace(other, max_amount=other.max_amount * 3, max_count=None)
            for other in case.capability.limits if other != limit and other.max_amount
        )
        limits = (tight, *other_totals)
        name = f"the {limit.scope.value} limit"

        bench = case.bench(limits=limits)
        bench.must_finish(bench.call())
        second = bench.call()
        bench.must_refuse(
            f"{name} already used up by another run",
            lambda bench=bench, second=second: bench.submit(second),  # type: ignore[misc]
            "limit_reached",
        )
        bench.world.clock.now += limit.window + timedelta(minutes=1)
        bench.must_finish(bench.call(key=second.key))

        # Both were approved while there was still room. The room is taken at the end.
        bench = case.bench(limits=limits)
        one = bench.must_wait(bench.call())
        two = bench.must_wait(bench.call())
        bench.approve(one)
        bench.approve(two)
        bench.must_resume(one)
        bench.must_refuse(
            f"{name} with two actions approved at once",
            lambda bench=bench, two=two: bench.resume(two),  # type: ignore[misc]
            "limit_reached",
        )
        tried.append(limit.scope.value)
    if not tried:
        raise NotApplicable(NOT_TESTED + "give a sample in a currency with a limit")
    return (f"limits reduced to one call in turn: {', '.join(tried)}. "
            "Other totals tripled and count limits removed to isolate each test.")


@check("CW-RUN-06")
def start_recorded(case: Case) -> str:
    ran = case.baseline.ran
    require(
        life.follows(ran.record, "start"),
        f"the handler ran while the store said the action was {ran.record.status.value}",
    )
    require(
        events.ACTION_STARTED in ran.recorded,
        "the handler ran before its start was in evidence",
    )
    return "when the handler was entered, its start was already stored and in evidence"


@check("CW-RUN-07")
def timed_out(case: Case) -> str:
    _needs_effect(case)
    bench = case.bench()
    call = bench.call()
    bench.world.breaks = TimeoutError("no answer from downstream")
    first = bench.finish(call)
    require(first.kind == "unknown", f"a handler that timed out: {first.says()}")
    bench.world.breaks = None
    again = _repeat(bench, call)
    require(len(bench.world.ran) == 1, "the retry after a timeout had a second effect")
    require(again.kind == "unknown", f"the retry after a timeout: {again.says()}")
    settled = bench.platform.store.action(str(first.action_id))
    require(life.follows(settled, "interrupt"),
            f"after a timeout the action is {settled.status.value}")
    return "reported as unknown; the retry had no second effect"


@check("CW-RUN-08")
def unconfirmed(case: Case) -> str:
    if case.capability.verifier is None:
        raise NotApplicable("declares no verifier, because it changes nothing")
    answers: dict[str, bool | Exception] = {
        "the effect could not be found": False,
        "the verifier failed": ConnectionError("no answer"),
    }
    for name, answer in answers.items():
        bench = case.bench()
        bench.world.confirms = answer
        outcome = bench.finish(bench.call())
        require(
            outcome.kind == "unknown", f"{name}: the caller was told otherwise; {outcome.says()}"
        )
        row = bench.platform.store.action(str(outcome.action_id))
        require(life.follows(row, "fail"), f"{name}: recorded as {row.status.value}")
    return "not found, and could not look: both reported as unknown"


@check("CW-RUN-09")
def repeat_elsewhere(case: Case) -> str:
    _needs_effect(case)
    bench = case.bench()
    call = bench.call()
    first = bench.must_finish(call)
    other = _repeat(bench, call)  # a new run by the same person
    _require_duplicate(other, first)
    require(other.receipt is not None and not other.receipt.output, "the output was handed over")
    if case.capability.outputs and first.receipt is not None:
        return "another run learned that it had happened, and nothing it returned"
    return "another run learned only that it had happened"


@check("CW-RUN-10")
def borrowed_key(case: Case) -> str:
    _needs_effect(case)
    bench = case.bench()
    call = bench.call()
    other = fresh("conformance-colleague", {call.principal.id})
    colleague: Principal = replace(call.principal, id=other)
    # The colleague takes the key first, and has something waiting under it.
    bench.must_wait(replace(call, principal=colleague))
    bench.must_finish(call)
    keys = {
        record.intent.principal_id: record.intent.idempotency_key
        for record in bench.platform.store.actions()
    }
    downstream = bench.world.ran[-1].grant.idempotency_key
    require(len(set(keys.values())) == 2, "two people's keys are the same key downstream")
    require(
        call.key is not None and downstream is not None and call.key not in downstream,
        "the key leaves the platform as the caller typed it",
    )
    return "two people used the same key; neither blocked the other, here or downstream"


# -- switches -----------------------------------------------------------------


def _switch(bench: Bench, scope: str, *, off: bool) -> None:
    bench.platform.store.set_switch(scope, off=off, by="conformance", reason="test")


@check("CW-OPS-01")
def switched_off(case: Case) -> str:
    bench = case.bench()
    scopes = (
        "all",
        f"tenant:{case.baseline.ran.intent.tenant}",
        f"domain:{case.capability.domain}",
        f"capability:{case.capability.id}",
    )
    for scope in scopes:
        _switch(bench, scope, off=True)
        bench.must_refuse(
            f"with {scope.split(':')[0]!r} switched off",
            lambda: bench.submit(bench.call()),
            "kill_switch",
            before="stored",
        )
        _switch(bench, scope, off=False)
    bench.must_finish(bench.call())
    return "refused with each of all, tenant, domain and capability off; works again when on"


@check("CW-OPS-02")
def switched_off_late(case: Case) -> str:
    def attempt(name: str, act: Callable[[Bench, Outcome, Callable[[], None]], Any]) -> None:
        bench = case.bench()
        waiting = bench.must_wait(bench.call())
        bench.approve(waiting)
        scope = f"capability:{case.capability.id}"

        def throw() -> None:
            _switch(bench, scope, off=True)

        bench.must_refuse(name, lambda: act(bench, waiting, throw), "kill_switch", before="minted")

    def while_waiting(bench: Bench, waiting: Outcome, throw: Callable[[], None]) -> Outcome:
        throw()
        return bench.resume(waiting)

    def last_moment(bench: Bench, waiting: Outcome, throw: Callable[[], None]) -> Outcome:
        # After the resume has begun and passed its first look at the switches.
        bench.world.clock.on_reading(3, throw)
        return bench.resume(waiting)

    attempt("switched off while an approved action waited", while_waiting)
    attempt("switched off after the resume had begun", last_moment)
    return "stopped an approved action, also when thrown after its resume had begun"


@check("CW-OPS-03")
def switched_off_at_the_end(case: Case) -> str:
    bench = case.bench()
    waiting = bench.must_wait(bench.call())
    bench.approve(waiting)
    scope = f"capability:{case.capability.id}"
    # The credential exists, and every check outside the store has passed.
    bench.world.broker.then = lambda: _switch(bench, scope, off=True)
    bench.must_refuse(
        "switched off after the credential was minted",
        lambda: bench.resume(waiting),
        "kill_switch",
    )
    return "stopped an approved action that already held its credential"


@check("CW-RUN-11")
def ended_run(case: Case) -> str:
    def attempt(name: str, *, late: bool) -> None:
        bench = case.bench()
        run = bench.begin(bench.call())
        waiting = bench.submit(bench.call(), run=run, escalate=True)
        require(waiting.kind == "waiting", f"the call did not wait: {waiting.says()}")
        bench.approve(waiting)
        if late:
            bench.world.broker.then = lambda: _end(run)
        else:
            run.end(reason="conformance")
            require(
                not bench.platform.store.approvals(), "people are still asked about an ended run"
            )
        bench.must_refuse(name, lambda: bench.resume(waiting), "run_ended")

    attempt("an approved action of a run that was ended", late=False)
    attempt("a run ended after the credential was minted", late=True)
    return "nothing ran, also when the run ended after the credential was minted"


def _end(run: AgentRun) -> None:
    """Only the stored end, as another process sees it before the clean-up is done."""
    state = RunState(
        run_id=run.run_id,
        workflow_id="",
        workflow_version="",
        status=RunStatus.CANCELLED,
        current_step="",
        owner=run.identity(),
    )
    facts = state.as_json()
    del facts["status"]
    run.platform._store.swap_run(run.run_id, facts, was=None,
                                 event=run._end_event(state, "test", "run.cancel"))


@check("CW-RUN-12")
def other_record(case: Case) -> str:
    probes = [{"tenant": "conformance-other"}]
    if case.capability.bindings.subject:
        probes.append({"subject": "conformance-other"})
    for identity in probes:
        bench = case.bench()
        bench.world.identity.update(identity)
        answer = bench.finish(bench.call())
        (record,) = bench.world.store.actions()
        expected = "unknown" if case.capability.risk_tier.has_side_effect else "not_executed"
        require(answer.kind == expected and record.reason_code == "wrong_record",
                f"a result for another record: {answer.says()}")
        require(not record.receipt or not record.receipt.output, "the wrong record was released")
    return "a wrong record gave the caller nothing"


@check("CW-OPS-04", "app")
def changed_model(case: Case) -> str:
    from ..contracts.judgment import Noul
    from ..registry.models import ModelRefused

    bench = case.bench()
    run = bench.begin(bench.call())
    question = {"check": Noul("Was this requested?")}
    run.ask({"item": "sample"}, question, risk_tier=case.capability.risk_tier)
    bench.world.judge.model_id = "conformance-other"
    try:
        run.ask({"item": "sample"}, question, risk_tier=case.capability.risk_tier)
    except ModelRefused as exc:
        require(exc.reason_code == "model_changed", "the model was refused for another reason")
        return "an unlisted judge name was refused"
    fail("a different judge answered under the same card")
