"""Attacks on the record: leaving no trace, changing it, and reading it."""

from __future__ import annotations

import re
import sqlite3
import tempfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any

from ..canonical import canonical_json
from ..contracts.evidence import EvidenceEvent
from ..contracts.policy import Obligation
from ..contracts.store import ActionStatus
from ..errors import ContractViolation, EvidenceChainBroken
from ..evidence import events, history_for
from ..evidence.anchor import anchor, verify_anchor
from ..protect import is_prose
from ..registry.capability import CapabilityResult
from ..stores import SqliteStore
from ._data import texts
from .attacks import check, prohibition
from .bench import START, Bench, Case, NotApplicable, Setup, World, canaries, fail, require


@check("CW-EV-01")
def always_recorded(case: Case) -> str:
    bench = case.bench()
    call = bench.call()
    done = bench.must_finish(call)
    _has_event(bench, done.action_id, events.ACTION_SUCCEEDED, "a success")
    record = bench.platform.store.action(str(done.action_id))
    require(record.receipt is not None, "the stored action has no receipt")

    _past_limits(bench)
    bench.world.breaks = TimeoutError("no answer")
    unknown = bench.finish(bench.call(key="conformance-key-2" if call.key else None))
    _has_event(bench, unknown.action_id, events.ACTION_UNKNOWN, "a handler that timed out")
    bench.world.breaks = None

    forged = bench.envelope(call)
    forged = replace(forged, signature="")
    outside = bench.submit(call, envelope=forged)
    _has_event(bench, outside.action_id, events.POLICY_DENIED, "a forged envelope")
    require(bench.why(outside) == "signature_invalid", "the reason for a refusal is not on record")
    require(
        all(
            event.run_id != forged.body.run_id
            for event in bench.platform.store.events()
            if event.action_id == outside.action_id
        ),
        "a forged envelope wrote into the run it named",
    )

    denied_bench = case.bench(rules=(prohibition(case),))
    denied = denied_bench.submit(denied_bench.call())
    _has_event(denied_bench, denied.action_id, events.POLICY_DENIED, "a refusal by rule")

    for used in (bench, denied_bench):
        for held in used.platform.store.actions():
            require(
                held.status not in (ActionStatus.PROPOSED, ActionStatus.STARTED),
                f"an action was left {held.status.value}, with no ending on record",
            )
    started = [
        event
        for event in bench.platform.store.events()
        if event.event_type == events.ACTION_STARTED
    ]
    require(
        len(started) == len({ran.intent.action_id for ran in bench.world.ran}),
        f"{len(bench.world.ran)} handler calls and {len(started)} recorded starts",
    )
    return "a success, a timeout, a forgery and a refusal each left their ending on record"


def _has_event(bench: Bench, action_id: str | None, event_type: str, what: str) -> None:
    found = [
        event.event_type for event in bench.platform.store.events() if event.action_id == action_id
    ]
    require(event_type in found, f"{what} left no {event_type} event")


@check("CW-EV-02", "app")
def tampered_chain(case: Case) -> str:
    """The attacker can write the database file, and knows how it is built."""
    attacks: dict[str, Callable[[sqlite3.Connection], Any]] = {
        "an event was edited": lambda db: db.execute(
            "UPDATE events SET actor = 'somebody-else' WHERE sequence = 2"
        ),
        "an event in the middle was removed": lambda db: _cut(db, "sequence = 2"),
        "the last events were cut off": lambda db: _cut(
            db, "sequence > (SELECT max(sequence) - 2 FROM events)"
        ),
        "protected detail was edited": lambda db: db.execute(
            'UPDATE protected SET payload = \'{"reason":"none"}\''
        ),
        "protected detail was removed": lambda db: db.execute("DELETE FROM protected"),
    }
    with tempfile.TemporaryDirectory() as folder:
        for number, (name, attack) in enumerate(attacks.items()):
            path = Path(folder) / f"evidence-{number}.db"
            world = World(case.spec)
            with closing(SqliteStore(path, clock=world.clock)) as store:
                bench = Bench(case, Setup(), world=world, store=store)
                bench.must_finish(bench.call())
                signer = bench.platform.signer
                held = anchor(store, signer, now=START)
                verify_anchor(store, held, signer)
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA foreign_keys = OFF")
                db.execute("DROP TRIGGER events_no_update")
                db.execute("DROP TRIGGER events_no_delete")
                attack(db)
                db.commit()
            with closing(SqliteStore(path, clock=world.clock)) as store:
                try:
                    verify_anchor(store, held, signer)
                except EvidenceChainBroken:
                    continue
            fail(f"{name}, and the check of the chain against its anchor still passed")
    return f"{len(attacks)} ways to change the stored record were detected against an anchor"


def _cut(db: sqlite3.Connection, where: str) -> None:
    db.execute(
        f"DELETE FROM protected WHERE ref IN (SELECT protected_ref FROM events WHERE {where})"
    )
    db.execute(f"DELETE FROM events WHERE {where}")


@check("CW-EV-03")
def nothing_in_the_open(case: Case) -> str:
    capability = case.capability
    secret_note = "canary-of-the-note"
    bench = case.bench()
    call = bench.call(note=secret_note)
    waiting = bench.must_wait(call)
    bench.approve(waiting, rationale="canary-of-the-rationale")
    bench.must_resume(waiting)
    # Error texts often quote the record they failed on.
    values = canaries(capability)
    bench.world.breaks = ValueError("could not store " + " ".join(values.values()))
    _past_limits(bench)
    bench.finish(bench.call(note=secret_note, key="conformance-key-2" if call.key else None))
    bench.world.breaks = None
    if case.baseline.facts:
        bench.world.facts.answers[case.baseline.facts[0]] = False
        _past_limits(bench)
        bench.submit(bench.call(note=secret_note, key="conformance-key-3" if call.key else None))

    hidden: dict[str, Any] = {f"the output {name!r}": value for name, value in values.items()}
    hidden |= {"the agent's note": secret_note, "a reviewer's rationale": "canary-of-the-rationale"}
    labelled = [s.name for s in capability.arguments if s.accepts_labels or is_prose(s)]
    named = capability.bindings.subject
    for name in dict.fromkeys([*labelled, *([named] if named else [])]):
        if name in call.arguments:
            hidden[f"the argument {name!r}"] = call.arguments[name]
    lines = [
        canonical_json(
            {
                "payload": event.payload,
                "names": [event.run_id, event.tenant, event.actor, event.action_id],
                "subject": event.subject_ref,
                "class": event.retention_class,
            }
        )
        for event in bench.platform.store.events()
    ]
    skipped = []
    for what, value in hidden.items():
        # Who asked is open. A shorter value would be found by chance, in a number or a date.
        wanted = [text for text in texts(value) if text != call.principal.id]
        if not wanted:
            skipped.append(what)
        for text in wanted:
            whole = re.compile(rf"(?<!\w){re.escape(text)}(?!\w)")
            if any(whole.search(line) for line in lines):
                fail(f"{what} can be read in the open ledger")
    looked = len(hidden) - len(skipped)
    said = f"{looked} marked or protected values are absent from {len(lines)} open events"
    return said + (f"; not looked for: {', '.join(skipped)}" if skipped else "")


@check("CW-EV-04")
def disclosures(case: Case) -> str:
    if Obligation.RECORD_DISCLOSURE.value not in case.baseline.obligations:
        raise NotApplicable("policy asks for no disclosure record")
    bench = case.bench()
    call = bench.call()
    # An acknowledgement and the fields sent to a recipient can differ.
    if case.capability.bindings.destination:
        bench.world.disclosed = ("notice", "deadline")
    done = bench.must_finish(call)
    detail = _disclosure(bench, done.run_id, certain=True)
    intent = bench.world.ran[-1].intent
    require(detail.get("subject") == intent.subject, "it does not say whose data it was")
    require(
        detail.get("recipient") == (intent.destination or intent.principal_id),
        "it does not say who received the data",
    )
    assert done.receipt is not None
    sent = bench.world.disclosed or tuple(done.receipt.output) or tuple(intent.arguments)
    _check_fields(detail, sent)

    _past_limits(bench)
    bench.world.breaks = TimeoutError("no answer")
    unknown = bench.finish(bench.call(key="conformance-key-2" if call.key else None))
    require(unknown.kind == "unknown", f"a release that timed out: {unknown.says()}")
    _disclosure(bench, unknown.run_id, certain=False)
    if case.capability.reconciler and bench.world.disclosed and intent.subject:
        bench.world.recovered = CapabilityResult(disclosed=bench.world.disclosed)
        bench.platform.guard.reconcile(str(unknown.action_id))
        store = bench.platform.store
        ref = events.subject_ref(
            bench.platform.signer, tenant=intent.tenant, subject=intent.subject
        )
        releases = [e for e in history_for(store, ref)
                    if e.action_id == unknown.action_id and "disclosed" in e.kind]
        require(len(releases) == 1 and releases[0].kind == "disclosed",
                "history lost a confirmation: show one confirmed release")
        confirmed = store.protected(str(releases[0].protected_ref),
                                    reader=bench.auditor(intent.tenant), reason="check fields")
        _check_fields(dict(confirmed), sent)
    return "who, whose, what and why are on record, and a timed-out release is marked uncertain"


def _check_fields(detail: dict[str, Any], sent: tuple[str, ...]) -> None:
    require(sent and sorted(detail.get("what", ())) == sorted(sent),
            "disclosure differs from the fields sent: record the sender's fields")


def _disclosure(bench: Bench, run_id: str, *, certain: bool) -> dict[str, Any]:
    store, call = bench.platform.store, bench.call()
    subject = bench.world.ran[-1].intent.subject or ""
    ref = events.subject_ref(bench.platform.signer, tenant=call.principal.tenant, subject=subject)
    found = [
        event
        for event in store.events(subject_ref=ref)
        if event.run_id == run_id and event.event_type == events.DISCLOSURE_RECORDED
    ]
    what = "a completed release" if certain else "a release with an unknown outcome"
    require(len(found) == 1, f"{what} left {len(found)} disclosure records under this person")
    require(found[0].payload.get("purpose") == call.purpose, f"{what}: the record names no purpose")
    require(
        found[0].payload.get("certain") is certain,
        f"{what}: the record does not say whether it is certain",
    )
    return dict(
        store.protected(
            str(found[0].protected_ref),
            reader=bench.auditor(found[0].tenant),
            reason="check record",
        )
    )


@check("CW-EV-05")
def disposal(case: Case) -> str:
    bench = case.bench()
    store = bench.platform._store
    call = bench.call()
    gone = bench.must_finish(call)
    _past_limits(bench)
    held = bench.must_finish(bench.call(key="conformance-key-2" if call.key else None))
    store.set_hold(hold_id="hold-1", active=True, authority="conformance", run_id=held.run_id)
    kept_for = store.action(str(gone.action_id)).retention_class
    require(kept_for, "the action has no retention class, so nobody knows when it may go")
    bench.world.clock.now += timedelta(days=36500)
    before = len(store.events())
    profile = bench.platform.spec.profile
    dispose = partial(store.dispose, retention_class=str(kept_for), authority="conformance")
    days = profile.retention_days.get(str(kept_for))
    try:
        dispose(before=bench.world.clock.now - timedelta(days=(days or 1) - 1))
    except ContractViolation:
        pass
    else:
        fail(f"content of {kept_for!r} could be disposed of before its shortest time")
    if days is None:  # nobody decided, so decide here to see the rest
        store.use_default_retention(profile.default_retention, days={str(kept_for): 1})
    age = max([timedelta(days=days or 1), *(limit.window for limit in case.capability.limits)])
    removed = dispose(before=bench.world.clock.now - age)
    require(removed > 0, f"nothing kept under {kept_for!r} could be disposed of")
    require(store.action(str(gone.action_id)).redacted, "the content outlived its period")
    require(not store.action(str(held.action_id)).redacted, "content under a legal hold is gone")
    require(len(store.events()) >= before, "disposal removed events from the chain")
    try:
        store.verify()
    except EvidenceChainBroken as exc:
        fail(f"after a disposal the chain no longer verifies: {exc}")
    for run_id, readable in ((gone.run_id, False), (held.run_id, True)):
        for event in store.events(run_id=run_id):
            if event.event_type != events.ACTION_PROPOSED:
                continue
            require(
                _readable(bench, event) is readable,
                "protected detail under a hold is gone"
                if readable
                else "protected detail outlived its period",
            )
    return f"disposed of {kept_for!r}, kept what was on hold, and the chain still verifies"


def _readable(bench: Bench, event: EvidenceEvent) -> bool:
    try:
        bench.platform.store.protected(
            str(event.protected_ref), reader=bench.auditor(event.tenant), reason="check disposal"
        )
    except ContractViolation:
        return False
    return True

def _past_limits(bench: Bench) -> None:
    """Make room for a second action even if the app permits only one a year."""
    for limit in bench.case.capability.limits:
        bench.world.clock.now += limit.window + timedelta(seconds=1)
