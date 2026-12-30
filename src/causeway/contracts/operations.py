"""The sources behind a rendered statement."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .. import strict
from ..canonical import utc
from .action import When


@dataclass(frozen=True, slots=True, kw_only=True)
class Premise:
    source_id: str
    revision: int
    required: When
    through: datetime | None
    rendering_tag: str

    def __post_init__(self) -> None:
        strict.text(self.source_id, "source_id")
        strict.integer(0)(self.revision, "revision")
        if not isinstance(self.required, When):
            strict.fail("required", "invalid outcome: give a When")
        strict.text(self.rendering_tag, "rendering_tag")
        if self.through is not None:
            object.__setattr__(self, "through", utc(self.through))


@dataclass(frozen=True, slots=True, kw_only=True)
class Quote:
    page_tag: str
    version: str
    text_tag: str
    before: datetime

    def __post_init__(self) -> None:
        strict.text(self.page_tag, "page_tag")
        strict.text(self.version, "version")
        strict.text(self.text_tag, "text_tag")
        object.__setattr__(self, "before", utc(self.before))


@dataclass(frozen=True, slots=True, kw_only=True)
class Rendered:
    text: str
    premise: Premise | Quote | None

    def __post_init__(self) -> None:
        strict.optional_text(self.text, "text")
        if self.premise is not None and not isinstance(self.premise, Premise | Quote):
            strict.fail("premise", "invalid source: give a Premise or Quote")
