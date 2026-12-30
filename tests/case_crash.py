"""Stop after the effect commits, before the step can use the answer."""

from dataclasses import replace

import pytest

from causeway.authority.signer import HmacSigner
from causeway.runtime.workflow import RunStatus
from causeway.sdk import AgentRun, Platform


def on_store(monkeypatch, store, office):
    """Keep the scenario's clock, records and judge on either test store."""
    build = Platform.build

    def configured(spec, **settings):
        signer = HmacSigner({"k1": bytes(range(32))}, "k1")
        return build(spec, store=store, signer=signer, **settings)

    with monkeypatch.context() as patch:
        patch.setattr(Platform, "build", staticmethod(configured))
        return office()


def crash_after(monkeypatch, runner, journey, effects):
    original, begin = AgentRun.act, Platform.begin

    def takeover(platform, *, principal, **kwargs):
        if stopped:
            principal = replace(principal, id=f"colleague-{len(stopped)}")
        return begin(platform, principal=principal, **kwargs)

    stopped = []

    def stop(run, name, *args, **kwargs):
        receipt = original(run, name, *args, **kwargs)
        if len(stopped) < len(effects) and name == effects[len(stopped)]:
            stopped.append(run)
            raise SystemExit
        return receipt

    with monkeypatch.context() as patch:
        patch.setattr(AgentRun, "act", stop)
        patch.setattr(Platform, "begin", takeover)
        for _ in effects:
            with pytest.raises(SystemExit):
                journey()
            assert runner.cancel(stopped[-1], reason="worker stopped").status is RunStatus.CANCELLED
        state = journey()
    assert state.status is RunStatus.COMPLETED, (state.error, state.history)
    assert len({state.run_id, *(run.run_id for run in stopped)}) == len(effects) + 1
    records = stopped[0].platform.store.actions()
    assert [r.intent.capability for r in records if r.start_sequence
            and r.intent.capability in effects] == list(effects)
    return state
