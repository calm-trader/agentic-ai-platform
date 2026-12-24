"""What the outside review found in the guard: old answers, late changes, thin records.

Each test is one finding, with the honest use next to it that has to keep working.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from causeway.contracts.action import ActionIntent, CredentialGrant, ResultClass
from causeway.contracts.delegation import Constraints
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.policy import Obligation
from causeway.contracts.store import ActionStatus
from causeway.errors import ApprovalRequired, NotExecuted, OutcomeUnknown, PolicyDenied
from causeway.evidence import events
from causeway.human.decisions import DEFAULT_VALIDITY
from causeway.policy.pack import Rule, RuleEffect
from causeway.registry.capability import (
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
)
from causeway.stores import SqliteStore, codec
from guard_kit import (
    AUDITOR,
    LEAD,
    LEND,
    NOTICE,
    READ,
    REFUND,
    RULES,
    SECOND_LEAD,
    Desk,
    fields_only,
    raising,
)
from test_guard_obligations import plain_profile

S = ActionStatus
NAME = "Wilhelmina Ostrander"


def rule(name: str, capability: str, **changes: Any) -> Rule:
    return Rule(name, RuleEffect.REQUIRE, capabilities=frozenset({capability}), **changes)


def detail(desk: Desk, kind: str) -> dict[str, Any]:
    """The protected part of the only event of one kind."""
    (event,) = desk.events(kind)
    assert event.protected_ref is not None
    return dict(desk.store.protected(event.protected_ref, reader=AUDITOR, reason="test"))


# -- C1: a stored answer is masked for the model that asks now ----------------------


def shows_a_name(item: Capability) -> Capability:
    def handler(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        return CapabilityResult({"name": NAME, "note": "card 4111 1111 1111 1111", "n": 7})

    outputs = (OutputSpec("name", "personal"), OutputSpec("note"), OutputSpec("n"))
    return replace(item, handler=handler, outputs=outputs)


@pytest.mark.parametrize("resumed", [False, True], ids=["asked again", "resumed"])
def test_a_stored_answer_is_masked_for_a_model_that_may_see_less(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore], resumed: bool
) -> None:
    change = fields_only("lend_tool", shows_a_name)
    how: dict[str, Any] = {"profile": plain_profile(), "change": change}
    before = Desk(open_store(tmp_path / "s.db"), agent_model="offline-judge", **how)
    run = before.run()
    done = run.act("lend_tool", LEND, key="k")
    assert done.output["name"] == NAME and "4111" in done.output["note"]
    # The same model asks again, after a restart too, and gets the same answer.
    same = Desk(open_store(tmp_path / "s.db"), agent_model="offline-judge", **how)
    assert same.run(run_id=run.run_id).act("lend_tool", LEND, key="k").output == done.output

    after = Desk(open_store(tmp_path / "s.db"), **how)
    if resumed:
        again = after.guard.resume(done.action_id, run_id=run.run_id)
    else:
        again = after.run(run_id=run.run_id).act("lend_tool", LEND, key="k")
    assert again.result_class is ResultClass.DUPLICATE
    assert again.output["name"].startswith("[PERSONAL:")
    assert "4111" not in str(again.output) and again.output["n"] == 7


def test_a_record_from_before_is_masked_and_its_tokens_stay(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    """Such a record does not say what it holds in clear."""
    change = fields_only("lend_tool", shows_a_name)
    desk = Desk(open_store(tmp_path / "s.db"), change=change)
    run = desk.run()
    done = run.act("lend_tool", LEND, key="k")
    with desk.store._transaction() as db:
        old = replace(desk.store._load_action(db, done.action_id), clear_labels=None)
        desk.store._save_action(db, old)
    newer = Desk(open_store(tmp_path / "s.db"), change=change)
    assert newer.run(run_id=run.run_id).act("lend_tool", LEND, key="k").output == done.output


def test_an_answer_settled_later_is_masked_too(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    change = fields_only("lend_tool", shows_a_name)
    how: dict[str, Any] = {"profile": plain_profile(), "change": change}
    desk = Desk(open_store(tmp_path / "s.db"), agent_model="offline-judge", **how)
    desk.library.confirms = False
    with pytest.raises(OutcomeUnknown) as unsure:
        desk.run().act("lend_tool", LEND, key="k")
    after = Desk(open_store(tmp_path / "s.db"), **how)
    after.library.remembers = lambda there: True
    receipt = after.guard.reconcile(unsure.value.action_id)
    assert NAME not in str(receipt.output) and "4111" not in str(receipt.output)


# -- C4: a helper that holds less does not finish what a wider one asked for --------


def test_a_helper_does_not_finish_an_action_above_its_own_cap(desk: Desk) -> None:
    run, pause = desk.approved()
    held = frozenset({"refund_deposit"})
    small = run.spawn(capabilities=held, constraints=Constraints(max_amount=Decimal(5)))
    why = desk.refused(lambda: small.act("refund_deposit", REFUND, key="k-1"))
    assert why == "amount_above_bound"
    assert desk.status(pause.action_id) is S.WAITING
    # One whose own cap is high enough could have asked for it, and may finish it.
    enough = run.spawn(capabilities=held, constraints=Constraints(max_amount=Decimal(50)))
    assert enough.act("refund_deposit", REFUND, key="k-1").action_id == pause.action_id
    told = small.act("refund_deposit", REFUND, key="k-1")
    assert told.result_class is ResultClass.DUPLICATE and told.output == {}


def test_a_parent_finishes_what_its_helper_asked_for(desk: Desk) -> None:
    run = desk.run()
    small = run.spawn(
        capabilities=frozenset({"refund_deposit"}), constraints=Constraints(max_amount=Decimal(50))
    )
    _, pause = desk.approved(run=small)
    desk.wait(minutes=6)  # the sign-in is no longer fresh enough to ask for something new
    receipt = run.act("refund_deposit", REFUND, key="k-1")
    assert receipt.action_id == pause.action_id and receipt.output


# -- C5: the handler knows what the approvers read ----------------------------------


def test_the_handler_gets_the_text_that_was_approved(desk: Desk) -> None:
    _, pause = desk.approved("send_notice", NOTICE)
    text = desk.library.letters["L-1"]
    begins = desk.store.begin_action

    def then_edited(*asked: Any, **how: Any) -> Any:
        done = begins(*asked, **how)
        desk.library.letters["L-1"] = "Your ladder is now ours."
        return done

    desk.store.begin_action = then_edited
    desk.resume(pause)
    (grant,) = desk.library.grants
    assert grant.preview == {"letter": text}
    assert text not in repr(grant)


def test_without_an_approval_nobody_read_anything(desk: Desk) -> None:
    desk.run().act("lend_tool", LEND, key="k")
    assert desk.library.grants[0].preview is None


# -- C6: stricter approval rules reach what already waits ---------------------------


@pytest.mark.parametrize(
    ("now", "still_good"),
    [
        (ApprovalRequirement("desk-leads", frozenset({"lead"}), quorum=2), False),
        (ApprovalRequirement("desk-leads", frozenset({"director"})), False),
        (ApprovalRequirement("desk-leads", frozenset({"lead", "director"})), True),
        (ApprovalRequirement("other-queue", frozenset({"lead"})), True),
    ],
    ids=["two people", "somebody else", "more may approve", "another queue"],
)
def test_an_old_yes_counts_only_under_todays_approval_rule(
    tmp_path: Path,
    open_store: Callable[[Path], SqliteStore],
    now: ApprovalRequirement,
    still_good: bool,
) -> None:
    desk = Desk(open_store(tmp_path / "s.db"))
    _, pause = desk.approved()
    today = Desk(
        open_store(tmp_path / "s.db"),
        change=fields_only("refund_deposit", lambda item: replace(item, approval=now)),
    )
    if still_good:
        assert today.resume(pause).verified is True
        return
    assert today.refused(lambda: today.resume(pause)) == "stale_decision"
    assert today.status(pause.action_id) is S.STALE
    # The key is free, so it can be asked under the new rule.
    _, again = today.waiting()
    asked = today.store.approval(again.approval_id)[0].requirement
    assert (asked.quorum, asked.authority) == (now.quorum, now.authority)


# -- C7: a disclosure names what the rules let out ----------------------------------


def told(desk: Desk) -> list[tuple[bool, list[str]]]:
    return [
        (
            event.payload["certain"],
            desk.store.protected(event.protected_ref or "", reader=AUDITOR, reason="t")["what"],
        )
        for event in desk.events(events.DISCLOSURE_RECORDED)
    ]


def releases_fields(item: Capability) -> Capability:
    """``send_notice``, which now sends fields of the record and answers with a reference."""
    names = ("name", "email", "tools_out")
    kind = ArgumentType.STRING_LIST
    asked = ArgumentSpec("fields", kind, "Fields", required=False, choices=names)
    return replace(
        item,
        arguments=(*item.arguments, asked),
        bindings=replace(item.bindings, fields="fields"),
        outputs=(OutputSpec("reference"), *(OutputSpec(name) for name in names)),
    )


@pytest.mark.parametrize("asked", [None, ["name", "email"]], ids=["all", "two fields"])
@pytest.mark.parametrize("outcome", ["clean", "settled", "restarted", "unverified"])
def test_a_disclosure_names_only_the_fields_that_were_allowed(
    store: Any, asked: list[str] | None, outcome: str
) -> None:
    only = rule(
        "only-the-name",
        "send_notice",
        obligations=frozenset({Obligation.RECORD_DISCLOSURE}),
        permitted_fields=frozenset({"name"}),
    )
    desk = Desk(store, rules=(only,), change=fields_only("send_notice", releases_fields))
    _, pause = desk.approved("send_notice", {**NOTICE, **({"fields": asked} if asked else {})})
    if outcome == "clean":
        desk.resume(pause)
        assert told(desk) == [(True, ["name"])]
        return
    if outcome == "unverified":
        desk.library.confirms = False
    else:
        crash = KeyboardInterrupt() if outcome == "restarted" else TimeoutError()
        desk.library.after = raising(crash)
    if outcome == "restarted":
        desk.guard._leave_unknown = lambda *_: None  # the process is gone
    with pytest.raises((OutcomeUnknown, KeyboardInterrupt)):
        desk.resume(pause)
    if outcome == "restarted":
        desk.guard.recover()
    desk.guard.reconcile(pause.action_id)
    assert told(desk) == [(False, ["name"]), (True, ["name"])]


def test_what_the_handler_says_it_sent_is_still_known_when_it_is_settled(store: Any) -> None:
    def sends_one(item: Capability) -> Capability:
        write = item.handler
        assert write is not None
        return replace(
            releases_fields(item),
            handler=lambda i, g: replace(write(i, g), disclosed=("name",)),
        )

    demand = rule("tell", "send_notice", obligations=frozenset({Obligation.RECORD_DISCLOSURE}))
    desk = Desk(store, rules=(demand,), change=fields_only("send_notice", sends_one))
    _, pause = desk.approved("send_notice", {**NOTICE, "fields": ["name", "email"]})
    desk.library.confirms = False
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    desk.guard.reconcile(pause.action_id)
    assert told(desk) == [(False, ["name"]), (True, ["name"])]


# -- C8: the names on the document are those whose yes counted ----------------------


def test_the_approvers_are_those_whose_yes_counted_at_the_start(desk: Desk) -> None:
    _, pause = desk.approved()
    desk.wait(seconds=int(DEFAULT_VALIDITY.total_seconds()) - 1)

    def the_first_lapses_and_another_arrives() -> None:
        desk.broker.when_asked = lambda: None
        desk.wait(seconds=1)
        desk.vote(pause.approval_id, SECOND_LEAD)

    desk.broker.when_asked = the_first_lapses_and_another_arrives
    receipt = desk.resume(pause)
    (grant,) = desk.library.grants
    assert grant.approvers == (SECOND_LEAD.id,)
    assert desk.store.action(receipt.action_id).approvers == (SECOND_LEAD.id,)
    assert detail(desk, events.ACTION_SUCCEEDED)["approvers"] == [SECOND_LEAD.id]


# -- C16: an old answer to a read is given only while a new one would be ------------


@pytest.fixture
def read_done(store: Any) -> tuple[Desk, ApprovalRequired]:
    """An approved read that finished. Whoever asked was interrupted and never heard."""
    waits = rule(
        "reads-wait",
        "read_member",
        obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}),
        facts=RULES[1].facts,
    )
    desk = Desk(store, rules=(waits,))
    _, pause = desk.approved("read_member", READ, key=None)
    assert desk.resume(pause).output["tools_out"] == 2
    return desk, pause


def test_an_old_answer_is_not_given_when_the_facts_now_say_no(
    read_done: tuple[Desk, ApprovalRequired],
) -> None:
    desk, pause = read_done
    again = desk.resume(pause)
    assert again.result_class is ResultClass.DUPLICATE and again.output["tools_out"] == 2
    desk.library.facts["member_in_good_standing"] = False
    assert desk.refused(lambda: desk.resume(pause)) == "fact_missing:member_in_good_standing"
    desk.library.facts["member_in_good_standing"] = True
    desk.library.facts_down = True
    with pytest.raises(PolicyDenied) as later:
        desk.resume(pause)
    assert later.value.retryable
    desk.library.facts_down = False
    assert desk.resume(pause).output == again.output
    assert desk.status(pause.action_id) is S.SUCCEEDED and len(desk.library.grants) == 1


def test_an_old_answer_is_not_given_when_reading_is_switched_off(
    read_done: tuple[Desk, ApprovalRequired],
) -> None:
    desk, pause = read_done
    desk.store.set_switch("capability:read_member", off=True, by="ops", reason="stop")
    assert desk.refused(lambda: desk.resume(pause)) == "kill_switch"


# -- C18: the same request twice in one moment --------------------------------------


def at_the_same_moment(desk: Desk, happens: Callable[[], object]) -> None:
    """Do this once, after the guard found nobody with the key and before it stores."""
    creates = desk.store.create_action

    def create(*asked: Any) -> None:
        desk.store.create_action = creates
        happens()
        creates(*asked)

    desk.store.create_action = create


def test_the_second_of_two_equal_requests_is_a_repeat(desk: Desk) -> None:
    run = desk.run()
    at_the_same_moment(desk, lambda: run.act("lend_tool", LEND, key="k"))
    late = desk.run(run_id=run.run_id).act("lend_tool", LEND, key="k")
    assert late.result_class is ResultClass.DUPLICATE and late.output == {"reference": "REF-1"}
    assert desk.library.did("lend_tool") == 1


def test_another_request_under_the_same_key_is_still_refused(desk: Desk) -> None:
    run = desk.run()
    at_the_same_moment(desk, lambda: run.act("lend_tool", LEND, key="k"))
    other = {**LEND, "days": 3}
    with pytest.raises(PolicyDenied) as refusal:
        desk.run(run_id=run.run_id).act("lend_tool", other, key="k")
    assert desk.why(refusal.value.action_id) == "idempotency_key_conflict"


def test_a_key_that_came_free_in_that_moment_is_taken(desk: Desk) -> None:
    run = desk.run()

    def somebody_fails() -> None:
        desk.library.before = raising(NotExecuted("the shelf was empty"))
        with pytest.raises(NotExecuted):
            run.act("lend_tool", LEND, key="k")
        desk.library.before = lambda: None

    at_the_same_moment(desk, somebody_fails)
    assert desk.run(run_id=run.run_id).act("lend_tool", LEND, key="k").verified is True


def test_equal_requests_from_many_threads_are_never_called_invalid(desk: Desk) -> None:
    run = desk.run()
    runs = [desk.run(run_id=run.run_id) for _ in range(6)]
    gate, heard = threading.Barrier(len(runs)), []

    def ask(mine: Any) -> None:
        gate.wait()
        try:
            heard.append(mine.act("lend_tool", LEND, key="k").result_class.value)
        except OutcomeUnknown as busy:
            heard.append(str(busy))
        except PolicyDenied as refusal:
            heard.append(refusal.public_code.value)

    threads = [threading.Thread(target=ask, args=(mine,)) for mine in runs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert desk.library.did("lend_tool") == 1 and heard.count("success") == 1
    assert set(heard) <= {"success", "duplicate", "this action is still in progress"}


# -- C19: a refusal is kept as long as what it refused ------------------------------


KEPT = ("lend_tool", "take_back", "refund_deposit")


def test_a_refused_action_keeps_its_retention_class(store: Any) -> None:
    kept = [
        rule(f"keep-{name}", name, retention_class="loans") for name in KEPT
    ]
    never = Rule(
        "nothing-comes-back",
        RuleEffect.DENY,
        capabilities=frozenset({"take_back"}),
    )
    desk = Desk(store, rules=(*kept, never), profile=plain_profile())
    desk.library.facts["member_in_good_standing"] = False
    desk.refused(lambda: desk.run().act("lend_tool", LEND, key="a"))
    desk.refused(
        lambda: desk.run().act("take_back", {k: LEND[k] for k in ("member_id", "tool_id")}, key="b")
    )
    desk.library.facts["member_in_good_standing"] = True
    _, pause = desk.waiting()
    desk.wait(hours=5)
    desk.guard.sweep()
    assert desk.status(pause.action_id) is S.STALE
    assert {item.retention_class for item in store.actions()} == {"loans"}
    # Refused before anything was stored, so the event has only its own class to go by.
    before = len(store.actions())
    desk.refused(lambda: desk.run().act("lend_tool", LEND, key=" "))
    assert len(store.actions()) == before
    assert {event.retention_class for event in desk.events(events.POLICY_DENIED)} == {"loans"}


# -- C21: the decision a receipt names is on file, with its grounds ------------------


def test_the_decision_on_the_receipt_is_in_the_record(desk: Desk) -> None:
    _, pause = desk.approved()
    receipt = desk.resume(pause)
    (start,) = desk.events(events.ACTION_STARTED)
    assert start.payload["decision_id"] == receipt.decision_id
    grounds = detail(desk, events.ACTION_STARTED)
    assert {fact["name"]: fact["holds"] for fact in grounds["facts"]} == {
        "member_in_good_standing": True,
        "address_confirmed": True,
    }
    assert "clerks-serve-members" in grounds["rules"]
    assert grounds["policy_version"] == receipt.policy_version
    assert grounds["effect"] == "review" and grounds["obligations"] and grounds["signals"]


# -- records from before ------------------------------------------------------------


def test_a_waiting_action_from_before_these_fields_still_finishes(desk: Desk) -> None:
    _, pause = desk.approved()
    with desk.store._transaction() as db:
        (text,) = db.execute(
            "SELECT body FROM actions WHERE action_id = ?", (pause.action_id,)
        ).fetchone()
        body = json.loads(text)
        for name in ("approvers", "released", "clear_labels"):
            del body["fields"][name]
        db.execute(
            "UPDATE actions SET body = ? WHERE action_id = ?",
            (json.dumps(body), pause.action_id),
        )
    old = desk.store.action(pause.action_id)
    assert (old.approvers, old.released, old.clear_labels) == ((), None, None)
    assert codec.loads(codec.dumps(old), type(old)) == old
    receipt = desk.resume(pause)
    assert receipt.verified and desk.store.action(pause.action_id).approvers == (LEAD.id,)


def test_a_helper_does_not_finish_it_by_asking_before_it_waits(desk: Desk) -> None:
    """While the first request is still being checked, a repeat must not get hold of its id."""
    run = desk.run()
    small = run.spawn(
        capabilities=frozenset({"refund_deposit"}), constraints=Constraints(max_amount=Decimal(5))
    )
    heard: list[str] = []

    def meanwhile() -> None:
        desk.judge.when_asked = lambda: None
        heard.append(desk.refused(lambda: small.act("refund_deposit", REFUND, key="k-1")))

    desk.judge.when_asked = meanwhile
    _, pause = desk.approved(run=run)
    assert heard == ["amount_above_bound"] and small.pending is None
    assert desk.refused(lambda: small.act("refund_deposit", REFUND, key="k-1")) == heard[0]
    assert desk.status(pause.action_id) is S.WAITING


def test_what_an_agent_typed_is_not_confirmed_when_it_is_masked_again(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    """A right guess in an old answer must look like a wrong one, also under a new model."""

    def says(item: Capability) -> Capability:
        def handler(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
            return CapabilityResult({"said": f"noted: {intent.arguments['remark']}"})

        return replace(item, handler=handler, outputs=(OutputSpec("said"),))

    how: dict[str, Any] = {"profile": plain_profile(), "change": fields_only("lend_tool", says)}
    desk = Desk(open_store(tmp_path / "s.db"), **how)
    run = desk.run()
    asks = {who: {**LEND, "remark": f"for {who}"} for who in (NAME, "Jane Fitzgerald")}
    for who, ask in asks.items():
        run.act("lend_tool", ask, key=who)
    newer = Desk(
        open_store(tmp_path / "s.db"),
        profile=plain_profile(),
        change=lambda item: replace(says(item), version="2") if item.id == "lend_tool" else item,
    )
    again = newer.run(run_id=run.run_id)
    again.act("read_member", READ)
    for who, ask in asks.items():
        assert again.act("lend_tool", ask, key=who).output == {"said": f"noted: for {who}"}
