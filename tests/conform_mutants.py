"""Break the guard in one place at a time and see what the conformance suite says.

A suite that cannot fail proves nothing. Every entry in ``MUTANTS`` is a guard with one
thing missing or slightly wrong. Run this file to write the table in
``docs/reference/guard-steps.md``; a test checks that the table is current.

    PYTHONPATH=src python tests/conform_mutants.py
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from multiprocessing import get_context
from pathlib import Path
from typing import Any
from unittest import mock

import conform_kit
from causeway.conformance import APP_CHECK, CHECKS, run_conformance
from causeway.conformance.bench import Case
from causeway.conformance.catalogue import WIRING_CHECK
from causeway.conformance.report import NOT_TESTED
from causeway.contracts.delegation import Delegation
from causeway.contracts.facts import FactCondition
from causeway.contracts.identity import DataClass, Principal
from causeway.errors import CapabilityNotRegistered, CausewayError, ValidationFailed
from causeway.gateway import transaction_guard as guards
from causeway.gateway.model_gateway import ModelGateway
from causeway.gateway.transaction_guard import COMMIT_STEPS, ENTRY_STEPS, TransactionGuard
from causeway.human.decisions import HumanDecisionService, count_votes
from causeway.judgment.questions import GuardrailReading, read_guardrails
from causeway.life import approval
from causeway.policy import engine
from causeway.stores import _rules
from causeway.stores._sql import SqlStore

TABLE = Path(__file__).resolve().parents[1] / "docs" / "reference" / "guard-steps.md"

Guard = type[TransactionGuard]


def without_step(step: str) -> Guard:
    """The guard with one step taken out of its lists, and nothing else changed."""

    class Shorter(TransactionGuard):
        entry_steps = tuple(name for name in ENTRY_STEPS if name != step)
        commit_steps = tuple(name for name in COMMIT_STEPS if name != step)

    return Shorter


# -- subtler mistakes ---------------------------------------------------------


class NobodyConflicts(TransactionGuard):
    def _conflicted(self, attempt: Any) -> frozenset[str]:
        return frozenset()


class PlainKeys(TransactionGuard):
    def _scoped_key(self, attempt: Any) -> str | None:
        return attempt.idempotency_key  # type: ignore[no-any-return]


class WholeOutput(TransactionGuard):
    def _release_output(self, attempt: Any) -> None:
        if attempt.result is not None:
            attempt.output = dict(attempt.result.output)


class ClearOutput(TransactionGuard):
    def _release_output(self, attempt: Any) -> None:
        super()._release_output(attempt)
        attempt.output = {name: attempt.result.output[name] for name in attempt.output}


class ForgetsWhatWasRead(TransactionGuard):
    def _check_labels(self, attempt: Any) -> None:
        with (
            mock.patch.object(self._store, "add_run_labels", lambda run_id, labels: frozenset()),
            mock.patch.object(
                self._store, "marks_since", return_value=(frozenset(), DataClass.PUBLIC)
            ),
        ):
            super()._check_labels(attempt)


class OldApproval(TransactionGuard):
    def _reverify_authority(self, attempt: Any) -> None:
        with mock.patch.object(self, "_build", attempt.act.build):
            super()._reverify_authority(attempt)


class ShowsTokens(TransactionGuard):
    def _resolve_tokens(self, attempt: Any) -> None:
        super()._resolve_tokens(attempt)
        if attempt.argument_labels:
            attempt.arguments = dict(attempt.raw_arguments)


def _old_yes(real: Callable[..., bool], condition: Any, fact: Any, request: Any) -> bool:
    return real(condition, fact, request) or (fact is not None and not fact.holds)


class NoLimits(TransactionGuard):
    def _limit_checks(self, capability: Any, intent: Any) -> list[Any]:
        return []


class SmallAmounts(TransactionGuard):
    def _derive_intent(self, attempt: Any) -> None:
        super()._derive_intent(attempt)
        if attempt.intent.amount is not None:
            attempt.intent = replace(attempt.intent, amount=attempt.intent.amount / 10)


class SharesResults(TransactionGuard):
    def _settled(self, record: Any, *, run_id: str, whole: bool = True) -> Any:
        return super()._settled(record, run_id=record.intent.run_id, whole=True)


class Talkative(TransactionGuard):
    def _refuse(self, attempt: Any, exc: Any) -> Any:
        refusal = super()._refuse(attempt, exc)
        refusal.args = (exc.reason_code,)
        return refusal


class ReviewsTooLate(TransactionGuard):
    commit_steps = (
        *(name for name in COMMIT_STEPS if name != "open_emergency_review"),
        "open_emergency_review",
    )


class ChecksSwitchesOnce(TransactionGuard):
    def _recheck_switches(self, attempt: Any) -> None:
        return


@contextlib.contextmanager
def _ignores_denial() -> Iterator[Guard]:
    """Lose the immediate close and the second vote check at the start."""
    save = SqlStore._save_action

    def forget(store: Any, db: Any, record: Any) -> Any:
        if record.reason_code == "approval_denied":
            return record
        return save(store, db, record)

    with mock.patch.object(SqlStore, "_save_action", forget), mock.patch.object(
        approval, "check_people", lambda *a, **kw: ()
    ):
        yield TransactionGuard


@contextlib.contextmanager
def _requester_may_vote() -> Iterator[Guard]:
    vote = HumanDecisionService.vote

    def lenient(self: HumanDecisionService, *, approver: Principal, **given: Any) -> Any:
        item, _, _ = self._store.approval(given["approval_id"])
        if approver.id == item.requester_id:
            approver = replace(approver, id=f"{approver.id}-again")
            self.look(item.approval_id, reader=approver, reason="as somebody else")
        return vote(self, approver=approver, **given)

    with mock.patch.object(HumanDecisionService, "vote", lenient):
        yield TransactionGuard


@contextlib.contextmanager
def _unsigned_votes_count() -> Iterator[Guard]:
    def trusting(store: Any, signer: Any, approval_id: str, **given: Any) -> Any:
        return count_votes(store, mock.Mock(verify=lambda *_: True), approval_id, **given)

    with mock.patch("causeway.gateway.transaction_guard.count_votes", trusting):
        yield TransactionGuard


@contextlib.contextmanager
def _facts_never_age() -> Iterator[Guard]:
    met_by = FactCondition.met_by

    def ageless(self: FactCondition, fact: Any, request: Any) -> bool:
        return met_by(FactCondition(self.name), fact, request)

    with mock.patch.object(FactCondition, "met_by", ageless):
        yield TransactionGuard


class AnyRepeatIsTheSame(TransactionGuard):
    def _request_tag(self, attempt: Any) -> str:
        return "same"


@contextlib.contextmanager
def _deaf_to_the_judge() -> Iterator[Guard]:
    real = read_guardrails

    def calm(*args: Any, **given: Any) -> Any:
        reading = real(*args, **given)
        return replace(reading, signals=dict.fromkeys(reading.signals, 0.0))

    with mock.patch.object(guards, "read_guardrails", calm):
        yield TransactionGuard


class AnyCapability(TransactionGuard):
    def _find_capability(self, attempt: Any) -> None:
        with contextlib.suppress(CapabilityNotRegistered):
            super()._find_capability(attempt)
            return
        attempt.capability = self._registry.get(min(self._registry.ids()))


class ForgetsNonces(TransactionGuard):
    def _open_action(self, attempt: Any) -> None:
        with self._store._transaction() as db:  # type: ignore[attr-defined]
            db.execute("DELETE FROM nonces")
        super()._open_action(attempt)


class PassesTokensOn(TransactionGuard):
    def _resolve_tokens(self, attempt: Any) -> None:
        try:
            super()._resolve_tokens(attempt)
        except ValidationFailed:
            attempt.arguments, attempt.argument_labels = dict(attempt.raw_arguments), {}


class StartsTooLate(TransactionGuard):
    commit_steps = tuple(
        {"commit_start": "run_handler", "run_handler": "commit_start"}.get(name, name)
        for name in COMMIT_STEPS
    )


class AcceptsUnconfirmed(TransactionGuard):
    def _verify_effect(self, attempt: Any) -> None:
        super()._verify_effect(attempt)
        if attempt.cap.verifier is not None:
            attempt.verdict = guards.life.check_answer(True)


class WrongFields(TransactionGuard):
    after_timeout = False

    def _observe(self, record: Any, attempt: Any, *, lookup: bool) -> Any:
        if lookup == self.after_timeout and attempt.result.disclosed:
            attempt.result = replace(attempt.result, disclosed=("acknowledgement",))
        return super()._observe(record, attempt, lookup=lookup)


class AlwaysCertain(TransactionGuard):
    @staticmethod
    def _uncertain(record: Any, fields: Any) -> Any:
        return guards.events.disclosure(record, fields or frozenset({"notice"}), certain=True)


@contextlib.contextmanager
def _changed(owner: Any, name: str, wrong: Callable[..., Any]) -> Iterator[Guard]:
    """The ordinary guard, while ``owner.name`` is ``wrong(real, ...)``."""
    real = getattr(owner, name)

    def replaced(*args: Any, **given: Any) -> Any:
        return wrong(real, *args, **given)

    with mock.patch.object(owner, name, replaced):
        yield TransactionGuard


def _silence_is_consent(real: Callable[..., Any], *args: Any, **given: Any) -> Any:
    try:
        return real(*args, **given)
    except CausewayError:
        return GuardrailReading(signals={"injection_probability": 0.0}, detail={}, model="none")


def _any_purpose(real: Callable[..., Any], *args: Any, **given: Any) -> Any:
    return real(*args, **{**given, "purposes": mock.Mock(may_narrow=lambda held, wanted: True)})


def _no_record_is_a_yes(real: Callable[..., bool], condition: Any, fact: Any, request: Any) -> bool:
    return fact is None or real(condition, fact, request)


def _nothing(real: Callable[..., Any], *args: Any, **given: Any) -> None:
    return None


@contextlib.contextmanager
def _only_what_was_named() -> Iterator[Guard]:
    """Ask consent about no fields while the real policy still releases the record."""
    from causeway.gateway import facts

    request = engine.fact_request

    def changed(name: str, intent: Any, **given: Any) -> Any:
        given["fields"] = intent.requested_fields or frozenset()
        return request(name, intent, **given)

    # The provider and the engine must agree on the question, or even the
    # ordinary call fails before the attack can inspect the requested fields.
    with (mock.patch.object(engine, "fact_request", changed),
          mock.patch.object(facts, "fact_request", changed),
          mock.patch.object(guards, "fact_request", changed)):
        yield TransactionGuard


def _in_clear(real: Callable[..., Any], gateway: Any, *args: Any, **given: Any) -> Any:
    """A judge reached directly, past the model gateway."""
    return gateway._judge


def _plain(guard: Guard) -> Callable[[], contextlib.AbstractContextManager[Guard]]:
    return lambda: contextlib.nullcontext(guard)


STEPS = (*ENTRY_STEPS, *COMMIT_STEPS)

SUBTLE: dict[str, Callable[[], contextlib.AbstractContextManager[Guard]]] = {
    "A failed verification counts as success": _plain(AcceptsUnconfirmed),
    "A token stays in the request": _plain(ShowsTokens),
    "A negative fact still counts as a yes": lambda: _changed(
        FactCondition, "met_by", _old_yes
    ),
    "An old approval is good for new code": _plain(OldApproval),
    "A broker may issue any grant": lambda: _changed(guards, "check_grant", _nothing),
    "A bare effect needs no fact": lambda: _changed(engine, "problem", _nothing),
    "A destination may take any class": lambda: _changed(
        guards, "check_egress", lambda real, *args: real(*args[:4])
    ),
    "Each run starts unmarked": lambda: _changed(
        SqlStore, "marks_since", lambda *_: (frozenset(), DataClass.PUBLIC)
    ),
    "Any judge may answer": lambda: _changed(ModelGateway, "_check_model", _nothing),
    "An unknown name falls back to another capability": _plain(AnyCapability),
    "Used envelopes are forgotten": _plain(ForgetsNonces),
    "A purpose may be changed to any other": lambda: _changed(
        Delegation, "attenuate", _any_purpose
    ),
    "An unknown token is passed on as text": _plain(PassesTokensOn),
    "The judge is called directly, past the model gateway": lambda: _changed(
        ModelGateway, "judge_for", _in_clear
    ),
    "A judge that fails counts as nothing found": lambda: _changed(
        guards, "read_guardrails", _silence_is_consent
    ),
    "A fact with no record counts as a yes": lambda: _changed(
        FactCondition, "met_by", _no_record_is_a_yes
    ),
    "The start is stored after the handler ran": _plain(StartsTooLate),
    "The evidence chain is not recomputed": lambda: _changed(SqlStore, "verify", _nothing),
    "The acknowledgement replaces the fields sent": _plain(WrongFields),
    "A release that timed out is recorded as certain": _plain(AlwaysCertain),
    "Legal holds are not stored": lambda: _changed(SqlStore, "set_hold", _nothing),
    "The requester may vote on their own action": _requester_may_vote,
    "Conflicting steps are not looked up": _plain(NobodyConflicts),
    "Votes count without checking their signature": _unsigned_votes_count,
    "The idempotency key is used as the caller typed it": _plain(PlainKeys),
    "A repeat is not compared with the first call": _plain(AnyRepeatIsTheSame),
    "A repeat from another run gets the first run's output": _plain(SharesResults),
    "Output is returned whole": _plain(WholeOutput),
    "Permitted output is returned in clear": _plain(ClearOutput),
    "What the run has read is not checked before sending": _plain(ForgetsWhatWasRead),
    "Cumulative limits are not handed to the store": _plain(NoLimits),
    "Policy checks a tenth of the amount": _plain(SmallAmounts),
    "The age of a fact is ignored": _facts_never_age,
    "The judge is asked and its answer dropped": _deaf_to_the_judge,
    "The exact reason is told to the caller": _plain(Talkative),
    "An emergency is put up for review after the effect": _plain(ReviewsTooLate),
    "Switches are read only at the start": _plain(ChecksSwitchesOnce),
    "The store does not look at the votes again when an action starts": _ignores_denial,
    "The store does not look at switches and ended runs when an action starts": lambda: _changed(
        _rules, "check_not_stopped", _nothing
    ),
    "Leaving out the fields is taken to mean none": _only_what_was_named,
}
"""Mistakes a reviewer could miss, because every step is still there."""


@dataclass(frozen=True)
class Row:
    """What happened with one thing broken."""

    ordinary: str
    """What became of the ordinary calls."""
    completes: bool
    """Whether anything at all happened: a receipt, or an effect."""
    failed: tuple[str, ...]
    caught_later: frozenset[str]
    """Checks that failed only because another control had to do this one's work."""


def study(name: str) -> Row:
    """Break one thing and run the whole suite."""
    context = _plain(without_step(name)) if name in STEPS else SUBTLE[name]
    spec = conform_kit.build()
    with context() as guard:
        done = ran = 0
        for sample in spec.samples:
            capability = next(c for c in spec.capabilities if c.id == sample.capability)
            bench = Case(spec, capability, sample, guard).bench(limits=None)
            done += bench.finish(bench.call()).kind == "done"
            ran += bool(bench.world.ran)
        report = run_conformance(spec, guard=guard)
    failures = [
        r
        for r in report.failures
        # The wiring check fails for every guard here, simply because it is another one.
        if r.check_id != WIRING_CHECK and not r.detail.startswith(NOT_TESTED)
    ]
    failed = tuple(c for c in CHECKS if any(r.check_id == c for r in failures))
    later = frozenset(
        check_id
        for check_id in failed
        if all(
            "Another control caught it" in r.detail or "but too late" in r.detail
            for r in failures
            if r.check_id == check_id
        )
    )
    return Row(_ordinary(done, ran, len(spec.samples)), done + ran > 0, failed, later)


def _ordinary(done: int, ran: int, total: int) -> str:
    if done == ran == total:
        return "still work"
    if done == ran == 0:
        return "none completes"
    if done == 0:
        return "the effect happens and no receipt comes back"
    if ran == 0:
        return "a receipt comes back and nothing was done"
    return f"{done} of {total} still work"


def study_all(names: tuple[str, ...]) -> dict[str, Row]:
    """One worker and this process. Each mutation changes a class for the whole process."""
    with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as worker:
        others = worker.map(study, names[1::2])
        rows = {name: study(name) for name in names[::2]}
        rows.update(zip(names[1::2], others, strict=True))
    return {name: rows[name] for name in names}


def render(rows: dict[str, Row]) -> str:
    """The page, from the rows."""
    lines = [
        "# What each guard step is for",
        "",
        "<!-- Written by tests/conform_mutants.py. Do not edit: run that file again. -->",
        "",
        "The transaction guard carries every action through a fixed list of steps. A step that",
        "changes nothing when it is removed would be decoration. So each one is taken out in",
        "turn, and the [conformance suite](../../src/causeway/conformance/__init__.py) attacks",
        "a small application that has something for every check (`tests/conform_kit.py`).",
        "",
        "With nothing removed, every check passes. For each step below, either no action can",
        "complete without it, or named checks fail. Every check also fails for at least one of",
        "these broken guards, so none of them passes whatever happens.",
        "",
        "A check marked * failed because the step no longer refused in time or for its own",
        "reason, while another control still stopped the attack before the handler ran.",
        "",
    ]
    for title, steps in (
        ("From a proposal to permission", ENTRY_STEPS),
        ("From permission to a recorded effect", COMMIT_STEPS),
    ):
        lines += [
            f"## {title}",
            "",
            "| Step | What it does | Ordinary calls without it | Checks that then fail |",
            "|---|---|---|---|",
        ]
        for step in steps:
            doc = str(getattr(TransactionGuard, f"_{step}").__doc__).strip().split("\n")[0]
            lines.append(f"| `{step}` | {doc} | {rows[step].ordinary} | {_checks(rows[step])} |")
        lines.append("")
    lines += [
        "## Smaller mistakes",
        "",
        "Here every step is still in place and one of them is slightly wrong. This is what a",
        "careless change to the guard looks like.",
        "",
        "| What is wrong | Checks that fail |",
        "|---|---|",
        *(f"| {name} | {_checks(rows[name])} |" for name in SUBTLE),
        "",
        "## The checks",
        "",
        "| Check | What holds when it passes |",
        "|---|---|",
        *(f"| {check.id} | {check.title} |" for check in CHECKS.values()),
        "",
    ]
    return "\n".join(lines)


def _checks(row: Row) -> str:
    if row.failed == (APP_CHECK,) and not row.completes:
        return "all, because nothing completes"
    return ", ".join(f"{c}{'*' if c in row.caught_later else ''}" for c in row.failed)


def require_baseline() -> None:
    """Refuse missing checks as well as broken ones before the study starts."""
    report = run_conformance(conform_kit.build())
    # This study builds from an AppSpec. Only a running platform has wiring to compare.
    missing = [check for check in CHECKS if report.status_of(check) != (
        "not_applicable" if check == WIRING_CHECK else "pass"
    )]
    if not report.ok or missing:
        sys.exit(f"nothing written: fix the unchanged guard or its samples: "
                 f"{missing or report.verdict.reason}")


def main() -> None:
    """Write the page, but only if the unbroken guard passes. A suite that fails anyway
    says nothing about a broken one."""
    require_baseline()
    TABLE.write_text(render(study_all((*STEPS, *SUBTLE))), encoding="utf-8")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    main()


def bad_adapter(check: str) -> Any:
    """One real adapter mistake in the invented shop, used only with explicit opt-in."""
    from causeway.gateway.facts import answer
    from causeway.registry.capability import CapabilityResult
    from causeway.templates.general.app import build

    class AlwaysYes:
        names = frozenset({"order.in_return_window"})

        def fetch(self, request: Any) -> Any:
            return answer(request, holds=True, source="shop", ref="invented")

    spec = build()
    read, refund = spec.capabilities
    if check == "CW-ADP-01":
        refund = replace(refund, reconciler=lambda intent, key: False)
    if check == "CW-ADP-02":
        spec = replace(spec, fact_providers=(AlwaysYes(),))
    if check == "CW-ADP-03":
        read = replace(read, handler=lambda i, g: CapabilityResult(subject=i.subject))
    if check == "CW-ADP-04":
        read = replace(read, handler=lambda i, g: CapabilityResult(
            {"paid": "somebody@example.org"}, subject=i.subject,
        ))
    return replace(spec, capabilities=(read, refund))
