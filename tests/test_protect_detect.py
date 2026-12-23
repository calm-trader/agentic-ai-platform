"""The detectors find five shapes, and say nothing about anything else."""

from __future__ import annotations

import time

import pytest
from tests.protect_support import LABELS

from causeway.errors import ConfigurationError
from causeway.protect.detect import Detector, detect, detector_labels


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("her number is 219-09-9999.", Detector.SSN),
        ("219 09 9999", Detector.SSN),
        ("219\u201309\u20139999", Detector.SSN),  # typographic dashes
        ("\uff12\uff11\uff19-09-9999", Detector.SSN),  # full-width digits
        ("219-\u200b09-9999", Detector.SSN),  # an invisible space
        ("x219-09-9999x", Detector.SSN),
        ("219_09_9999", Detector.SSN),
        ("219 - 09 - 9999", Detector.SSN),
        ("ssn 219099999", Detector.SSN),
        ("card 4111 1111 1111 1111 ok", Detector.PAN),
        ("4111-1111-1111-1111", Detector.PAN),
        ("4111 1111 1111 1111 12 27", Detector.PAN),  # followed by an expiry
        ("3 4111 1111 1111 1111", Detector.PAN),  # after a line number
        ("send it to routing 021000021 now", Detector.ABA_ROUTING),
        ("wire it to 021000021", Detector.ABA_ROUTING),
        ("write to a.person+x@mail.example.org", Detector.EMAIL),
        ("ring (555) 010-0199", Detector.US_PHONE),
        ("ring +1 555-010-0199", Detector.US_PHONE),
        ("phone 5550100199", Detector.US_PHONE),
        ("my cvv is 321", Detector.CARD_CODE),
        ("C.V.V: 3 2 1", Detector.CARD_CODE),
        ("security code on the back is 7391", Detector.CARD_CODE),
        ("321 is my CVC2", Detector.CARD_CODE),
        ("321 is your CVC2", Detector.CARD_CODE),
        ("the cvv on her card was 321", Detector.CARD_CODE),
        ("321 is their security code", Detector.CARD_CODE),
    ],
)
def test_a_known_shape_is_found(text: str, expected: Detector) -> None:
    assert expected in {hit.detector for hit in detect(text)}


@pytest.mark.parametrize(
    "text",
    [
        "case 219099999",  # nine digits, no checksum, no hint
        "000-12-3456",  # never issued
        "4111 1111 1111 1112",  # wrong check digit
        "021000022",
        "invoice 5550100199",
        "2026-03-02T09:00:00Z",
        "0.4111111111111111",
        "act_01KD9",
        "they asked for my security code and took 180 dollars",
        "I waited 100 minutes",
        "",
    ],
)
def test_other_numbers_are_left_alone(text: str) -> None:
    assert detect(text) == ()


def test_the_field_name_is_a_hint() -> None:
    assert detect("219099999") == ()
    assert detect("219099999", context="patient_ssn")[0].detector is Detector.SSN
    assert detect("021000021") == ()
    assert detect("021000021", context="routing_number")[0].detector is Detector.ABA_ROUTING


def test_positions_refer_to_the_original_text() -> None:
    text = "x \uff12\uff11\uff19-\u200b09-9999 y"
    hit = detect(text)[0]
    assert text[hit.start : hit.end] == "\uff12\uff11\uff19-\u200b09-9999"


def test_what_it_misses_is_what_the_docstring_says() -> None:
    """Recorded so nobody mistakes the backstop for detection of personal data."""
    for text in ("Dana Whitfield, 12 Elm Street", "born 4 May 1980", "four one one one"):
        assert detect(text) == ()


def test_every_card_in_a_long_run_is_found() -> None:
    text = " ".join(["4111 1111 1111 1111"] * 9)
    covered = {i for hit in detect(text) for i in range(hit.start, hit.end)}
    assert all(i in covered for i, char in enumerate(text) if char.isdigit())


def test_hostile_text_does_not_stall_the_scan() -> None:
    """Text comes from outside. A slow pattern would let one document stop a run."""
    started = time.perf_counter()
    for piece in ("a", "a.", "1 ", "4", "a@", "a@b.", "(555) ", "[a", "\u200b"):
        detect(piece * 50_000)
    assert time.perf_counter() - started < 5


def test_a_detector_maps_to_a_label_by_name_or_by_choice() -> None:
    by_name = detector_labels(LABELS)
    assert by_name(Detector.SSN) == "ssn"
    assert by_name(Detector.EMAIL) is None
    assert detector_labels(LABELS, {"email": "phi"})(Detector.EMAIL) == "phi"
    with pytest.raises(ConfigurationError):
        detector_labels(LABELS, {"email": "nonsense"})
    with pytest.raises(ConfigurationError):
        detector_labels(LABELS, {"e-mail": "phi"})
