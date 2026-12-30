"""Ordinary calls for statements, including those about recorded actions."""

from __future__ import annotations

from ..contracts.store import outcome
from ..errors import NotExecuted
from ..life import action as life
from ..registry.capability import Capability
from ..sdk.speech import Statement, When
from .bench import Bench, Case, Failed, require


def ordinary(capability: Capability, working: list[Case]) -> tuple[str, frozenset[str]]:
    """Try the available principals on fresh benches. Never use a real sender."""
    name = capability.id
    failures = []
    for case in working:
        words = next((s for s in case.spec.statements if f"say.{s.id}" == name), None)
        if words and words.about and case.capability.id != words.about:
            continue
        bench = case.bench(daily=case.spec.daily)
        try:
            if words:
                detail = _statement(bench, capability, words)
            else:
                raise Failed("no ordinary setup for this operation")
        except Failed as exc:
            failures.append(str(exc))
            continue
        return detail, frozenset(bench.world.facts.asked)
    why = failures[0] if failures else "no working sample supplies its starting record"
    raise Failed(f"{why}: supply an ordinary example with the needed role and purpose")


def _statement(bench: Bench, capability: Capability, words: Statement) -> str:
    args = {"channel": min(words.channels)}
    names = {capability.id}
    if words.about:
        names.add(words.about)
    run = bench.begin(bench.call(), capabilities=frozenset(names))
    if words.about:
        world = bench.world
        if words.when is When.UNKNOWN:
            world.breaks = TimeoutError()
        elif words.when is When.NOT_DONE:
            world.breaks = NotExecuted()
        source = bench.submit if words.when is When.WAITING else bench.finish
        result = source(bench.call(), run=run)
        world.breaks = None
        action = result.action_id
        if result.kind == "not_executed" and world.ran:
            action = world.ran[0].intent.action_id
        if not action or outcome(world.store.action(action)) is not words.when:
            raise Failed(f"needed {words.when.value}: {result.says()}")
        args["action"] = action
    if name := capability.bindings.subject:
        args[name] = bench.call().subject or ""
    bench.world.facts.asked.clear()
    call = bench.call(capability=capability.id, arguments=args, key="say-example")
    result = bench.finish(call, run=run)
    if result.kind != "done" or result.receipt is None:
        raise Failed(result.says())
    require(life.response(result.receipt) == "done", "no successful receipt")
    return "the statement worked with a stand-in for delivery"
