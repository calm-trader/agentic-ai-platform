"""Labels decide what an argument may hold, what may leave, and what comes back."""

from __future__ import annotations

import pytest
from tests.protect_support import LABELS, capability

from causeway.contracts.policy import PublicCode
from causeway.errors import PolicyDenied
from causeway.protect import (
    ProtectionRefused,
    check_arguments,
    check_egress,
    imply_labels,
    project_output,
)
from causeway.registry.capability import ArgumentSpec, ArgumentType, OutputSpec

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


def test_detectors_run_on_prose_even_if_the_flag_was_forgotten() -> None:
    refusal = refused(check_arguments, capability(), {"comment": "219-09-9999"}, NONE, LABELS)
    assert refusal.reason_code == "label_not_accepted"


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
                "code", ArgumentType.STRING, "", accepts_labels=frozenset({"cvv"}), free_text=True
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
    cap = capability(outputs=(OutputSpec("status"), OutputSpec("tags"), OutputSpec("r", "phi")))
    raw = {"status": {"ssn": "219-09-9999"}, "tags": ["a", "b"], "r": {"note": "x"}}
    fields, _ = project_output(cap, raw, None, None)
    assert fields == {"tags": ["a", "b"], "r": {"note": "x"}}
