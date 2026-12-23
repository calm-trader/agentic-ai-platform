"""Core behaviour that writing the conformance suite showed to be wrong."""

from __future__ import annotations

import conform_kit
from causeway.conformance.bench import Bench, Case
from causeway.gateway.transaction_guard import TransactionGuard


def _bench(capability_id: str) -> Bench:
    spec = conform_kit.build()
    capability = next(c for c in spec.capabilities if c.id == capability_id)
    sample = next(s for s in spec.samples if s.capability == capability_id)
    return Case(spec, capability, sample, TransactionGuard).bench()


def test_a_stated_concern_about_a_plain_read_is_not_dropped() -> None:
    """A plain read asks no judge, and the guard used to forget the caller's concern too."""
    bench = _bench("member.read")
    assert bench.finish(bench.call()).kind == "done"
    before = len(bench.world.ran)

    outcome = bench.submit(bench.call(), escalate=True)

    assert outcome.kind == "waiting"
    assert len(bench.world.ran) == before
