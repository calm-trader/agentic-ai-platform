"""Platform calls through ordinary provider clients and a catalogue fixed at startup."""

from dataclasses import dataclass, replace

import pytest

from causeway.authority import HmacSigner
from causeway.contracts.delegation import Constraints
from causeway.contracts.identity import DataClass
from causeway.contracts.judgment import Choice, Score
from causeway.contracts.risk import RiskTier
from causeway.errors import JudgmentUnavailable, LimitReached
from causeway.gateway.model_gateway import ModelReply, ModelUnavailable
from causeway.judgment import HostedSystemOne
from causeway.knowledge import Chunk
from causeway.registry.models import ModelCard, ModelCatalog, ModelKind, ModelRefused
from causeway.sdk import Platform
from causeway.sdk.app import Daily
from causeway.sdk.platform import offline_catalog
from causeway.stores import MemoryStore, SqliteStore
from guard_kit import AUDITOR, CLERK, KEY, NOW, Desk
from test_true_numbers import QUESTION, SAY, Writer, begin, library

RISK = RiskTier.R1_INTERNAL_READ
LABELS = frozenset({"personal"})
ALL = Constraints(data_classes=frozenset(c.value for c in DataClass))


def platform(store, *, agent=False, judge=None):
    spec = Desk(MemoryStore()).platform.spec
    card, = offline_catalog(spec).all()
    if agent == "explicit":
        spec = replace(spec, agent_model=card.id)
    else:
        spec = replace(spec, agent_model="writer" if agent else None)
        card = replace(card, allowed_data_classes=None,
                       permitted_labels=LABELS if agent else frozenset())
    writer = ModelCard("writer", "1", "local", kind=ModelKind.SYSTEM_TWO, max_call_tokens=1000,
                       serves=frozenset({"writer"}), permitted_labels=LABELS)
    return Platform.build(spec, catalog=ModelCatalog([card, writer]), clock=lambda: NOW,
                          store=store, judge=judge, signer=HmacSigner({"k1": KEY}, "k1"))


def ask_record(run, field):
    questions = {**QUESTION, "rank": Score("How?", ["low", "high"]),
                 "where": Choice("Which?", {"first": None, "second": None})}
    result = run.ask({"record": {field: "Read on Monday"}}, questions,
                     labels={"record": LABELS}, risk_tier=RISK)
    assert result.choice("where").choice == "first"
    assert run.ask("hello", QUESTION, risk_tier=RISK).noul("q")
    assert run.model_use.calls == 2


def test_ordinary(store):
    ask_record(begin(platform(store)), "status")


@pytest.mark.parametrize("field", ["instructions", "criteria"])
def test_structural(store, field):
    run = begin(platform(store))
    try:
        ask_record(run, field)
    except KeyError as exc:
        pytest.fail(f"framework field masked as data {exc}")
    for questions in ({field: QUESTION["q"]},
                      {"q": Choice("Which?", {field: None, "other": None})}):
        with pytest.raises(ModelRefused) as exc:
            run.ask("hello", questions, risk_tier=RISK)
        assert exc.value.reason_code == "protected_value_in_question_key"
    assert run.model_use.calls == 2


def page(level, label="personal"):
    return Chunk("guide" if label else "other", "Weekly rota", "desk", "1", "team", level, NOW,
                 tenant=CLERK.tenant, subject="M-1001", read_via="read_member", label=label,
                 purposes=frozenset({"lending"}))


def test_minimum(store):
    app = platform(store, agent=True)
    app.retrieval.ingest(page(DataClass.RESTRICTED))
    run = begin(app, constraints=ALL)
    assert len(run.retrieve("rota", allowed_labels=LABELS).chunks) == 1
    assert run.complete("writer", Writer(6, 2), SAY).text == "fine"
    assert run.ask("hello", QUESTION, risk_tier=RISK).noul("q")


def test_stronger(store):
    app = platform(store, agent=True)
    app.retrieval.ingest(page(DataClass.REGULATED))
    run = begin(app, constraints=ALL)
    assert not run.retrieve("rota", allowed_labels=LABELS).chunks
    assert run.complete("writer", Writer(6, 2), SAY).text == "fine"


@pytest.mark.parametrize("reverse", [False, True])
def test_mixed(store, reverse):
    app = platform(store, agent="explicit")
    pages = [page(DataClass.RESTRICTED), page(DataClass.CONFIDENTIAL, None)]
    for chunk in reversed(pages) if reverse else pages:
        app.retrieval.ingest(chunk)
    run = begin(app, constraints=ALL)
    assert len(run.retrieve("rota", allowed_labels=LABELS).chunks) == 2
    client = Writer()
    with pytest.raises(ModelRefused):
        begin(app).complete("writer", client, SAY)
    assert not client.calls


def test_restart(tmp_path):
    path = tmp_path / "reader.db"
    with platform(SqliteStore(path), agent=True) as app:
        app.retrieval.ingest(page(DataClass.RESTRICTED))
        run = begin(app, constraints=ALL)
        assert run.retrieve("rota", allowed_labels=LABELS).chunks
    with platform(SqliteStore(path), agent=True) as other:
        again = begin(other, run_id=run.run_id, constraints=ALL)
        assert again.complete("writer", Writer(6, 2), SAY).text == "fine"


@dataclass(frozen=True)
class Traced(ModelReply):
    trace: str = "local"


class Text(str):
    pass


class Client:
    def __init__(self, make):
        self.make, self.calls = make, []

    def complete(self, name, messages, *, max_tokens):
        self.calls.append(name)
        return self.make(name)


def test_trace(store):
    client = Client(lambda name: Traced(Text("Café\n受付"), 7, 2, served_by=Text(name)))
    run = begin(library(store, fallbacks=("spare",)))
    try:
        reply = run.complete("writer", client, SAY)
    except ModelUnavailable:
        pytest.fail("an ordinary reply subclass was lost")
    assert client.calls == ["writer"] and run.model_use.tokens == 9
    assert type(reply) is ModelReply and type(reply.text) is type(reply.served_by) is str
    assert reply.text == "Café\n受付"


def refusal(store):
    event, = (e for e in store.events() if e.event_type == "model.refused")
    return store.protected(event.protected_ref, reader=AUDITOR, reason="check model accounting")


@pytest.mark.parametrize("text,read,wrote,known", [
    (None, 6, 2, (6, 2)), ("private", 6, "two", (6, None)), ("private", True, 0, (None, 0)),
])
def test_bad_reply(store, text, read, wrote, known):
    run = begin(library(store))
    with pytest.raises(ModelUnavailable):
        run.complete("writer", Client(lambda name: Traced(text, read, wrote, served_by=name)), SAY)
    detail = refusal(store)
    assert "private" not in str(detail)
    assert (detail.get("input_tokens"), detail.get("output_tokens")) == known
    assert run.model_use.tokens == 1000


@pytest.mark.parametrize("wrote", [2, "two"])
def test_unnamed(store, wrote):
    app = library(store, fallbacks=("spare",), daily=Daily(model_tokens=2100))
    run = begin(app)
    client = Client(lambda name: ModelReply("private", 1250, wrote, served_by=""))
    with pytest.raises(ModelUnavailable) as exc:
        run.complete("writer", client, SAY)
    assert "served_by" in exc.value.detail and client.calls == ["writer"]
    assert run.model_use.tokens == (1252 if wrote == 2 else 1250)
    assert refusal(store)["input_tokens"] == 1250
    with pytest.raises(LimitReached):
        begin(app).complete("writer", client, SAY)
    assert client.calls == ["writer"]


def test_hosted(store):
    class Endpoint:
        def system_one(self, **kwargs):
            return {"model": "offline-judge", "answers": {},
                    "usage": {"input_tokens": 33, "output_tokens": 2}}

    run = begin(platform(store, judge=HostedSystemOne(client=Endpoint())))
    with pytest.raises(JudgmentUnavailable):
        run.ask("hello", QUESTION, risk_tier=RISK)
    detail = refusal(store)
    assert (detail.get("input_tokens"), detail.get("output_tokens")) == (33, 2)
    assert run.model_use.tokens == 10000


def test_judge_trace(store):
    from causeway.contracts.judgment import JudgmentResult, NoulAnswer, Usage
    from causeway.judgment import OfflineSystemOne

    @dataclass(frozen=True)
    class Meter(Usage):
        trace: str = "private"

    @dataclass(frozen=True)
    class Response(JudgmentResult):
        trace: str = "private"

    class Judge(OfflineSystemOne):
        def ask(self, state, questions):
            return Response(Text(self.model_id), {"q": NoulAnswer(.8)}, Meter(11, 5))

    run = begin(platform(store, judge=Judge()))
    result = run.ask("hello", QUESTION, risk_tier=RISK)
    assert type(result) is JudgmentResult and type(result.usage) is Usage
    assert run.model_use.tokens == 16 and result.usage == Usage(11, 5)
