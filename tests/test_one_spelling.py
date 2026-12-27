"""One thing has one spelling. A second one would be a second person to every limit."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from causeway.adapters.tools import export_tools
from causeway.errors import ContractViolation, ValidationFailed
from causeway.registry.capability import Capability
from causeway.stores import MemoryStore
from guard_kit import LEND, REFUND, Desk

WIDE = "M-\uff11\uff10\uff10\uff11"
OTHERS = (
    WIDE,
    "M-\u0661\u0660\u0660\u0661",
    "M-\U0001d7cf\U0001d7ce\U0001d7ce\U0001d7cf",
    "M-1\uff1001",
)


def member(pattern: str, **more: Any) -> Callable[[Capability], Capability]:
    """Every capability of the library, with another pattern for a member's id."""

    def change(item: Capability) -> Capability:
        arguments = tuple(
            replace(spec, pattern=pattern, **more) if spec.name == "member_id" else spec
            for spec in item.arguments
        )
        return replace(item, arguments=arguments)

    return change


def takes(change: Callable[[Capability], Capability], member_id: str) -> bool:
    capability = Desk(MemoryStore(), change=change).platform.registry.get("refund_deposit")
    try:
        capability.normalise({**REFUND, "member_id": member_id})
    except ValidationFailed:
        return False
    return True


@pytest.mark.parametrize("spelling", OTHERS)
@pytest.mark.parametrize("pattern", [
    r"M-\d{4}", r"M-\w{4}", r"M-[0-9\u0660-\u0669\uff10-\uff19\U0001d7ce-\U0001d7d7]{4}",
])
def test_an_id_in_other_digits_is_not_a_second_person(pattern: str, spelling: str) -> None:
    assert takes(member(pattern), "M-1001")
    assert not takes(member(pattern), spelling)
    assert not takes(member(pattern, any_script=True), spelling)


def test_ids_with_other_letters_are_possible_in_one_spelling() -> None:
    names = member(r"M-\w{1,24}", any_script=True)
    assert takes(names, "M-J\u00f6rg")
    assert not takes(member(r"M-\w{1,24}"), "M-J\u00f6rg")
    for other in ("M-Jo\u0308rg", "M-\uff2a\u00f6rg", "M-J\u00f6rg\u200b"):
        assert not takes(member(r"M-\S{1,24}", any_script=True), other)


def test_capitals_are_not_a_second_person() -> None:
    desk = Desk(MemoryStore(), change=member(r"[Mm]-\w{1,24}"))

    def lend(name: str, key: str) -> None:
        run = desk.run(subject=name, capabilities=frozenset({"lend_tool"}))
        run.act("lend_tool", {**LEND, "member_id": name}, key=key)

    for number, name in enumerate(("M-ab", "m-ab", "M-AB")):
        lend(name, f"k-{number}")
    assert desk.refused(lambda: lend("m-AB", "k-9")) == "limit_reached"


def test_capitals_do_not_hide_who_did_the_other_half() -> None:
    desk = Desk(MemoryStore(), change=member(r"[Mm]-\d{4}"))
    first = desk.run(subject="M-1001", capabilities=frozenset({"change_address"}))
    change = {"member_id": "M-1001", "address": "1 New Road"}
    _, pause = desk.approved("change_address", change, run=first)
    desk.resume(pause)
    given = {**REFUND, "member_id": "m-1001"}
    again = desk.run(subject=given["member_id"], capabilities=frozenset({"refund_deposit"}))
    assert desk.refused(lambda: again.act("refund_deposit", given, key="k-2")) == (
        "separation_of_duties"
    )


def test_a_pattern_for_every_script_is_not_published_as_ascii() -> None:
    desk = Desk(MemoryStore(), change=member(r"M-\d{4}", any_script=True))
    (tool,) = export_tools([desk.platform.registry.get("lend_tool")])
    assert "pattern" not in tool.schema["properties"]["member_id"]


# -- stop switches -------------------------------------------------------------


def test_a_switch_that_would_stop_nothing_is_refused() -> None:
    desk = Desk(MemoryStore())
    for scope in ("capability:Lend_tool", "domain:Nowhere", "model:nobody", "capabilty:lend_tool"):
        with pytest.raises(ContractViolation):
            desk.platform.set_switch(scope, off=True, by="on-call", reason="drill")
    desk.platform.set_switch("capability:lend_tool", off=True, by="on-call", reason="drill")
    run = desk.run()
    assert desk.refused(lambda: run.act("lend_tool", LEND, key="k")) == "kill_switch"


def test_a_tenant_with_a_space_can_be_stopped_and_an_unknown_one_warns(
    recwarn: pytest.WarningsRecorder,
) -> None:
    desk = Desk(MemoryStore())
    run = desk.run()
    run.act("lend_tool", LEND, key="k")
    desk.platform.set_switch(f"tenant:{run.tenant}", off=True, by="on-call", reason="drill")
    assert not recwarn.list
    with pytest.warns(RuntimeWarning, match="check the spelling"):
        desk.platform.set_switch("tenant:Brook  Street", off=True, by="on-call", reason="drill")
    assert desk.store.switched_off(["tenant:Brook  Street"])
    with pytest.raises(ContractViolation):
        desk.store.set_switch("tenant: ", off=True, by="on-call", reason="drill")
