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


@pytest.mark.parametrize("text", [
    "Bearer abc.def-123", "-----BEGIN PRIVATE KEY-----", "-----BEGIN RSA PRIVATE KEY-----",
    "-----BEGIN OPENSSH PRIVATE KEY-----", "AKIA" + "A" * 16, "ghp_" + "z" * 36,
    "sk-" + "x" * 29 + "1", "github_pat_" + "N" * 30, "xoxb-" + "1" * 20,
])
def test_credential(text: str) -> None:
    assert Detector.CREDENTIAL in {hit.detector for hit in detect(text)}
    assert not detect("a" * 50)


@pytest.mark.parametrize("text", [
    "see https://outside.invalid", "www.example.org/path", "![map](/internal)",
    "[see](relative)", "<a href='file'>a</a>", "<img src=x>", "data:image/png,ab",
    "//outside.invalid/x", "ftp://outside.invalid", "[name][ref]", "mailto:a@b.co",
])
def test_link(text: str) -> None:
    assert Detector.LINK in {hit.detector for hit in detect(text)}


def test_preview_lists_only_distinct_hosts() -> None:
    from causeway.protect.detect import links_in

    assert links_in({
        "first": "See https://desk.example/private?note=words and www.help.example",
        "second": "![alt](https://DESK.example/image) or data:text/plain,words",
    }) == ("desk.example", "possible link: www.help.example")


def test_letters() -> None:
    letters = (
        # Bank
        "Bearer shares are not accepted.",
        "Your balance on 03 May was EUR 1,245.50.",
        "Please quote ref. AC/142 when you write to us.",
        "The bearer of this letter may collect the order.",
        "Ihr Konto wurde am 12.03.2026 eröffnet.",
        "Wir haben 50,00 EUR für Sie zurückgelegt.",
        "Die Filiale schließt um 17:30 Uhr.",
        "Bitte geben Sie die Nr. B/72 an.",
        "Su transferencia de 25,50 EUR se abonó el lunes.",
        "El extracto cubre el período del 1 al 31 de marzo.",
        "Conserve el resguardo de la operación n.º 23.",
        "La oficina abre a las 8:30 h.",
        # Clinic
        "Supporting data: reviewed today.",
        "Please arrive at 9:15 a.m. for your appointment.",
        "Your appointment card carries reference C-32/6.",
        "Please bring a list of your current medicines.",
        "Ihr Termin ist am 4. Mai um 10:45 Uhr.",
        "Die Praxis bleibt am Fr. geschlossen.",
        "Bitte bringen Sie Ihren Impfpass mit.",
        "Die Gebühr beträgt 12,50 EUR.",
        "Su cita está prevista para el 18/05 a las 14:00.",
        "Traiga la hoja de derivación al centro.",
        "El informe estará disponible el día 12.",
        "La consulta está en la planta 2, sala B.",
        # Public office
        "Your application was received on 2026-04-15.",
        "See note 3 below for details.",
        "The fee is £12.50 incl. postage.",
        "Our file ref. is CA/142.",
        "Bitte beachten Sie § 4 Abs. 2.",
        "Ihre Unterlagen sind vollständig.",
        "Wir bestätigen den Eingang vom 02.06.2026.",
        "Sie finden uns im 1. OG, Zimmer 14.",
        "Su solicitud consta en el expediente A/17.",
        "La tasa se abona en la caja municipal.",
        "El plazo termina el 31 de enero.",
        "Presente el original y una copia del documento.",
        # Shop
        "Costs: 12.50 EUR // paid",
        "Order no. 73 is ready for collection.",
        "We have refunded $24.95 to your card.",
        "Returns are accepted until 12 June.",
        "Ihre Bestellung ist ab 14:00 Uhr abholbereit.",
        "Wir haben den Betrag inkl. MwSt. erstattet.",
        "Die Lieferung erfolgt in 2 bis 3 Tagen.",
        "Bitte zeigen Sie den Beleg an der Kasse vor.",
        "Su pedido n.º 145 ya está preparado.",
        "El precio incluye el IVA.",
        "Hemos recibido su devolución del 09/04/2026.",
        "El importe total es de 38,70 euros.",
    )
    assert [line for line in letters if detect(line)] == []


def test_relative_note() -> None:
    # In Markdown even a bare word opens a path next to the current document.
    text = "[see note 3](below)"
    (hit,) = detect(text)
    assert hit.detector is Detector.LINK and text[hit.start:hit.end] == "below"
    assert not detect("[see note 3] below")


def test_repeated_data_prefix() -> None:
    started = time.perf_counter()
    assert not detect("data:" * 16_000)
    assert time.perf_counter() - started < 1


def test_detector_import() -> None:
    import subprocess
    import sys

    # The test fixtures import the SDK first, which can hide an import cycle.
    subprocess.run(
        [sys.executable, "-c", "from causeway.protect.detect import detect"],
        check=True,
    )


@pytest.mark.parametrize("secret", [
    "api_key=Abcd12345678", "password: hunter72", "secret is q8Do0KaY",
    '"access_token": "abcdef123456"', "API key abcdef123456",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.aBcDeFGhIJk12345",
])
def test_written_secret(secret: str) -> None:
    hits = detect(f"Note {secret} here")
    assert any(hit.detector is Detector.CREDENTIAL for hit in hits)
    assert not detect("The password expires tomorrow. Return the key to the desk.")


@pytest.mark.parametrize("sentence", [
    "Your password is wrong, please reset it.", "The key is under the mat at the front desk.",
    "The token is expired.", "Your key is ready for collection.", "The secret is patience.",
    "Password: required at every sign-in", "The key responsibilities-list is attached.",
    "Key contacts/numbers are below.", "The key account manager will call at 9.",
    "Your access token has expired. Ask the desk for a new one.",
])
def test_talk_about_a_password_is_not_a_password(sentence: str) -> None:
    """A clinic and a bank write such lines every day."""
    assert not detect(sentence)


@pytest.mark.parametrize("secret", ["password is 'wintergarden'", "api key abcdefghijklmnopqrst",
                                   "token=abc.def.ghi", "password='spaced phrase'"])
def test_whole_secret(secret: str) -> None:
    end = len(secret.rstrip("'"))
    assert any(h.detector is Detector.CREDENTIAL and h.end >= end for h in detect(secret))


def test_a_long_task_reference_is_not_a_key() -> None:
    assert not detect("sk-" + "x" * 30, keys_only=True)
    assert not detect("sk-" + "1" * 30, keys_only=True)
    assert not detect("sk-" + "x" * 14 + "1", keys_only=True)
    assert not detect("TASK-12345678901234567890", keys_only=True)
    assert detect("TASK-sk-abcdefghijklmnop1234", keys_only=True)


def test_link_spellings() -> None:
    for text in ("bit.ly/3xYzAbC", "clinic.example/login", "sms:+15550100", "tel:123",
                 "custom+x.2-3://value", "whatsapp:send", "ms-word:ofe|u|x", "site.example?x=1",
                 "\uff53\uff4d\uff53\uff1a\uff11\uff12", "clinic\u3002example\u2215path",
                 "host\uff0eexample\uff0fpath", "https\ua789//host.example", "192.0.2.1/path"):
        assert any(hit.detector is Detector.LINK for hit in detect(text)), text
    for text in ("Note: bring your card", "Time: 9:30", "Dr. Lee", "e.g. this",
                 "and/or", "5/12", "visit clinic.example.", "www.example.org",
                 "MRN:12345 needs a call", "Re:your claim", "Time:9:30", "BP 120.5/80",
                 "Section 4.2/4.3 applies", "Is it 9.30?", "Priority:high", "ICD:E11.9",
                 "EUR 1.250/month", "No.4/2026", "Open Mon-Fri:9-17", "at 9 a.m./clinic B",
                 "Return key CARD-1234 to the desk", "key sparring:model-1"):
        assert not detect(text), text
    from causeway.protect.detect import links_in

    # An app can open a word nobody listed here. The reviewer sees it.
    assert links_in({"text": "newapp:pay?to=x"}) == ("possible link: newapp:",)
    assert not links_in({"text": "MRN:12345 at 9:30"})


@pytest.mark.parametrize("hidden", [
    "\x1b", "\x7f", "\r", "\u034f", "\u115f", "\u1160", "\u2800", "\u3164",
    "\uffa0", "\ufeff", "\u2065", "\ufe0f", "\U000e0100", "\U000e0fff",
    "🙂\ufe0f\ufe00", "葛\U000e0100\U000e0101", "a\u180b",
])
def test_blank_or_ignorable(hidden: str) -> None:
    from causeway.protect.detect import format_problem

    assert "remove" in (format_problem("Pay " + hidden + "here") or "")


def test_visible_variants() -> None:
    from causeway.protect.detect import format_problem

    for text in ("👩‍👩‍👧‍👧", "葛\U000e0100城", "ᠠ\u180b", "❤️‍🔥", "👩🏽‍💻", "a\tb\nc"):
        assert format_problem(text) is None


@pytest.mark.parametrize("text", [
    "Open Mon.Tue/Wed only.", "Use the side door (Dr. Moss/Dr. Vale).",
    "Open Fri.Sat/Sun.", "Call 312-555-0142 or desk@example.org.",
])
def test_dotted_prose(text: str) -> None:
    assert all(hit.detector is not Detector.LINK for hit in detect(text))
    for link in ("https://mon.tue/wed", "dr.moss/login", "dr.moss/dr.vale?q=1"):
        assert any(hit.detector is Detector.LINK for hit in detect(link))


def test_dotted_hosts() -> None:
    for link in ("Use the side door (Dr.Moss/Dr.Vale).",
                 "dr.com/dr.net", "dr.org/dr.example", "mon.tue/wed", "Dr.com/dr.net"):
        assert any(hit.detector is Detector.LINK for hit in detect(link))
