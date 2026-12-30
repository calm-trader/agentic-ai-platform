"""Controls: which outside requirement each mechanism helps with, and how far it goes.

A control entry exists to be checked by someone who does not trust us. So it links to
its source, says on which day its legal status was checked, and says what the
organisation still has to do. ``coverage`` is a claim with a price:

* ``enforced``: the code refuses otherwise. Must name a check that proves it.
* ``supported``: the code helps, but people or other systems have to do the rest.
* ``organisation``: software cannot do this. Must not name a check, because a green
  tick beside it would suggest that it can.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any

from .. import strict
from ..errors import ConfigurationError


class ControlStatus(StrEnum):
    """Whether the source binds anyone today."""

    IN_FORCE = "in_force"
    FINAL_NOT_IN_EFFECT = "final_not_in_effect"
    """Adopted, with a later effective date."""
    PROPOSED = "proposed"
    GUIDANCE = "guidance"
    """Published advice or a voluntary framework. Binds nobody by itself."""
    INDUSTRY_STANDARD = "industry_standard"
    """Binding through a contract, not through law."""


class Coverage(StrEnum):
    """How much of the requirement the framework carries."""

    ENFORCED = "enforced"
    SUPPORTED = "supported"
    ORGANISATION = "organisation"


_CLAIMS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        ("compliant", r"\bcompliant\b"),
        ("tamper-proof", r"\btamper[\s-]*proof"),
        ("de-identified data", r"\bde[\s-]*identified\s+data\b"),
    )
)


def refuse_claims(value: Any, path: str) -> None:
    """Refuse text that promises what software cannot, anywhere inside ``value``.

    A product is not "compliant"; an organisation is. The check is a plain word
    search, so a sentence that *denies* the claim is refused too. Reword it.
    """
    for place, words in _texts(value, path):
        # Dashes and spaces come in many forms that look the same to a reader.
        plain = re.sub(r"[\u2010-\u2015\u2212]", "-", unicodedata.normalize("NFKC", words))
        plain = plain.replace("\u00ad", "").replace("\u200b", "")
        for name, pattern in _CLAIMS:
            if pattern.search(plain):
                strict.fail(place, f"claims must not say {name!r}")


def _texts(value: Any, path: str) -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _texts(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            yield from _texts(item, f"{path}[{index}]")


@dataclass(frozen=True, slots=True)
class Control:
    """One outside requirement and an honest account of what the framework does for it."""

    id: str
    source: str
    """The citation, as a lawyer would look it up."""
    title: str
    requirement: str
    """What the source asks, in our words."""
    status: ControlStatus
    status_date: date
    """The day somebody last checked the status. Not the day the rule was made."""
    url: str
    coverage: Coverage
    you_must: str
    """What the organisation still has to do. Never empty."""
    mechanism: str = ""
    checks: tuple[str, ...] = ()
    """Conformance checks or tests that prove an ``enforced`` claim."""
    evidence: tuple[str, ...] = ()
    """What an auditor can look at."""
    facts: tuple[str, ...] = ()
    """The facts this mechanism rests on. A check then proves the claim only on an action
    for which policy asks about them. Without one, the claim was not tested on this app."""

    def __post_init__(self) -> None:
        owner = f"control {self.id!r}"
        strict.name(self.id, f"{owner}.id")
        if not isinstance(self.coverage, Coverage):
            strict.fail(f"{owner}.coverage", "invalid value: use Coverage")
        if not isinstance(self.status, ControlStatus):
            strict.fail(f"{owner}.status", "invalid value: use ControlStatus")
        for name in ("checks", "facts", "evidence"):
            strict.members(getattr(self, name), f"{owner}.{name}", strict.text,
                           kind=tuple, empty=True)
        problems: list[str] = []
        if not self.url.startswith("https://"):
            problems.append("needs an https link to its source")
        if not self.you_must.strip():
            problems.append("must say what the organisation still has to do")
        if self.coverage is Coverage.ENFORCED and not self.checks:
            problems.append("claims to be enforced but names no check")
        if self.coverage is Coverage.ORGANISATION and self.checks:
            problems.append("is for the organisation to do, so it cannot name a check")
        if self.coverage is not Coverage.ORGANISATION and not self.mechanism.strip():
            problems.append("must name the mechanism")
        if problems:
            raise ConfigurationError(f"control {self.id!r} " + "; ".join(problems))
        for name in ("source", "title", "requirement", "you_must", "mechanism"):
            refuse_claims(getattr(self, name), f"control {self.id!r}.{name}")


def read_controls(raw: Any, path: str, *, profile_id: str) -> tuple[Control, ...]:
    """Read ``controls.json``. The caller has already checked its words for claims."""
    with strict.StrictObject(raw, path) as obj:
        owner = obj.get("profile", strict.name, profile_id)
        if owner != profile_id:
            strict.fail(f"{path}.profile", f"belongs to {owner!r}, not {profile_id!r}")
        obj.get("as_of", strict.day, None)
        return obj.need("controls", strict.list_of(_read_control, allow_empty=True))


def _read_control(raw: Any, path: str) -> Control:
    many = strict.list_of(strict.text, allow_empty=True)
    with strict.StrictObject(raw, path) as obj:
        values: dict[str, Any] = {
            "id": obj.need("id", strict.name),
            "source": obj.need("source", strict.text),
            "title": obj.need("title", strict.text),
            "requirement": obj.need("requirement", strict.text),
            "status": obj.need("status", strict.enumeration(ControlStatus)),
            "status_date": obj.need("status_date", strict.day),
            "url": obj.need("url", strict.text),
            "coverage": obj.need("coverage", strict.enumeration(Coverage)),
            "you_must": obj.need("you_must", strict.text),
            "mechanism": obj.get("mechanism", strict.optional_text, ""),
            "checks": obj.get("checks", many, ()),
            "evidence": obj.get("evidence", many, ()),
            "facts": obj.get("facts", many, ()),
        }
    return strict.build(path, lambda: Control(**values))
