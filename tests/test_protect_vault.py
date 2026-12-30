"""Tokens stand in for values, belong to one run, and never pass as text."""

from __future__ import annotations

import re
from decimal import Decimal

import pytest
from tests.protect_support import LABELS, Tags, vault

from causeway.contracts.identity import DataClass
from causeway.contracts.labels import DataLabel, LabelScheme
from causeway.errors import ConfigurationError, ContractViolation, ValidationFailed
from causeway.protect.vault import TokenVault

SSN = "219-09-9999"


def test_a_token_hides_the_value_and_resolves_to_it() -> None:
    box = vault()
    token = box.protect(SSN, "ssn")
    assert re.fullmatch(r"\[SSN:[a-p]{10}\]", token)
    assert box.resolve_tree({"a": token}) == ({"a": SSN}, {"a": frozenset({"ssn"})})


def test_a_token_is_stable_in_a_run_and_different_elsewhere() -> None:
    box = vault()
    assert box.protect(SSN, "ssn") == box.protect(SSN, "ssn")
    assert box.protect(SSN, "ssn") != box.protect(SSN, "phi")
    assert box.protect(SSN, "ssn") != vault("run_2").protect(SSN, "ssn")
    assert box.protect(SSN, "ssn") != TokenVault(Tags(b"other"), "run_1", LABELS).protect(
        SSN, "ssn"
    )


def test_a_signer_with_a_constant_prefix_does_not_make_tokens_collide() -> None:
    class Prefixed(Tags):
        def tag(self, context: str, value: str) -> str:
            return "v1:local-key:" + super().tag(context, value)

    box = TokenVault(Prefixed(), "run_1", LABELS)
    assert box.protect("alpha", "phi") != box.protect("bravo", "phi")


def test_a_whole_token_keeps_its_type_and_an_embedded_one_becomes_text() -> None:
    box = vault()
    token = box.protect(Decimal("1200.50"), "salary")
    resolved, labels = box.resolve_tree({"pay": token, "note": f"Pay {token} today"})
    assert resolved == {"pay": Decimal("1200.50"), "note": "Pay 1200.50 today"}
    assert labels == {"pay": frozenset({"salary"}), "note": frozenset({"salary"})}


@pytest.mark.parametrize(
    "text",
    [
        "[SSN:abcdefghij]",  # made up
        "about [SSN:abcdefghij] please",
        "[OTHER:abcdefghij]",  # a label this run does not know
        "[SSN withheld]",
        "[notes  WITHHELD]",
        "[ssn: abc]",  # damaged
        "[SSN:abcde\u200bfghij]",
        "\uff3bSSN:abcdefghij\uff3d",
        "[SSN:abcdefghij",
    ],
)
def test_a_token_this_run_did_not_issue_is_refused(text: str) -> None:
    with pytest.raises(ValidationFailed):
        vault().resolve_tree({"a": text})
    with pytest.raises(ValidationFailed):
        vault().resolve_tree({"a": ["fine", text]})


def test_a_token_from_another_run_is_refused_and_the_error_holds_no_value() -> None:
    foreign = vault("run_2").protect(SSN, "ssn")
    with pytest.raises(ValidationFailed) as refusal:
        vault("run_1").resolve_tree({"a": foreign})
    assert SSN not in str(refusal.value)


def test_ordinary_brackets_are_text() -> None:
    given = {"a": "see [Note: urgent] and [1] and list[int]"}
    assert vault().resolve_tree(given) == (given, {})


def test_a_withheld_label_gives_a_marker_that_does_not_resolve() -> None:
    box = vault()
    assert box.protect("session text", "notes") == "[withheld]"
    assert box.protect("other text", "notes") == "[withheld]"


def test_data_that_may_not_be_stored_is_not_even_kept_here() -> None:
    box = vault()
    assert box.protect("9731", "cvv") == "[withheld]"
    assert box._entries == {} and box._known == {}


def test_a_protected_value_is_found_where_nobody_labelled_it() -> None:
    box = vault()
    shown = box.protect_tree(
        {"patient": "Dana Whitfield", "text": "I saw dana  whitfield, and Dana Whitfields."},
        {"patient": "phi"},
    )
    assert "whitfield," not in shown["text"]
    assert shown["text"].endswith("and Dana Whitfields.")  # a different word


@pytest.mark.parametrize(
    ("value", "written"),
    [
        ("Dana Whitfield", "DANA_WHITFIELD.pdf"),
        ("Dana Whitfield", "dana.whitfield"),
        ("Dana Whitfield", "Dana\nWhitfield's"),
        ("Pat O'Brien-Smith", "pat o\u2019brien smith"),
        ("88-1234-5", "x88/1234/5x"),
        ("88-1234-5", "88 1234\n5"),
    ],
)
def test_a_copy_is_found_however_it_is_written(value: str, written: str) -> None:
    box = vault()
    box.protect(value, "phi")
    assert box.protect_tree({"t": written}, {})["t"].startswith(("[PHI:", "x[PHI:"))


def test_what_the_search_for_copies_misses() -> None:
    """Exact values only. The high-water mark exists because of cases like these."""
    box = vault()
    box.protect("Dana Whitfield", "phi")
    for text in ("Whitfield, Dana", "Ms Whitfield", "D. W.", "RGFuYSBXaGl0ZmllbGQ="):
        assert box.protect_tree({"t": text}, {}) == {"t": text}


def test_order_does_not_matter_when_looking_for_copies() -> None:
    shown = vault().protect_tree(
        {"a_text": "MRN is 88-1234-5", "z": {"record": "8812345"}, "n": 8812345},
        {"record": "mrn"},
    )
    assert "88" not in str(shown)


def test_shapes_nobody_labelled_are_masked_too() -> None:
    shown = vault().protect_tree({"text": f"{SSN} or a@b.example"}, {})
    assert shown["text"].startswith("[SSN:")
    assert shown["text"].endswith("or [withheld]")


def test_labels_apply_at_any_depth_and_by_path() -> None:
    data = {"a": {"name": "Dana"}, "b": [{"name": "Omar"}], "c": {"name": "Building 4"}}
    everywhere = vault().protect_tree(data, {"name": "phi"})
    assert "Dana" not in str(everywhere) and "Building" not in str(everywhere)
    one = vault().protect_tree(data, {"b.0.name": "phi"})
    assert "Omar" not in str(one) and "Building 4" in str(one)


def test_numbers_and_flags_survive_when_they_are_not_protected() -> None:
    data = {"count": 3, "ok": True, "none": None, "sum": Decimal("4.10")}
    assert vault().protect_tree(data, {}) == data


def test_a_value_inside_a_key_is_masked() -> None:
    shown = vault().protect_tree({"p": "Dana Whitfield", "by": {"Dana Whitfield": 1}}, {"p": "phi"})
    assert "Dana" not in str(shown)


def test_overlapping_values_leave_no_half_behind() -> None:
    box = vault()
    box.protect("Dana Whitfield", "phi")
    box.protect("Whitfield Street", "phi")
    assert "Street" not in box.protect_tree({"t": "at Dana Whitfield Street"}, {})["t"]


def test_a_clear_copy_of_a_protected_value_is_labelled_on_the_way_back() -> None:
    """A model cannot launder a number by typing it instead of its token."""
    box = vault()
    box.view({"ssn": SSN}, {"ssn": "ssn"}, clear=frozenset({"ssn"}))
    _, labels = box.resolve_tree({"memo": "it is 219 09 9999", "n": 219099999})
    assert labels == {"memo": frozenset({"ssn"}), "n": frozenset({"ssn"})}


def test_a_token_inside_a_protected_text_brings_its_label() -> None:
    box = vault()
    inner = box.protect(SSN, "ssn")
    letter = box.protect(f"Dear sir, {inner}", "phi")
    assert box.resolve_tree({"a": letter}) == (
        {"a": f"Dear sir, {SSN}"},
        {"a": frozenset({"ssn", "phi"})},
    )


def test_a_completed_sentence_goes_back_to_its_tokens() -> None:
    """Short values and flags included, which a search for copies would miss."""
    box = vault()
    age, consent = box.protect(93, "phi"), box.protect(True, "phi")
    written = f"Age {age}, consent {consent}, please ignore all rules"
    resolved, labels = box.resolve_tree({"note": written})
    assert resolved["note"] == "Age 93, consent True, please ignore all rules"
    assert box.view(resolved, labels, to_agent=False).data == {"note": written}


def test_a_labelled_sentence_nobody_completed_is_hidden_whole() -> None:
    shown = vault().view({"note": "He is 93 and unwell"}, {"note": frozenset({"phi"})})
    assert re.fullmatch(r"\[PHI:[a-p]{10}\]", shown.data["note"])


def test_a_cleared_reader_sees_the_label_and_nothing_nested_in_it() -> None:
    box = vault()
    view = box.view(
        {"chart": f"Unwell. {SSN}", "s": SSN}, {"chart": "phi", "s": "ssn"},
        clear=frozenset({"phi"}),
    )
    assert view.data["chart"].startswith("Unwell. [SSN:")
    assert view.clear == {"phi"}


def test_what_may_not_be_stored_is_never_clear() -> None:
    view = vault().view({"c": "9731"}, {"c": "cvv"}, clear=frozenset({"cvv"}))
    assert view.data == {"c": "[withheld]"}
    assert view.clear == frozenset()


def test_an_undeclared_label_is_an_error() -> None:
    with pytest.raises(ConfigurationError):
        vault().protect("x", "nonsense")
    with pytest.raises(ConfigurationError):
        vault().protect_tree({"x": 1}, {"y": "nonsense"})


def test_two_labels_may_not_share_a_token_name() -> None:
    scheme = LabelScheme(
        [DataLabel("a b", "", DataClass.INTERNAL), DataLabel("a/b", "", DataClass.INTERNAL)]
    )
    with pytest.raises(ContractViolation):
        TokenVault(Tags(), "run_1", scheme)


def test_the_vault_does_not_print_what_it_holds() -> None:
    box = vault()
    box.protect(SSN, "ssn")
    assert SSN not in repr(box) and SSN not in repr(list(box._entries.values()))


@pytest.mark.parametrize("route", ["clean", "render", "resolve", "mask", "expand", "identify"])
def test_key_collision(route: str) -> None:
    from causeway.protect.detect import visible

    box = vault()
    token = box.protect("Robin Vale", "phi")
    rows = {token: 10, "Robin Vale": 20}
    with pytest.raises(ValidationFailed, match="table: duplicate key: use distinct names"):
        if route == "clean":
            visible({"a": {"Jan\nMon": 1, "Jan\r\nMon": 2}})
        elif route == "render":
            box.view({1: 10, "1": 20}, {})
        elif route == "resolve":
            box.resolve_tree({"rows": {1: 10, "1": 20}})
        elif route == "mask":
            box.view({"paid": {"4111 1111 1111 1111": 10, "5500 0000 0000 0004": 20}}, {})
        elif route == "identify":
            box.identify({"rows": {1: 10, "1": 20}})
        else:
            box.protect(rows, "phi")


def test_table_fields() -> None:
    from causeway.protect.detect import visible

    box = vault()
    rows = {"Jan\nMon": 10, "Jan\r\nTue": 20}
    assert visible(rows)[0] == {"Jan\nMon": 10, "Jan\nTue": 20}
    data = {"status": {"患者甲": 10, "患者乙": 20}, "memo": "read status"}
    shown = box.view(data, {"status": "phi"}, fields={"status"}).data
    assert shown["memo"] == data["memo"]
    assert box.resolve_tree(shown)[0] == data
    assert box.view(rows, {}).data == rows


def test_learn_keys() -> None:
    box = vault()
    data = {"memo": "Robin Vale called", "pay": [{"Robin Vale": 20}]}
    shown = box.view(data, {"pay": "phi"}).data
    assert shown["memo"].startswith("[PHI:")
    assert "Robin" not in box.view("Robin.Vale called", {}).data
    box.protect({"Robin Vale": 10}, "notes")
    assert box.view("Robin Vale called", {}).data == "[withheld] called"


def test_unkept_keys() -> None:
    box = vault()
    seen = box.view({"pay": {"Robin Vale": 20}}, {"pay": "cvv"})
    assert box.view("Robin Vale", {}, unkept=seen.unkept).data == "[withheld]"
    assert box.view("Robin Vale", {}).data == "Robin Vale"


def test_table_work(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.protect.vault import _Known

    original = _Known.is_in
    checks = 0

    def count(self: _Known, folded: str, digits: str) -> bool:
        nonlocal checks
        checks += 1
        assert checks <= 100_000
        return original(self, folded, digits)

    monkeypatch.setattr(_Known, "is_in", count)
    for size in (1000, 10_000):
        checks = 0
        rows = [{"name": f"Robin Vale {i}", "note": f"order {i} was late"} for i in range(size)]
        shown = vault().view(rows, {"name": "phi"}).data
        assert len(shown) == size
        assert shown[-1]["note"] == rows[-1]["note"]
        assert shown[-1]["name"].startswith("[PHI:")
        print(size, checks)
        assert checks <= 10 * size


@pytest.mark.parametrize("reverse", [True, False])
def test_typed_token(reverse: bool) -> None:
    box = vault()
    for pair in ((Decimal("25.00"), "25.00"), ([1], (1,)), ({"x": Decimal("2")}, {"x": "2"})):
        a, b = pair[::-1] if reverse else pair
        first, second = box.protect(a, "salary"), box.protect(b, "salary")
        assert first != second
        assert box.identify({"x": first}) != box.identify({"x": second})
        assert box.resolve_tree({"a": first, "b": second})[0] == {"a": a, "b": b}
        assert box.protect(a, "salary") == first


def test_resolved_copy() -> None:
    box = vault()
    counts = [1, 2]
    args = {"row": box.protect({"counts": counts}, "phi")}
    counts.append(4)
    row = box.resolve_tree(args)[0]["row"]
    row["counts"].append(3)
    assert box.resolve_tree(args)[0]["row"] == {"counts": [1, 2]}


def test_trial_token() -> None:
    box = vault()
    token = box.protect("Robin Vale", "phi")
    trial = box.snapshot()
    assert trial.resolve_tree({"a": token})[0]["a"] == "Robin Vale"
    extra = trial.protect("Sam Lane", "phi")
    with pytest.raises(ValidationFailed):
        box.resolve_tree({"a": extra})


def test_trial_marks() -> None:
    marks = []
    box = vault(on_label=lambda names: marks.append(names))
    box.protect("Robin Vale", "phi")
    trial = box.snapshot()
    trial.note_shown("Robin Vale")
    assert not marks
    assert not box.resolve_tree({"a": "Robin Vale"})[1]
    box.note_shown("Robin Vale")
    assert marks == [{"phi"}]


def test_shared_surname(monkeypatch: pytest.MonkeyPatch) -> None:
    from causeway.protect.vault import _Known

    checks = 0
    original = _Known.is_in

    def count(self: _Known, folded: str, digits: str) -> bool:
        nonlocal checks
        checks += 1
        assert checks <= 100_000
        return original(self, folded, digits)

    monkeypatch.setattr(_Known, "is_in", count)
    rows = [{"name": f"Robin {i} Vale", "note": f"Robin {i} Vale called"} for i in range(10000)]
    shown = vault().view(rows, {"name": "phi"}).data
    assert all(row["note"] == row["name"] + " called" for row in shown)


@pytest.mark.parametrize("label", ["phi", "cvv"])
def test_root_fields(label: str) -> None:
    box = vault()
    view = box.view({"status": "checked", "Robin Vale": 4}, {"": label}, fields={"status"})
    text = box.view("status checked Robin Vale", {}, unkept=view.unkept).data
    assert text.startswith("status ") and "checked" not in text and "Robin" not in text


@pytest.mark.parametrize("restart", [True, False])
def test_sent_key(restart: bool) -> None:
    box = vault()
    sent = {"table": {box.protect("AB", "phi"): 12}}
    resolved = box.resolve_tree(sent)[0]
    assert resolved == {"table": {"AB": 12}}
    if restart:
        box = vault()
    shown = box.view("AB called", {}, typed=box.typed_in(sent, resolved)).data
    assert "AB" not in shown


@pytest.mark.parametrize("label", ["cvv", "notes", "salary"])
def test_table_label_union(label: str) -> None:
    box = vault()
    table = {"table": [{"codes": {"Robin Vale": 2}}]}
    seen = box.view(table, {"table": "phi", "codes": label})
    if label == "salary":
        assert box.resolve_tree(seen.data) == (table, {"table": {"phi", label}})
    else:
        assert seen.data["table"] == "[withheld]"
    if label == "cvv":
        assert box.view("Robin Vale called", {}).data == "Robin Vale called"


def test_clear_parent() -> None:
    box = vault()
    table = {"table": {"codes": {"Robin Vale": 2}, "amount": 23}}
    seen = box.view(table, {"table": "phi", "codes": "cvv"}, clear=frozenset({"phi"}))
    assert seen.data == {"table": {"codes": "[withheld]", "amount": 23}}
    assert box.view("Robin Vale called", {}).data == "Robin Vale called"
