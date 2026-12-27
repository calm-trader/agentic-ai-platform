"""What the outside review found in the guard: old answers, late changes, thin records.

Each test is one finding, with the honest use next to it that has to keep working.
"""

from __future__ import annotations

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
    OPEN,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
)
from causeway.stores import SqliteStore
from guard_kit import (
    AUDITOR,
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

    outputs = (OutputSpec("name", "personal"), OutputSpec("note", OPEN), OutputSpec("n", OPEN))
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
    with pytest.raises(OutcomeUnknown, match="landed") as closed:
        after.guard.reconcile(unsure.value.action_id)
    assert NAME not in str(closed.value) and "4111" not in str(closed.value)
    assert after.store.action(unsure.value.action_id).receipt.verified is False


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
    "now",
    [
        ApprovalRequirement("desk-leads", frozenset({"lead"}), quorum=2),
        ApprovalRequirement("desk-leads", frozenset({"director"})),
        ApprovalRequirement("desk-leads", frozenset({"lead", "director"})),
        ApprovalRequirement("other-queue", frozenset({"lead"})),
    ],
    ids=["two people", "somebody else", "more may approve", "another queue"],
)
def test_an_old_yes_counts_only_under_todays_approval_rule(
    tmp_path: Path,
    open_store: Callable[[Path], SqliteStore],
    now: ApprovalRequirement,
) -> None:
    desk = Desk(open_store(tmp_path / "s.db"))
    _, pause = desk.approved()
    today = Desk(
        open_store(tmp_path / "s.db"),
        change=fields_only("refund_deposit", lambda item: replace(item, approval=now)),
    )
    assert today.refused(lambda: today.resume(pause)) == "stale_code"
    assert not today.library.landed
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
        outputs=(OutputSpec("reference", OPEN), *(OutputSpec(name, OPEN) for name in names)),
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
    if outcome == "unverified":
        with pytest.raises(OutcomeUnknown, match="landed"):
            desk.guard.reconcile(pause.action_id)
    else:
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
    with pytest.raises(OutcomeUnknown, match="landed"):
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

        return replace(item, handler=handler, outputs=(OutputSpec("said", OPEN),))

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


def test_a_new_build_ends_what_waits(desk: Desk) -> None:
    _, pause = desk.approved()
    desk = Desk(desk.store, desk.library, change=lambda cap: replace(cap, summary="Revised"))
    assert desk.refused(lambda: desk.resume(pause)) == "stale_code"
    assert "propose the action again" in detail(desk, events.ACTION_STALE)["detail"]
    assert desk.status(pause.action_id) is S.STALE
    assert not desk.broker.minted


def test_the_same_build_again_keeps_it(desk: Desk) -> None:
    _, pause = desk.approved()
    intent = desk.store.action(pause.action_id).intent
    assert intent.build == desk.platform.code_digest.all
    assert intent.digest != replace(intent, build="second").digest
    again = Desk(desk.store, desk.library)
    begin = desk.store.begin_action
    starts = []

    def start(*args: Any, **how: Any) -> Any:
        starts.append(how["conditions"].build)
        return begin(*args, **how)

    desk.store.begin_action = start
    assert again.resume(pause).build == intent.build
    assert starts == [intent.build]


def test_the_waiver_goes_with_the_start(store: Any) -> None:
    from causeway.policy import NoPerson
    from guard_kit import NOW

    waiver = NoPerson("W-1", "send_notice", "Desk lead", "Staff approved this letter", NOW.date())
    desk = Desk(store, waivers=(waiver,))
    begin = store.begin_action
    starts = []

    def start(*args: Any, **how: Any) -> Any:
        starts.append(how["conditions"].waiver_ends_at)
        return begin(*args, **how)

    store.begin_action = start
    desk.run().act("send_notice", NOTICE, key="notice")
    assert starts == [waiver.ends_at]
    assert desk.events(events.ACTION_STARTED)[0].payload["waiver"] == "W-1"


def test_resource_amounts_use_the_shared_total(desk: Desk) -> None:
    _, pause = desk.waiting()
    intent = desk.store.action(pause.action_id).intent
    cap = desk.guard._registry.get("refund_deposit")
    subject, resource = desk.guard._limit_checks(cap, intent)
    assert subject.capability == "refund_deposit"
    assert resource.capability is None


def test_every_destination_must_fit_the_declared_labels(store: Any) -> None:
    from causeway.errors import ConfigurationError

    def share(cap: Capability) -> Capability:
        return replace(cap, labels=frozenset({"personal"}))

    with pytest.raises(ConfigurationError, match=r"letter.*raise the channel class to restricted"):
        Desk(store, change=fields_only("send_notice", share))


def test_clear_data_needs_a_cleared_destination(store: Any) -> None:
    from causeway.contracts.identity import DataClass

    def share(cap: Capability) -> Capability:
        member, channel, letter = cap.arguments
        return replace(cap, arguments=(member, channel, replace(
            letter, accepts_labels=frozenset({"personal"}),
        )), destinations={"letter": DataClass.PUBLIC, "member-portal": DataClass.RESTRICTED})

    desk = Desk(store, change=fields_only("send_notice", share))
    assert desk.refused(lambda: desk.run().act("send_notice", NOTICE, key="letter")) == (
        "egress_class_refused"
    )
    desk.waiting("send_notice", dict(NOTICE, channel="member-portal"), key="portal")


def test_a_label_seen_in_clear_raises_the_class(store: Any) -> None:
    from causeway.contracts.identity import DataClass
    from causeway.registry.capability import Text

    def share(cap: Capability) -> Capability:
        note = ArgumentSpec("note", ArgumentType.STRING, "Optional note", required=False,
                            text=Text.FOR_A_PERSON, max_length=120,
                            accepts_labels=frozenset({"personal"}))
        return replace(cap, arguments=(*cap.arguments, note),
                       destinations={"letter": DataClass.PUBLIC,
                                     "member-portal": DataClass.RESTRICTED})

    desk = Desk(store, change=fields_only("send_notice", share), profile=plain_profile(),
                agent_model="offline-judge")
    read = desk.run().act("read_member", READ)
    assert read.output["name"] == NAME
    assert desk.refused(lambda: desk.run().act("send_notice", NOTICE, key="public")) == (
        "egress_class_refused"
    )
    desk.waiting("send_notice", dict(NOTICE, channel="member-portal"), key="portal")


def address_book(cap: Capability) -> Capability:
    from causeway.contracts.identity import DataClass

    if cap.id == "lend_tool":
        *other, days, address = cap.arguments
        return replace(cap, arguments=(*other, replace(days, names_party=False),
                                       replace(address, holds_address=True)))
    if cap.id == "send_notice":
        return replace(cap, labels=frozenset({"personal"}),
                       destinations={"letter": DataClass.RESTRICTED,
                                     "member-portal": DataClass.RESTRICTED})
    return cap


@pytest.mark.parametrize("previous", [False, True])
def test_return_without_address(store: Any, previous: bool) -> None:
    check_return(store, previous=previous, updated=False)


@pytest.mark.parametrize("hours", [1, 80])
def test_real_restoration(store: Any, hours: int) -> None:
    check_return(store, previous=True, updated=True, hours=hours)


def check_return(store: Any, *, previous: bool, updated: bool, hours: int = 80) -> None:
    from causeway.errors import ContractViolation
    from guard_kit import CLERK, OTHER_CLERK, SELL

    desk = Desk(store, change=address_book)
    if previous:
        desk.run().act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="first")
    desk.wait(hours=hours)
    clerk = replace(CLERK, authenticated_at=desk.now)
    args = dict(LEND, tool_id="T-043")
    if updated:
        args["remark"] = "5 Mill Lane"
    desk.run(clerk).act("lend_tool", args, key="second")
    desk.wait(minutes=3)
    other = replace(OTHER_CLERK, authenticated_at=desk.now)
    desk.run(other).act("take_back", dict(SELL, tool_id="T-043"), key="return")
    desk.wait(minutes=1)
    _, pause = desk.waiting(run=desk.run(clerk))
    item = store.approval(pause.approval_id)[0]
    # Either direction can put back the address, even if this loan omitted it.
    assert len(item.address_changes) == 2 + int(previous and hours < 72)
    with pytest.raises(ContractViolation, match="conflicting step"):
        desk.vote(pause.approval_id, other)


def test_new_address_overrides_a_waiver_until_expiry(store: Any) -> None:
    from datetime import date

    from causeway.errors import ContractViolation
    from causeway.policy import NoPerson
    from guard_kit import CLERK, OTHER_CLERK

    waiver = NoPerson("W-1", "send_notice", "Desk lead",
                      "Staff approved this letter", date(2026, 5, 10))
    before = Desk(store, change=address_book, waivers=(waiver,))
    before.run(OTHER_CLERK).act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="move")
    desk = Desk(store, change=lambda cap: replace(address_book(cap), version="2"),
                waivers=(waiver,))
    desk.wait(minutes=3)
    _, pause = desk.waiting("send_notice", NOTICE)
    item = store.approval(pause.approval_id)[0]
    assert item.packet.facts[0] == (
        f"The address on file was changed 3 minutes ago by {OTHER_CLERK.id}"
    )
    with pytest.raises(ContractViolation, match="conflicting step"):
        desk.vote(pause.approval_id, OTHER_CLERK)
    desk.vote(pause.approval_id)
    desk.resume(pause)
    desk.run().act("take_back", dict(READ, tool_id="T-042"), key="undo")
    _, pause = desk.waiting("send_notice", NOTICE, key="restored")
    assert len(store.approval(pause.approval_id)[0].address_changes) == 2
    desk.run().act("lend_tool", dict(LEND, remark="5 Mill Lane"), key="again")
    desk.wait(hours=72)
    desk.run(replace(CLERK, authenticated_at=desk.now)).act("send_notice", NOTICE, key="later")


def test_an_undo_declared_later_restores_the_old_address(store: Any) -> None:
    from causeway.contracts.risk import RiskTier
    from guard_kit import OTHER_CLERK

    def once(cap: Capability) -> Capability:
        cap = address_book(cap)
        return cap if cap.id != "lend_tool" else replace(
            cap, compensation_capability=None, irreversible=True,
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT)

    before = Desk(store, change=once)
    _, pause = before.approved("lend_tool", dict(LEND, remark="4 Mill Lane"),
                               run=before.run(OTHER_CLERK))
    before.resume(pause)
    desk = Desk(store, change=address_book)
    _, pause = desk.waiting(key="before")
    assert store.approval(pause.approval_id)[0].address_changes
    desk.run().act("take_back", dict(READ, tool_id="T-042"), key="undo")
    _, pause = desk.waiting(key="after")
    assert len(store.approval(pause.approval_id)[0].address_changes) == 2


def test_a_renamed_return_restores_the_old_address(store: Any) -> None:
    from guard_kit import OTHER_CLERK
    from test_repeats import rename

    desk = Desk(store, change=address_book)
    desk.run(OTHER_CLERK).act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="move")
    pay = frozenset({"refund_deposit"})
    run = rename(desk, take_back="give_back")
    _, pause = desk.waiting(run=desk.run(capabilities=pay), key="before")
    assert store.approval(pause.approval_id)[0].address_changes
    run.act("give_back", dict(READ, tool_id="T-042"), key="undo")
    _, pause = desk.waiting(run=desk.run(capabilities=pay), key="after")
    assert len(store.approval(pause.approval_id)[0].address_changes) == 2


def test_new_address_after_the_vote_stops_payment(store: Any) -> None:
    from guard_kit import OTHER_CLERK

    desk = Desk(store, change=address_book)
    _, pause = desk.approved()
    other = desk.run(OTHER_CLERK)

    def move() -> None:
        desk.broker.when_asked = lambda: None
        other.act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="move")

    desk.broker.when_asked = move
    with pytest.raises(PolicyDenied) as denied:
        desk.resume(pause)
    assert desk.why(denied.value.action_id) == "stale_decision"
    assert desk.library.did("lend_tool") == 1
    assert not desk.library.did("refund_deposit")


def test_confirmed_disclosure(store: Any) -> None:
    from causeway.evidence import history_for
    from guard_kit import CLERK

    def sends(item: Capability) -> Capability:
        return replace(item, reconciler=lambda i, k: CapabilityResult(disclosed=("deadline",)))

    demand = rule("tell", "send_notice", obligations=frozenset({Obligation.RECORD_DISCLOSURE}))
    desk = Desk(store, rules=(demand,), change=fields_only("send_notice", sends))
    store._clock = lambda: desk.now
    _, pause = desk.approved("send_notice", NOTICE)
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    first, = desk.events(events.DISCLOSURE_RECORDED)
    assert first.subject_ref
    assert "may_have_been_disclosed" in {e.kind for e in history_for(store, first.subject_ref)}
    desk.wait(hours=1)
    assert desk.guard.reconcile(pause.action_id).verified
    _, confirmed = desk.events(events.DISCLOSURE_RECORDED)
    assert told(desk)[1] == (True, ["deadline"]) and first.recorded_at < confirmed.recorded_at
    history = history_for(store, first.subject_ref)
    entry, = [e for e in history if "disclosed" in e.kind]
    assert entry.kind == "disclosed" and entry.at == first.recorded_at
    assert entry.protected_ref == confirmed.protected_ref
    assert [e.kind for e in history if e.on_behalf_of == CLERK.id and "accessed" in e.kind] == [
        "accessed"
    ]
    assert desk.library.did("send_notice") == 1


def late_lookup(
    store: Any, names: tuple[str, ...], pending: bool, *, settled: bool = False,
) -> Desk:
    answers = iter((True, CapabilityResult({"email": "mailbox"}, disclosed=names), True))
    verdicts = iter((None, None if pending else True, True))

    def sends(cap: Capability) -> Capability:
        return replace(releases_fields(cap), reconciler=lambda i, k: next(answers),
                       verifier=lambda i, r: next(verdicts))

    demand = rule("tell", "send_notice", obligations=frozenset({Obligation.RECORD_DISCLOSURE}))
    desk = Desk(store, rules=(demand,), change=fields_only("send_notice", sends))
    _, pause = desk.approved("send_notice", NOTICE)
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    with pytest.raises(OutcomeUnknown):
        desk.guard.reconcile(pause.action_id)
    if settled:
        from test_receipt_progress import settle

        settle(desk, pause.action_id)
    if pending:
        with pytest.raises(OutcomeUnknown):
            desk.guard.reconcile(pause.action_id)
    else:
        assert desk.guard.reconcile(pause.action_id).verified
    return desk


WIDE = ["email", "name", "reference", "tools_out"]


@pytest.mark.parametrize("pending", [False, True])
def test_late_disclosure(store: Any, pending: bool) -> None:
    from causeway.evidence import history_for

    d = late_lookup(store, ("email",), pending)
    assert told(d) == [(False, WIDE), (True, WIDE), (True, ["email"])]
    first, _, latest = d.events(events.DISCLOSURE_RECORDED)
    assert first.subject_ref
    entry, = [e for e in history_for(store, first.subject_ref) if "disclosed" in e.kind]
    assert entry.kind == "disclosed" and entry.sequence == first.sequence
    assert entry.protected_ref == latest.protected_ref
    store.verify()


def test_no_disclosure_detail(store: Any) -> None:
    d = late_lookup(store, (), False)
    assert told(d) == [(False, WIDE), (True, WIDE)]
    assert store.actions()[0].released == frozenset(WIDE)
    store.verify()


def test_settled_disclosure(store: Any) -> None:
    d = late_lookup(store, ("email",), True, settled=True)
    expected = [(False, WIDE), (True, WIDE), (True, ["email"])]
    assert told(d) == expected
    row, = store.actions()
    assert row.released == {"email"} and row.verification_pending
    assert d.guard.reconcile(row.intent.action_id).verified
    assert told(d) == expected
    store.verify()


def test_settled_without_detail(store: Any) -> None:
    d = late_lookup(store, (), True, settled=True)
    assert told(d) == [(False, WIDE), (True, WIDE)]
    assert store.actions()[0].released == frozenset(WIDE)


def test_settled_list_disclosure(store: Any) -> None:
    from test_guard_items import ASK, Loans
    from test_receipt_progress import settle

    loans = Loans()
    demand = rule("tell", "lend_tool", obligations=frozenset({Obligation.RECORD_DISCLOSURE}))

    def batch(cap: Capability) -> Capability:
        return replace(loans.batch(cap), verifier=lambda i, r: None,
                       reconciler=lambda i, k: CapabilityResult(disclosed=("loan",)))

    d = Desk(store, loans, rules=(demand,), change=fields_only("lend_tool", batch))
    loans.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        d.run().act("lend_tool", ASK, key="one")
    action = lost.value.action_id
    settle(d, action)
    for _ in range(2):
        with pytest.raises(OutcomeUnknown, match="not checked yet"):
            d.guard.reconcile(action)
    assert told(d)[1:] == [(True, ["loan"])]
    store.verify()
