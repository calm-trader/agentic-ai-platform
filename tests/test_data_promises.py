"""What the documents promise about data and evidence, attacked on a whole application.

Each test began as a script that broke the promise. They use the clinic as shipped, with
the real store, vault and gateways, because the gaps were between the parts.
"""

from __future__ import annotations

import itertools
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from apps.patient_access.app import (
    NURSE,
    PHYSICIAN,
    PRIVACY_OFFICER,
    RELEASE_DESK,
    WORKLOAD,
    build,
)
from apps.patient_access.scenarios import RELEASE_ARGUMENTS

from causeway.adapters.tools import dispatch
from causeway.authority.signer import HmacSigner
from causeway.cli import main
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import DataClass, Principal
from causeway.contracts.judgment import Noul
from causeway.contracts.risk import RiskTier
from causeway.errors import (
    ApprovalRequired,
    CausewayError,
    ContractViolation,
    EvidenceChainBroken,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
)
from causeway.evidence import (
    anchor,
    events,
    export_jsonl,
    forensic_package,
    hidden_values_written,
    history_for,
    reconstruct,
    verify_anchor,
    verify_jsonl,
)
from causeway.gateway.model_gateway import ModelReply, ModelUnavailable
from causeway.knowledge.retrieval import Chunk
from causeway.registry.models import ModelCard, ModelCatalog, ModelKind, Validation
from causeway.sdk import NOBODY, Daily, Nobody, Platform
from causeway.sdk.platform import offline_catalog
from causeway.sdk.run import AgentRun
from causeway.stores import SqliteStore

PHI = frozenset({"phi"})
READ, SEND = "chart.read_summary", "patient.send_portal_message"
RELEASE = "records.release_to_third_party"
BIRTH_DATE = "1971-02-11"
SIGNER = HmacSigner({"k1": bytes(range(32))}, "k1")


def start(platform: Platform, *tools: str, subject: str | Nobody = "PT-1001") -> AgentRun:
    return platform.begin(
        principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment",
        capabilities=frozenset(tools), subject=subject,
    )


def release_run(clinic: Platform) -> AgentRun:
    return clinic.begin(
        principal=RELEASE_DESK, workload=WORKLOAD, purpose="authorized_disclosure",
        capabilities=frozenset({RELEASE}), subject="PT-1001",
    )


def ref(platform: Platform, subject: str = "PT-1001") -> str:
    return events.subject_ref(platform.signer, tenant=PHYSICIAN.tenant, subject=subject)


def told(platform: Platform, subject: str = "PT-1001") -> list[tuple[str, str]]:
    return [(e.on_behalf_of, e.kind) for e in history_for(platform.store, ref(platform, subject))]


def same_run() -> dict[str, Any]:
    return dict(
        workload=WORKLOAD, purpose="treatment", run_id="run_" + "7" * 26,
        capabilities=frozenset({READ}),
    )


def cleared_for(labels: frozenset[str], **changes: Any) -> Platform:
    """The clinic, with an agent model that may read ``labels`` in clear."""
    spec = replace(build(), agent_model="agent", **changes)
    (offline,) = offline_catalog(spec).all()
    agent = ModelCard(
        id="agent",
        kind=ModelKind.SYSTEM_TWO,
        version="1",
        provider="test",
        max_call_tokens=offline.max_call_tokens,
        validation=Validation("check", 1, "desk", date.min, date.max),
        serves=frozenset({"agent"}),
        permitted_labels=labels,
        agreements=offline.agreements,
    )
    return Platform.build(spec, catalog=ModelCatalog([offline, agent]))


# -- history names everyone and everything -------------------------------------


def test_history_lists_what_a_judge_was_shown_and_what_was_read_from_memory() -> None:
    clinic = Platform.build(build())
    run = start(clinic, READ)
    run.ask({"chart": "Marlowe Fennick"}, {"q": Noul("Urgent?")},
            labels={"chart": PHI}, risk_tier=RiskTier.R1_INTERNAL_READ)
    run.remember("note", "Fennick is diabetic")
    run.recall("note")
    assert told(clinic) == [
        ("dr-okonedo", "shown_to_model"), ("dr-okonedo", "accessed"),
    ]
    assert told(clinic, "PT-1002") == []


def test_history_lists_an_ordinary_model_and_the_judge_the_guard_asks() -> None:
    clinic = cleared_for(frozenset())
    run = start(clinic, SEND)

    class Writer:
        def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> ModelReply:
            return ModelReply("ok", served_by=model_id)

    context = run._context(RiskTier.R1_INTERNAL_READ)
    clinic.models.complete(
        context,
        clinic.guard.vault(run.run_id),
        "agent",
        Writer(),
        [{"role": "user", "content": "hello"}],
        {},
    )
    assert told(clinic) == [("dr-okonedo", "shown_to_model")]
    dispatch(run, "patient_send_portal_message", _message("Please call us."), "m1")
    assert [kind for _, kind in told(clinic)].count("shown_to_model") == 2


def test_history_says_which_model_and_whether_it_answered() -> None:
    clinic = cleared_for(frozenset())
    run = start(clinic, READ)

    class Broken:
        def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> ModelReply:
            raise ConnectionError("no route")

    context = run._context(RiskTier.R1_INTERNAL_READ)
    vault = clinic.guard.vault(run.run_id)
    with pytest.raises(ModelUnavailable):
        clinic.models.complete(context, vault, "agent", Broken(), [{"role": "user"}], {})
    run.ask({"chart": "Marlowe Fennick"}, {"q": Noul("Urgent?")},
            labels={"chart": PHI}, risk_tier=RiskTier.R1_INTERNAL_READ)
    failed, answered = history_for(clinic.store, ref(clinic))
    assert (failed.kind, answered.kind) == ("may_have_been_shown_to_model", "shown_to_model")
    for entry, model in ((failed, "agent"), (answered, clinic.models.judge_model_id)):
        card = clinic.catalog.get(model)
        assert (entry.model_id, entry.model_version, entry.provider) == (
            card.id, card.version, card.provider
        )


def test_nothing_found_is_not_an_access() -> None:
    clinic = Platform.build(build())
    run = start(clinic, READ)
    assert run.recall("nothing") is None
    assert run.retrieve("nothing at all").chunks == ()
    assert told(clinic) == []


def test_a_run_about_nobody_cannot_read_or_mark_a_patients_history() -> None:
    clinic = Platform.build(build())
    run = start(clinic, READ, subject=NOBODY)
    run.ask({"x": "before"}, {"q": Noul("Fine?")}, risk_tier=RiskTier.R1_INTERNAL_READ)
    with pytest.raises(PolicyDenied, match="begin with subject=") as refused:
        run.act(READ, {"patient_id": "PT-1001"})
    assert refused.value.reason_code == "subject_missing"
    assert told(clinic) == []
    run.ask({"x": "after"}, {"q": Noul("Fine?")}, risk_tier=RiskTier.R1_INTERNAL_READ)
    assert told(clinic) == []


# -- history and reconstruction come from the chain, not from tables or indexes --


@pytest.fixture
def lived(tmp_path: Path) -> Iterator[tuple[Path, Platform, Any, str]]:
    path = tmp_path / "clinic.db"
    clinic = Platform.build(build(), store=SqliteStore(path), signer=SIGNER)
    run = start(clinic, READ)
    run.act(READ, {"patient_id": "PT-1001"})
    held = anchor(clinic.store, clinic.signer)
    clinic.close()
    yield path, clinic, held, run.run_id


def test_an_edited_table_of_actions_does_not_change_who_acted(lived: Any) -> None:
    path, clinic, held, run_id = lived
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE actions SET body = replace(body, 'dr-okonedo', 'nurse-tamsin')")
        db.commit()
    with closing(SqliteStore(path)) as store:
        verify_anchor(store, held, clinic.signer)
        assert [e.on_behalf_of for e in history_for(store, ref(clinic))] == ["dr-okonedo"]
        assert reconstruct(store, run_id).principal_id == "dr-okonedo"
        package = forensic_package(store, run_id, reader=PRIVACY_OFFICER, reason="incident")
        assert "working records disagree" in json.dumps(package, default=str)
        with pytest.raises(EvidenceChainBroken, match="working records disagree"):
            store.verify()
    assert main(["evidence", "verify", "--store", str(path)]) == 1


def test_an_emptied_index_hides_nothing(lived: Any) -> None:
    path, clinic, held, run_id = lived
    script = "PRAGMA writable_schema = OFF;"
    for name, column in (("events_subject", "subject_ref"), ("events_run", "run_id")):
        script += (
            f"DROP INDEX {name}; CREATE INDEX {name} ON events ({column}) WHERE sequence < 0;"
            "PRAGMA writable_schema = ON;"
            f"UPDATE sqlite_schema SET sql = 'CREATE INDEX {name} ON events ({column})'"
            f" WHERE name = '{name}'; PRAGMA writable_schema = OFF;"
        )
    with closing(sqlite3.connect(path)) as db:
        db.executescript(script)
    with closing(SqliteStore(path)) as store:
        verify_anchor(store, held, clinic.signer)
        assert store.events(run_id=run_id) == ()  # the attack works on the query
        assert len(history_for(store, ref(clinic))) == 1
        assert len(reconstruct(store, run_id).timeline) == 6
        package = forensic_package(store, run_id, reader=PRIVACY_OFFICER, reason="incident")
        assert package["event_count"] == 6


# -- one run id, one person ----------------------------------------------------


@pytest.mark.parametrize(
    ("who", "subject"),
    [
        (NURSE, "PT-1001"),
        (PHYSICIAN, "PT-1002"),
        (PHYSICIAN, NOBODY),
        (replace(PHYSICIAN, tenant="another-clinic"), "PT-1001"),
    ],
)
def test_a_run_id_in_use_is_refused_to_anyone_else(who: Principal, subject: str | Nobody) -> None:
    app = build()
    clinic = Platform.build(replace(app, tenants=app.tenants | {"another-clinic"}))
    asked = same_run()
    clinic.begin(principal=PHYSICIAN, subject="PT-1001", **asked)
    before = len(clinic.store.events())
    with pytest.raises(ContractViolation, match="run id: original details differ: reopen"):
        clinic.begin(principal=who, subject=subject, **asked)
    assert len(clinic.store.events()) == before
    clinic.begin(principal=PHYSICIAN, subject="PT-1001", **asked)


def test_two_people_who_ask_at_the_same_moment_do_not_share_a_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second one looks before the first has written, and finds the id free."""
    clinic = Platform.build(build())
    asked = same_run()
    begin = clinic._store.begin_run

    def claim_first(*args: Any, **kwargs: Any) -> None:
        monkeypatch.setattr(clinic._store, "begin_run", begin)
        clinic.begin(principal=PHYSICIAN, subject="PT-1001", **asked)
        begin(*args, **kwargs)

    monkeypatch.setattr(clinic._store, "begin_run", claim_first)
    with pytest.raises(ContractViolation, match="run id: original details differ: reopen"):
        clinic.begin(principal=NURSE, subject="PT-1001", **asked)


def test_the_id_of_the_platform_is_nobodys_run() -> None:
    with pytest.raises(ContractViolation, match="turn a key of your own into one with Platform"):
        Platform.build(build()).begin(
            principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment",
            run_id=events.PLATFORM, subject="PT-1001", capabilities=frozenset({READ}),
        )


# -- errors carry nothing -------------------------------------------------------


def _chain(error: BaseException | None) -> str:
    """Everything an error tracker would print."""
    said, seen = "", set[int]()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        said += repr(error)
        error = error.__cause__ or error.__context__
    return said


def _fails(*_: Any) -> Any:
    raise ValueError("could not load Marlowe Fennick")


def _did_not_run(*_: Any) -> Any:
    raise NotExecuted("Marlowe Fennick is locked")


def _not_a_result(*_: Any) -> Any:
    return "Marlowe Fennick"


@pytest.mark.parametrize("handler", [_fails, _did_not_run, _not_a_result])
def test_a_handlers_error_is_not_on_the_exception(handler: Any) -> None:
    spec = build()
    changed = tuple(replace(c, handler=handler) if c.id == READ else c for c in spec.capabilities)
    clinic = Platform.build(replace(spec, capabilities=changed))
    with pytest.raises((OutcomeUnknown, NotExecuted)) as caught:
        start(clinic, READ).act(READ, {"patient_id": "PT-1001"})
    assert "Fennick" not in _chain(caught.value)
    assert caught.value.__context__ is None


@pytest.mark.parametrize("part", ["facts", "broker", "judge", "preview", "policy"])
def test_no_other_part_puts_its_error_on_the_exception(
    part: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    clinic = Platform.build(build())
    guard: Any = clinic.guard
    if part == "facts":
        for provider in clinic.spec.fact_providers:
            monkeypatch.setattr(type(provider), "fetch", _fails)
    elif part == "broker":
        monkeypatch.setattr(guard._credentials, "mint", _fails)
    elif part == "judge":
        judge = SimpleNamespace(ask=_fails, model_id=clinic.models.judge_model_id)
        monkeypatch.setattr(clinic.models, "_judge", judge)
    elif part == "policy":
        monkeypatch.setattr(clinic.policy, "evaluate", _fails)
    else:
        kept = clinic.registry.get(RELEASE)
        monkeypatch.setitem(clinic.registry._by_id, RELEASE, replace(kept, preview=_fails))
    run = release_run(clinic)
    with pytest.raises(CausewayError) as caught:
        if part == "broker":
            start(clinic, READ).act(READ, {"patient_id": "PT-1001"})
        else:
            run.act(RELEASE, RELEASE_ARGUMENTS, key="k-1")
    assert not isinstance(caught.value, ApprovalRequired)
    assert "Fennick" not in _chain(caught.value)
    assert caught.value.__context__ is None


# -- an export says only what an export says ------------------------------------


@pytest.mark.parametrize(
    "tamper",
    [
        lambda line: json.dumps(json.loads(line) | {"certified_by": "nobody"}),
        lambda line: line.replace('{"events":', '{"events":999,"events":', 1),
        lambda line: line.replace(",", ", ", 1),
    ],
)
def test_an_export_header_with_more_in_it_does_not_verify(tamper: Any, tmp_path: Path) -> None:
    clinic = Platform.build(build())
    start(clinic, READ)
    held = anchor(clinic.store, clinic.signer)
    file = tmp_path / "chain.jsonl"
    export_jsonl(clinic.store, file)
    assert verify_jsonl(file, held=held, signer=clinic.signer) == clinic.store.head()
    first, *rest = file.read_text().splitlines()
    assert tamper(first) != first
    file.write_text("\n".join([tamper(first), *rest]) + "\n")
    with pytest.raises(EvidenceChainBroken):
        verify_jsonl(file, held=held, signer=clinic.signer)


# -- a retrieved document keeps its label ---------------------------------------


NOTE = Chunk(
    id="n1",
    text="Visit note: Marlowe Fennick reports relapse",
    source_id="ehr",
    source_version="1",
    owner="clinic",
    classification=DataClass.REGULATED,
    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    tenant=PHYSICIAN.tenant,
    subject="PT-1001",
    label="phi", read_via=READ,
    purposes=frozenset({"treatment"}),
)


def test_the_caller_cannot_choose_to_see_a_label_the_model_is_not_cleared_for() -> None:
    clinic = Platform.build(replace(build(), knowledge=(NOTE,)))
    run = start(clinic, READ)
    with pytest.raises(PolicyDenied) as refusal:
        run.retrieve("visit relapse", allowed_labels=PHI)
    assert refusal.value.reason_code == "label_not_cleared"
    assert clinic.store.events(run_id=run.run_id)[-1].payload["returned"] == 0
    assert told(clinic) == []


def test_clear_text_from_a_document_marks_the_run_and_what_it_writes_down() -> None:
    clinic = cleared_for(PHI, knowledge=(NOTE,))
    run = start(clinic, READ)
    (hit,) = run.retrieve("visit relapse", allowed_labels=PHI).chunks
    assert clinic.store.add_run_labels(run.run_id, frozenset()) == PHI
    # In its own words, too: the vault cannot know them, and the mark does not need to.
    for text in (hit.text, "the patient had a relapse"):
        assert run.remember("handoff", text).labels == PHI
        other = start(clinic, READ, subject="PT-1002")
        assert other.recall("handoff") is None


def test_a_document_read_in_clear_does_not_reach_a_model_that_may_not_see_it() -> None:
    clinic = cleared_for(PHI, knowledge=(NOTE,))
    asked: list[Any] = []

    class Judge:
        model_id = "offline-judge"

        def ask(self, state: Any, questions: Any) -> Any:
            asked.append(state)
            raise AssertionError("must not be asked")

    catalog: Any = clinic.models._catalog
    (offline,) = [c for c in catalog.all() if c.id == clinic.models.judge_model_id]
    clinic.models._catalog = ModelCatalog(
        [replace(offline, permitted_labels=frozenset()), catalog.get("agent")]
    )
    clinic.models._judge = Judge()
    run = start(clinic, READ)
    (hit,) = run.retrieve("visit relapse", allowed_labels=PHI).chunks
    with pytest.raises(CausewayError):
        run.ask({"note": hit.text}, {"q": Noul("Urgent?")}, risk_tier=RiskTier.R1_INTERNAL_READ)
    assert asked == []


# -- opening a packet is on file -------------------------------------------------


@pytest.fixture
def waiting() -> tuple[Platform, AgentRun, ApprovalRequired]:
    clinic = Platform.build(build())
    run = release_run(clinic)
    with pytest.raises(ApprovalRequired) as pause:
        run.act(RELEASE, RELEASE_ARGUMENTS, key="k-1")
    return clinic, run, pause.value


def test_whoever_opens_a_packet_is_in_the_persons_history(waiting: Any) -> None:
    clinic, _, pause = waiting
    before = told(clinic)
    item = clinic.approvals.look(pause.approval_id, reader=PRIVACY_OFFICER, reason="to decide")
    assert item.packet.subject == "PT-1001"
    assert told(clinic) == [*before, ("privacy-yun", "opened_for_review")]
    opened = clinic.store.events()[-1]
    assert "to decide" not in str(opened.payload)
    detail = clinic.store.protected(
        str(opened.protected_ref), reader=PRIVACY_OFFICER, reason="audit"
    )
    assert detail == {"reason": "to decide"}


@pytest.mark.parametrize(("reader", "reason"), [("", "why"), ("who", " ")])
def test_a_packet_is_not_opened_without_a_name_and_a_reason(
    waiting: Any, reader: str, reason: str
) -> None:
    clinic, _, pause = waiting
    before = len(clinic.store.events())
    with pytest.raises(ContractViolation):
        clinic.approvals.look(
            pause.approval_id, reader=replace(PRIVACY_OFFICER, id=reader), reason=reason
        )
    assert len(clinic.store.events()) == before


def test_a_queue_shows_nothing_about_the_person(waiting: Any) -> None:
    clinic, _, pause = waiting
    packet = clinic.store.approval(pause.approval_id)[0].packet
    (line,) = clinic.approvals.pending(reader=PRIVACY_OFFICER)
    for value in (*packet.arguments.values(), packet.subject, *packet.preview.values()):
        assert str(value) not in repr(line)
    assert line.approval_id == pause.approval_id


def test_nobody_votes_on_a_packet_they_did_not_open(waiting: Any) -> None:
    clinic, _, pause = waiting
    item = clinic.store.approval(pause.approval_id)[0]
    officer = replace(PRIVACY_OFFICER, authenticated_at=clinic.clock())
    clinic.approvals.look(
        pause.approval_id, reader=replace(officer, id="somebody-else"), reason="curious"
    )
    ballot = {
        "approval_id": pause.approval_id,
        "approver": officer,
        "outcome": DecisionOutcome.APPROVED,
        "packet_digest": item.packet_digest,
        "now": clinic.clock(),
    }
    with pytest.raises(ContractViolation, match="has not opened"):
        clinic.approvals.vote(**ballot)
    assert clinic.store.approval(pause.approval_id)[1] == ()
    clinic.approvals.look(pause.approval_id, reader=officer, reason="to decide")
    clinic.approvals.vote(**ballot)
    assert len(clinic.store.approval(pause.approval_id)[1]) == 1


# -- a right guess is not confirmed ----------------------------------------------


def _message(body: str, patient: str = "PT-1001") -> dict[str, str]:
    return {"patient_id": patient, "channel": "patient-portal", "body": body}


def _said(answer: dict[str, Any]) -> dict[str, Any]:
    """What the agent can tell from an answer, without ids that always differ."""
    return {k: v for k, v in answer.items() if k not in ("action_id", "external_ref")}


def test_two_hundred_guesses_at_a_withheld_medication_teach_nothing() -> None:
    clinic = Platform.build(replace(build(), daily=Daily(runs=201)))
    run = start(clinic, "chart.read_part2_record", subject="PT-1002")
    seen = dispatch(run, "chart_read_part2_record", {"patient_id": "PT-1002"}, "1")["output"]
    assert seen["part2_medications"] == "[withheld]"
    drugs = ["Examplin", "Samplestat", "Dormivane", "Placidon", "Calmazole"]
    guesses = [
        f"{drug} {dose} mg, {how}"
        for drug, dose, how in itertools.product(drugs, range(1, 21), ("daily", "twice a day"))
    ]
    assert len(guesses) == 200 and "Placidon 8 mg, daily" in guesses
    answers = []
    for number, guess in enumerate(guesses):
        run = start(clinic, "chart.read_part2_record", SEND, subject="PT-1002")
        dispatch(run, "chart_read_part2_record", {"patient_id": "PT-1002"}, "1")
        sent = dispatch(
            run, "patient_send_portal_message", _message(guess, "PT-1002"), f"m{number}"
        )
        kept = run.remember("n", guess)
        back = run.recall("n")
        assert back is not None
        answers.append((_said(sent), kept.labels, kept.value == guess, back.value == guess))
    assert all(answer == answers[0] for answer in answers)


def test_no_birth_date_can_be_found_with_notes() -> None:
    clinic = Platform.build(build())
    run = start(clinic, READ)
    token = run.act(READ, {"patient_id": "PT-1001", "fields": ["date_of_birth"]}).output[
        "date_of_birth"
    ]
    assert token.startswith("[PHI:")
    days = [(date(1970, 1, 1) + timedelta(n)).isoformat() for n in range(800)]
    assert BIRTH_DATE in days
    for text in ("\n".join(days), BIRTH_DATE, "1980-01-01"):
        note = run.remember("n", text)
        back = run.recall("n")
        assert back is not None
        assert (note.labels, note.value, back.value) == (frozenset(), text, text)
    # The match is on file, for a person, and only there.
    (row,) = hidden_values_written(clinic.store)
    assert (row.principal_id, row.subject_ref, row.times) == ("dr-okonedo", ref(clinic), 2)
    found = [e for e in clinic.store.events() if e.event_type == events.HIDDEN_VALUE_WRITTEN]
    assert "phi" not in str([e.payload for e in found]).lower()


def test_the_token_of_a_note_cannot_be_compared_with_the_token_of_a_value() -> None:
    """In a marked run every note comes back as a token. Equal tokens would be a yes."""
    clinic = Platform.build(build())
    run = start(clinic, READ)
    token = run.act(READ, {"patient_id": "PT-1001", "fields": ["date_of_birth"]}).output[
        "date_of_birth"
    ]
    clinic.store.add_run_labels(run.run_id, PHI)
    run.remember("n", BIRTH_DATE)
    back = run.recall("n")
    assert back is not None
    assert back.value.startswith("[PHI:") and back.value != token


def test_a_model_does_not_get_its_own_right_guess_back_as_a_token() -> None:
    clinic = cleared_for(frozenset())
    run = start(clinic, READ)
    run.act(READ, {"patient_id": "PT-1001", "fields": ["date_of_birth"]})
    sent: list[Any] = []

    class Writer:
        def complete(self, model_id: str, messages: Any, *, max_tokens: int) -> ModelReply:
            sent.append(messages)
            return ModelReply("ok", served_by=model_id)

    context = run._context(RiskTier.R1_INTERNAL_READ)
    messages = [
        {"role": "assistant", "content": f"Is it {BIRTH_DATE}?"},
        {"role": "tool", "content": f"born {BIRTH_DATE}"},
    ]
    vault = clinic.guard.vault(run.run_id)
    clinic.models.complete(context, vault, "agent", Writer(), messages, {})
    ((own, from_a_tool),) = sent
    assert own["content"] == f"Is it {BIRTH_DATE}?"
    # What did not come from the model is still masked for a model that may not see it.
    assert BIRTH_DATE not in from_a_tool["content"]


def test_a_guess_does_not_raise_the_mark_of_the_run() -> None:
    """The guard's judge is cleared here. That it saw the guess must not show either."""
    clinic = Platform.build(build())
    marks = []
    for text in ("Born 1971-02-11?", "Born 1980-01-01?"):
        run = start(clinic, READ, SEND)
        run.act(READ, {"patient_id": "PT-1001", "fields": ["date_of_birth"]})
        dispatch(run, "patient_send_portal_message", _message(text), "m1")
        marks.append(clinic.store.add_run_labels(run.run_id, frozenset()))
    assert marks[0] == marks[1]


def shows_but_does_not_send() -> Platform:
    """The agent model may read a chart in clear. A message may not hold any of it."""
    capabilities = tuple(
        replace(
            capability,
            labels=frozenset(),
            arguments=tuple(replace(a, accepts_labels=frozenset()) for a in capability.arguments),
        )
        if capability.id == SEND
        else capability
        for capability in build().capabilities
    )
    return cleared_for(PHI, capabilities=capabilities)


def test_a_value_shown_in_clear_still_cannot_leave() -> None:
    clinic = shows_but_does_not_send()
    with pytest.raises(ApprovalRequired):  # the same message, from a run that read nothing
        start(clinic, SEND).act(SEND, _message("in other words"), key="m0")
    run = start(clinic, READ, SEND)
    name = str(run.act(READ, {"patient_id": "PT-1001"}).output["name"])
    assert name == "Marlowe Fennick"
    for key, body in (("m1", f"Dear {name}"), ("m2", "in other words")):
        with pytest.raises(PolicyDenied):
            run.act(SEND, _message(body), key=key)
    assert hidden_values_written(clinic.store) == ()


def test_a_value_learned_after_its_text_was_read_marks_the_run() -> None:
    """The agent has read the name in a plain field. Only later is it known as protected."""
    clinic = Platform.build(build())
    run = start(clinic, READ)
    vault = clinic.guard.vault(run.run_id)
    vault.view({"list": "next: Marlowe Fennick, 9:00"}, {})
    assert clinic.store.add_run_labels(run.run_id, frozenset()) == frozenset()
    vault.view({"name": "Marlowe Fennick"}, {"name": "phi"})
    assert clinic.store.add_run_labels(run.run_id, frozenset()) == PHI


@pytest.mark.parametrize("reader", ["parent", "child"])
def test_a_run_and_what_it_starts_are_one_reader(reader: str) -> None:
    clinic = shows_but_does_not_send()
    parent = start(clinic, READ, SEND)
    child = parent.spawn(capabilities=frozenset({READ, SEND}))
    first, second = (parent, child) if reader == "parent" else (child, parent)
    name = str(first.act(READ, {"patient_id": "PT-1001"}).output["name"])
    assert name == "Marlowe Fennick"
    with pytest.raises(PolicyDenied):
        second.act(SEND, _message(f"Dear {name}"), key="m1")


def test_question_tables() -> None:
    from causeway.errors import ValidationFailed
    from causeway.judgment import OfflineSystemOne

    class Watch(OfflineSystemOne):
        def ask(self, state: Any, questions: Any) -> Any:
            assert "Robin Vale" not in str(state)
            return super().ask(state, questions)

    with Platform.build(build(), judge=Watch()) as platform:
        run = start(platform, READ)
        questions = {"q": Noul("Is this urgent?")}
        with pytest.raises(ValidationFailed, match="duplicate key"):
            run.ask({"paid": {"4111 1111 1111 1111": 10, "5500 0000 0000 0004": 20}}, questions,
                    risk_tier=RiskTier.R1_INTERNAL_READ)
        assert run.model_use.calls == 0
        run.ask({"pay": {"Robin Vale": 20}, "memo": "Robin Vale called"}, questions,
                labels={"pay": frozenset({"credential"})}, risk_tier=RiskTier.R1_INTERNAL_READ)
        assert run.model_use.calls == 1
