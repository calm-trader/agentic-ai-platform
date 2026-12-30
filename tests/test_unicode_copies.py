"""W77. A copy carries the same label in both Unicode spellings."""

from typing import Any
from unicodedata import normalize

import pytest
from apps.patient_access.app import build
from tests.protect_support import vault
from tests.test_data_promises import READ, start

from causeway.contracts.judgment import Noul
from causeway.contracts.risk import RiskTier
from causeway.judgment import OfflineSystemOne
from causeway.protect.detect import detect
from causeway.sdk import Platform


@pytest.mark.parametrize("name", ["Étoile", "Café", "ﬁancé", "한글문서", "Diḉa", "Sêń"])
@pytest.mark.parametrize("reverse", [False, True])
def test_original_span(name: str, reverse: bool) -> None:
    normal = normalize("NFC", name)
    expanded = normalize("NFD", name)
    labelled, copy = (expanded, normal) if reverse else (normal, expanded)
    box = vault()
    text = f"ﬁ: {copy}, then {copy}!"
    view = box.protect_tree({"note": text, "patient": labelled}, {"patient": "phi"})
    token = box.protect(copy, "phi")
    assert view["note"] == f"ﬁ: {token}, then {token}!"
    assert box.resolve_tree(view)[0] == {"note": text, "patient": labelled}


def test_different_words() -> None:
    box = vault()
    box.protect("Café", "phi")
    assert box.view("Cafe and Cafés", {}).data == "Cafe and Cafés"
    assert vault("other").view("Café", {}).data == "Café"


def test_copy_on_return() -> None:
    box = vault()
    box.view({"name": "Étoile"}, {"name": "phi"}, clear=frozenset({"phi"}))
    note = {"messages": ["Meet E\u0301toile today", "Hello"]}
    assert box.resolve_tree(note) == (note, {"messages": frozenset({"phi"})})


def test_many_copies() -> None:
    box = vault()
    box.protect("Café", "phi")
    copy = "Cafe\u0301"
    note = (copy + " ") * 10_000
    assert box.view(note, {}).data == (box.protect(copy, "phi") + " ") * 10_000
    email = f"{copy}@desk.example"
    text = f"{copy} at {email}."
    hit, = detect(text)
    assert text[hit.start:hit.end] == email


def test_judge() -> None:
    seen = []

    class Watch(OfflineSystemOne):
        def ask(self, state: Any, questions: Any) -> Any:
            seen.append(state["open"])
            return super().ask(state, questions)

    with Platform.build(build(), judge=Watch()) as platform:
        run = start(platform, READ)
        run.ask(
            {"open": ["E\u0301toile", "Etoile"], "record": "Étoile"},
            {"q": Noul("Is this urgent?")},
            labels={"record": frozenset({"credential"})},
            risk_tier=RiskTier.R1_INTERNAL_READ,
        )
    assert seen == [["[withheld]", "Etoile"]]


def test_copy_at_minimum() -> None:
    box = vault()
    box.protect("The\u0301", "phi")
    assert box.view("Un Thé", {}).data.startswith("Un [PHI:")
    box.protect("The", "phi")
    assert box.view("The meeting", {}).data == "The meeting"


@pytest.mark.parametrize("after_restart", [False, True])
@pytest.mark.parametrize("many", [False, True])
@pytest.mark.parametrize("word", ["Jo", "Cafe", "HELLO"])
def test_join_across_token(word: str, many: bool, after_restart: bool) -> None:
    box = vault()
    item = box.protect(word, "phi") + "\u0301"
    sent = {"name": [item, "spare"] if many else item}
    resolved = box.resolve_tree(sent)[0]
    if after_restart:
        box = vault()
    typed = box.typed_in(sent, resolved)
    for spelling in (word + "\u0301", normalize("NFC", word + "\u0301")):
        echo = {"result": f"See {spelling} today."}
        answer = box.view(echo, {}, typed=typed).data
        assert answer["result"].startswith("See [PHI:")
        assert box.resolve_tree(answer)[0] == echo


@pytest.mark.parametrize("word", ["Jo", "Cafe", "HELLO"])
def test_partial_echo(word: str) -> None:
    box = vault()
    sent = {"name": "Visit " + box.protect(word, "phi") + "\u0301 today"}
    typed = box.typed_in(sent, box.resolve_tree(sent)[0])
    for spelling in (word + "\u0301", normalize("NFC", word + "\u0301")):
        answer = box.view(spelling, {}, typed=typed).data
        assert answer.startswith("[PHI:")
        assert box.resolve_tree({"reply": answer})[0]["reply"] == spelling
        echo = f"Visit {spelling} today"
        answer = box.view(echo, {}, typed=typed).data
        assert answer.startswith("Visit [PHI:") and answer.endswith(" today")
        assert box.resolve_tree({"reply": answer})[0]["reply"] == echo
