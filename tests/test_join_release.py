"""The store chooses the release and remembers what each record was promised."""

from dataclasses import replace
from datetime import timedelta

import pytest

from causeway.authority.signer import HmacSigner
from causeway.errors import ConfigurationError, ContractViolation, PolicyDenied
from causeway.sdk import Platform
from causeway.stores import MemoryStore, SqliteStore
from causeway.templates.general.app import build
from guard_kit import LEND, Desk
from store_helpers import NOW, draft
from test_old_and_new_release import lend
from test_old_and_new_release import release as release


def test_former_name(tmp_path, release, open_store):
    path = tmp_path / "store"
    old = release(open_store(path), most=1)
    pending = old.run()
    middle = release(open_store(path), ("lend_tool",), lend_tool="lend.out", most=1)
    lend(middle, "lend.out", "41")
    with pytest.raises(ConfigurationError, match="remove overlap"):
        release(open_store(path), ("lend.out",), app="1.0.1", most=1, overlap=30)
    back = release(open_store(path), ("lend.out",), app="1.0.1", most=1)
    assert back.refused(lambda: lend(back, "lend_tool", "42")) == "limit_reached"
    assert old.refused(lambda: pending.act("lend_tool", LEND, key="43")) == "stale_code"


def test_removed_tenant(desk):
    first = desk.platform
    spec = replace(first.spec, tenants=frozenset({"elsewhere"}))
    Platform.build(spec, store=desk.store, signer=first.signer, clock=first.clock, judge=desk.judge)
    with pytest.raises(PolicyDenied, match="denied") as refused:
        desk.run().act("lend_tool", LEND, key="mine")
    assert refused.value.reason_code == "stale_code"
    assert not desk.library.landed


def start(store, signer, days, name="desk"):
    spec = build()
    profile = replace(spec.profile, retention=(replace(spec.profile.retention[0], days=days),))
    spec = replace(spec, name=name, profile=profile, version=str(days))
    return Platform.build(spec, store=store, signer=signer, shares_store_with=frozenset({"desk"}))


@pytest.mark.parametrize("other", [False, True])
def test_older_restart(tmp_path, other):
    path = tmp_path / "ledger"
    signer = HmacSigner({"drill": bytes(range(32))}, "drill")
    with SqliteStore(path, clock=lambda: NOW) as store:
        start(store, signer, 10)
        platform = start(store, signer, 20)
        kind = platform.spec.profile.default_retention
    with SqliteStore(path, clock=lambda: NOW + timedelta(days=16)) as store:
        if other:
            start(store, signer, 10, "neighbour")
        else:
            with pytest.warns(RuntimeWarning, match="newer release"):
                start(store, signer, 10)
        with pytest.raises(ContractViolation, match="20 days"):
            store.dispose(before=NOW, retention_class=kind, authority="schedule")


def test_shared_owner():
    with MemoryStore() as store:
        spec = Desk(store).platform.spec
        with pytest.raises(ContractViolation, match="release"):
            store.use_default_retention("new", days={"new": 1})
        assert store.append(draft("app.note")).retention_class == spec.profile.default_retention


def test_original_minimum(desk):
    now = desk.now
    desk.store._clock = lambda: now
    platform = desk.platform
    spec = platform.spec
    kind = spec.profile.default_retention

    def launch(days):
        profile = replace(spec.profile, retention=tuple(
            replace(r, days=days) if r.id == kind else r for r in spec.profile.retention
        ))
        desk.platform = Platform.build(
            replace(spec, version=str(days), profile=profile), store=desk.store,
            signer=platform.signer, clock=lambda: now, judge=desk.judge,
        )

    launch(30)
    run = desk.run()
    first = run.act("lend_tool", LEND, key="one")
    run.end()
    launch(1)
    now += timedelta(days=2)
    desk.store.dispose(before=now - timedelta(days=1), retention_class=kind, authority="ops")
    assert not desk.store.action(first.action_id).redacted
    now += timedelta(days=30)
    desk.store.dispose(before=now - timedelta(days=1), retention_class=kind, authority="ops")
    assert desk.store.action(first.action_id).redacted


def test_new_record():
    now = NOW
    signer = HmacSigner({"drill": bytes(range(32))}, "drill")
    with MemoryStore(clock=lambda: now) as store:
        start(store, signer, 30)
        first = store.append(draft("app.note", protected={"a": "kept"}))
        start(store, signer, 1)
        second = store.append(draft("app.note", protected={"a": "due"}))
        now += timedelta(days=2)
        assert store.dispose(before=now - timedelta(days=1),
                             retention_class=first.retention_class, authority="ops") == 1
        assert first.protected_ref != second.protected_ref


def test_unused_rollback(store, release):
    release(store, most=1)
    renamed = release(store, ("lend_tool",), lend_tool="lend.out", most=1)
    pending = renamed.run(capabilities=frozenset({"lend.out"}))
    with pytest.raises(ConfigurationError, match="remove overlap"):
        release(store, app="1.0.1", most=1, overlap=30)
    back = release(store, app="1.0.1", most=1)
    assert renamed.refused(lambda: pending.act("lend.out", LEND, key="50")) == "stale_code"
    lend(back, "lend_tool", "51")


def test_unscheduled():
    now = NOW
    signer = HmacSigner()
    with MemoryStore(clock=lambda: now) as store:
        start(store, signer, None)
        first = store.append(draft("app.note", protected={"a": "kept"}))
        start(store, signer, 1)
        now += timedelta(days=2)
        assert store.dispose(before=now - timedelta(days=1),
                             retention_class=first.retention_class, authority="ops") == 0


def test_newer_run(store, release):
    old = release(store, most=2)
    with pytest.raises(ConfigurationError, match="remove overlap"):
        release(store, most=1, overlap=30)
    new = release(store, most=1)
    current = new.run()
    with pytest.raises(PolicyDenied, match="denied"):
        old.run(run_id=current.run_id)


def test_missing_term():
    now = NOW
    with MemoryStore(clock=lambda: now) as store:
        store.use_default_retention("unknown")
        store.append(draft("app.note", protected={"a": "kept"}))
        store.use_default_retention("unknown", days={"unknown": 1})
        now += timedelta(days=2)
        assert store.dispose(before=now - timedelta(days=1),
                             retention_class="unknown", authority="ops") == 0


def test_worker_warning(tmp_path, release, open_store, monkeypatch, caplog):
    from causeway.stores import _sql

    monkeypatch.setattr(_sql, "_warned", {})
    path = tmp_path / "store"
    old = release(open_store(path))
    middle = release(open_store(path), most=2)
    lend(middle, "lend_tool", "41")
    assert not caplog.messages
    for key in ("42", "43"):
        assert old.refused(lambda key=key: lend(old, "lend_tool", key)) == "stale_code"
    warning = "worker release replaced (stale_code): restart with the current release"
    assert caplog.messages == [warning]
    latest = release(open_store(path), most=4)
    assert middle.refused(lambda: lend(middle, "lend_tool", "44")) == "stale_code"
    assert caplog.messages == [warning, warning]
    lend(latest, "lend_tool", "45")
