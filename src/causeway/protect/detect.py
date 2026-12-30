"""Pattern detectors for a few well-shaped identifiers. A backstop, not a control.

The control is the label a system of record puts on a value, and the token that
follows it. The key detector also checks ids. Number detectors check only prose.
They cover United States social security numbers, payment card numbers, ABA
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
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

from ..contracts.labels import LabelScheme
from ..errors import ConfigurationError, ValidationFailed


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
    CREDENTIAL = "credential"
    LINK = "link"


@dataclass(frozen=True, slots=True)
class Detection:
    """Where a shape was found. It carries no value, so it is safe to log."""

    detector: Detector
    start: int
    end: int


@lru_cache(maxsize=4096)
def _fold_one(char: str) -> str:
    category = unicodedata.category(char)
    if category == "Cf":
        return ""
    if category == "Pd":
        return "-"
    if category == "Nd":
        return str(unicodedata.digit(char))
    if category == "Zs":
        return " "
    if char in "\u2018\u2019\u02bc":
        return "'"
    return unicodedata.normalize("NFKC", char).lower()


_Origin = Callable[[int, int], tuple[int, int]]


def fold(text: str) -> tuple[str, _Origin]:
    """Return one spelling and a way to translate any match back to the input.

    Full-width digits, invisible joiners and typographic dashes all read the same to
    a person and to the system that receives them, so they must match the same.
    """
    out: list[str] = []
    origin: list[int] = []
    for index, char in enumerate(text):
        pieces = _fold_one(char)
        out.extend(pieces)
        origin.extend([index] * len(pieces))
    raw = "".join(out)
    folded = unicodedata.normalize("NFC", raw)
    if folded == raw:
        return folded, lambda start, end: (origin[start], origin[end - 1] + 1)

    # NFC can join letters and reorder marks. Each decomposed character still
    # occurs in its original order relative to other copies of that character.
    positions: dict[str, deque[int]] = defaultdict(deque)
    for char, index in zip(raw, origin, strict=True):
        for part in unicodedata.normalize("NFD", char):
            positions[part].append(index)
    sources = [
        [positions[part].popleft() for part in unicodedata.normalize("NFD", char)]
        for char in folded
    ]

    def span(start: int, end: int) -> tuple[int, int]:
        indices = [i for group in sources[start:end] for i in group]
        return min(indices), max(indices) + 1

    return folded, span


_SSN = re.compile(r"(?<!\d)(?<!\d-)(\d{3})[ ._/-]{1,3}(\d{2})[ ._/-]{1,3}(\d{4})(?!\d)")
_NINE = re.compile(r"(?<![\w-])\d{9}(?![\w-])")
_DIGIT_RUN = re.compile(r"(?<!\d)(?<!\d\.)\d(?:[ -]?\d){12,}")
_EMAIL = re.compile(r"(?<![\w.+%-])[\w.+%-]+@(?:[\w-]{1,63}\.){1,8}[^\W\d_]{2,63}")
_PHONE = re.compile(
    r"(?<![\w-])(?:\+?1[ .-]?)?(?:\([2-9]\d{2}\) ?|[2-9]\d{2}[ .-])\d{3}[ .-]\d{4}(?![\w-])"
)
_TEN = re.compile(r"(?<![\w-])(?:\+?1)?[2-9]\d{9}(?![\w-])")

# A bearer may be a person. Look for a digit, token punctuation or a long opaque value.
_CREDENTIAL = re.compile(
    r"""\b(?:(?:api|access|secret|private)[ _-]?key|"""
    r"""(?:access|refresh|auth|session)[ _-]?token|client[ _-]?secret"""
    r"""|password|passwd|passphrase|secret|token|key(?=["']?(?:\s*[:=]|\s+is\s)))\b["']?"""
    # "The password is wrong" and "the key is under the mat" are ordinary sentences.
    # A value has a digit, is quoted, has the shape of a token, or is one very long word.
    r"""(?:\s+(?=[a-z_+/=]*[0-9])(?=[0-9_+/=]*[a-z])[a-z0-9_+/=]{8,}"""
    r"""|\s+["']?(?:[a-z0-9_-]+\.){2}[a-z0-9_-]+|\s+["']?[a-z]{20,}[^\s"',;]*"""
    r"""|(?:\s*[:=]\s*|\s+is\s+)(?:(?=["'][^"'\n]{4,}["'])["'][^"'\n]+"""
    r"""|["']?(?=[^\s"',;]{6})(?=[^\s"',;]*[0-9])[^\s"',;]+"""
    r"""|["']?(?:[a-z0-9_-]+\.){2}[a-z0-9_-]+|["']?[a-z]{20,}[^\s"',;]*))"""
    r"|\beyj[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]{8,}"
    r"|-----begin (?:[a-z0-9]+ ){0,3}private key-----"
    r"|\bbearer\s+(?=[a-z0-9._~+/=-]{8})(?:[a-z]*[0-9_~+/=-]|[a-z]+\.[a-z0-9]|[a-z]{20})"
    r"[a-z0-9._~+/=-]*"
    r"|(?:akia|asia)[a-z0-9]{16}"
    r"|(?<![a-z])sk-(?=[0-9_-]*[a-z])(?=[a-z_-]*[0-9])[a-z0-9_-]{16,}"
    r"|(?:gh[pousr]_|github_pat_|sk_live_"
    r"|xox[baprs]-|glpat-|aiza)[a-z0-9_-]{12,}"
)
# Capture the target also when the markup has no absolute URL. Without a host
# there is nothing to compare with the list of permitted hosts.
# Keep the start of a scheme anchored. Trying every suffix of a long dotted
# name would make scanning an ordinary document quadratic.
_LOOKALIKES = str.maketrans({
    "\u3002": ".", "\u2219": ".", "\xb7": ".", "\u2024": ".", "\ua789": ":", "\u2236": ":",
    "\u2215": "/", "\u2044": "/", "\u29f8": "/",
})
_HOST = r"(?<![\w-])(?:[\w-]{1,63}\.){1,32}(?:[^\W\d_][\w-]{0,62}|\d{1,3})"
_BARE = re.compile(_HOST + r"(?![\w-])")
# "120.5/80" and "is it 9.30?" are not addresses: a site ends in letters, or is four numbers.
_SITE = (
    r"(?<![\w-])(?:(?:[\w-]{1,63}\.){1,32}(?=[^\W\d_][\w-])[\w-]{2,63}"
    r"|(?:\d{1,3}\.){3}\d{1,3})"
)
_PATH = _SITE + r"(?::\d+)?(?:[/\\]|[?#](?=\w))"
# What a phone or a mail program opens without "//". Any other word before a colon can be
# "MRN:12345" or "Priority:high", so a reviewer sees it and it is not refused.
_OPENS = (
    r"(?:https?|ftps?|mailto|tel|callto|sms|smsto|mms|sips?|xmpp|facetime(?:-audio)?|skype"
    r"|whatsapp|viber|imessage|msteams|slack|zoommtg|zoomus|webcal|geo|javascript|vbscript|blob"
    r"|view-source|itms[a-z-]*|ms-[a-z-]+|search-ms|web\+[a-z]+|x-[a-z.-]+|magnet|ssh|telnet|ldaps?"
    r"|smb|bitcoin|ethereum|lightning|upi|venmo|cashapp|zoomphonecall|intent)"
)
_WORD_COLON = re.compile(r"(?<![a-z0-9+.-])([a-z][a-z0-9+.-]{1,30}):(?=[a-z/?+@])")
_LINK = re.compile(
    r"""(?:\]\s*\(\s*<?|\]\s*:\s*<?|\b(?:href|src|srcset)\s*=\s*["']?\s*)"""
    r"""(?P<target>[^\s"'<>)]+)"""
    rf"""|(?P<url>(?:(?<![a-z0-9+.-]){_OPENS}:(?=\S|$)|\bdata:(?=[^\s"'<>):,]*,)"""
    r"""|(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*://|//(?=\S)"""
    rf"""|{_PATH})[^\s"'<>)]*)"""
    r"|\]\s*\[|<\s*(?:a|img|area|link)\b(?![^<>]{0,2048}\b(?:href|src)\s*=)"
)


# Only closed sets of ordinary words. A surname can also be a real domain.
_DAY = r"(?:Mon|Tues?|Wed|Thurs?|Thu|Fri|Sat|Sun)"
_PROSE = re.compile(
    rf"(?:{_DAY}\.{_DAY}/{_DAY}(?:\.{_DAY})?"
    r"|tab\.(?:Morning|Noon|Evening)/(?:morning|noon|evening)"
    r"|ID\.(?:Passport|Licence|License)/(?:passport|licence|license))[.,;!?]?"
)


def _links(text: str, folded: str, origin: _Origin) -> Iterable[tuple[re.Match[str], bool]]:
    for match in _LINK.finditer(folded.translate(_LOOKALIKES)):
        first, last = origin(*match.span())
        original = text[first:last]
        yield match, bool(_PROSE.fullmatch(original))


_JOINING = {
    "ARABIC", "SYRIAC", "MANDAIC", "MONGOLIAN", "NKO", "ADLAM", "MANICHAEAN", "PHAGS-PA",
    "SOGDIAN", "DEVANAGARI", "BENGALI", "GURMUKHI", "GUJARATI", "ORIYA", "TAMIL", "TELUGU",
    "KANNADA", "MALAYALAM", "SINHALA", "MYANMAR", "KHMER", "TIBETAN", "JAVANESE", "BALINESE",
}


def _script(text: str, i: int, step: int) -> str:
    # Vowel signs and the virama can sit between a joiner and its base letter.
    while 0 <= i < len(text) and unicodedata.category(text[i]).startswith("M"):
        i += step
    if 0 <= i < len(text) and text[i].isalpha():
        return unicodedata.name(text[i], "").partition(" ")[0]
    return ""


# Default ignorable characters outside the Unicode format category, plus Braille blank.
_INVISIBLE = re.compile(
    r"[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2065\u2800\u3164"
    r"\ufe00-\ufe0f\uffa0\ufff0-\ufff8\U000e0000-\U000e0fff]"
)


def _emoji(char: str) -> bool:
    return (unicodedata.category(char) in {"So", "Sk"}
            and ("\U0001f000" <= char <= "\U0001faff" or "\u2190" <= char <= "\u2bff"
                 or char in "©®™㊗㊙"))


def _variant(text: str, i: int) -> bool:
    if not i:
        return False
    char, base = text[i], text[i - 1]
    name = unicodedata.name(base, "")
    if char in "\u180b\u180c\u180d\u180f":
        return name.startswith("MONGOLIAN LETTER ")
    if char in "\ufe0e\ufe0f" and (
        _emoji(base) or (base in "#*0123456789" and text[i + 1:i + 2] == "\u20e3")
    ):
        return True
    if "\ufe00" <= char <= "\ufe0f" or "\U000e0100" <= char <= "\U000e01ef":
        return name.startswith(("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-"))
    return False


def _joined(text: str, i: int) -> bool:
    left = _script(text, i - 1, -1)
    # A joiner after a virama can shape the last letter, as in Malayalam.
    if left in _JOINING and (
        left == _script(text, i + 1, 1) or unicodedata.combining(text[i - 1]) == 9
    ):
        return True
    if text[i] != "\u200d" or not i or i + 1 == len(text):
        return False
    prior = i - 1
    if text[prior] in "\ufe0e\ufe0f" or "🏻" <= text[prior] <= "🏿":
        prior -= 1
    return prior >= 0 and _emoji(text[prior]) and _emoji(text[i + 1])


def _hidden(text: str, i: int) -> str | None:
    char = text[i]
    if char in "\t\n" or " " <= char <= "~":
        return None
    if char in "\u200c\u200d" and _joined(text, i):
        return None
    category = unicodedata.category(char)
    if category == "Cf":
        return "format"
    if category in {"Cc", "Cs"} or (_INVISIBLE.fullmatch(char) and not _variant(text, i)):
        return "hidden"
    return None


def one_break(text: str) -> str:
    """Every line break as a newline, or a file from another system looks hidden."""
    return re.sub(r"\r\n?|[\x0b\x0c\x85\u2028\u2029]", "\n", text)


def map_unique(pairs: Iterable[tuple[str, Any]]) -> dict[str, Any]:
    """Refuse the whole table if two rows now have the same name."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationFailed(
                "table: duplicate key: use distinct names or put protected values in rows"
            )
        result[key] = value
    return result


def visible(value: Any) -> tuple[Any, int]:
    """``value`` without the characters that nobody can see, and how many there were.

    A person who checks a record cannot see them and a model reads them, so an instruction
    can hide there. A control character stands between two things, so it leaves a space:
    2, NUL, 3 must not read as 23.
    """
    if isinstance(value, str):
        text = one_break(value)
        kinds = [_hidden(text, i) for i in range(len(text))]
        kept = "".join(
            char if not kind else " " if unicodedata.category(char) == "Cc" else ""
            for char, kind in zip(text, kinds, strict=True)
        )
        return kept, sum(map(bool, kinds))
    if isinstance(value, Mapping):
        names = [visible(name) for name in value]
        parts = [visible(part) for part in value.values()]
        return (
            map_unique((name, part) for (name, _), (part, _) in zip(names, parts, strict=True)),
            sum(count for _, count in (*names, *parts)),
        )
    if isinstance(value, list | tuple):
        parts = [visible(part) for part in value]
        kind = list if isinstance(value, list) else tuple  # a row of a database has its own type
        return kind(part for part, _ in parts), sum(count for _, count in parts)
    return value, 0


def format_problem(text: str) -> str | None:
    """Keep visible words and emoji while refusing hidden instructions."""
    for i, char in enumerate(text):
        if kind := _hidden(text, i):
            return f"invisible text: remove the {kind} character U+{ord(char):04X}"
    return None


def review_reason(text: str, *, hidden: str = "") -> str:
    """Keep the original spelling. Mark omissions when quoting an old vote."""
    line = re.sub(r"[\t-\r\x1c-\x1e\x85\u2028\u2029]+", " ", text)
    return "".join(hidden if _hidden(line, i) else char for i, char in enumerate(line))


def joiners(text: str, field: str) -> tuple[str, ...]:
    return tuple(
        f"{field}: joiner U+{ord(char):04X} at character {i}"
        for i, char in enumerate(text, 1) if char in "\u200c\u200d"
    )


def link_host(target: str) -> str | None:
    """Reject ambiguous authorities. Different viewers parse these differently."""
    if target.startswith("www.") or re.match(_PATH, target):
        target = "//" + target
    if "\\" in target or any(ord(char) < 32 for char in target):
        return None
    try:
        address = urlsplit(target)
        if address.username is not None or not address.netloc.isascii():
            return None
        return address.hostname
    except ValueError:
        return None


def links_in(preview: Mapping[str, str], *other: str) -> tuple[str, ...]:
    """List only hosts, without paths or query strings from the preview."""
    hosts = set()
    for text in (*preview.values(), *other):
        folded, origin = fold(text)
        plain = folded.translate(_LOOKALIKES)
        end = 0
        for match, prose in _links(text, folded, origin):
            hosts.update(_possible(plain[end:match.start()]))
            end = match.end()
            if not prose and (host := link_host(match.group("url") or match.group("target") or "")):
                hosts.add(host)
        hosts.update(_possible(plain[end:]))
    return tuple(sorted(hosts))


def _possible(text: str) -> set[str]:
    names = {f"possible link: {match[1]}:" for match in _WORD_COLON.finditer(text)}
    for match in _BARE.finditer(text):
        host = match.group()
        tail = host.rsplit(".", 1)[1]
        if len(tail) >= 2 and (tail[0].isalpha() or host.count(".") == 3):
            names.add(f"possible link: {host}")
    return names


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


def detect(text: str, *, context: str = "", keys_only: bool = False) -> tuple[Detection, ...]:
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
        found.append(Detection(detector, *origin(*match.span())))

    for match in _CREDENTIAL.finditer(folded):
        add(Detector.CREDENTIAL, match)
    if keys_only:
        return tuple(found)
    for match, prose in _links(text, folded, origin):
        if prose:
            continue
        start, end = match.span(match.lastgroup or 0)
        found.append(Detection(Detector.LINK, *origin(start, end)))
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
            found.append(Detection(Detector.PAN, *origin(first, last)))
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
            found.append(Detection(Detector.CARD_CODE, *origin(start, end)))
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
