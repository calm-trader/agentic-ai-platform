"""Labels decide what an argument may hold, what may leave, and what comes back."""

from __future__ import annotations

from dataclasses import replace

import pytest
from tests.protect_support import LABELS, capability

from causeway.contracts.identity import DataClass
from causeway.contracts.policy import PublicCode
from causeway.errors import ConfigurationError, PolicyDenied
from causeway.protect import (
    ProtectionRefused,
    check_arguments,
    check_egress,
    imply_labels,
    project_output,
)
from causeway.registry.capability import OPEN, ArgumentSpec, ArgumentType, OutputSpec, Text

NONE: dict[str, frozenset[str]] = {}


def refused(call: object, *args: object, **options: object) -> ProtectionRefused:
    with pytest.raises(ProtectionRefused) as caught:
        call(*args, **options)  # type: ignore[operator]
    return caught.value


def test_an_accepted_label_passes_and_another_does_not() -> None:
    cap = capability()
    check_arguments(cap, {"patient": "MRN-1"}, {"patient": frozenset({"mrn"})}, LABELS)
    refusal = refused(
        check_arguments, cap, {"patient": "MRN-1"}, {"patient": frozenset({"ssn"})}, LABELS
    )
    assert refusal.reason_code == "label_not_accepted"


def test_a_refusal_tells_the_caller_nothing() -> None:
    refusal = refused(
        check_arguments, capability(), {"message": "ssn 219-09-9999"}, NONE, LABELS
    )
    assert isinstance(refusal, PolicyDenied)
    assert str(refusal) == PublicCode.NOT_PERMITTED.value
    assert "219" not in refusal.detail and "message" in refusal.detail


def test_detectors_run_on_search_words() -> None:
    cap = capability()
    refusal = refused(check_arguments, cap, {"comment": "219-09-9999"}, NONE, LABELS)
    assert refusal.reason_code == "label_not_accepted"
    refusal = refused(check_arguments, cap, {"comment": "https://example.org"}, NONE, LABELS)
    assert refusal.reason_code == "link_not_allowed"


def test_a_search_without_a_pattern_or_text_cannot_register() -> None:
    comment = ArgumentSpec("comment", ArgumentType.STRING, "Search")
    with pytest.raises(ConfigurationError) as caught:
        capability(arguments=(comment, capability().arguments[-1]))
    assert str(caught.value) == (
        "capability 'release_record': 'comment' is a string with no pattern: give it a pattern "
        "if it is an id, or text=Text.FOR_A_PERSON with max_length if a person reads it"
        ". If it names a payee, give it a pattern"
        r". Examples: [a-z]{1,32}, PT-\d{1,12}."
    )


def test_a_shape_with_no_label_is_refused() -> None:
    refusal = refused(check_arguments, capability(), {"message": "a@b.example"}, NONE, LABELS)
    assert refusal.reason_code == "undeclared_identifier"
    # Mapped to a label the argument accepts, the same text passes.
    check_arguments(
        capability(), {"message": "a@b.example"}, NONE, LABELS, detectors={"email": "phi"}
    )


def test_data_that_may_not_be_stored_is_refused_even_if_accepted() -> None:
    cap = capability(
        arguments=(
            ArgumentSpec(
                "code", ArgumentType.STRING, "", accepts_labels=frozenset({"cvv"}),
                text=Text.SEARCH_WORDS, max_length=500
            ),
            *capability().arguments,
        )
    )
    refusal = refused(check_arguments, cap, {"code": "9731"}, {"code": frozenset({"cvv"})}, LABELS)
    assert refusal.reason_code == "label_not_storable"


def test_an_identifier_argument_implies_its_label() -> None:
    implied = imply_labels(capability(), {"patient": "MRN-1", "message": "hello"}, NONE)
    assert implied == {"patient": frozenset({"mrn"})}


def test_egress_refuses_a_label_the_capability_was_not_registered_for() -> None:
    cap = capability()
    check_egress(cap, "clinic", {"patient": frozenset({"mrn"})}, frozenset())
    refusal = refused(check_egress, cap, "clinic", {"patient": frozenset({"ssn"})}, frozenset())
    assert refusal.reason_code == "egress_label_refused"


def test_egress_refuses_after_the_run_read_something_it_may_not_send() -> None:
    """The arguments look clean. The model may have put the fact into other words."""
    cap = capability()
    check_egress(cap, "clinic", NONE, frozenset({"phi"}))
    refusal = refused(check_egress, cap, "clinic", NONE, frozenset({"phi", "ssn"}))
    assert refusal.reason_code == "egress_run_label_refused"


def test_egress_checks_the_destination_itself() -> None:
    cap = capability()
    assert refused(check_egress, cap, None, NONE, frozenset()).reason_code == "destination_missing"
    elsewhere = refused(check_egress, cap, "attacker", NONE, frozenset())
    assert elsewhere.reason_code == "destination_not_allowed"


def test_output_keeps_only_declared_fields() -> None:
    raw = {"status": "ok", "record": "chart", "home_address": "12 Elm Street"}
    assert project_output(capability(), raw, None, None) == (
        {"status": "ok", "record": "chart"},
        frozenset({"phi"}),
    )


@pytest.mark.parametrize(
    ("permitted", "requested", "kept"),
    [
        (frozenset({"status"}), None, {"status"}),
        (None, frozenset({"record"}), {"record"}),
        (frozenset({"status"}), frozenset({"record"}), set()),
        (frozenset(), None, set()),
        (None, frozenset(), set()),
        (frozenset({"home_address"}), frozenset({"home_address"}), set()),
    ],
)
def test_permitted_and_requested_both_narrow(
    permitted: frozenset[str] | None, requested: frozenset[str] | None, kept: set[str]
) -> None:
    raw = {"status": "ok", "record": "chart", "home_address": "x"}
    fields, labels = project_output(capability(), raw, permitted, requested)
    assert set(fields) == kept
    assert labels == (frozenset({"phi"}) if "record" in kept else frozenset())


def test_a_record_cannot_hide_inside_an_unlabelled_field() -> None:
    cap = capability(outputs=(
        OutputSpec("status", OPEN), OutputSpec("tags", OPEN), OutputSpec("r", "phi"),
    ))
    raw = {"status": {"ssn": "219-09-9999"}, "tags": ["a", "b"], "r": {"note": "x"}}
    fields, _ = project_output(cap, raw, None, None)
    assert fields == {"tags": ["a", "b"], "r": {"note": "x"}}


def test_class_above_destination() -> None:
    refusal = refused(check_egress, capability(), "lab", NONE, frozenset(), DataClass.INTERNAL)
    assert refusal.reason_code == "egress_class_refused"
    assert "choose a destination cleared" in refusal.detail


def test_two_labels_of_one_class_stay_apart() -> None:
    cap = capability(destinations={"lab": DataClass.REGULATED})
    check_egress(cap, "lab", NONE, frozenset({"phi"}), DataClass.REGULATED)
    refusal = refused(check_egress, cap, "lab", NONE, frozenset({"ssn"}), DataClass.REGULATED)
    assert refusal.reason_code == "egress_run_label_refused"


def test_only_the_named_host_may_receive_a_link() -> None:
    cap = capability()
    message = replace(cap.arguments[1], links=frozenset({"clinic.example"}))
    cap = replace(cap, arguments=(message, cap.arguments[-1]))
    for text in ("[a](https://clinic.example/ok)", '<img src="https://CLINIC.example/x">'):
        check_arguments(cap, {"message": text}, NONE, LABELS)
    for link in ("https://clinic.example@evil.example/x", "https://clinic.example.evil/x",
                 "data:text/plain,hello", "![x](/file)", "https://evil.example\\@clinic.example"):
        refusal = refused(check_arguments, cap, {"message": link}, NONE, LABELS)
        assert refusal.reason_code == "link_not_allowed"
        assert "leave out the link" in refusal.detail


def test_a_host_is_never_a_substring_of_the_allowlist() -> None:
    cap = capability()
    message = replace(cap.arguments[1], links="notclinic.example")
    with pytest.raises(ConfigurationError, match=r"message.links:.*frozenset"):
        replace(cap, arguments=(message, cap.arguments[-1]))
    message = replace(message, links=frozenset({"notclinic.example"}))
    cap = replace(cap, arguments=(message, cap.arguments[-1]))
    refusal = refused(check_arguments, cap, {"message": "https://clinic.example"}, NONE, LABELS)
    assert refusal.reason_code == "link_not_allowed"


def test_empty_allowlist_is_not_inside() -> None:
    from causeway.registry import ArgumentBindings

    with pytest.raises(ConfigurationError, match="give destinations"):
        capability(destinations=frozenset())
    cap = capability(destinations=frozenset(), arguments=(), bindings=ArgumentBindings())
    assert cap.registered_constraints.destinations == frozenset()
    assert refused(check_egress, cap, None, NONE, frozenset()).reason_code == "destination_missing"


def test_key_refusal_explains_what_to_leave_out() -> None:
    key = "sk-abcdefghijklmnop1234"
    for mapping in ({}, {"credential": "cvv"}):
        denial = refused(check_arguments, capability(), {"patient": key}, NONE, LABELS,
                         detectors=mapping)
        assert "leave out" in denial.detail and key not in denial.detail


@pytest.mark.parametrize("hidden", ["\u202e", "\U000e0041", "\u200b", "\u200d", "\u200c",
                                    "\u2066", "\u00ad", "\ufeff"])
def test_invisible_text(hidden: str) -> None:
    cap = capability()
    body = replace(cap.arguments[1], text=Text.FOR_A_PERSON)
    cap = replace(cap, arguments=(body, cap.arguments[-1]))
    denial = refused(check_arguments, cap, {"message": "a" + hidden + "b"}, NONE, LABELS)
    assert "remove the format character" in denial.detail
    for word in ("می\u200cروم", "क्\u200dष"):
        check_arguments(cap, {"message": word}, NONE, LABELS)


def test_index_search() -> None:
    cap = capability()
    check_arguments(cap, {"comment": "Archive index key AB20270142"}, NONE, LABELS)
    for prefix in ("API key ", "access key ", "secret key ", "private key ", "password ",
                   "token ", "key: ", "key=", "key is "):
        args = {"comment": prefix + "AB20270142"}
        denial = refused(check_arguments, cap, args, NONE, LABELS)
        assert denial.reason_code == "undeclared_identifier"


def test_mixed_key() -> None:
    args = {"comment": "sk-abcdefghijklmno1"}
    denial = refused(check_arguments, capability(), args, NONE, LABELS,
                     detectors={"credential": "cvv"})
    assert denial.reason_code == "label_not_storable"
