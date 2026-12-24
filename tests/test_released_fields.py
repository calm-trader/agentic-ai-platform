"""Leaving out ``fields`` asks for everything, and everyone who decides has to hear that."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from causeway.contracts.facts import Fact, FactCondition, FactRequest
from causeway.contracts.policy import Obligation
from causeway.evidence import events
from causeway.gateway.facts import answer
from causeway.policy.pack import Rule, RuleEffect
from causeway.stores import MemoryStore
from guard_kit import AUDITOR, READ, Desk, ToolLibrary

ALL = {"name", "email", "tools_out"}


@dataclass(slots=True)
class Consents(ToolLibrary):
    """The member agreed that some fields may be read, and the register knows which."""

    agreed: frozenset[str] = frozenset({"tools_out"})
    asked: list[frozenset[str]] = field(default_factory=list)

    def fetch(self, request: FactRequest) -> Fact | None:
        self.asked.append(request.fields)
        holds = request.fields <= self.agreed
        return answer(request, holds=holds, source="register", ref="C-1")


CONSENT = Rule(
    "reading-needs-consent",
    RuleEffect.REQUIRE,
    capabilities=frozenset({"read_member"}),
    facts=(FactCondition("address_confirmed"),),
)


def consenting(*rules: Rule, **how: Any) -> Desk:
    return Desk(MemoryStore(), Consents(), rules=(CONSENT, *rules), **how)


def test_naming_no_fields_asks_consent_for_all_of_them() -> None:
    desk = consenting()
    library: Any = desk.library
    run = desk.run()
    run.act("read_member", {**READ, "fields": ["tools_out"]})
    assert set(library.asked) == {frozenset({"tools_out"})} and len(library.grants) == 1
    library.asked.clear()
    reason = desk.refused(lambda: run.act("read_member", READ))
    assert reason == "fact_missing:address_confirmed"
    assert set(library.asked) == {frozenset(ALL)} and len(library.grants) == 1


def test_consent_is_asked_for_what_the_rules_leave_and_no_more() -> None:
    narrow = Rule(
        "count-only",
        RuleEffect.REQUIRE,
        capabilities=frozenset({"read_member"}),
        permitted_fields=frozenset({"tools_out", "shoe_size"}),
    )
    desk = consenting(narrow)
    library: Any = desk.library
    receipt = desk.run().act("read_member", READ)
    assert set(library.asked) == {frozenset({"tools_out"})}
    assert set(receipt.output) == {"tools_out"}


def test_an_empty_list_of_fields_is_refused() -> None:
    """The handler could read it as "no filter" and the rules as "nothing"."""
    desk = consenting()
    run = desk.run()
    assert desk.refused(lambda: run.act("read_member", {**READ, "fields": []})) == (
        "validation_failed"
    )
    assert not desk.library.grants


@pytest.mark.parametrize(
    ("asked", "shown"), [({}, ("email", "name", "tools_out")), ({"fields": ["name"]}, ("name",))]
)
def test_the_reviewer_reads_what_would_be_released(
    asked: dict[str, Any], shown: tuple[str, ...]
) -> None:
    reviewed = Rule(
        "ask-a-lead",
        RuleEffect.REQUIRE,
        capabilities=frozenset({"read_member"}),
        obligations=frozenset(
            {Obligation.REQUIRE_HUMAN_APPROVAL, Obligation.RECORD_DISCLOSURE}
        ),
    )
    desk = Desk(MemoryStore(), rules=(reviewed,))
    _, pause = desk.waiting("read_member", {**READ, **asked}, key=None)
    item, _, _ = desk.store.approval(pause.approval_id)
    assert item.packet.releases == shown
    desk.vote(pause.approval_id)
    assert set(desk.resume(pause).output) == set(shown)
    (event,) = desk.events(events.DISCLOSURE_RECORDED)
    detail = desk.store.protected(event.protected_ref or "", reader=AUDITOR, reason="test")
    assert detail["what"] == sorted(shown)


def test_more_to_release_than_was_approved_is_stale() -> None:
    """A restart brought a wider rule while the approval was waiting."""

    def reviewed(*fields: str) -> tuple[Rule, ...]:
        return (
            Rule(
                "ask-a-lead",
                RuleEffect.REQUIRE,
                capabilities=frozenset({"read_member"}),
                obligations=frozenset({Obligation.REQUIRE_HUMAN_APPROVAL}),
                permitted_fields=frozenset(fields),
            ),
        )

    desk = Desk(MemoryStore(), rules=reviewed("tools_out"))
    _, pause = desk.approved("read_member", READ, key=None)
    wider = Desk(MemoryStore(), rules=reviewed("tools_out", "email"))
    desk.guard._policy = wider.guard._policy
    assert desk.refused(lambda: desk.resume(pause)) == "stale_preview"
    assert not desk.library.grants
