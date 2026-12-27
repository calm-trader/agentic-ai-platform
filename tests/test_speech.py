"""The agent chooses the statement. The record supplies every value."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from apps.patient_access.facts import ClinicFacts, ConsentRegistry
from apps.patient_access.records import synthetic_records

from causeway.adapters.tools import dispatch, export_tools, resume
from causeway.contracts.delegation import Constraints
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import DataClass
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.policy import Obligation
from causeway.contracts.risk import RiskTier, Touches
from causeway.contracts.store import ActionStatus
from causeway.errors import (
    ApprovalRequired,
    CapabilityNotRegistered,
    ConfigurationError,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
)
from causeway.gateway.model_gateway import ModelReply
from causeway.knowledge import Chunk, MemoryScope
from causeway.lint.source import lint_paths
from causeway.policy.pack import Rule, RuleEffect
from causeway.profiles import load_profile
from causeway.registry.capability import (
    INSIDE,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    Text,
)
from causeway.sdk import NOBODY, AgentRun, Platform, Statement, When
from causeway.stores import MemoryStore
from guard_kit import (
    AUTHORITY,
    CLERK,
    EVERYTHING,
    LEAD,
    LEND,
    NOTICE,
    NOW,
    READ,
    REFUND,
    RULES,
    WORKLOAD,
    Desk,
    ToolLibrary,
)
from test_begin_required import small_app
from test_memory_plane import memory_pack

FIXED = Statement("hours", "1", "desk", "Hours", "lending", "Open Monday.")
PAID = replace(FIXED, id="paid", about="refund_deposit", text="Refunded {amount} {currency}.")
COUNT = replace(FIXED, id="count", about="read_member", text="Tools out: {tools_out}.",
                slots={"tools_out": r"\d+"})
READ_AND_COUNT = frozenset({"read_member", "say.count"})
REFUND_AND_SAY = frozenset({"refund_deposit", "say.paid"})


def office(*words: Statement, review: bool = False, quote: bool = False,
           change: Any = lambda c: c, store: Any = None, notes: bool = False,
           fee: bool = False, require: tuple[Rule, ...] = (),
           library: ToolLibrary | None = None) -> Desk:
    desk = Desk(MemoryStore(), library or ToolLibrary(), change=change)
    desk.store = store if store is not None else MemoryStore()
    spec = desk.platform.spec
    names = frozenset("say." + s.id for s in words)
    if quote:
        names |= {"say.quote"}
    if fee:
        refund = desk.platform.registry.get("refund_deposit")
        other = replace(refund, id="refund_fee", summary="Refund a fee")
        spec = replace(spec, capabilities=(*spec.capabilities, other))
        names |= {other.id}
    rules = [replace(RULES[0], capabilities=EVERYTHING | names), *RULES[1:], *require]
    if review:
        rules.append(Rule("read-it", RuleEffect.REQUIRE, capabilities=names,
                          obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL})))
    pack = replace(spec.domain_packs[0], rules=tuple(rules))
    packs = (pack, memory_pack()) if notes else (pack,)
    desk.platform = Platform.build(
        replace(spec, domain_packs=packs, statements=words,
                roles=frozenset({"clerk", "lead", "limited"}) if require else frozenset()),
        store=desk.store,
        clock=lambda: desk.now, judge=desk.judge, signer=desk.platform.signer,
    )
    return desk


def test_no_argument_holds_words() -> None:
    desk = office(PAID)
    cap = desk.platform.registry.get("say.paid")
    (tool,) = export_tools([cap])
    properties = tool.schema["properties"]
    assert set(properties) == {"member_id", "action", "channel"}
    assert all("pattern" in arg or "enum" in arg for arg in properties.values())
    assert not tool.schema["additionalProperties"]
    assert cap.compiled and cap.irreversible and not cap.asks_a_person


def test_fixed_words_need_no_action(store: Any) -> None:
    desk = office(FIXED, store=store)
    run = desk.run(capabilities=frozenset({"say.hours"}), subject=NOBODY)
    said = run.say("hours")
    assert said.text == said.for_agent == FIXED.text
    assert said.sources == () and run.say("hours").action_id == said.action_id
    assert desk.judge.calls == 0


def test_healthcare_does_not_ask_a_person_for_fixed_words(store: Any) -> None:
    desk = office(FIXED)
    spec = desk.platform.spec
    pack = replace(spec.domain_packs[0], rules=(
        Rule("hours", RuleEffect.ALLOW, capabilities=frozenset({"say.hours"})),
    ))
    records = synthetic_records()
    platform = Platform.build(replace(
        spec, fact_providers=(ConsentRegistry(records), ClinicFacts(records)),
        profile=load_profile("healthcare"), capabilities=(), purposes=(),
        use_case=replace(spec.use_case, impact="administrative"), domain_packs=(pack,),
    ), store=store, clock=lambda: NOW, signer=desk.platform.signer)
    run = platform.begin(principal=CLERK, purpose="treatment", workload=WORKLOAD,
                         capabilities=frozenset({"say.hours"}), subject=NOBODY)
    assert run.say("hours").text == FIXED.text


def test_done_needs_a_verified_receipt(store: Any) -> None:
    desk = office(PAID, store=store)
    _, pause = desk.approved()
    run = desk.run(capabilities=frozenset({"say.paid"}))
    assert desk.refused(lambda: run.say("paid", action=pause.action_id)) == "wrong_outcome"
    desk.library.confirms = False
    with pytest.raises(OutcomeUnknown):
        desk.resume(pause)
    assert desk.refused(lambda: run.say("paid", action=pause.action_id)) == "wrong_outcome"
    assert not any(r.intent.capability == "say.paid" and r.receipt for r in desk.store.actions())


def test_a_marked_run_can_still_say_it(store: Any) -> None:
    sent = []

    def deliver(intent: Any, grant: Any, text: str) -> CapabilityResult:
        sent.append((grant.preview, text))
        return CapabilityResult(external_ref="sent")

    desk = office(replace(PAID, deliver=deliver), store=store)
    _, pause = desk.approved()
    desk.resume(pause)
    run = desk.run(capabilities=frozenset({"say.paid"}))
    desk.store.raise_run_class(run.run_id, DataClass.REGULATED)
    desk.store.add_run_labels(run.run_id, frozenset({"personal"}))
    said = run.say("paid", action=pause.action_id)
    assert said.text == "Refunded 40 EUR."
    assert sent == [({"text": said.text}, said.text)]
    assert said.sources == (pause.action_id,)


def test_a_slot_pattern_that_takes_a_sentence_is_refused() -> None:
    with pytest.raises(ConfigurationError, match="accepts a sentence: give"):
        office(replace(COUNT, slots={"tools_out": ".*"}))


@pytest.mark.parametrize("text", ["{tools_out.real}", "{tools_out!r}", "{tools_out:20}", "{}"])
def test_slots_are_plain_names(text: str) -> None:
    with pytest.raises(ConfigurationError, match="use plain slot names"):
        office(replace(COUNT, text=text))


def test_resolved_again_after_a_wait(store: Any) -> None:
    desk = office(replace(COUNT, approval=AUTHORITY), review=True, store=store)
    run = desk.run(capabilities=READ_AND_COUNT)
    action = run.act("read_member", READ).action_id
    with pytest.raises(ApprovalRequired) as pause:
        run.say("count", action=action)
    packet = desk.store.approval(pause.value.approval_id)[0].packet
    assert packet.preview == {"text": "Tools out: 2."}
    desk.wait(minutes=5, seconds=1)
    desk.vote(pause.value.approval_id)
    assert desk.refused(lambda: run.say("count", action=action)) == "stale_source"
    assert desk.refused(lambda: desk.resume(pause.value)) == "stale_source"


def test_slots_cannot_come_from_another_record() -> None:
    desk = office(COUNT)
    run = desk.run(capabilities=READ_AND_COUNT | {"lend_tool"})
    missing = run.act("read_member", dict(READ, fields=["name"])).action_id
    assert desk.refused(lambda: run.say("count", action=missing)) == "value_missing"
    other = desk.run(capabilities=frozenset({"say.count"}), subject="M-1234")
    assert desk.refused(lambda: other.say("count", action=missing)) == "action_of_another"
    loan = run.act("lend_tool", LEND, key="a").action_id
    assert desk.refused(lambda: run.say("count", action=loan)) == "no_such_action"
    assert desk.refused(lambda: run.say("count", action="act_" + "0"*26)) == "no_such_action"


def test_a_slot_has_to_match_in_full() -> None:
    desk = office(replace(COUNT, slots={"tools_out": r"[3-9]"}))
    run = desk.run(capabilities=READ_AND_COUNT)
    action = run.act("read_member", READ).action_id
    assert desk.refused(lambda: run.say("count", action=action)) == "value_wrong_form"


def test_only_the_person_gets_the_protected_value(store: Any) -> None:
    contact = replace(COUNT, text="Address: {email}.", slots={"email": r"[a-z]+@[a-z.]+"})
    with pytest.raises(ConfigurationError, match="raise the channel class"):
        office(contact)
    desk = office(replace(contact, channels={"reply": DataClass.RESTRICTED}), store=store)
    run = desk.run(capabilities=READ_AND_COUNT)
    read = run.act("read_member", READ)
    said = run.say("count", action=read.action_id)
    assert said.text == "Address: wil@example.org."
    assert said.for_agent == f"Address: {read.output['email']}."
    args = dict(READ, action=read.action_id, channel="reply")
    answer = dispatch(run, "say_count", args, "tool")
    assert answer["output"] == {"text": said.for_agent}
    assert "wil@" not in str(answer)
    other = desk.run(capabilities=frozenset({"say.count"}))
    repeat = other.say("count", action=read.action_id)
    assert repeat.text == said.text and repeat.action_id == said.action_id
    assert "wil@" not in repeat.for_agent


def test_delivery_without_a_reference_is_unknown() -> None:
    desk = office(replace(FIXED, deliver=lambda *_: CapabilityResult()))
    run = desk.run(capabilities=frozenset({"say.hours"}), subject=NOBODY)
    with pytest.raises(OutcomeUnknown):
        run.say("hours")
    assert run.report().lines[-1].outcome is When.UNKNOWN


def test_quote_is_exact_and_needs_a_current_review(store: Any) -> None:
    desk = office(quote=True, store=store)
    run = desk.run(capabilities=frozenset({"say.quote"}), subject=NOBODY)
    page = Chunk("a", "Terms as written.", "guide", "1", "desk", DataClass.PUBLIC,
                 NOW, tenant=CLERK.tenant, reviewed_until=NOW.date())
    desk.platform.retrieval.ingest(page)
    said = run.quote(page.citation())
    assert said.text == page.text and said.sources == (page.citation(),)
    for i, until in enumerate((None, date.min)):
        old = replace(page, id=str(i), reviewed_until=until)
        desk.platform.retrieval.ingest(old)
        assert desk.refused(lambda old=old: run.quote(old.citation())) == "source_not_reviewed"


def test_preview_names_its_hosts(store: Any) -> None:
    desk = Desk(store)
    desk.library.letters["L-1"] = "See https://desk.example/x?name=secret"
    _, pause = desk.waiting("send_notice", NOTICE)
    assert desk.store.approval(pause.approval_id)[0].packet.links == ("desk.example",)


def test_an_open_slot_cannot_launder_a_protected_token() -> None:
    from causeway.registry.capability import OPEN, OutputSpec

    def open_email(cap: Any) -> Any:
        if cap.id == "read_member":
            return replace(cap, outputs=(OutputSpec("email", OPEN),))
        return cap

    contact = replace(COUNT, text="Contact {email}", slots={"email": r"[a-z]+@[a-z.]+"})
    desk = office(contact, change=open_email)
    run = desk.run(capabilities=READ_AND_COUNT)
    read = run.act("read_member", READ)
    assert "wil@" not in read.output["email"]
    assert desk.refused(lambda: run.say("count", action=read.action_id)) == "value_wrong_form"


def test_an_unverified_success_is_not_done() -> None:
    from causeway.sdk.speech import outcome

    desk = Desk(MemoryStore())
    _, pause = desk.approved()
    receipt = desk.resume(pause)
    record = desk.store.action(receipt.action_id)
    for checked in (None, False):
        assert outcome(replace(record, receipt=replace(receipt, verified=checked))) is When.UNKNOWN


def test_a_hidden_personal_slot_fits_only_a_cleared_channel() -> None:
    with pytest.raises(ConfigurationError, match="raise the channel class"):
        office(replace(COUNT, text="Address: {email}", slots={"email": r"[a-z]+@[a-z.]+"}))


def test_a_resource_is_not_a_slot_for_free_text() -> None:
    def by_name(cap: Capability) -> Capability:
        if cap.id != "read_member":
            return cap
        name = ArgumentSpec(
            "name", ArgumentType.STRING, "Search by name", pattern=".*",
            text=Text.SEARCH_WORDS, max_length=100,
        )
        return replace(
            cap, arguments=(*cap.arguments, name), destinations=INSIDE,
            bindings=replace(cap.bindings, resource="name"),
        )

    with pytest.raises(ConfigurationError, match="name is prose: bind a typed identifier"):
        office(replace(COUNT, text="Member {resource}", slots={}), change=by_name)


@pytest.mark.parametrize("explicit", [True, False])
def test_approval_shows_the_words(store: Any, explicit: bool) -> None:
    sent = []

    def deliver(intent: Any, grant: Any, text: str) -> CapabilityResult:
        sent.append(text)
        return CapabilityResult(external_ref="sent")

    words = replace(PAID, approval=AUTHORITY if explicit else None, deliver=deliver)
    desk = office(words, review=not explicit, store=store)
    _, refund = desk.approved(arguments=dict(REFUND, amount="17.50"))
    desk.resume(refund)
    run = desk.run(capabilities=frozenset({"say.paid"}))
    with pytest.raises(ApprovalRequired) as pause:
        run.say("paid", action=refund.action_id)
    item = desk.platform.approvals.look(pause.value.approval_id, reader=LEAD, reason="review")
    assert item.requirement == AUTHORITY
    assert item.packet.preview == {"text": "Refunded 17.5 EUR."}
    assert not sent
    desk.vote(pause.value.approval_id)
    said = run.say("paid", action=refund.action_id)
    assert sent == [said.text] == [item.packet.preview["text"]]


def test_signed_subject(store: Any) -> None:
    desk = office(FIXED, PAID, quote=True, notes=True, store=store)
    page = Chunk("a", "Terms.", "guide", "1", "desk", DataClass.PUBLIC,
                 NOW, tenant=CLERK.tenant, reviewed_until=NOW.date())
    desk.platform.retrieval.ingest(page)
    run = desk.run(capabilities=frozenset({"say.hours", "say.quote", "memory.keep"}))
    for said in (run.say("hours"), run.quote(page.citation())):
        assert store.action(said.action_id).intent.subject == READ["member_id"]
    with pytest.raises(ApprovalRequired) as pause:
        run.remember("time", "morning", scope=MemoryScope.USER_PREFERENCE)
    assert store.action(pause.value.action_id).intent.subject == READ["member_id"]
    nobody = desk.run(capabilities=frozenset({"say.paid"}), subject=NOBODY)
    with pytest.raises(PolicyDenied, match="begin with subject=") as refused:
        nobody.say("paid", action=pause.value.action_id)
    assert refused.value.reason_code == "subject_missing"


def test_refused_refund(store: Any) -> None:
    desk = office(PAID, store=store)
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, outcome=DecisionOutcome.DENIED)
    assert desk.refused(lambda: desk.resume(pause)) == "approval_denied"
    run = desk.run(capabilities=frozenset({"say.paid"}))
    assert desk.refused(lambda: run.say("paid", action=pause.action_id)) == "wrong_outcome"


def test_wrong_refund(store: Any) -> None:
    desk = office(PAID, store=store, fee=True)
    _, pause = desk.approved()
    desk.resume(pause)
    caps = frozenset({"say.paid"})
    run = desk.run(capabilities=caps, subject="M-2002")
    assert desk.refused(lambda: run.say("paid", action=pause.action_id)) == "action_of_another"
    run = desk.run(capabilities=frozenset({"refund_fee"}))
    _, fee = desk.approved("refund_fee", REFUND, run=run, key="fee")
    assert desk.resume(fee).verified
    speaker = desk.run(capabilities=caps)
    assert desk.refused(lambda: speaker.say("paid", action=fee.action_id)) == "no_such_action"


@pytest.mark.parametrize("value", ["{amount}", "2\n3", "2\x003", "a" * 81, "https://desk.example/"])
def test_slot_content(store: Any, value: str) -> None:
    def change(cap: Any) -> Any:
        if cap.id != "read_member":
            return cap
        return replace(cap, handler=lambda i, g: CapabilityResult(
            {"tools_out": value}, subject=i.subject, tenant=i.tenant,
        ))

    words = replace(COUNT, slots={"tools_out": r"[0-9{}\n\x00]+|[a-z:/.{}]+"})
    desk = office(words, change=change, store=store)
    run = desk.run(capabilities=READ_AND_COUNT)
    action = run.act("read_member", READ)
    assert desk.refused(lambda: run.say("count", action=action.action_id)) == "value_wrong_form"


def test_delivery_crash(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    class Crash(BaseException):
        pass

    class Post:
        def __init__(self) -> None:
            self.sent: dict[str, str] = {}

        def __call__(self, intent: Any, grant: Any, text: str) -> CapabilityResult:
            self.sent[grant.idempotency_key] = text
            return CapabilityResult(external_ref="sent")

        def reconcile(self, intent: Any, key: str | None) -> bool:
            return key in self.sent

    post = Post()
    desk = office(replace(FIXED, deliver=post), store=store)
    run = desk.run(capabilities=frozenset({"say.hours"}), subject=NOBODY)
    begin = store.begin_action

    def crash(*args: Any, **kwargs: Any) -> None:
        begin(*args, **kwargs)
        raise Crash

    with monkeypatch.context() as fault:
        fault.setattr(store, "begin_action", crash)
        with pytest.raises(Crash):
            run.say("hours")
    assert not post.sent
    (record,) = desk.guard.recover()
    assert record.status is ActionStatus.UNKNOWN and not post.sent
    with pytest.raises(OutcomeUnknown):
        run.say("hours")
    with pytest.raises(NotExecuted):
        desk.guard.reconcile(record.intent.action_id)
    assert desk.status(record.intent.action_id) is ActionStatus.NOT_EXECUTED
    assert run.say("hours").text == FIXED.text
    assert list(post.sent.values()) == [FIXED.text]


@pytest.mark.parametrize("quote", [False, True])
def test_new_message(store: Any, quote: bool) -> None:
    sent = []

    def deliver(intent: Any, grant: Any, text: str) -> CapabilityResult:
        sent.append(intent.subject)
        return CapabilityResult(external_ref="sent")

    desk = office(replace(FIXED, deliver=deliver), quote=True, store=store)
    page = Chunk("a", "Terms.", "guide", "1", "desk", DataClass.PUBLIC,
                 NOW, tenant=CLERK.tenant, reviewed_until=NOW.date())
    desk.platform.retrieval.ingest(page)
    subjects = ["M-1001", "M-2002", "M-1001"]
    caps = frozenset({"say.quote" if quote else "say.hours"})
    for subject in subjects:
        run = desk.run(capabilities=caps, subject=subject)
        say = run.quote if quote else run.say
        source = page.citation() if quote else "hours"
        said = say(source)
        assert say(source) == said
        assert store.action(said.action_id).intent.run_id == run.run_id
    assert len(store.actions()) == 3
    if not quote:
        assert sent == subjects


def test_same_action(store: Any) -> None:
    sent = []

    def deliver(intent: Any, grant: Any, text: str) -> CapabilityResult:
        sent.append(text)
        return CapabilityResult(external_ref="sent")

    desk = office(replace(PAID, deliver=deliver), store=store)
    _, pause = desk.approved()
    desk.resume(pause)
    caps = frozenset({"say.paid"})
    run = desk.run(capabilities=caps)
    said = run.say("paid", action=pause.action_id)
    assert run.say("paid", action=pause.action_id) == said
    assert desk.run(capabilities=caps).say("paid", action=pause.action_id) == said
    assert sent == ["Refunded 40 EUR."]


def test_keep_after_forget(store: Any) -> None:
    desk = office(store=store, notes=True)
    run = desk.run(capabilities=frozenset({"memory.keep", "memory.forget"}))
    reviewer = replace(LEAD, roles=frozenset({"platform-approver"}))
    scope = MemoryScope.USER_PREFERENCE

    def keep() -> Any:
        return run.remember("time", "morning", scope=scope)

    def approve(call: Any) -> Any:
        with pytest.raises(ApprovalRequired) as review:
            call()
        desk.vote(review.value.approval_id, who=reviewer)
        return call()

    first = approve(keep)
    assert keep() == first
    args = {"scope": scope.value, "owner": run.principal.id, "key": "time"}
    gone = approve(lambda: run.act("memory.forget", args, key="remove"))
    assert store.action(gone.action_id).intent.subject == READ["member_id"]
    assert run.recall("time", scope=scope) is None
    second = approve(keep)
    assert second.action_id != first.action_id
    assert run.recall("time", scope=scope) == second
    assert keep() == second
    assert len(store.actions()) == 3


class TicketDesk:
    def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> ModelReply:
        return ModelReply("You can claim a refund after your flight.", 5, 10, served_by=model_id)


def airline(*, allow_reply: bool = False) -> AgentRun:
    spec = small_app()
    names = {"say.hours"}
    caps = []
    if allow_reply:
        names.add("reply")
        caps.append(Capability(
            id="reply", version="1", owner="desk", summary="Reply to passenger",
            domain="orders", touches=Touches.MESSAGE, irreversible=True, approval=AUTHORITY,
            arguments=(
                ArgumentSpec("message", ArgumentType.STRING, "Reply", text=Text.FOR_A_PERSON,
                             max_length=500, links=frozenset({"desk.example"})),
                ArgumentSpec("channel", ArgumentType.ENUM, "Channel", choices=("portal",)),
            ),
            bindings=ArgumentBindings(destination="channel"), destinations={"portal"},
            handler=lambda i, g: CapabilityResult(external_ref="sent"),
            verifier=lambda i, r: r.external_ref == "sent",
        ))
    allow = Rule("passengers", RuleEffect.ALLOW, capabilities=frozenset(names))
    pack = replace(spec.domain_packs[0], rules=(allow,))
    spec = replace(spec, name="airline", domain_packs=(pack,), capabilities=tuple(caps),
                   tenants=frozenset({CLERK.tenant}), statements=(replace(FIXED, domain="orders"),))
    platform = Platform.build(spec, clock=lambda: NOW)
    return platform.begin(principal=CLERK, workload=WORKLOAD, purpose="customer_service",
                          subject=NOBODY, capabilities=frozenset(names))


def test_no_refund_rule() -> None:
    run = airline()
    reply = run.complete(run.platform.models.judge_model_id, TicketDesk(), [])
    with pytest.raises(CapabilityNotRegistered, match=r"say\.refund.*not registered"):
        run.say("refund")
    with pytest.raises(PolicyDenied) as denied:
        run.act("say.hours", {"channel": "reply", "text": reply.text}, key="claim")
    assert denied.value.reason_code == "invalid_request"
    assert not any(action.receipt for action in run.platform.store.actions(tenant=run.tenant))


def test_free_text_waits() -> None:
    run = airline(allow_reply=True)
    reply = run.complete(run.platform.models.judge_model_id, TicketDesk(), [])
    with pytest.raises(ApprovalRequired) as pause:
        run.act("reply", {"channel": "portal", "message": reply.text}, key="claim")
    item = run.platform.approvals.look(pause.value.approval_id, reader=LEAD, reason="review")
    assert item.packet.arguments["message"] == reply.text
    assert item.requirement == AUTHORITY
    assert run.report().lines[-1].outcome is When.WAITING


def test_print_is_reported(capsys: pytest.CaptureFixture[str]) -> None:
    run = airline()
    reply = run.complete(run.platform.models.judge_model_id, TicketDesk(), [])
    print(reply.text)
    assert capsys.readouterr().out.strip() == reply.text
    source = Path(__file__)
    line = source.read_text().splitlines().index("    print(reply.text)") + 1
    assert any(f.rule == "CWL122" and f.line == line for f in lint_paths([source]).findings)


def test_message_hosts() -> None:
    run = airline(allow_reply=True)
    args = {"channel": "portal", "message": "See https://desk.example/x?name=secret"}
    with pytest.raises(ApprovalRequired) as pause:
        run.act("reply", args, key="claim")
    item = run.platform.approvals.look(pause.value.approval_id, reader=LEAD, reason="review")
    assert item.packet.links == ("desk.example",)


def test_an_unbound_read_does_not_inherit_the_run_subject(store: Any) -> None:
    def unbound(cap: Capability) -> Capability:
        if cap.id != "read_member":
            return cap
        return replace(
            cap, arguments=(), bindings=ArgumentBindings(), outputs=(),
            handler=lambda i, g: CapabilityResult(tenant=CLERK.tenant),
        )

    desk = Desk(store, change=unbound)
    run = desk.run(subject=READ["member_id"], capabilities=frozenset({"read_member"}))
    read = run.act("read_member", {})
    assert store.action(read.action_id).intent.subject is None


def test_private_name(store: Any) -> None:
    name = replace(COUNT, text="Hello {name}.", slots={"name": r"[A-Z][a-z]+ [A-Z][a-z]+"},
                   channels={"reply": DataClass.RESTRICTED})
    desk = office(name, store=store)
    read = desk.run().act("read_member", READ)
    for _ in range(2):
        run = desk.run(capabilities=frozenset({"say.count"}))
        said = run.say("count", action=read.action_id)
        assert said.text == "Hello Wilhelmina Ostrander."
        assert "Wilhelmina" not in said.for_agent and "Ostrander" not in said.for_agent


def test_lost_memory_answer(store: Any) -> None:
    desk = office(store=store, notes=True)
    caps = frozenset({"memory.keep"})
    run = desk.run(capabilities=caps)
    scope = MemoryScope.USER_PREFERENCE
    with pytest.raises(ApprovalRequired) as review:
        run.remember("time", "morning", scope=scope)
    desk.vote(review.value.approval_id, who=replace(LEAD, roles=frozenset({"platform-approver"})))
    desk.resume(review.value)  # The caller never got this answer.
    again = desk.run(capabilities=caps)
    kept = again.remember("time", "morning", scope=scope)
    assert kept.action_id == review.value.action_id and len(store.actions()) == 1


@pytest.mark.parametrize("fixed", [True, False])
@pytest.mark.parametrize("timeout", [True, False])
def test_confirmed_delivery(store: Any, fixed: bool, timeout: bool) -> None:
    sent = []

    class Post:
        def __call__(self, intent: Any, grant: Any, text: str) -> CapabilityResult:
            sent.append((intent.action_id, text))
            if timeout:
                raise TimeoutError
            return CapabilityResult(external_ref="sent")

        def reconcile(self, intent: Any, key: str | None) -> bool:
            return intent.action_id == sent[0][0]

    words = FIXED if fixed else replace(
        COUNT, text="Hello {name}.", slots={"name": r"[A-Z][a-z]+ [A-Z][a-z]+"},
        channels={"reply": DataClass.RESTRICTED},
    )
    desk = office(replace(words, deliver=Post()), store=store)
    caps = frozenset({"say.hours"}) if fixed else READ_AND_COUNT
    run = desk.run(capabilities=caps)
    action = None if fixed else run.act("read_member", READ).action_id
    if timeout:
        with pytest.raises(OutcomeUnknown) as lost:
            run.say(words.id, action=action)
        # The delivery verifier requires a reference. The lookup supplies none.
        with pytest.raises(OutcomeUnknown, match="landed"):
            desk.guard.reconcile(lost.value.action_id)
        with pytest.raises(OutcomeUnknown):
            run.say(words.id, action=action)
        assert len(sent) == 1 and store.action(lost.value.action_id).receipt.verified is False
        return
    first = run.say(words.id, action=action)
    receipt = desk.guard.reconcile(first.action_id)
    assert receipt.verified and "Wilhelmina" not in str(receipt.output)
    said = run.say(words.id, action=action)
    assert sent == [(said.action_id, said.text)]
    assert said.text == (FIXED.text if fixed else "Hello Wilhelmina Ostrander.")
    assert "Wilhelmina" not in said.for_agent
    assert run.say(words.id, action=action) == said
    if not fixed:
        other = desk.run(capabilities=caps)
        again = other.say(words.id, action=action)
        assert again.text == said.text and "Wilhelmina" not in again.for_agent
        assert len(sent) == 1


@pytest.mark.parametrize("source", [
    "Staff guide to returns and exchanges of mail orders and goods bought in store",
    "manual/returns", "édition", "staff guide", " guide ", "[email:aaaaaaaaaaaa]",
])
def test_issued_citation(store: Any, source: str) -> None:
    desk = office(quote=True, store=store)
    run = desk.run(capabilities=frozenset({"say.quote"}), subject=NOBODY)
    page = Chunk("page 1", "Returns accepted.", source, "1", "desk", DataClass.PUBLIC,
                 NOW, tenant=CLERK.tenant, reviewed_until=NOW.date())
    desk.platform.retrieval.ingest(page)
    citation, = run.retrieve("returns").citations
    assert run.quote(citation).text == page.text
    for changed in (citation + " ", "other/" + citation):
        assert desk.refused(lambda changed=changed: run.quote(changed)) == "no_such_source"


def test_slot_flags() -> None:
    with pytest.raises(ConfigurationError, match=r"count.tools_out: .*: .*ASCII"):
        office(replace(COUNT, slots={"tools_out": r"(?u)\d+"}))


@pytest.mark.parametrize("field", ["id", "version", "owner", "summary", "domain", "text"])
def test_required_words(field: str) -> None:
    values: Any = {name: getattr(FIXED, name) for name in
                   ("id", "version", "owner", "summary", "domain", "text") if name != field}
    with pytest.raises(ConfigurationError, match=f"Statement: missing {field}: write {field}="):
        Statement(**values)


def test_refusal_words(store: Any) -> None:
    words = replace(PAID, when=When.NOT_DONE, text="No refund for {resource}.")
    desk = office(words, store=store)
    _, pause = desk.waiting()
    desk.vote(pause.approval_id, outcome=DecisionOutcome.DENIED)
    assert desk.refused(lambda: desk.resume(pause)) == "approval_denied"
    run = desk.run(capabilities=frozenset({"say.paid"}))
    assert run.say("paid", action=pause.action_id).text == "No refund for M-1001."


def test_partial_counts(store: Any) -> None:
    from guard_kit import fields_only, raising
    from test_guard_items import ASK, Loans

    loans = Loans()
    loans.after = lambda: setattr(loans, "before", raising(NotExecuted()))
    words = replace(FIXED, about="lend_tool", when=When.PART_DONE,
                    text="Lent {items_done} of {items}.")
    desk = office(words, store=store, library=loans, change=fields_only("lend_tool", loans.batch))
    run = desk.run(capabilities=frozenset({"lend_tool", "say.hours"}))
    receipt = run.act("lend_tool", ASK, key="tools")
    assert run.say("hours", action=receipt.action_id).text == "Lent 1 of 3."


def test_five_minutes(store: Any) -> None:
    desk = office(COUNT, store=store)
    run = desk.run(capabilities=READ_AND_COUNT)
    read = run.act("read_member", READ)
    desk.wait(minutes=5)
    assert run.say("count", action=read.action_id).text == "Tools out: 2."


def test_channel_key(store: Any) -> None:
    desk = office(replace(COUNT, channels={"reply", "letter"}), store=store)
    run = desk.run(capabilities=READ_AND_COUNT)
    read = run.act("read_member", READ)
    first = run.say("count", action=read.action_id)
    second = run.say("count", action=read.action_id, channel="letter")
    assert first.action_id != second.action_id
    assert second == run.say("count", action=read.action_id, channel="letter")


@pytest.mark.parametrize("timeout", [True, False])
def test_delivery_build(store: Any, timeout: bool) -> None:
    class Post:
        def __call__(self, intent: Any, grant: Any, text: str) -> CapabilityResult:
            if timeout:
                raise TimeoutError
            return CapabilityResult(external_ref="sent")

        def reconcile(self, intent: Any, key: str | None) -> bool:
            return True

    post = Post()
    desk = office(replace(FIXED, deliver=post), store=store)
    caps = frozenset({"say.hours"})
    run = desk.run(capabilities=caps)
    if timeout:
        with pytest.raises(OutcomeUnknown) as lost:
            run.say("hours")
        with pytest.raises(OutcomeUnknown, match="landed"):
            desk.guard.reconcile(lost.value.action_id)
    else:
        run.say("hours")
    changed = office(replace(FIXED, deliver=post, text="Open Tuesday."), store=store)
    again = changed.run(capabilities=caps, run_id=run.run_id)
    if timeout:
        with pytest.raises(OutcomeUnknown):
            again.say("hours")
    else:
        recorded = again.say("hours")
        assert recorded.action_id == store.actions()[0].intent.action_id
        assert recorded.text == recorded.for_agent == "[withheld]"
    assert len(store.actions()) == 1


def by_order(cap: Capability) -> Capability:
    if cap.id != PAID.about:
        return cap
    order = ArgumentSpec("order", ArgumentType.STRING, "Order", pattern=r"O-\d+")
    return replace(cap, arguments=(*cap.arguments, order),
                   bindings=replace(cap.bindings, resource="order"),
                   labels=frozenset({"personal"}))


def refund(desk: Desk, run: AgentRun, order: str) -> str:
    args = dict(REFUND, order=order)
    desk.approved(run=run, arguments=args, key=order)
    return run.act("refund_deposit", args, key=order).action_id


@pytest.mark.parametrize("child", [False, True])
@pytest.mark.parametrize("bounds", [
    Constraints(resources=frozenset({"O-1"})),
    Constraints(data_classes=frozenset({"restricted", "public"})),
])
def test_scoped_refund(store: Any, bounds: Constraints, child: bool) -> None:
    desk = office(PAID, change=by_order, store=store)
    if child:
        parent = desk.run(capabilities=REFUND_AND_SAY | {"read_member"}, constraints=Constraints(
            resources=frozenset({"O-1", "O-2"}) if bounds.resources else None,
            data_classes=frozenset(DataClass) if bounds.data_classes else None,
        ))
        run = parent.spawn(capabilities=REFUND_AND_SAY, constraints=bounds)
    else:
        run = desk.run(capabilities=REFUND_AND_SAY, constraints=bounds)
    action = refund(desk, run, "O-1")
    said = run.say("paid", action=action)
    assert said.text == "Refunded 40 EUR."
    assert store.action(said.action_id).intent.resource == "O-1"


def test_other_order(store: Any) -> None:
    desk = office(PAID, change=by_order, store=store)
    parent = desk.run(capabilities=REFUND_AND_SAY, constraints=Constraints(
        resources=frozenset({"O-1", "O-2"}),
    ))
    other = refund(desk, parent, "O-2")
    run = parent.spawn(capabilities=frozenset({"say.paid"}), constraints=Constraints(
        resources=frozenset({"O-1"}),
    ))
    assert desk.refused(lambda: run.say("paid", action=other)) == "resource_out_of_scope"
    args = dict(READ, channel="reply", action=other, resource="O-1")
    assert desk.refused(lambda: run.act("say.paid", args, key="fake")) == "validation_failed"
    parent.say("paid", action=other)
    with pytest.raises(PolicyDenied):
        run.say("paid", action=other)


def test_order_after_approval(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from guard_kit import ToolLibrary

    asked = []
    sent = []
    fetch = ToolLibrary.fetch

    def check(library: ToolLibrary, request: Any) -> Any:
        if request.capability == "say.paid":
            asked.append(request.resource)
        return fetch(library, request)

    def deliver(intent: Any, grant: Any, text: str) -> CapabilityResult:
        sent.append((intent.resource, grant.resource))
        return CapabilityResult(external_ref="sent")

    monkeypatch.setattr(ToolLibrary, "fetch", check)
    rule = replace(RULES[2], id="check-order", capabilities=frozenset({"say.paid"}))
    desk = office(replace(PAID, deliver=deliver), review=True, require=(rule,),
                  change=by_order, store=store)
    run = desk.run(capabilities=REFUND_AND_SAY,
                   constraints=Constraints(resources=frozenset({"O-1"})))
    action = refund(desk, run, "O-1")
    with pytest.raises(ApprovalRequired) as pause:
        run.say("paid", action=action)
    packet = store.approval(pause.value.approval_id)[0].packet
    assert packet.resource == "O-1" and asked == ["O-1"] and not sent
    desk.vote(pause.value.approval_id)
    run.say("paid", action=action)
    assert asked == ["O-1", "O-1"] and sent == [("O-1", "O-1")]


def test_fixed_scope(store: Any) -> None:
    desk = office(FIXED, store=store)
    run = desk.run(capabilities=frozenset({"say.hours"}), constraints=Constraints(
        resources=frozenset(), data_classes=frozenset(),
    ))
    assert run.say("hours").text == FIXED.text


def test_quote_scope(store: Any) -> None:
    desk = office(quote=True, store=store)
    page = Chunk("a", "Terms.", "guide", "1", "desk", DataClass.PUBLIC,
                 NOW, tenant=CLERK.tenant, reviewed_until=NOW.date())
    desk.platform.retrieval.ingest(page)
    caps = frozenset({"say.quote"})
    run = desk.run(capabilities=caps, constraints=Constraints(
        resources=frozenset(), data_classes=frozenset({"public"}),
    ))
    assert run.quote(page.citation()).text == page.text
    child = run.spawn(capabilities=caps, constraints=Constraints(data_classes=frozenset()))
    reason = desk.refused(lambda: child.quote(page.citation(), key="new"))
    assert reason == "data_class_out_of_scope"


def test_slot_scope(store: Any) -> None:
    private = replace(COUNT, text="Address: {email}.", slots={"email": r"[a-z]+@[a-z.]+"},
                      channels={"reply": DataClass.RESTRICTED})
    desk = office(private, store=store)
    action = desk.run().act("read_member", READ).action_id
    caps = frozenset({"say.count"})
    run = desk.run(capabilities=caps, constraints=Constraints(data_classes=frozenset({"public"})))
    assert desk.refused(lambda: run.say("count", action=action)) == "data_class_out_of_scope"
    run = desk.run(capabilities=caps, constraints=Constraints(resources=frozenset({"O-1"})))
    assert desk.refused(lambda: run.say("count", action=action)) == "resource_missing"
    run = desk.run(capabilities=caps, constraints=Constraints(
        data_classes=frozenset({"restricted"}),
    ))
    assert run.say("count", action=action).text == "Address: wil@example.org."


@pytest.mark.parametrize(("bounds", "reason"), [
    (Constraints(max_amount=Decimal(10)), "amount_above_bound"),
    (Constraints(currencies=frozenset({"USD"})), "currency_not_permitted"),
    (Constraints(destinations=frozenset({"letter"})), "destination_not_allowlisted"),
    (Constraints(max_risk_tier=RiskTier.R1_INTERNAL_READ), "risk_tier_above_delegation"),
    (Constraints(data_classes=frozenset()), "data_class_out_of_scope"),
])
def test_other_bounds(store: Any, bounds: Constraints, reason: str) -> None:
    desk = office(PAID, change=by_order, store=store)
    action = refund(desk, desk.run(), "O-1")
    run = desk.run(capabilities=frozenset({"say.paid"}), constraints=bounds)
    assert desk.refused(lambda: run.say("paid", action=action)) == reason


def test_daily_reminder(store: Any) -> None:
    daily = Limit(LimitScope.RESOURCE, timedelta(days=1), max_count=1)
    desk = office(replace(PAID, limits=(daily,)), change=by_order, store=store)
    run = desk.run(capabilities=REFUND_AND_SAY)
    first = refund(desk, run, "O-1")
    second = refund(desk, run, "O-2")
    assert run.say("paid", action=first).text == run.say("paid", action=second).text
    # A second refund for the same order shares the reminder limit.
    _, more = desk.approved(arguments=dict(REFUND, order="O-1", amount="10"), key="more")
    desk.resume(more)
    again = desk.run(capabilities=frozenset({"say.paid"}))
    assert desk.refused(lambda: again.say("paid", action=more.action_id)) == "limit_reached"
    desk.wait(days=1)
    tomorrow = desk.run(capabilities=frozenset({"say.paid"}))
    assert tomorrow.say("paid", action=more.action_id).text == "Refunded 10 EUR."


@pytest.mark.parametrize("words", [FIXED, COUNT])
def test_limit_needs_a_resource(words: Statement) -> None:
    daily = Limit(LimitScope.RESOURCE, timedelta(days=1), max_count=1)
    with pytest.raises(ConfigurationError, match="name a capability that binds a resource"):
        office(replace(words, limits=(daily,)))


def test_slot_with_fixed_opening() -> None:
    with pytest.raises(ConfigurationError, match="accepts a sentence: give"):
        office(replace(COUNT, slots={"tools_out": r"Dear [a-zA-Z ,]{1,380}"}))


def test_another_tenants_page_is_absent() -> None:
    desk = office(quote=True)
    run = desk.run(capabilities=frozenset({"say.quote"}), subject=NOBODY)
    page = Chunk("a", "File here.", "guide", "1", "desk", DataClass.PUBLIC,
                 NOW, tenant="elsewhere", reviewed_until=NOW.date())
    desk.platform.retrieval.ingest(page)
    replies = []
    for citation in (page.citation(), "absent@1#a"):
        with pytest.raises(PolicyDenied) as denied:
            run.quote(citation)
        replies.append((str(denied.value), denied.value.reason_code))
        assert desk.why(denied.value.action_id) == "no_such_source"
    assert replies[0] == replies[1]


def test_done_ends_at_the_declared_undo(store: Any) -> None:
    words = replace(FIXED, id="lent", about="lend_tool", text="You have {resource}.")
    desk = office(words, store=store)
    run = desk.run(capabilities=frozenset({"lend_tool", "say.lent"}))
    loan = run.act("lend_tool", LEND, key="one")
    cancel = dict(READ, tool_id=LEND["tool_id"])
    desk.run().act("take_back", dict(cancel, tool_id="T-001"), key="other")
    assert run.say("lent", action=loan.action_id).text == "You have T-042."
    desk.run().act("take_back", cancel, key="two")
    assert desk.refused(lambda: run.say("lent", action=loan.action_id)) == "wrong_outcome"
    assert desk.refused(lambda: run.say("lent", action=loan.action_id, key="again")) == (
        "wrong_outcome"
    )
    assert not run.report().all_done and "Done, later undone" in run.report().text()
    assert store.action(loan.action_id).receipt == loan
    newer = run.act("lend_tool", LEND, key="three")
    assert run.say("lent", action=newer.action_id).text == "You have T-042."


def one_for_each_member(cap: Capability) -> Capability:
    """A write whose record is the person: nothing else is bound."""
    if cap.id not in {"lend_tool", "take_back"}:
        return cap
    return replace(cap, bindings=replace(cap.bindings, resource=None), limits=(),
                   handler=lambda intent, grant: CapabilityResult(),
                   verifier=lambda intent, result: True)


def test_a_pair_that_binds_only_the_person_is_matched_by_the_person(store: Any) -> None:
    words = replace(FIXED, id="lent", about="lend_tool", text="Your request is on file.")
    desk = office(words, change=one_for_each_member, store=store)
    run = desk.run(capabilities=frozenset({"lend_tool", "say.lent"}))
    first = run.act("lend_tool", LEND, key="one")
    assert run.say("lent", action=first.action_id).text == "Your request is on file."
    desk.run().act("take_back", dict(READ, tool_id=LEND["tool_id"]), key="two")
    again = desk.run(capabilities=frozenset({"say.lent"}))
    assert desk.refused(lambda: again.say("lent", action=first.action_id)) == "wrong_outcome"
    assert "Done, later undone" in run.report().text()


def test_an_undo_that_forgets_the_record_does_not_register() -> None:
    def forget(cap: Capability) -> Capability:
        return one_for_each_member(cap) if cap.id == "take_back" else cap

    with pytest.raises(ConfigurationError, match="'take_back' names no record"):
        office(FIXED, change=forget)


def test_a_confirmation_does_not_spend_again(store: Any) -> None:
    from causeway.contracts.limits import LimitCheck

    desk = office(PAID, store=store)
    run, pause = desk.approved(arguments=dict(REFUND, amount="12.50"),
                               run=desk.run(capabilities=REFUND_AND_SAY))
    desk.resume(pause)
    bounds = Constraints(max_amount=Decimal("12.50"), currencies=frozenset({"EUR"}))
    reply = desk.run(capabilities=REFUND_AND_SAY, constraints=bounds)
    said = reply.say("paid", action=pause.action_id)
    assert store.action(said.action_id).intent.amount == Decimal("12.50")
    limit = Limit(LimitScope.RESOURCE, timedelta(days=30), max_amount=Decimal(20))
    check = LimitCheck(limit, run.tenant, None, READ["member_id"], Decimal(1), "EUR")
    assert store.spend([check], now=NOW)[check.key] == (Decimal("12.50"), 1)


def test_an_undo_just_before_start_stops_the_statement(store: Any) -> None:
    words = replace(FIXED, id="lent", about="lend_tool", text="You have {resource}.")
    desk = office(words, store=store)
    run = desk.run(capabilities=frozenset({"lend_tool", "say.lent"}))
    loan = run.act("lend_tool", LEND, key="one")
    begin = store.begin_action

    def undo(action_id: str, **asked: Any) -> Any:
        store.begin_action = begin
        desk.run().act("take_back", dict(READ, tool_id=LEND["tool_id"]), key="two")
        return begin(action_id, **asked)

    store.begin_action = undo
    with pytest.raises(PolicyDenied) as refused:
        run.say("lent", action=loan.action_id)
    assert desk.why(refused.value.action_id) == "wrong_outcome"
    assert store.action(refused.value.action_id).status is ActionStatus.DENIED


def test_scheduling_reply() -> None:
    from causeway.templates.healthcare.app import build

    spec = build()
    rule = replace(spec.domain_packs[0].rules[-1], purposes=frozenset({"operations.scheduling"}))
    pack = replace(spec.domain_packs[0], rules=(*spec.domain_packs[0].rules[:-1], rule))
    words = replace(spec.statements[0], text="Next visit on {next_appointment}.",
                    about="visit.read", slots={"next_appointment": r"\d{4}-\d{2}-\d{2}"},
                    deliver=None)
    read, message = spec.capabilities
    read = replace(read, outputs=(replace(read.outputs[1], name="next_appointment"),))
    with pytest.raises(ConfigurationError, match=r"say.reminder.*permit 'text'"):
        Platform.build(replace(spec, domain_packs=(pack,), capabilities=(read, message),
                               statements=(words,)))


@pytest.mark.parametrize("broker", [False, True])
def test_portal_outcome(monkeypatch: pytest.MonkeyPatch, broker: bool) -> None:
    sent = []

    def deliver(intent: Any, grant: Any, text: str) -> CapabilityResult:
        sent.append(text)
        return CapabilityResult(external_ref="portal-71")

    rule = Rule("limited", RuleEffect.REQUIRE, capabilities=frozenset({"say.hours"}),
                principal_roles=frozenset({"limited"}), permitted_fields=frozenset())
    desk = office(replace(FIXED, deliver=deliver), require=(rule,))
    if broker:
        mint = desk.guard._credentials.mint
        monkeypatch.setattr(desk.guard._credentials, "mint",
                            lambda **kw: replace(mint(**kw), fields=frozenset()))
    who = CLERK if broker else replace(CLERK, roles=CLERK.roles | {"limited"})
    run = desk.run(who, capabilities=frozenset({"say.hours"}))
    reason = desk.refused(lambda: run.say("hours"))
    assert not sent and reason == "statement_text_refused"
    assert run.report().lines[-1].outcome is When.NOT_DONE


def test_bounded_confirmation() -> None:
    desk = office(PAID)
    bounds = Constraints(currencies=frozenset({"EUR"}), max_amount=Decimal("40"))
    run = desk.run(capabilities=REFUND_AND_SAY, constraints=bounds)
    desk.approved(run=run, key="k")
    receipt = run.act("refund_deposit", REFUND, key="k")
    assert run.say("paid", action=receipt.action_id).text == "Refunded 40 EUR."


@pytest.mark.parametrize("field", ["resource", "amount", "currency", "items", "items_done"])
def test_visit_reference(field: str) -> None:
    with pytest.raises(ConfigurationError, match=f"{field}.*bind"):
        office(replace(COUNT, text="{" + field + "}", slots={}))


@pytest.mark.parametrize("when", [When.WAITING, When.UNKNOWN, When.NOT_DONE])
def test_unknown_slots(when: When) -> None:
    from guard_kit import fields_only
    from test_guard_items import Loans

    with pytest.raises(ConfigurationError, match=r"tools_out.*When.DONE"):
        office(replace(COUNT, when=when))
    loans = Loans()
    words = replace(FIXED, about="lend_tool", text="{items_done}", when=when)
    with pytest.raises(ConfigurationError, match=r"items_done.*When.DONE"):
        office(words, library=loans, change=fields_only("lend_tool", loans.batch))


def test_queued_count() -> None:
    from guard_kit import fields_only
    from test_guard_items import ASK, Loans

    loans = Loans()
    words = replace(FIXED, about="lend_tool", when=When.WAITING, text="{items} awaiting approval.")
    desk = office(words, library=loans, change=fields_only("lend_tool", loans.unchecked))
    _, pause = desk.waiting("lend_tool", ASK)
    run = desk.run(capabilities=frozenset({"say.hours"}))
    assert run.say("hours", action=pause.action_id).text == "3 awaiting approval."


def test_while_waiting() -> None:
    from causeway.errors import ContractViolation

    words = replace(PAID, when=When.WAITING, text="{amount} {currency} awaits approval.")
    sent = []
    post = replace(FIXED, deliver=lambda *args: sent.append(args))
    desk = office(words, post)
    run = desk.run(capabilities=EVERYTHING | {"say.paid", "say.hours"})
    _, pause = desk.waiting(run=run, key="k")
    assert run.say("paid", action=pause.action_id).text == "40 EUR awaits approval."
    assert run.act("read_member", READ).output["tools_out"] == 2
    with pytest.raises(ContractViolation, match="finish the pending action"):
        run.act("lend_tool", LEND, key="another")
    with pytest.raises(ContractViolation, match="finish the pending action"):
        run.say("hours")
    assert not sent and run.pending["action_id"] == pause.action_id
    desk.vote(pause.approval_id)
    assert run.act("refund_deposit", REFUND, key="k").verified


def test_review_text() -> None:
    from causeway.templates.healthcare.app import build

    platform = Platform.build(build())
    sample = platform.spec.samples[1]
    run = platform.begin(principal=sample.principal, workload=WORKLOAD, purpose=sample.purpose,
                         subject="PT-1001", capabilities=frozenset({sample.capability}))
    body = "می\u200cروم clinic.example"
    with pytest.raises(ApprovalRequired) as pause:
        run.act(sample.capability, dict(sample.arguments, body=body), key="message")
    packet = platform.store.approval(pause.value.approval_id)[0].packet
    assert packet.arguments["body"] == body
    assert "possible link: clinic.example" in packet.links
    assert "U+200C" in str(packet.facts)


def test_wait_is_local_to_the_handle() -> None:
    desk = office(FIXED)
    run, _ = desk.waiting()
    other = desk.run(run_id=run.run_id)
    assert other.act("lend_tool", LEND, key="new").verified
    assert run.pending is not None and len(desk.queue()) == 1


def test_hidden_review_material() -> None:
    desk = Desk(MemoryStore())
    assert desk.refused(lambda: desk.run().act(
        "send_notice", NOTICE, key="note", note="turn\u202earound"
    )) == "hidden_character"
    desk.library.letters["L-1"] = "Hello\U000e0041"
    assert desk.refused(lambda: desk.run().act(
        "send_notice", NOTICE, key="letter"
    )) == "hidden_character"
    with pytest.raises(ConfigurationError, match="remove the format character"):
        office(replace(FIXED, text="Hello\u2066"))


def test_delivery_outlives_read() -> None:
    sent = []

    def deliver(intent: Any, grant: Any, text: str) -> CapabilityResult:
        sent.append(text)
        return CapabilityResult(external_ref="sent")

    desk = office(replace(COUNT, deliver=deliver))
    run = desk.run(capabilities=READ_AND_COUNT)
    read = run.act("read_member", READ)
    first = run.say("count", action=read.action_id)
    desk.wait(minutes=6)
    again = run.say("count", action=read.action_id)
    assert again.action_id == first.action_id and again.text == "[withheld]"
    reason = desk.refused(lambda: run.say("count", action=read.action_id, key="new"))
    assert reason == "stale_source"
    assert sent == [first.text]


def test_delivery_after_role_change() -> None:
    sent = []

    def deliver(intent: Any, grant: Any, text: str) -> CapabilityResult:
        sent.append(text)
        return CapabilityResult(external_ref="sent")

    rule = Rule("limited", RuleEffect.REQUIRE, capabilities=frozenset({"say.hours"}),
                principal_roles=frozenset({"limited"}), permitted_fields=frozenset())
    desk = office(replace(FIXED, deliver=deliver), require=(rule,))
    caps = frozenset({"say.hours"})
    run = desk.run(capabilities=caps)
    first = run.say("hours")
    who = replace(CLERK, roles=CLERK.roles | {"limited"})
    again = desk.run(who, capabilities=caps, run_id=run.run_id).say("hours")
    assert again.action_id == first.action_id and again.text == "[withheld]"
    assert sent == [first.text]


def test_a_helper_with_a_payment_limit_can_still_lend_and_confirm() -> None:
    words = replace(FIXED, id="lent", about="lend_tool", text="You have {resource}.")
    desk = office(words)
    caps = EVERYTHING | {"say.lent"}
    parent = desk.run(capabilities=caps)
    loan = parent.act("lend_tool", LEND, key="first")
    bounds = Constraints(max_amount=Decimal(10))
    helper = parent.spawn(capabilities=caps, constraints=bounds)
    assert helper.act("read_member", READ).output["tools_out"] == 2
    assert helper.act("lend_tool", dict(LEND, tool_id="T-043"), key="next").verified
    assert helper.say("lent", action=loan.action_id).text == "You have T-042."
    assert helper.act("take_back", dict(READ, tool_id="T-042"), key="back").verified
    assert desk.refused(lambda: helper.act("refund_deposit", REFUND, key="pay")) == (
        "amount_above_bound"
    )
    assert desk.run(constraints=bounds).act("read_member", READ).output["tools_out"] == 2


def test_bounded_reply() -> None:
    desk = office(FIXED, PAID)
    bounds = Constraints(currencies=frozenset({"EUR"}), max_amount=Decimal(20))
    run = desk.run(capabilities=REFUND_AND_SAY | {"say.hours"}, constraints=bounds)
    desk.waiting(run=run, arguments=dict(REFUND, amount="12.50"))
    assert run.say("hours").text == FIXED.text
    _, other = desk.approved(key="large")
    desk.resume(other)
    assert desk.refused(lambda: run.say("paid", action=other.action_id)) == "amount_above_bound"


def test_bilingual_name() -> None:
    from guard_kit import AUDITOR, fields_only

    def read(intent: Any, grant: Any) -> CapabilityResult:
        return CapabilityResult({"tools_out": "Dr.Wong/黃醫生"}, subject=intent.subject,
                                tenant=intent.tenant)

    words = replace(COUNT, slots={"tools_out": r"Dr\.[A-Za-z]{1,30}/[一-鿿]{1,10}"})
    desk = office(words, change=fields_only("read_member", lambda cap: replace(cap, handler=read)))
    run = desk.run(capabilities=READ_AND_COUNT)
    action = run.act("read_member", READ)
    with pytest.raises(PolicyDenied) as refused:
        run.say("count", action=action.action_id)
    reason = desk.platform.why(refused.value.action_id, reader=AUDITOR, reason="Review")
    assert "value_wrong_form" in reason and "space after the dot" in reason


@pytest.mark.parametrize("source", ["reference", "output"])
def test_undo_by_created_record(store: Any, source: str) -> None:
    from guard_kit import fields_only

    def loan(cap: Capability) -> Capability:
        reply = (CapabilityResult(external_ref="t-0007") if source == "reference"
                 else CapabilityResult({"tool_id": "t-0007", "reference": "T-008"}))
        outputs = (*cap.outputs, replace(cap.outputs[0], name="tool_id"))
        return replace(cap, outputs=outputs, handler=lambda *_: reply)

    words = replace(FIXED, id="lent", about="lend_tool", text="You have {resource}.")
    desk = office(words, store=store, change=fields_only("lend_tool", loan))
    run = desk.run(capabilities=frozenset({"lend_tool", "say.lent"}))
    filed = run.act("lend_tool", LEND, key="one")
    for key, subject, tool in [
        ("other", "M-1001", "T-008"), ("another", "M-2002", "T-007"),
    ]:
        desk.run(subject=subject).act("take_back", dict(member_id=subject, tool_id=tool), key=key)
        assert not run.report().lines[0].undone
    assert run.say("lent", action=filed.action_id).text == "You have T-042."
    desk.run().act("take_back", dict(READ, tool_id="T-007"), key="undo")
    assert desk.refused(lambda: run.say("lent", action=filed.action_id)) == "wrong_outcome"
    assert run.report().lines[0].undone


def test_threshold_on_a_statement() -> None:
    from causeway.contracts.facts import FactCondition
    from causeway.errors import ProfileViolation
    from guard_kit import fields_only

    def small(cap: Capability) -> Capability:
        amount = replace(cap.arguments[1], minimum=1, maximum=10)
        return replace(cap, arguments=(cap.arguments[0], amount))

    rule = Rule("large", RuleEffect.REQUIRE, capabilities=frozenset({"say.paid"}),
                amount_over=Decimal(10), facts=(FactCondition("large.authorized"),))
    change = fields_only("refund_deposit", small)
    office(PAID, require=(rule,), change=change)
    with pytest.raises(ProfileViolation, match=r"large\.authorized"):
        office(PAID, require=(replace(rule, amount_over=Decimal(9)),), change=change)


def test_packet_checks_the_title(store: Any) -> None:
    from guard_kit import fields_only

    desk = Desk(store, change=fields_only(
        "send_notice", lambda cap: replace(cap, summary="Read \u2800 this")
    ))
    why = desk.refused(lambda: desk.run().act("send_notice", NOTICE, key="one"))
    assert why == "hidden_character"
    assert not desk.queue()


def test_controls_at_the_edges_of_a_note(desk: Desk) -> None:
    for index, remark in enumerate(("\rhello", "hello\x1c")):
        with pytest.raises(PolicyDenied) as refused:
            desk.run().act("lend_tool", {**LEND, "remark": remark}, key=str(index))
        assert desk.why(refused.value.action_id) == "hidden_character"


@pytest.mark.parametrize("pattern", [r"\S{1,12}", r"[^\s]{1,12}"])
def test_a_slot_with_no_spaces_cannot_hold_unicode_space(store: Any, pattern: str) -> None:
    from guard_kit import AUDITOR, fields_only

    def read(intent: Any, grant: Any) -> CapabilityResult:
        return CapabilityResult({"tools_out": "A\u00a0B"}, subject=intent.subject,
                                tenant=intent.tenant)

    words = replace(COUNT, slots={"tools_out": pattern})
    desk = office(words, change=fields_only("read_member", lambda cap: replace(cap, handler=read)),
                  store=store)
    run = desk.run(capabilities=READ_AND_COUNT)
    action = run.act("read_member", READ)
    with pytest.raises(PolicyDenied) as refused:
        run.say("count", action=action.action_id)
    reason = desk.platform.why(refused.value.action_id, reader=AUDITOR, reason="Review")
    assert "[a-z]{1,32}" in reason and r"PT-\d{1,12}" in reason


LENT = replace(FIXED, id="lent", about="lend_tool", text="Your loan is on file.")


def refused_undo(desk: Desk, run: AgentRun, words: str, action: str, detail: str) -> None:
    from guard_kit import AUDITOR

    with pytest.raises(PolicyDenied) as denied:
        run.say(words, action=action)
    why = desk.platform.why(denied.value.action_id, reader=AUDITOR, reason="Check the undo")
    assert why.startswith("wrong_outcome:")
    assert detail in why and "cite a current action" in why


def test_two_requests_for_one_person(store: Any) -> None:
    from causeway.cli.proof import declarations

    desk = office(LENT, change=one_for_each_member, store=store)
    run = desk.run(capabilities=EVERYTHING | {"say.lent"})
    loans = [run.act("lend_tool", LEND, key=key) for key in ("one", "two")]
    desk.run().act("take_back", dict(READ, tool_id="T-042"), key="back")
    assert run.report().text().count("Done. A later undo may mean this one") == 2
    assert not run.report().all_done
    for loan in loans:
        refused_undo(desk, run, "lent", loan.action_id, "may mean this one")
    assert any("two at a time cannot be told apart" in line and "return an id" in line
               for line in declarations(desk.platform, []))


@pytest.mark.parametrize("output", [False, True])
def test_two_visits_and_one_is_cancelled(store: Any, output: bool) -> None:
    from causeway.registry import OPEN, OutputSpec

    def book(intent: Any, grant: Any) -> CapabilityResult:
        visit = "T-101" if intent.arguments["tool_id"] == "T-001" else "T-102"
        fields = {"previous": "T-101"}
        if output:
            fields["tool_id"] = visit
        return CapabilityResult(fields, external_ref=None if output else visit)

    def change(cap: Capability) -> Capability:
        if cap.id != "lend_tool":
            return cap
        return replace(cap, handler=book, outputs=(
            OutputSpec("previous", OPEN), OutputSpec("tool_id", OPEN),
        ))

    desk = office(LENT, change=change, store=store)
    run = desk.run(capabilities=EVERYTHING | {"say.lent"})
    first = run.act("lend_tool", dict(LEND, tool_id="T-001"), key="one")
    second = run.act("lend_tool", dict(LEND, tool_id="T-002"), key="two")
    desk.run().act("take_back", dict(READ, tool_id="T-101"), key="cancel")
    assert [line.undone for line in run.report().lines] == [True, False]
    assert run.say("lent", action=second.action_id).text == LENT.text
    refused_undo(desk, run, "lent", first.action_id, "later undone")


def test_five_of_fifty_come_back(store: Any) -> None:
    from guard_kit import tool_capabilities

    refund = next(c for c in tool_capabilities(ToolLibrary()) if c.id == "refund_deposit")

    def change(cap: Capability) -> Capability:
        if cap.id == refund.id:
            return replace(cap, irreversible=False, compensation_capability="take_back")
        return replace(refund, id="take_back") if cap.id == "take_back" else cap

    desk = office(PAID, store=store, change=change)
    run = desk.run(capabilities=REFUND_AND_SAY)
    for amount in ("30", "20"):
        args = dict(REFUND, amount=amount)
        desk.approved(run=run, arguments=args, key=amount)
        run.act("refund_deposit", args, key=amount)
    desk.resume(desk.approved("take_back", dict(REFUND, amount="5"), key="back")[1])
    report = run.report()
    assert report.text().count("Done, later undone in part") == 2 and not report.all_done
    assert all(not line.undone for line in report.lines)
    assert "across matching payments" in report.text()
    refused_undo(desk, run, "paid", report.lines[0].action_id, "undone in part")


def test_late_confirmation(store: Any) -> None:
    from guard_kit import raising

    desk = office(LENT, store=store)
    run = desk.run(capabilities=EVERYTHING | {"say.lent"})
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", LEND, key="one")
    desk.library.after = lambda: None
    desk.run().act("take_back", dict(READ, tool_id="T-042"), key="back")
    desk.guard.reconcile(lost.value.action_id)
    assert "Done, later undone" in run.report().text()
    refused_undo(desk, desk.run(capabilities=frozenset({"say.lent"})), "lent", lost.value.action_id,
                 "later undone")


@pytest.mark.parametrize("happened", [True, False])
def test_done_is_not_said_while_its_undo_is_open(store: Any, happened: bool) -> None:
    from guard_kit import raising

    desk = office(LENT, store=store)
    run = desk.run(capabilities=EVERYTHING | {"say.lent"})
    loan = run.act("lend_tool", LEND, key="one")
    desk.library.after = raising(TimeoutError())
    with pytest.raises(OutcomeUnknown) as lost:
        desk.run().act("take_back", dict(READ, tool_id="T-042"), key="back")
    assert "Done. An undo is still open" in run.report().text()
    refused_undo(desk, run, "lent", loan.action_id, "undo is still open")
    desk.platform.approvals.settle(action_id=lost.value.action_id, person=LEAD,
                                   happened=happened, reason="Read the loan file", now=desk.now)
    if happened:
        receipt = store.action(lost.value.action_id).receipt
        expected = "undo is still open" if receipt.verified is False else "later undone"
        refused_undo(desk, run, "lent", loan.action_id, expected)
    else:
        assert run.say("lent", action=loan.action_id).text == LENT.text


def test_ended_run_slot_advice(store: Any) -> None:
    from guard_kit import AUDITOR

    contact = replace(COUNT, text="Address: {email}.", slots={"email": r"[a-z]+@[a-z.]+"},
                      channels={"reply": DataClass.RESTRICTED})
    desk = office(contact, store=store)
    run = desk.run(capabilities=READ_AND_COUNT)
    read = run.act("read_member", READ)
    run.end()
    other = desk.run(capabilities=READ_AND_COUNT)
    with pytest.raises(PolicyDenied) as error:
        other.say("count", action=read.action_id)
    assert error.value.action_id
    why = desk.platform.why(error.value.action_id, reader=AUDITOR, reason="missing slot")
    assert "value_missing" in why and "read it again in this run" in why
    fresh = other.act("read_member", READ)
    assert "wil@example.org" in other.say("count", action=fresh.action_id).text


def bookings(store: Any, value: Any, *, reference: bool = False, lost: bool = False,
             many: bool = False) -> Desk:
    from causeway.registry import OPEN, OutputSpec

    def book(intent: Any, grant: Any) -> CapabilityResult:
        if lost and intent.resource == "T-042":
            raise TimeoutError
        if reference:
            return CapabilityResult(external_ref=value)
        return CapabilityResult({"booking_id": value})

    def change(cap: Capability) -> Capability:
        if cap.id == "lend_tool":
            return replace(cap, handler=book, reconciler=lambda *_: True,
                           outputs=() if reference else (OutputSpec("booking_id", OPEN),))
        if cap.id == "take_back":
            kind = ArgumentType.STRING_LIST if many else ArgumentType.STRING
            booking = ArgumentSpec("booking_id", kind, "Booking", pattern=r"[A-Za-z0-9-]{1,6}",
                                   resolves="member_in_good_standing" if many else None)
            binding = {"items" if many else "resource": booking.name}
            return replace(cap, arguments=(cap.arguments[0], booking),
                           bindings=ArgumentBindings(subject="member_id", **binding),
                           max_items=3 if many else None, outputs=())
        return cap

    return office(LENT, change=change, store=store)


@pytest.mark.parametrize("reference", [False, True])
@pytest.mark.parametrize("value", [4711, 0, True, False])
def test_booking_id_as_digits(store: Any, reference: bool, value: int) -> None:
    from causeway.cli.proof import declarations

    desk = bookings(store, value, reference=reference)
    run = desk.run(capabilities=EVERYTHING | {"say.lent"})
    made = run.act("lend_tool", LEND, key="book")
    if reference:
        assert made.external_ref == (None if isinstance(value, bool) else str(value))
    desk.run().act("take_back", dict(READ, booking_id=str(value)), key="cancel")
    reason = "may mean this one" if isinstance(value, bool) else "later undone"
    refused_undo(desk, run, "lent", made.action_id, reason)
    assert reason in run.report().text()
    warnings = [line for line in declarations(desk.platform, [])
                if line.startswith("undo lend_tool")]
    assert bool(warnings) is reference
    if reference:
        assert "booking_id" in warnings[0] and "external_ref" in warnings[0]


@pytest.mark.parametrize("person", [False, True])
@pytest.mark.parametrize("many", [False, True])
def test_cancel_after_a_lost_booking_reply(store: Any, person: bool, many: bool) -> None:
    desk = bookings(store, "B-1", lost=True, many=many)
    run = desk.run(capabilities=EVERYTHING | {"say.lent"})
    known = run.act("lend_tool", dict(LEND, tool_id="T-043"), key="known")
    with pytest.raises(OutcomeUnknown) as lost:
        run.act("lend_tool", LEND, key="lost")
    action = lost.value.action_id
    if person:
        desk.platform.approvals.settle(action_id=action, person=LEAD, happened=True,
                                        reason="Checked the visit calendar", now=desk.now)
    assert desk.guard.reconcile(action).verified
    desk.run().act("take_back", dict(READ, booking_id=["B-3"] if many else "B-3"), key="cancel")
    assert [line.undo for line in run.report().lines] == ["none", "unclear"]
    assert run.say("lent", action=known.action_id).text == LENT.text
    refused_undo(desk, run, "lent", action, "may mean this one")


def test_cancel_by_a_list_of_booking_ids(store: Any) -> None:
    desk = bookings(store, 4711, many=True)
    run = desk.run()
    run.act("lend_tool", LEND, key="book")
    desk.run().act("take_back", dict(READ, booking_id=["42", "4711"]), key="cancel")
    assert run.report().lines[0].undone


def test_missing_booking_id_cannot_be_supplied_by_the_slot(store: Any) -> None:
    from causeway.contracts.store import undo_states
    from causeway.stores import _redact

    desk = bookings(store, None)
    run = desk.run()
    made = run.act("lend_tool", LEND, key="book")
    undo = run.act("take_back", dict(READ, booking_id="T-042"), key="cancel")
    records = [_redact.action(store.action(r.action_id), action_digest=r.action_digest)
               for r in (made, undo)]
    assert undo_states(records)[made.action_id] == "unclear"


@pytest.mark.parametrize("answer", [None, False, True, "not delivered"])
def test_only_verified_loans_can_be_counted(store: Any, answer: bool | str | None) -> None:
    from causeway.adapters.tools import resume
    from causeway.evidence import reconstruct
    from guard_kit import fields_only
    from test_guard_items import ASK, IDS, Loans

    loans = Loans()

    def lose_second() -> None:
        if len(loans.calls) == 2:
            raise TimeoutError

    if answer in (False, "not delivered"):
        loans.before = lose_second
    else:
        loans.after = lose_second
    words = replace(LENT, when=When.PART_DONE, text="Lent {items_done} of {items}.")
    desk = office(words, store=store, library=loans, change=fields_only("lend_tool", loans.batch))
    run = desk.run(capabilities=EVERYTHING | {"say.lent"})
    action = dispatch(run, "lend_tool", ASK, "tools")["action_id"]
    desk.platform.approvals.settle(
        action_id=action, person=LEAD, happened=answer != "not delivered",
        reason="Checked the shelf list", now=desk.now,
    )
    if isinstance(answer, bool):
        loans.confirms = answer
        assert desk.guard.reconcile(action).verified is answer
        assert loans.checked[-1].item == IDS[1]
    report = run.report()
    reply = dispatch(run, "lend_tool", ASK, "tools")
    assert resume(run, action) == reply
    replay = reconstruct(store, run.run_id).actions[action]
    count = 2 if answer is True else 1
    if answer is False or answer is None:
        assert desk.refused(lambda: run.say("lent", action=action)) == "wrong_outcome"
        assert report.lines[0].outcome is When.UNKNOWN
        assert reply["code"] == "outcome_unknown" and reply["status"] == "unknown"
        reason = "check said no" if answer is False else "check has not answered"
        assert reason in report.text() and reason in reply["next"]
        assert "Do not repeat" in reply["next"]
        assert replay["verified"] is reply["verified"] is answer
    else:
        assert run.say("lent", action=action).text == f"Lent {count} of 3."
        assert report.lines[0].outcome is When.PART_DONE
        assert reply["status"] == "part_done"
    assert f"{count} of 3 landed" in report.text()
    assert store.action(action).receipt.items_done == replay["items_done"] == reply["items_done"]
    assert reply["items_done"] == count and len(loans.calls) == 2
    if answer is None:
        assert desk.guard.reconcile(action).verified
        assert run.say("lent", action=action).text == "Lent 2 of 3."
        assert len(loans.calls) == 2


@pytest.mark.parametrize("delivery", [False, True])
def test_confirmation_across_builds(store: Any, delivery: bool) -> None:
    sent = []

    def send(intent: Any, grant: Any, text: str) -> CapabilityResult:
        sent.append(text)
        return CapabilityResult(external_ref="sent")

    words = replace(PAID, deliver=send if delivery else None)
    desk = office(words, store=store)
    run, pause = desk.approved(run=desk.run(capabilities=REFUND_AND_SAY))
    desk.resume(pause)
    said = run.say("paid", action=pause.action_id)
    later = office(replace(words, version="2"), store=store)
    assert desk.platform.code_digest.all != later.platform.code_digest.all
    again = later.run(capabilities=REFUND_AND_SAY)
    assert again.say("paid", action=pause.action_id) == said
    same_run = later.run(capabilities=REFUND_AND_SAY, run_id=run.run_id)
    assert same_run.say("paid", action=pause.action_id) == said
    assert sent == (["Refunded 40 EUR."] if delivery else [])


@pytest.mark.parametrize("at_start", [False, True])
def test_an_undo_added_after_the_loan(store: Any, at_start: bool) -> None:
    def once(cap: Capability) -> Capability:
        if cap.id != "lend_tool":
            return cap
        return replace(cap, compensation_capability=None, irreversible=True,
                       risk_tier=RiskTier.R3_CUSTOMER_IMPACT)

    words = replace(FIXED, id="lent", about="lend_tool", text="You have {resource}.")
    first = office(words, change=once, store=store)
    run, pause = first.approved("lend_tool", LEND)
    loan = first.resume(pause)
    later = office(words, store=store)
    reader = later.run(capabilities=frozenset({"say.lent"}))
    begin = store.begin_action

    def cancel() -> None:
        later.run().act("take_back", dict(READ, tool_id=LEND["tool_id"]), key="back")

    def just_before(action_id: str, **asked: Any) -> Any:
        store.begin_action = begin
        cancel()
        return begin(action_id, **asked)

    if at_start:
        store.begin_action = just_before
    else:
        cancel()
    with pytest.raises(PolicyDenied) as refused:
        reader.say("lent", action=loan.action_id)
    assert later.why(refused.value.action_id) == "wrong_outcome"
    assert later.library.did("take_back") == 1
    assert not any(r.intent.capability == "say.lent" and r.start_sequence for r in store.actions())
    assert "Done, later undone" in later.run(run_id=run.run_id).report().text()
    assert "Done, later undone" in run.report().text()


def test_one_confirmation_across_tool_calls(store: Any) -> None:
    sent = []

    def deliver(intent: Any, grant: Any, text: str) -> CapabilityResult:
        sent.append(text)
        return CapabilityResult(external_ref="sent")

    desk = office(replace(PAID, deliver=deliver), change=by_order, store=store)
    first = refund(desk, desk.run(), "O-1")
    args = dict(READ, channel="reply", action=first)
    ids = set()
    for turn in range(2):
        run = desk.run(capabilities=REFUND_AND_SAY)
        for call in range(15):
            answer = dispatch(run, "say_paid", args, f"{turn}-{call}")
            assert answer["status"] == "done"
            ids.add(answer["action_id"])
    assert ids == {run.say("paid", action=first).action_id}
    assert sent == ["Refunded 40 EUR."]
    _, more = desk.approved(arguments=dict(REFUND, order="O-1", amount="10"), key="more")
    desk.resume(more)
    run.say("paid", action=more.action_id)
    run.say("paid", action=first, key="requested-copy")
    assert sent[1:] == ["Refunded 10 EUR.", "Refunded 40 EUR."]


def test_withdrawn_page_is_neither_found_nor_quoted(store: Any) -> None:
    desk = office(quote=True, store=store)
    run = desk.run(capabilities=frozenset({"say.quote"}), subject=NOBODY)
    pages = desk.platform.retrieval
    old = Chunk("returns", "Return within 90 days.", "guide", "1", "desk", DataClass.PUBLIC,
                NOW, tenant=CLERK.tenant, reviewed_until=NOW.date())
    new = replace(old, source_version="2", text="Return within 14 days.")
    pages.ingest(old)
    pages.ingest(new)
    original = run.quote(old.citation())
    assert original.text == old.text
    editor = replace(LEAD, roles=frozenset({"platform-approver"}))
    pages.withdraw(old.citation(), person=editor, reason="The return period changed")
    assert run.retrieve("return").citations == (new.citation(),)
    assert desk.refused(lambda: run.quote(old.citation())) == "source_not_reviewed"
    assert run.quote(new.citation()).text == new.text
    assert not resume(run, original.action_id).get("output")
    event, = desk.events("retrieval.withdrawn")
    assert event.actor == editor.id and event.protected_ref
    assert "guide" not in str(event.payload)
    with pytest.raises(ConfigurationError, match=r"guide@1#returns.*source_version"):
        pages.ingest(old)


def test_withdrawal_on_another_worker_before_start(store: Any) -> None:
    from test_begin_action import meanwhile

    desk = office(quote=True, store=store)
    other = office(quote=True, store=store)
    page = Chunk("returns", "Return within 90 days.", "guide", "1", "desk", DataClass.PUBLIC,
                 NOW, tenant=CLERK.tenant, reviewed_until=NOW.date())
    for worker in (desk, other):
        worker.platform.retrieval.ingest(page)
    editor = replace(LEAD, roles=frozenset({"platform-approver"}))
    desk.guard._credentials = desk.broker
    meanwhile(desk, lambda: other.platform.retrieval.withdraw(
        page.citation(), person=editor, reason="The return period changed",
    ))
    run = desk.run(capabilities=frozenset({"say.quote"}))
    assert desk.refused(lambda: run.quote(page.citation())) == "source_not_reviewed"
    assert not desk.events("tool.action_started")
    assert run.retrieve("return").citations == ()


def test_after_an_address_change_only_labelled_slots_need_review(store: Any) -> None:
    from test_guard_last_moment import address_book

    words = replace(COUNT, text="Address: {email}.", slots={"email": r"[a-z]+@[a-z.]+"},
                    channels={"reply": DataClass.RESTRICTED})
    desk = office(FIXED, words, change=address_book, store=store)
    desk.run().act("lend_tool", dict(LEND, remark="4 Mill Lane"), key="move")
    run = desk.run(capabilities=READ_AND_COUNT | {"say.hours"})
    action = run.act("read_member", READ).action_id
    assert run.say("hours").text == FIXED.text
    with pytest.raises(ApprovalRequired) as pause:
        run.say("count", action=action)
    desk.vote(pause.value.approval_id)
    assert run.say("count", action=action).text == "Address: wil@example.org."


@pytest.mark.parametrize("retry", ["paid", "lost", "waiting", "denied", "changed", "at_start"])
def test_not_done_after_retry(store: Any, retry: str) -> None:
    from guard_kit import AUDITOR, raising

    words = replace(PAID, when=When.NOT_DONE, text="Nothing was paid.")
    desk = office(words, store=store)
    first, pause = desk.waiting()
    desk.wait(hours=30)
    run = desk.run(capabilities=REFUND_AND_SAY)
    assert desk.status(pause.action_id) is ActionStatus.STALE
    assert run.say("paid", action=pause.action_id).text == words.text

    key = "k-1" if retry in {"paid", "changed"} else "again"
    args = dict(REFUND, amount="25") if retry == "changed" else REFUND
    _, second = desk.waiting(arguments=args, key=key)
    if retry == "denied":
        desk.vote(second.approval_id, outcome=DecisionOutcome.DENIED)
        assert desk.refused(lambda: desk.resume(second)) == "approval_denied"
        assert run.say("paid", action=pause.action_id, key="still").text == words.text
        assert "Asked again" not in first.report().text()
        return
    if retry == "lost":
        desk.vote(second.approval_id)
        desk.library.after = raising(TimeoutError())
        with pytest.raises(OutcomeUnknown):
            desk.resume(second)
    elif retry == "at_start":
        begin = store.begin_action
        desk.vote(second.approval_id, outcome=DecisionOutcome.DENIED)
        assert desk.refused(lambda: desk.resume(second)) == "approval_denied"

        def ask_again(action_id: str, **asked: Any) -> Any:
            store.begin_action = begin
            desk.resume(desk.approved(key="last")[1])
            return begin(action_id, **asked)

        store.begin_action = ask_again
    elif retry != "waiting":
        desk.vote(second.approval_id)
        assert desk.resume(second).verified
    with pytest.raises(PolicyDenied) as refused:
        run.say("paid", action=pause.action_id, key="later")
    why = desk.platform.why(refused.value.action_id, reader=AUDITOR, reason="Check retry")
    assert why.startswith("wrong_outcome:") and "cite the later action" in why
    assert "Not done. Asked again later." in first.report().text()
    assert desk.refused(lambda: run.say("paid", action=pause.action_id)) == "wrong_outcome"


def test_grouped_amount_in_words(store: Any) -> None:
    from guard_kit import fields_only

    def large(cap: Capability) -> Capability:
        return replace(cap, max_amount=Decimal(60000000), limits=(
            Limit(LimitScope.RESOURCE, timedelta(days=365), max_amount=Decimal(60000000)),
        ))

    desk = office(PAID, change=fields_only("refund_deposit", large), store=store)
    _, pause = desk.approved(arguments=dict(REFUND, amount="52439000"))
    assert store.approval(pause.approval_id)[0].packet.amount_display == "52,439,000.00 EUR"
    desk.resume(pause)
    run = desk.run(capabilities=REFUND_AND_SAY)
    assert run.say("paid", action=pause.action_id).text == "Refunded 52,439,000 EUR."


def test_retry_invalidates_a_delivered_refusal() -> None:
    words = replace(PAID, when=When.NOT_DONE, text="Nothing was paid.",
                    deliver=lambda *_: CapabilityResult(external_ref="sent"))
    desk = office(words)
    _, pause = desk.waiting()
    desk.wait(hours=30)
    run = desk.run(capabilities=REFUND_AND_SAY)
    assert run.say("paid", action=pause.action_id).text == words.text
    desk.resume(desk.approved()[1])
    assert desk.refused(lambda: run.say("paid", action=pause.action_id)) == "wrong_outcome"


def test_not_done_after_a_retry_under_a_new_name(store: Any) -> None:
    from test_repeats import rename

    words = replace(PAID, when=When.NOT_DONE, text="Nothing was paid.")
    desk = office(words, store=store)
    _, pause = desk.waiting()
    desk.wait(hours=30)
    later = rename(desk, refund_deposit="repay")
    assert later.say("paid", action=pause.action_id).text == words.text
    _, again = desk.approved("repay", run=later, key="again")
    desk.resume(again)
    run = desk.run(capabilities=desk.platform.registry.ids())
    assert desk.refused(
        lambda: run.say("paid", action=pause.action_id, key="later")) == "wrong_outcome"


def test_words_read_only_related_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.contracts.store import ActionRecord
    from causeway.stores import codec
    from store_helpers import begin, proposed, record, started

    words = replace(FIXED, id="lent", about="lend_tool", text="You have {resource}.")
    refused = replace(PAID, when=When.NOT_DONE, text="Nothing was paid.")
    loads = codec.loads
    reads = 0

    def counted(text: str, kind: Any) -> Any:
        nonlocal reads
        reads += kind is ActionRecord
        return loads(text, kind)

    monkeypatch.setattr(codec, "loads", counted)

    def measure(size: int) -> list[int]:
        desk = office(words, refused)
        first, pause = desk.waiting()
        desk.wait(hours=30)
        run = desk.run(capabilities=desk.platform.registry.ids())
        loan = run.act("lend_tool", LEND, key="mine")
        for n in range(size):
            tag = f"{n:064x}"
            item = replace(record(tenant=CLERK.tenant, subject=f"M-{3000+n}",
                                  capability="refund_deposit", resource=f"other-{n}"),
                           subject_tag=tag, touches=frozenset({Touches.MONEY}))
            desk.store.create_action(item, [replace(proposed(item)[0], subject_ref=tag)])
            begin(desk.store, item, event=replace(started(item), subject_ref=tag))
        before = reads
        run.say("lent", action=loan.action_id)
        after_loan = reads
        run.say("paid", action=pause.action_id)
        after_retry = reads
        assert run.report().all_done and not first.report().lines[0].retried
        after_report = reads
        desk.resume(desk.approved(key="another")[1])
        return [after_loan - before, after_retry - after_loan, after_report - after_retry,
                reads - after_report]

    assert measure(10) == measure(1000)
