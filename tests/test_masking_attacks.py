"""Ways a hidden value came back in clear, or a guess about it was confirmed.

Each case also checks what an honest agent must still get.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from apps.client_service.app import build as bank_app
from apps.patient_access.app import PHYSICIAN, build
from apps.patient_access.app import WORKLOAD as CLINIC
from tests.protect_support import allow_notes, vault, with_notes

from causeway.authority.signer import HmacSigner
from causeway.contracts.delegation import Constraints
from causeway.contracts.identity import DataClass
from causeway.contracts.judgment import JudgmentResult, Noul, NoulAnswer, Score, ScoreAnswer
from causeway.contracts.labels import DataLabel, LabelScheme
from causeway.contracts.policy import Obligation
from causeway.contracts.risk import RiskTier
from causeway.errors import ApprovalRequired, CausewayError, PolicyDenied
from causeway.gateway.model_gateway import ModelReply, RunContext
from causeway.knowledge.memory import MemoryScope
from causeway.knowledge.retrieval import Chunk
from causeway.policy.pack import Rule, RuleEffect
from causeway.protect.detect import _cards, detect
from causeway.registry.capability import (
    OPEN,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
    Text,
)
from causeway.registry.models import ModelCard, ModelCatalog, ModelRefused, Validation
from causeway.sdk import Platform
from causeway.sdk.platform import offline_catalog
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import AUDITOR, LEND, READ, Desk

PERSONAL = frozenset({"personal"})
NAME = "Wilhelmina Ostrander"
RECORD: dict[str, Any] = {
    "name": NAME,
    "blood_type": "AB-",
    "status": "HIV",
    "age": 87,
    "balance": Decimal("5200.50"),
    "code": "0420",
    "groups": ["HIV", "B2"],
}
PREFERENCE = MemoryScope.USER_PREFERENCE

Say = Callable[[Mapping[str, Any]], Any]


def echo_app(say: Say, record: Mapping[str, Any] = RECORD) -> Callable[[Capability], Capability]:
    """The library with hidden fields, and a loan that says something about its arguments."""

    def change(item: Capability) -> Capability:
        if item.id == "read_member":
            return replace(
                item,
                handler=lambda i, g: CapabilityResult(
                    dict(record), subject="M-1001", tenant="brook-street"
                ),
                arguments=item.arguments[:1],
                bindings=replace(item.bindings, fields=None),
                outputs=tuple(OutputSpec(name, "personal") for name in record),
            )
        if item.id != "lend_tool":
            return item

        def spec(name: str, kind: ArgumentType) -> ArgumentSpec:
            if kind is ArgumentType.STRING_LIST:
                return ArgumentSpec(name, kind, name, required=False, accepts_labels=PERSONAL,
                                    text=Text.FOR_A_PERSON, max_length=1000)
            return ArgumentSpec(name, kind, name, required=False, accepts_labels=PERSONAL,
                                minimum=-1_000_000, maximum=1_000_000)

        return replace(
            item,
            handler=lambda i, g: CapabilityResult({"said": say(i.arguments)}),
            arguments=(
                *item.arguments[:3],
                replace(item.arguments[3], accepts_labels=PERSONAL),
                spec("number", ArgumentType.DECIMAL),
                spec("count", ArgumentType.INTEGER),
                replace(
                    spec("tags", ArgumentType.STRING_LIST), text=Text.FOR_A_PERSON, max_length=1000
                ),
            ),
            outputs=(OutputSpec("said", OPEN),),
            limits=(),
        )

    return change


def lend(run: Any, key: str, **arguments: Any) -> Any:
    return run.act("lend_tool", {**LEND, **arguments}, key=key).output["said"]


# -- data-1: a token comes back as the token --------------------------------------


@pytest.mark.parametrize(
    ("field", "argument"),
    [
        ("name", "remark"),
        ("blood_type", "remark"),
        ("status", "remark"),
        ("code", "remark"),
        ("balance", "number"),
        ("age", "count"),
        ("groups", "tags"),
    ],
)
def test_a_value_behind_a_token_does_not_come_back_in_clear(field: str, argument: str) -> None:
    texts: dict[str, Say] = {
        "bare": lambda a: a[argument],
        "text": lambda a: str(a[argument]),
        "sentence": lambda a: f"Checked: {a[argument]}, 2026-05-04.",
        "capitals": lambda a: f"CHECKED {a[argument]}".upper(),
    }
    for how, say in texts.items():
        desk = Desk(MemoryStore(), change=echo_app(say))
        run = desk.run()
        token = run.act("read_member", READ).output[field]
        said = lend(run, "k", **{argument: token})
        shown = json.dumps(said, default=str).lower()
        for hidden in ("ostrander", "ab-", "hiv", "87", "5200", "0420", "b2"):
            assert hidden not in shown, how
        if field != "groups":
            assert token.lower() in shown


@pytest.mark.parametrize("money", ["{:.2f}", "{:,.2f}", "{:,}", "EUR {:.3f}", "EUR{:.2f}"])
def test_a_number_is_known_by_its_value_and_not_its_spelling(money: str) -> None:
    desk = Desk(MemoryStore(), change=echo_app(lambda a: money.format(a["number"])))
    run = desk.run()
    token = run.act("read_member", READ).output["balance"]
    assert lend(run, "k", number=token) == money.split("{")[0] + token


def test_a_short_value_does_not_hide_what_only_looks_like_it() -> None:
    text = "On 2026-05-87 at 10:87, item T187, 87.5 kg, 1,870 EUR"
    desk = Desk(MemoryStore(), change=echo_app(lambda a: f"{text}, {a['count']}"))
    run = desk.run()
    token = run.act("read_member", READ).output["age"]
    assert lend(run, "k", count=token) == f"{text}, {token}"


def test_a_token_inside_a_sentence_comes_back_where_it_was() -> None:
    desk = Desk(MemoryStore(), change=echo_app(lambda a: f"Noted: {a['remark']} (7 days)"))
    run = desk.run()
    seen = run.act("read_member", READ).output
    remark = f"type {seen['blood_type']}, aged {seen['age']}, not AB- or 87"
    assert lend(run, "k", remark=remark) == f"Noted: {remark} (7 days)"


@pytest.mark.parametrize("field", ["status", "age", "balance"])
def test_a_short_guess_next_to_the_token_is_not_confirmed(field: str) -> None:
    desk = Desk(MemoryStore(), change=echo_app(lambda a: a["remark"]))
    run = desk.run()
    token = run.act("read_member", READ).output[field]
    for number, guess in enumerate(("XYZ", "86", RECORD[field])):
        remark = f"{token} or maybe {guess}"
        assert lend(run, f"k{number}", remark=remark) == remark


def test_a_short_value_that_is_also_a_field_name_does_not_change_the_field() -> None:
    box = vault()
    sent = {"remark": box.protect("age", "phi")}
    typed = box.typed_in(sent, box.resolve_tree(sent)[0])
    assert box.view({"age": "age"}, {}, typed=typed).data == {"age": sent["remark"]}


def test_one_long_answer_with_many_repeats_is_quick() -> None:
    desk = Desk(MemoryStore(), change=echo_app(lambda a: "87 7 HIV, " * 20_000))
    run = desk.run()
    seen = run.act("read_member", READ).output
    begun = time.process_time()
    said = lend(run, "k", remark=seen["status"], count=seen["age"])
    assert "HIV" not in said and "87" not in said
    assert time.process_time() - begun < 20


def test_a_typed_amount_is_left_as_typed_in_every_spelling() -> None:
    desk = Desk(MemoryStore(), change=echo_app(lambda a: f"{a['number']:.2f}"))
    run = desk.run()
    run.act("read_member", READ)
    said = {lend(run, amount, number=amount) for amount in ("5200.5", "5200.4")}
    assert said == {"5200.50", "5200.40"}


def test_a_note_from_another_run_stays_a_token_when_it_is_echoed() -> None:
    kept: list[str] = []

    def say(arguments: Mapping[str, Any]) -> Any:
        kept.append(arguments.get("remark", ""))
        return f"on file: {kept[0]}"

    desk = Desk(MemoryStore(), change=echo_app(say))
    allow_notes(desk)
    first = desk.run(capabilities=desk.platform.registry.ids())
    first.remember("contact", first.act("read_member", READ).output["name"], scope=PREFERENCE)
    first.end()
    run = desk.run()
    note = run.recall("contact", scope=PREFERENCE)
    assert note is not None and note.value.startswith("[PERSONAL:")
    said = [lend(run, "a", remark=note.value), lend(run, "b", remark="anything else")]
    assert said == [f"on file: {note.value}"] * 2


def test_a_guess_kept_in_a_note_comes_back_as_the_note() -> None:
    """Not as the token of the hidden value, which would say that the guess was right."""
    desk = Desk(MemoryStore(), change=echo_app(lambda a: a["remark"]))
    answers = []
    for number, guess in enumerate(("Wilhelmina Fitzgerald", NAME)):
        run = desk.run()
        token = run.act("read_member", READ).output["name"]
        own = desk.guard.vault(run.run_id).protect_all(guess, PERSONAL, written=True)
        answers.append((lend(run, f"k{number}", remark=own) == own, own != token))
    assert answers == [(True, True)] * 2


@pytest.mark.parametrize("field", ["name", "blood_type", "balance", "groups"])
def test_after_a_restart_the_echo_of_an_approved_action_is_still_masked(
    field: str, tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    ask = Rule(
        "lead-agrees",
        RuleEffect.REQUIRE,
        capabilities=frozenset({"lend_tool"}),
        obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}),
    )
    name = {"balance": "number", "groups": "tags"}.get(field, "remark")
    change = echo_app(lambda a: f"noted {a[name]}")
    desk = Desk(open_store(tmp_path / "s.db"), rules=(ask,), change=change)
    run = desk.run()
    token = run.act("read_member", READ).output[field]
    given: Any = f"for {token}, as agreed" if name == "remark" else token
    with pytest.raises(ApprovalRequired) as pause:
        run.act("lend_tool", {**LEND, name: given}, key="k")
    desk.vote(pause.value.approval_id)
    later = Desk(open_store(tmp_path / "s.db"), rules=(ask,), change=change, library=desk.library)
    said = later.guard.resume(pause.value.action_id, run_id=run.run_id).output["said"]
    for hidden in ("Ostrander", "AB-", "5200", "HIV", "B2"):
        assert hidden not in said
    if field != "groups":
        assert said == f"noted {given}"


# -- data-7, data-8: a right guess looks like a wrong one ---------------------------


def test_a_sentence_the_agent_guessed_does_not_open_a_labelled_field() -> None:
    record = {"name": NAME, "standing": f"{NAME} is barred for unpaid fines"}
    shapes = set()
    for guess in ("is barred for unpaid fines", "is in good standing"):
        box = vault()
        name = box.protect(NAME, "phi")
        box.resolve_tree({"remark": f"{name} {guess}"})
        shown = box.view(record, {"name": "phi", "standing": "phi"}).data
        shapes.add(shown["standing"].count(" "))
        # And the vault knows the field afterwards, so a copy is hidden as well.
        assert box.view({"t": record["standing"]}, {}).data["t"] == shown["standing"]
    assert shapes == {0}


@pytest.mark.parametrize(
    ("capability", "argument"), [("send_notice", "channel"), ("take_back", "tool_id")]
)
def test_a_refusal_does_not_say_whether_a_hidden_value_fits(
    capability: str, argument: str
) -> None:
    told = set()
    for hidden in ("letter", "telephone", "T-042", "M-2044", 7, ["x"]):
        desk = Desk(MemoryStore(), change=echo_app(lambda a: "", {"secret": hidden}))
        run = desk.run()
        token = run.act("read_member", READ).output["secret"]
        arguments = {"member_id": "M-1001", "channel": "letter", "letter_id": "L-1"}
        if capability == "take_back":
            arguments = {"member_id": "M-1001"}
        with pytest.raises(CausewayError) as refusal:
            run.act(capability, {**arguments, argument: token}, key="k")
        told.add((type(refusal.value), str(refusal.value)))
    assert len(told) == 1
    assert {text for _, text in told} == {"not_permitted"}


def test_a_validator_that_fails_on_a_hidden_value_says_nothing_either() -> None:
    def picky(arguments: Mapping[str, Any]) -> None:
        date.fromisoformat(arguments["remark"])

    def change(item: Capability, hidden: str) -> Capability:
        item = echo_app(lambda a: "", {"secret": hidden})(item)
        if item.id != "lend_tool":
            return item
        plain = tuple(replace(spec, accepts_labels=frozenset()) for spec in item.arguments)
        return replace(item, arguments=plain, semantic_validators=(picky,))

    told = set()
    for hidden in ("2026-05-06", "tomorrow"):
        run = Desk(MemoryStore(), change=partial(change, hidden=hidden)).run()
        token = run.act("read_member", READ).output["secret"]
        with pytest.raises(CausewayError) as refusal:
            run.act("lend_tool", {**LEND, "remark": token}, key="k")
        told.add(str(refusal.value))
    assert told == {"not_permitted"}


def test_an_honest_mistake_is_still_called_an_invalid_request(desk: Desk) -> None:
    with pytest.raises(CausewayError) as refusal:
        desk.run().act("lend_tool", {**LEND, "tool_id": "ladder"}, key="k")
    assert str(refusal.value) == "invalid_request"


# -- the clinic -------------------------------------------------------------------


def clinic(
    *cards: ModelCard, judge: Any = None, store: Any = None, signer: Any = None, **changes: Any
) -> Platform:
    notes = changes.pop("notes", False)
    spec = replace(build(), **changes)
    if notes:
        spec = with_notes(spec)
    (offline,) = offline_catalog(spec).all()
    return Platform.build(
        spec,
        judge=judge,
        store=store,
        signer=signer,
        catalog=ModelCatalog([offline, *cards]),
    )


def start(platform: Platform, **changes: Any) -> Any:
    about: dict[str, Any] = {
        "principal": PHYSICIAN,
        "capabilities": platform.registry.ids(),
        "workload": CLINIC,
        "purpose": "treatment",
        "subject": "PT-1001",
        **changes,
    }
    return platform.begin(**about)


def paper(name: str = "p1", **changes: Any) -> Chunk:
    about: dict[str, Any] = {
        "text": "Visiting hours are nine to five every weekday.",
        "source_id": "handbook",
        "source_version": "1",
        "owner": "ops",
        "classification": DataClass.INTERNAL,
        "updated_at": datetime.now(UTC),
        "tenant": PHYSICIAN.tenant,
        **changes,
    }
    return Chunk(id=name, **about)


def evidence(platform: Platform, run: Any) -> str:
    return json.dumps(
        [
            platform.store.protected(
                event.protected_ref, reader=replace(PHYSICIAN, tenant=event.tenant), reason="test"
            )
            for event in platform.store.events(run_id=run.run_id)
            if event.protected_ref
        ],
        default=str,
    )


# -- data-2, data-3: who and what may read a document -------------------------------


def test_a_document_of_one_case_is_not_for_a_run_that_names_none() -> None:
    platform = clinic(knowledge=(paper(resource="C-2002"), paper("open")))
    run = start(platform)
    result = run.retrieve("visiting hours")
    assert [chunk.id for chunk in result.chunks] == ["open"] and result.withheld == 1
    bound = start(platform, constraints=Constraints(resources=frozenset({"C-2002"})))
    assert len(bound.retrieve("visiting hours").chunks) == 2


def agent(*classes: DataClass, **changes: Any) -> ModelCard:
    return ModelCard(
        id="agent",
        version="1",
        provider="vendor",
        validation=Validation("check", 1, "desk", date.min, date.max),
        serves=frozenset({"helper", "agent"}),
        allowed_data_classes=frozenset(classes) or None,
        max_call_tokens=1000,
        **changes,
    )


PAPERS = tuple(
    paper(cls.value, classification=cls)
    for cls in (DataClass.PUBLIC, DataClass.INTERNAL, DataClass.CONFIDENTIAL)
)


@pytest.mark.parametrize(
    ("card", "readable"),
    [
        (agent(), {"public", "internal"}),
        (agent(DataClass.INTERNAL), {"public", "internal"}),
        (agent(DataClass.INTERNAL, DataClass.CONFIDENTIAL), {"public", "internal", "confidential"}),
    ],
)
def test_the_agents_model_reads_only_the_classes_on_its_card(
    card: ModelCard, readable: set[str]
) -> None:
    run = start(clinic(card, knowledge=PAPERS, agent_model="agent"))
    result = run.retrieve("visiting hours")
    assert {chunk.id for chunk in result.chunks} == readable
    assert result.withheld == 3 - len(readable)


def test_a_document_does_not_reach_another_model_whose_card_is_lower() -> None:
    cards = (
        agent(DataClass.INTERNAL, DataClass.CONFIDENTIAL),
        replace(agent(DataClass.INTERNAL), id="helper"),
    )
    platform = clinic(*cards, knowledge=PAPERS, agent_model="agent")
    sent: list[str] = []

    class Vendor:
        def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> ModelReply:
            sent.append(model_id)
            return ModelReply("ok", served_by=model_id)

    def ask(run: Any, model: str) -> None:
        context = RunContext(
            run.run_id, run.tenant, "a", "treatment", RiskTier.R1_INTERNAL_READ, "PT-1001"
        )
        box = platform.guard.vault(run.run_id)
        text = [{"role": "user", "content": "in other words: hours"}]
        platform.models.complete(context, box, model, Vendor(), text, {})

    run = start(platform)
    ask(run, "helper")
    run.retrieve("visiting hours")
    ask(run, "agent")
    with pytest.raises(PolicyDenied):
        ask(run, "helper")
    ask(start(platform), "helper")
    assert sent == ["helper", "agent", "helper"]
    run.ask({"x": "y"}, {"q": Noul("Is it?")})  # the offline judge keeps all in this process


def test_the_class_of_a_document_goes_with_the_run_and_with_its_notes(
    tmp_path: Path, open_store: Callable[[Path], SqliteStore]
) -> None:
    """In another process, after a restart, and in the next run of the same person."""
    reads_all = agent(DataClass.INTERNAL, DataClass.CONFIDENTIAL)
    cards = (reads_all, replace(agent(DataClass.INTERNAL), id="helper"))

    class Vendor:
        def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> ModelReply:
            return ModelReply("ok", served_by=model_id)

    def ask(platform: Platform, run: Any, model: str = "helper") -> None:
        context = RunContext(
            run.run_id, run.tenant, "a", "treatment", RiskTier.R1_INTERNAL_READ, "PT-1001"
        )
        text = [{"role": "user", "content": "in other words: hours"}]
        box = platform.guard.vault(run.run_id)
        platform.models.complete(context, box, model, Vendor(), text, {})

    def worker() -> Platform:
        return clinic(
            *cards,
            notes=True,
            knowledge=PAPERS,
            agent_model="agent",
            store=open_store(tmp_path / "s.db"),
            signer=HmacSigner({"k1": bytes(range(32))}, "k1"),
        )

    first, second = worker(), worker()
    run = start(first)
    run.remember("before", "nothing special", scope=MemoryScope.USER_PREFERENCE)
    run.retrieve("visiting hours")
    run.remember("after", "in other words: hours", scope=MemoryScope.USER_PREFERENCE)
    for platform in (first, second, worker()):
        same = start(platform, run_id=run.run_id)
        ask(platform, same, "agent")
        with pytest.raises(PolicyDenied):
            ask(platform, same)
    following = start(first)
    assert following.recall("before", scope=MemoryScope.USER_PREFERENCE).data_class == "public"
    ask(first, following)  # a note from before the document holds nobody back
    assert following.recall("after", scope=MemoryScope.USER_PREFERENCE).data_class == "confidential"
    with pytest.raises(PolicyDenied):
        ask(first, following)
    ask(first, start(first))


# -- data-4, data-5: what may never be kept ------------------------------------------


class Listening:
    """A judge that keeps what it was sent, and puts the state into its answer."""

    model_id = "offline-judge"

    def __init__(self) -> None:
        self.sent: list[str] = []

    def ask(self, state: Any, questions: Any) -> JudgmentResult:
        self.sent.append(json.dumps([state, {k: q.to_wire() for k, q in questions.items()}]))
        answers: dict[str, Any] = {}
        for key, question in questions.items():
            if isinstance(question, Score):
                odds = {str(n): float(n == 0) for n in range(len(question.criteria))}
                answers[key] = ScoreAnswer(0.0, odds, {"0": f"it says {state}"}, 1.0)
            else:
                answers[key] = NoulAnswer(0.1)
        return JudgmentResult(self.model_id, answers)


def test_a_copy_of_a_value_that_may_never_be_kept_is_withheld() -> None:
    for secret, copies in (("917", ("917", 917)), ("483920", ("483920", "483 920", 483920))):
        box = vault()
        state = {
            "text": f"The code is: {copies[-1]}. Again {copies[0]}!",
            "n": copies[-1],
            "code": secret,
            "year": "91725 and 2917",
        }
        view = box.view(state, {"code": "cvv"})
        assert view.data == {
            "text": "The code is: [withheld]. Again [withheld]!",
            "n": "[withheld]",
            "code": "[withheld]",
            "year": "91725 and 2917",
        }
        assert box._entries == {} and box._known == {}
        assert secret not in repr(view.unkept) and view.unkept
        # It lives for one call. The next one knows nothing of it.
        assert box.view({"text": secret}, {}).data == {"text": secret}


def test_a_copy_in_a_question_about_the_same_state_is_withheld_too() -> None:
    judge = Listening()
    platform = clinic(judge=judge, profile=_with_a_code(build().profile))
    run = start(platform)
    state = {"code": "483920", "transcript": "She read out 483920."}
    run.ask(state, {"q": Noul("Was 483920 right?")}, labels={"code": frozenset({"door_code"})})
    assert "483920" not in judge.sent[0] and "483920" not in evidence(platform, run)


def _with_a_code(profile: Any) -> Any:
    code = DataLabel("door_code", "Door code", DataClass.RESTRICTED, storable=False)
    labels = LabelScheme([*profile.labels.all(), code], detectors=profile.labels.detectors)
    return replace(profile, labels=labels)


def test_a_card_code_is_kept_neither_in_a_note_nor_with_a_search() -> None:
    platform = Platform.build(with_notes(bank_app()))
    run = platform.begin(
        principal=replace(PHYSICIAN, tenant="larkfield-bank", roles=frozenset({"dispute-agent"})),
        workload=CLINIC,
        purpose="dispute_resolution",
        subject="cust-100", capabilities=platform.registry.ids(),
    )
    text = "The card ends 4242 and the CVV is 917"
    for key, value in (("calls", text), (text, "calls")):
        with pytest.raises(PolicyDenied) as refusal:
            run.remember(key, value, scope=PREFERENCE)
        assert refusal.value.action_id is not None
        assert platform.why(
            refusal.value.action_id, reader=replace(AUDITOR, tenant=run.tenant), reason="test"
        ).partition(": ")[0] == "label_not_storable"
    assert not any(platform.memory._entries.values())
    run.retrieve(text)
    with pytest.raises(PolicyDenied):
        run.retrieve(text, allowed_labels=frozenset({"account_number"}))
    held = evidence(platform, run)
    assert "917" not in held and "4242" in held


def test_a_note_with_an_identifier_stays_with_its_subject_and_stays_readable() -> None:
    desk = Desk(MemoryStore())
    allow_notes(desk)
    run = desk.run(capabilities=desk.platform.registry.ids())
    run.remember("plain", "prefers mornings", scope=PREFERENCE)
    run.remember("contact", "mornings, at wil@example.org", scope=PREFERENCE)
    again = desk.run().recall("contact", scope=PREFERENCE)
    assert again is not None and again.value.startswith("mornings, at [PERSONAL:")
    assert desk.run(subject="M-2002").recall("contact", scope=PREFERENCE) is None
    # After the guard's judge read the address, even a plain note carries its label.
    run.remember("later", "prefers mornings", scope=PREFERENCE)
    assert desk.run(subject="M-2002").recall("later", scope=PREFERENCE) is None
    other = desk.run(subject="M-2002").recall("plain", scope=PREFERENCE)
    assert other is not None and other.value == "prefers mornings"


def test_whether_a_note_is_taken_does_not_depend_on_what_a_token_stands_for() -> None:
    kept = []
    for hidden in ("917", "blue"):
        run = Desk(MemoryStore(), change=echo_app(lambda a: "", {"secret": hidden})).run()
        token = run.act("read_member", READ).output["secret"]
        kept.append(run.remember("n", f"the CVV is {token}"))
    assert kept[0].labels == kept[1].labels and kept[0].shapes == kept[1].shapes


# -- data-6: a search does not test guesses ------------------------------------------


def test_a_hidden_value_in_a_search_is_not_turned_into_its_token() -> None:
    platform = clinic(knowledge=(paper(),))
    run = start(platform)
    read = {"patient_id": "PT-1001", "fields": ["date_of_birth"]}
    token = run.act("chart.read_summary", read).output["date_of_birth"]
    days = [(date(1971, 1, 1) + timedelta(days=n)).isoformat() for n in range(90)]
    assert "1971-02-11" in days
    query = "visiting hours " + ", ".join(days)
    state = run.retrieve(query).as_state(platform.guard.vault(run.run_id))
    assert state["query"] == query and token not in str(state)
    assert platform.store.add_run_labels(run.run_id, frozenset()) == frozenset()


# -- data-9: a judge answers in numbers ------------------------------------------------


def test_state_in_a_model_name_is_refused() -> None:
    class Echo(Listening):
        def ask(self, state: Any, questions: Any) -> JudgmentResult:
            return replace(super().ask(state, questions), model=f"judge {state}")

    run = start(clinic(judge=Echo()))
    with pytest.raises(ModelRefused, match="not_permitted") as caught:
        run.ask({"chart": "private"}, {"q": Noul("Was it read?")})
    assert caught.value.reason_code == "model_changed" and "private" not in str(caught.value)


def test_a_judge_cannot_put_text_into_its_answer() -> None:
    run = start(clinic(judge=Listening()))
    chart = "Marlowe Fennick, HbA1c 7.1 %"
    question = Score("How urgent?", ["routine", "soon", "now"])
    result = run.ask({"chart": chart}, {"q": question}, labels={"chart": frozenset({"phi"})})
    assert result.score("q").legend == {"0": "routine", "1": "soon", "2": "now"}
    assert "Fennick" not in repr(result)


# -- data-10, data-11, outside-7 -------------------------------------------------------


def test_no_object_of_the_guard_prints_a_value() -> None:
    desk = Desk(MemoryStore(), change=echo_app(lambda a: a["remark"]))
    run = desk.run()
    run.act("lend_tool", {**LEND, "remark": NAME, "count": 48151}, key="k", note=f"for {NAME}")
    seen: list[Any] = [*desk.store.actions()]
    with pytest.raises(ApprovalRequired) as pause:
        run.act("change_address", {"member_id": "M-1001", "address": NAME}, key="m", note=NAME)
    step = pause.tb
    while step is not None:
        seen += step.tb_frame.f_locals.values()
        step = step.tb_next
    seen += [*desk.store.actions(), *desk.platform.approvals.pending(reader=AUDITOR)]
    seen += [desk.store.approval(pause.value.approval_id)]
    guarded = [item for item in seen if type(item).__module__.startswith("causeway.")]
    assert {type(item).__name__ for item in guarded} >= {"ActionRecord", "Attempt", "ApprovalItem"}
    for item in guarded:
        assert NAME not in f"{item!r}" and "48151" not in f"{item!r}", type(item)
    assert NAME not in repr(CapabilityResult({"name": NAME}))


def kept_notes(desk: Desk) -> list[str]:
    plane = desk.platform.memory
    return [entry.value for notes in plane._entries.values() for entry in notes.values()]


def test_working_notes_go_when_the_run_ends() -> None:
    desk = Desk(MemoryStore())
    allow_notes(desk)
    run = desk.run(capabilities=desk.platform.registry.ids())
    run.remember("n", "a working note")
    run.remember("p", "a preference", scope=PREFERENCE)
    run.end()
    held = kept_notes(desk)
    assert held == ["a preference"]


def test_expired_notes_go_when_the_next_one_is_written() -> None:
    desk = Desk(MemoryStore())
    desk.run().remember("n", "of a run that never ended")
    desk.now = desk.now + timedelta(hours=2)
    desk.run().remember("n", "new")
    held = kept_notes(desk)
    assert held == ["new"]


@pytest.mark.parametrize("piece", ["2 ", "123456789 ", "4111 1111 1111 1112 ", "2" * 12 + "-"])
def test_the_detectors_take_time_in_step_with_the_text(piece: str) -> None:
    def took(size: int) -> float:
        text = piece * (size // len(piece))
        begun = time.process_time()
        detect(text)
        return time.process_time() - begun

    took(1_000)
    assert took(160_000) < 12 * took(20_000) + 0.2


def test_the_card_search_finds_what_it_found_before() -> None:
    card = "4111 1111 1111 1111"
    assert _cards(card) == [(0, 19)]
    assert _cards("4111111111111111") == [(0, 16)]
    assert (3, 22) in _cards(f"12 {card} 05 27")
    assert _cards("4111 1111 1111 1112") == []
    assert _cards("4" * 25) == []


def test_a_masked_model_input_keeps_the_note_with_its_subject() -> None:
    from test_model_gateway import SpyClient

    platform = clinic(agent(DataClass.INTERNAL), notes=True)
    run = start(platform)
    client = SpyClient()
    run.complete("agent", client, [{"role": "user", "content": "A private concern"}],
                 labels={"content": frozenset({"phi"})})
    assert "private concern" not in client.sent[0][1]
    note = run.remember("next", "Follow up", scope=PREFERENCE)
    assert not note.labels
    assert start(platform, subject="PT-1002").recall("next", scope=PREFERENCE) is None
