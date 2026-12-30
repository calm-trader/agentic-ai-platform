"""A string says what can go in it."""

from dataclasses import replace

import pytest

from causeway.adapters.tools import export_tools
from causeway.contracts.risk import Touches
from causeway.errors import ConfigurationError
from causeway.registry import (
    INSIDE,
    OPEN,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    OutputSpec,
    Text,
)
from test_registry_touches import ID, write

NOTE = ArgumentSpec("note", ArgumentType.STRING, "Note")


@pytest.mark.parametrize("kind", [ArgumentType.STRING, ArgumentType.STRING_LIST])
def test_ids_and_text(kind: ArgumentType) -> None:
    arg = replace(NOTE, type=kind)
    for pattern in [None, ".+", "[A-Z ]+"]:
        hint = "white space: give a bounded id pattern" if pattern else "give it a pattern"
        with pytest.raises(ConfigurationError, match=hint):
            write(arguments=(replace(arg, pattern=pattern),))
    with pytest.raises(ConfigurationError, match=r"text=Text.FOR_A_PERSON with max_length"):
        write(arguments=(replace(arg, text=Text.FOR_A_PERSON),))
    text = replace(arg, pattern=".+", text=Text.FOR_A_PERSON, max_length=30)
    assert write(destinations=INSIDE, arguments=(text,))


def test_choices_are_real() -> None:
    with pytest.raises(ConfigurationError, match=r"use ArgumentType.ENUM"):
        write(arguments=(replace(NOTE, choices=("one",)),))
    assert write(arguments=(replace(NOTE, type=ArgumentType.STRING_LIST, choices=("one",)),))


def test_search_is_only_for_reads() -> None:
    search = replace(NOTE, text=Text.SEARCH_WORDS, max_length=10)
    with pytest.raises(ConfigurationError, match=r"use Text.FOR_A_PERSON"):
        write(arguments=(search,))
    assert write(touches=Touches.NOTHING, arguments=(search,), destinations=INSIDE)
    with pytest.raises(ConfigurationError, match=r"use Text.FOR_A_PERSON"):
        write(arguments=(replace(search, text="command"),))


@pytest.mark.parametrize("pattern", [r"\w{1,20}@\w{1,20}\.\w{1,9}", r"https://[a-z./]{1,50}",
                                      r"\+\d+"])
def test_addresses(pattern: str) -> None:
    address = replace(ID, pattern=pattern)
    with pytest.raises(ConfigurationError, match="say holds_address=True"):
        write(arguments=(address,))
    assert write(arguments=(replace(address, holds_address=True),))
    with pytest.raises(ConfigurationError, match="give destinations"):
        write(arguments=(address,), bindings=ArgumentBindings(destination="order_id"))
    place = {r"\+\d+": "+123", r"https://[a-z./]{1,50}": "https://a.org"}.get(
        pattern, "ab@cd.ef"
    )
    assert write(arguments=(address,), bindings=ArgumentBindings(destination="order_id"),
                 destinations={place})


def test_outputs() -> None:
    with pytest.raises(ConfigurationError, match=r"say who may read 'email'.*or OPEN"):
        write(outputs=(OutputSpec("email"),))
    assert write(outputs=(OutputSpec("email", OPEN),))


def test_tool_text_and_enum() -> None:
    note = replace(NOTE, text=Text.FOR_A_PERSON, max_length=50)
    kind = ArgumentSpec("kind", ArgumentType.ENUM, "Kind", choices=("one", "two"))
    tool, = export_tools([write(arguments=(note, kind), destinations=INSIDE)])
    props = tool.schema["properties"]
    assert "for a person" in props["note"]["description"]
    assert props["note"]["maxLength"] == 50
    assert props["kind"]["enum"] == ["one", "two"]


def test_no_shipped_id_needs_holds_address() -> None:
    import re
    from importlib import import_module
    from pathlib import Path

    from causeway.registry.patterns import accepts_prose
    from causeway.sdk import Platform
    from causeway.templates import available_templates

    apps = [f"apps.{path.parent.name}.app" for path in Path("apps").glob("*/app.py")]
    starters = [f"causeway.templates.{name}.app" for name in available_templates()]
    assert apps and starters
    checked = 0
    for module in sorted(apps + starters):
        if module == "apps.careless.app":
            # This example has no registry. Its address must fail at registration.
            with pytest.raises(ConfigurationError) as caught:
                import_module(module).reset()
            assert str(caught.value) == (
                "capability 'account.reset': 'email' can hold an address: send to the address "
                "your records hold and bind a channel; if it is data to store, "
                r"say holds_address=True. Examples: [a-z]{1,32}, PT-\d{1,12}."
            )
            continue
        with Platform.build(import_module(module).build()) as platform:
            registry = platform.registry
        for cap in registry.all():
            for arg in cap.arguments:
                if arg.pattern is None:
                    continue
                pattern = re.compile(arg.pattern, 0 if arg.any_script else re.ASCII)
                for probe in ("a@b.co", "https://a.example/x", "+14155550123"):
                    assert not pattern.fullmatch(probe), (module, cap.id, arg.name, probe)
                if accepts_prose(arg.pattern, arg.max_length) is None:
                    assert write(arguments=(replace(arg, holds_address=False),),
                                 destinations=INSIDE)
                checked += 1
    assert checked >= 59


def test_only_true_declares_an_address() -> None:
    address = replace(ID, pattern=r"\+\d+", holds_address="false")
    with pytest.raises(ConfigurationError, match="say holds_address=True"):
        write(arguments=(address,))


def test_a_label_is_a_name_or_open() -> None:
    with pytest.raises(ConfigurationError, match="say who may read 'email'"):
        write(outputs=(OutputSpec("email", False),))


@pytest.mark.parametrize("kind", [ArgumentType.STRING, ArgumentType.STRING_LIST])
def test_search_needs_a_length(kind: ArgumentType) -> None:
    query = replace(NOTE, type=kind, text=Text.SEARCH_WORDS)
    with pytest.raises(ConfigurationError) as caught:
        write(touches=Touches.NOTHING, arguments=(query,))
    assert "add max_length" in str(caught.value)
    assert "FOR_A_PERSON" not in str(caught.value)


@pytest.mark.parametrize(("text", "sentence"), [
    (Text.FOR_A_PERSON, "Write for a person."),
    (Text.SEARCH_WORDS, "Give search words only."),
])
def test_text_sentence(text: Text, sentence: str) -> None:
    note = replace(NOTE, text=text, max_length=50)
    tool, = export_tools([write(touches=Touches.NOTHING, arguments=(note,), destinations=INSIDE)])
    assert tool.schema["properties"]["note"]["description"] == f"Note. {sentence}"


def test_one_character() -> None:
    note = replace(NOTE, text=Text.FOR_A_PERSON, max_length=1)
    cap = write(arguments=(note,), destinations=INSIDE)
    assert cap.normalise({"note": "x"}) == {"note": "x"}


def test_search_on_a_write_needs_both_changes() -> None:
    with pytest.raises(ConfigurationError) as caught:
        write(arguments=(replace(NOTE, text=Text.SEARCH_WORDS),))
    assert "use Text.FOR_A_PERSON" in str(caught.value)
    assert "add max_length" in str(caught.value)


@pytest.mark.parametrize(("pattern", "problem"), [
    (r"REF-\d{3}( \w+)*", "white space"),
    (r"(Dear customer|Good news), [a-z]{1,380}", "white space"),
    (r"X[\x08-\x0b]Z", "white space"),
    (r"X[^\d]{2}", "white space"),
    (r"REF-(?:[A-Z]{2,8}[-_])+", "unbounded letters"),
    (r"REF-(?:\d|abc)*", "unbounded letters"),
    (r"(?i:ref-\w+)", "unbounded letters"),
    ("(", "invalid pattern"),
])
def test_id_syntax(pattern: str, problem: str) -> None:
    with pytest.raises(ConfigurationError, match=problem + ": .*pattern") as error:
        write(arguments=(replace(ID, pattern=pattern),))
    assert "no pattern" not in str(error.value)


@pytest.mark.parametrize(("suffix", "limit"), [(r"\d+", 64), (r"\d{1,180}", 128)])
def test_id_length(suffix: str, limit: int) -> None:
    from causeway.errors import ValidationFailed

    arg = replace(ID, pattern="PT-" + suffix)
    cap = write(arguments=(arg,))
    good = "PT-" + "0" * (limit - 3)
    assert cap.normalise({"order_id": good})["order_id"] == good
    with pytest.raises(ValidationFailed, match=f"use at most {limit}"):
        cap.normalise({"order_id": good + "1"})


@pytest.mark.parametrize("pattern", [r"\d{16}", r"\d{3}-\d{2}-\d{4}", r"sk-[a-z0-9]{20}",
                                     r"[A-Za-z0-9_-]{6,48}"])
def test_secret_id(pattern: str) -> None:
    arg = replace(ID, pattern=pattern)
    if pattern == r"\d{16}":
        for labels in (frozenset(), frozenset({"personal"})):
            with pytest.raises(ConfigurationError, match=r"card number.*bind.*resolves="):
                write(arguments=(replace(arg, accepts_labels=labels),))
        return
    with pytest.raises(ConfigurationError, match=r"prefix.*width.*accepts_labels"):
        write(arguments=(arg,))
    assert write(arguments=(replace(arg, accepts_labels=frozenset({"personal"})),))


def test_search_destination() -> None:
    query = replace(NOTE, text=Text.SEARCH_WORDS, max_length=50)
    for omitted in (None, frozenset()):
        with pytest.raises(ConfigurationError, match=r"bind.*destinations=INSIDE"):
            write(touches=Touches.NOTHING, arguments=(query,), destinations=omitted)


def test_blank_search_destination() -> None:
    query = replace(NOTE, text=Text.SEARCH_WORDS, max_length=50)
    with pytest.raises(ConfigurationError, match="empty destination: name"):
        write(touches=Touches.NOTHING, arguments=(query,), destinations={" "})


def test_a_mail_address_to_store() -> None:
    from causeway.errors import ValidationFailed

    mail = replace(ID, pattern=r"[A-Za-z0-9._-]+@[A-Za-z0-9.-]+\.[a-z]{2,}", holds_address=True)
    cap = write(arguments=(mail,))
    long = "a" * 60 + "@" + "clinic." * 26 + "example"
    assert cap.normalise({"order_id": long})["order_id"] == long
    with pytest.raises(ValidationFailed, match="use at most 254"):
        cap.normalise({"order_id": "a" * 10 + long})
    for loose, why in ((r"[A-Za-z0-9._@-]+", "without an address"), (r"[a-z ]+@[a-z.]+", "space")):
        with pytest.raises(ConfigurationError, match=why):
            write(arguments=(replace(mail, pattern=loose),))


def test_a_card_with_separators_is_still_a_card() -> None:
    with pytest.raises(ConfigurationError, match="declare accepts_labels"):
        write(arguments=(replace(ID, pattern=r"\d{4}(?:-\d{4}){3}"),))


def test_bank_reference() -> None:
    ref = replace(ID, pattern=r"(?=.{1,35}$)RF[0-9]{2}[A-Z0-9]+")
    assert write(arguments=(ref,)).normalise({"order_id": "RF18539007547034"})


@pytest.mark.parametrize("pattern", [
    r"(?=.{1,35}$)[A-Z ]+", r"(?=.{1,35})[A-Z]+", r"(?=.{1,129}$)[A-Z]+",
])
def test_sentence_after_lookahead(pattern: str) -> None:
    with pytest.raises(ConfigurationError, match="give a bounded id pattern"):
        write(arguments=(replace(ID, pattern=pattern),))


def test_open_destination() -> None:
    with pytest.raises(ConfigurationError, match="destinations"):
        write(bindings=ArgumentBindings(destination="order_id"))


@pytest.mark.parametrize("start", ["^", r"\A"])
def test_anchored_width(start: str) -> None:
    from causeway.errors import ValidationFailed

    arg = replace(ID, pattern=start + r"(?=.{1,128}$)RF[A-Z0-9]+")
    cap = write(arguments=(arg,))
    full = "RF" + "A" * 126
    assert cap.normalise({"order_id": full})["order_id"] == full
    with pytest.raises(ValidationFailed, match="use at most 128"):
        cap.normalise({"order_id": full + "A"})


@pytest.mark.parametrize("pattern", [r"\S+@\S+\.\S+", r"[^@\s]+@[^@\s]+\.[^@\s]+"])
def test_mail_never_takes_unicode_space(pattern: str) -> None:
    from causeway.errors import ValidationFailed

    cap = write(arguments=(replace(ID, pattern=pattern, holds_address=True),))
    assert cap.normalise({"order_id": "a@b.co"})["order_id"] == "a@b.co"
    for space in ("\u00a0", "\u2028", "\u3000", "\x1c", "\t"):
        for text in (space + "a@b.co", "a@" + space + "b.co", "a@b.co" + space):
            with pytest.raises(ValidationFailed, match=r"white space.*remove"):
                cap.normalise({"order_id": text})


@pytest.mark.parametrize("pattern", [r"\d+", r"\d{9}", r"[0-9]{16}", r"(?:\d{2}){4}"])
def test_digits_need_a_binding_or_lookup(pattern: str) -> None:
    number = replace(ID, pattern=pattern)
    write(arguments=(number,), bindings=ArgumentBindings(resource=number.name))
    write(arguments=(replace(number, resolves="order.exists"),))
    with pytest.raises(ConfigurationError, match=r"bind.*resolves=") as error:
        write(arguments=(number,))
    assert r"PT-\d{1,12}" in str(error.value) and "[a-z]{1,32}" in str(error.value)


@pytest.mark.parametrize("role", ["subject", "resource"])
def test_bound_id(role: str) -> None:
    prose = replace(ID, text=Text.FOR_A_PERSON, max_length=80, pattern=".{1,80}")
    number = replace(ID, type=ArgumentType.INTEGER, minimum=1, maximum=2)
    for arg in (prose, number):
        with pytest.raises(ConfigurationError, match="bind a typed identifier"):
            write(arguments=(arg,), bindings=ArgumentBindings(**{role: ID.name}),
                  destinations=INSIDE)


@pytest.mark.parametrize("kind", [ArgumentType.STRING, ArgumentType.STRING_LIST])
def test_lookup_id(kind: ArgumentType) -> None:
    prose = replace(ID, text=Text.FOR_A_PERSON, max_length=80, pattern=".{1,80}",
                    resolves="address.confirmed", type=kind)
    with pytest.raises(ConfigurationError, match="bind a typed identifier"):
        write(arguments=(prose,), destinations=INSIDE)


def test_empty_id() -> None:
    arg = replace(ID, pattern=r"(?:O-\d{3})?")
    with pytest.raises(ConfigurationError, match="empty id: require at least one character"):
        write(arguments=(arg,), bindings=ArgumentBindings(resource=ID.name))


def test_optional_lookup() -> None:
    arg = replace(ID, required=False, pattern=r"作業-\d{3}", any_script=True,
                  resolves="order.exists")
    cap = write(arguments=(arg,))
    assert cap.normalise({}) == {}
    assert cap.normalise({"order_id": "作業-123"}) == {"order_id": "作業-123"}


def _channel(destinations):
    channel = ArgumentSpec("where", ArgumentType.ENUM, "Where", choices=("a", "b", "ab"))
    return write(arguments=(channel,), bindings=ArgumentBindings(destination="where"),
                 destinations=destinations)


def test_single_destination() -> None:
    with pytest.raises(ConfigurationError, match=r"destinations:.*use a collection"):
        _channel("ab")


def test_real_destinations() -> None:
    from causeway.contracts.identity import DataClass

    cap = _channel({"a": DataClass.PUBLIC})
    assert cap.destinations == {"a"}
    assert cap.normalise({"where": "a"}) == {"where": "a"}


def test_duplicate_outputs() -> None:
    for labels in (("personal", "secret"), ("secret", "personal"), ("secret", "secret")):
        with pytest.raises(ConfigurationError, match="duplicate output: name each field once"):
            write(outputs=tuple(OutputSpec("email", label) for label in labels))


def test_shared_label() -> None:
    assert write(outputs=(OutputSpec("email", "personal"), OutputSpec("name", "personal")))


@pytest.mark.parametrize("menu", ["red", (), ("a", "a"), ("",), (True,)])
def test_bad_menu(menu) -> None:
    arg = replace(ID, type=ArgumentType.ENUM, pattern=None, choices=menu)
    with pytest.raises(ConfigurationError, match=r"order_id.*choices"):
        write(arguments=(arg,))


@pytest.mark.parametrize("length", [0, 1, True, -1])
def test_bad_length(length) -> None:
    with pytest.raises(ConfigurationError, match=r"order_id.*max_length"):
        write(arguments=(replace(ID, max_length=length),))


def test_bad_note_pattern() -> None:
    arg = replace(NOTE, text=Text.FOR_A_PERSON, max_length=20, pattern="[")
    with pytest.raises(ConfigurationError, match=r"note.*invalid pattern"):
        write(arguments=(arg,), destinations=INSIDE)


@pytest.mark.parametrize("name", ["labels", "currencies", "conflicts_with", "writes_facts"])
def test_scalar_settings(name) -> None:
    with pytest.raises(ConfigurationError, match=f"{name}.*frozenset"):
        write(**{name: "ab"}, bindings=ArgumentBindings(resource=ID.name))


@pytest.mark.parametrize("pattern", [b"O-[0-9]", "[", 123])
def test_bad_key_pattern(pattern) -> None:
    with pytest.raises(ConfigurationError, match=r"order_id.*invalid pattern"):
        write(arguments=(replace(ID, pattern=pattern),),
              bindings=ArgumentBindings(resource="order_id"))


def test_unusable_choices() -> None:
    arg = replace(ID, type=ArgumentType.STRING_LIST, choices=("O-1", "missing"))
    with pytest.raises(ConfigurationError, match=r"order_id.*unusable choices"):
        write(arguments=(arg,))
