"""Pattern detectors for a few well-shaped identifiers. A backstop, not a control.

The control is the label a system of record puts on a value, and the token that
follows it. These patterns only catch the case where someone pasted a number into
prose. They cover United States social security numbers, payment card numbers, ABA
routing numbers, email addresses and United States phone numbers. They also cover a
card security code when it stands next to its name, since three digits alone say nothing.

What they do not find: names, addresses, dates, record numbers, anything spelled
out ("four one one one"), split over two arguments, or encoded. A clean result
means these shapes are absent. It does not mean the text is free of personal
or health information.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from ..contracts.labels import LabelScheme
from ..errors import ConfigurationError


class Detector(StrEnum):
    """The shapes that can be recognised.

    A label with the same id receives the hits, so a profile that declares a label
    called ``ssn`` needs no mapping.
    """

    SSN = "ssn"
    PAN = "pan"
    ABA_ROUTING = "aba_routing"
    EMAIL = "email"
    US_PHONE = "us_phone"
    CARD_CODE = "card_code"
    """May never be kept, so finding it late is finding it too late."""


@dataclass(frozen=True, slots=True)
class Detection:
    """Where a shape was found. It carries no value, so it is safe to log."""

    detector: Detector
    start: int
    end: int


def fold(text: str) -> tuple[str, list[int]]:
    """Reduce look-alike spellings to one, keeping each character's origin.

    Full-width digits, invisible joiners and typographic dashes all read the same to
    a person and to the system that receives them, so they must match the same.
    """
    out: list[str] = []
    origin: list[int] = []
    for index, char in enumerate(text):
        category = unicodedata.category(char)
        if category == "Cf":
            continue
        if category == "Pd":
            pieces = "-"
        elif category == "Nd":
            pieces = str(unicodedata.digit(char))
        elif category == "Zs":
            pieces = " "
        elif char in "\u2018\u2019\u02bc":
            pieces = "'"
        else:
            pieces = unicodedata.normalize("NFKC", char).lower()
        out.extend(pieces)
        origin.extend([index] * len(pieces))
    return "".join(out), origin


_SSN = re.compile(r"(?<!\d)(?<!\d-)(\d{3})[ ._/-]{1,3}(\d{2})[ ._/-]{1,3}(\d{4})(?!\d)")
_NINE = re.compile(r"(?<![\w-])\d{9}(?![\w-])")
_DIGIT_RUN = re.compile(r"(?<!\d)(?<!\d\.)\d(?:[ -]?\d){12,}")
_EMAIL = re.compile(r"(?<![\w.+%-])[\w.+%-]+@(?:[\w-]{1,63}\.){1,8}[^\W\d_]{2,63}")
_PHONE = re.compile(
    r"(?<![\w-])(?:\+?1[ .-]?)?(?:\([2-9]\d{2}\) ?|[2-9]\d{2}[ .-])\d{3}[ .-]\d{4}(?![\w-])"
)
_TEN = re.compile(r"(?<![\w-])(?:\+?1)?[2-9]\d{9}(?![\w-])")

_SSN_CONTEXT = re.compile(r"\bssn\b|social.?security|\btax.?(?:payer.?)?id")
_ABA_CONTEXT = re.compile(r"\baba\b|routing|\brtn\b|transit")
_PHONE_CONTEXT = re.compile(r"phone|mobile|\bcell\b|\btel\b|\bfax\b|\bcall\b|\btext\b")


_CODE_NAME = (
    r"\b(?:c\W?v\W?[vc]\W?2?|c\W?i\W?d|csc"
    r"|(?:security|verification)\W+(?:code|value|number))\b"
)
_CODE_LINK = r"(?:\W|is|was|on|the|back|of|my|your|his|her|their|our|card|number|code|for|as){0,12}"
"""Only small words may stand between a code and its name. Any looser, and "they asked
for my security code and took 180 dollars" would match."""
_CODE_DIGITS = r"(?<!\d)(\d(?:\W?\d){2,3})\b"
_CARD_CODE = (
    re.compile(_CODE_NAME + _CODE_LINK + _CODE_DIGITS),
    re.compile(r"\b" + _CODE_DIGITS + _CODE_LINK + _CODE_NAME),
)


def _is_ssn(area: str, group: str, serial: str) -> bool:
    return area not in ("000", "666") and area < "900" and group != "00" and serial != "0000"


_DOUBLED = tuple(value * 2 - 9 if value > 4 else value * 2 for value in range(10))


def _cards(run: str) -> list[tuple[int, int]]:
    """Card numbers inside a run of digit groups.

    A card number is often followed by an expiry date or preceded by a line number
    with only a space between, so every whole-group window is tried.
    """
    groups = [(m.start(), m.end(), m.group()) for m in re.finditer(r"\d+", run)]
    hits: list[tuple[int, int]] = []
    for first, (start, _, _) in enumerate(groups):
        if run[start] not in "23456":
            continue
        # No copy of what follows and no second look at a digit: a long column of numbers
        # would take minutes. ``total`` is the Luhn sum, ``other`` the one that doubles
        # the last digit, and each further digit swaps them.
        count = total = other = 0
        for index in range(first, len(groups)):
            _, end, group = groups[index]
            count += len(group)
            if count > 19:
                break
            for char in group:
                value = int(char)
                total, other = other + value, total + _DOUBLED[value]
            if count >= 13 and total % 10 == 0:
                hits.append((start, end))
    return hits


def _is_aba(digits: str) -> bool:
    prefix = int(digits[:2])
    if not (prefix <= 12 or 21 <= prefix <= 32 or 61 <= prefix <= 72 or prefix == 80):
        return False
    weights = (3, 7, 1) * 3
    checksum = sum(int(d) * w for d, w in zip(digits, weights, strict=True)) % 10
    return digits != "0" * 9 and checksum == 0


def detect(text: str, *, context: str = "") -> tuple[Detection, ...]:
    """Every shape found in ``text``, by position in the original string.

    A bare nine- or ten-digit number is ambiguous, so it needs a telling word in
    the text or in ``context``, the name of the field it came from. The exception is
    a valid routing number inside prose, which is reported without one.
    """
    folded, origin = fold(text)
    # Field names use underscores, which would hide word boundaries.
    hints = f"{context.replace('_', ' ').lower()} {folded}"
    # Looked up once, not once for each number in the text.
    about_ssn = _SSN_CONTEXT.search(hints) is not None
    about_aba = _ABA_CONTEXT.search(hints) is not None
    bare = folded.strip()
    found: list[Detection] = []

    def add(detector: Detector, match: re.Match[str]) -> None:
        found.append(
            Detection(detector, origin[match.start()], origin[match.end() - 1] + 1)
        )

    for match in _SSN.finditer(folded):
        if _is_ssn(*match.groups()):
            add(Detector.SSN, match)
    for match in _NINE.finditer(folded):
        digits = match.group()
        alone = bare == digits
        if about_ssn and _is_ssn(digits[:3], digits[3:5], digits[5:]):
            add(Detector.SSN, match)
        elif _is_aba(digits) and (about_aba or not alone):
            add(Detector.ABA_ROUTING, match)
    for match in _DIGIT_RUN.finditer(folded):
        for start, end in _cards(match.group()):
            first, last = match.start() + start, match.start() + end
            found.append(Detection(Detector.PAN, origin[first], origin[last - 1] + 1))
    for match in _EMAIL.finditer(folded):
        add(Detector.EMAIL, match)
    for match in _PHONE.finditer(folded):
        add(Detector.US_PHONE, match)
    if _PHONE_CONTEXT.search(hints):
        for match in _TEN.finditer(folded):
            add(Detector.US_PHONE, match)
    for pattern in _CARD_CODE:
        for match in pattern.finditer(folded):
            start, end = match.span(1)
            found.append(Detection(Detector.CARD_CODE, origin[start], origin[end - 1] + 1))
    return tuple(sorted(found, key=lambda hit: (hit.start, hit.end)))


LabelFor = Callable[[Detector], str | None]


def detector_labels(
    labels: LabelScheme, mapping: Mapping[str, str] | None = None
) -> LabelFor:
    """Say which declared label each detector's hits belong to.

    A hit nobody mapped returns ``None``. Callers must treat that as "protected and
    accepted nowhere", because the deployment never said how to handle it.
    """
    chosen = {**labels.detectors, **(mapping or {})}
    unknown = sorted(set(chosen) - {item.value for item in Detector})
    if unknown:
        raise ConfigurationError(f"no such detector: {unknown}")
    for label_id in chosen.values():
        labels.get(label_id)
    declared = labels.ids()

    def label_for(detector: Detector) -> str | None:
        if detector.value in chosen:
            return chosen[detector.value]
        return detector.value if detector.value in declared else None

    return label_for
