"""One person under two spellings of an id, and an id that is not plain text."""

from dataclasses import replace
from enum import IntEnum, StrEnum
from uuid import UUID

import pytest

from causeway.errors import ContractViolation
from causeway.registry import CapabilityResult
from guard_kit import Desk, fields_only, person


class Text(str):
    """What XML and HTML parsers return."""


class Ref(StrEnum):
    A = "R-1"


class Number(IntEnum):
    A = 42


def ask_and_approve(store, asks, votes):
    d = Desk(store)
    _, waiting = d.waiting(run=d.run(person(asks, "clerk")))

    def approve():
        d.vote(waiting.approval_id, person(votes, "lead"))
        d.resume(waiting)

    return d, approve


@pytest.mark.parametrize(
    ("asks", "votes"),
    [
        ("petra.weiss", "PETRA.WEISS"),
        ("petra.gro\u00df", "PETRA.GROSS"),
        ("petra", "\uff50\uff45\uff54\uff52\uff41"),
        ("ste\ufb00i", "steffi"),
    ],
)
def test_one_person_two_spellings(store, asks, votes):
    d, approve = ask_and_approve(store, asks, votes)
    with pytest.raises(ContractViolation, match="cannot decide their own action"):
        approve()
    assert not d.library.did("refund_deposit")


@pytest.mark.parametrize("votes", ["lead-omar", "clerk-01"])
def test_two_people(store, votes):
    """An id from the sign-in is not typed: clerk-1 and clerk-01 are two accounts."""
    d, approve = ask_and_approve(store, "clerk-1", votes)
    approve()
    assert d.library.did("refund_deposit") == 1


def landed(store, ref, plain):
    def handler(intent, grant):
        d.library.write(intent, grant)
        return CapabilityResult(external_ref=ref)

    d = Desk(store, change=fields_only("refund_deposit", lambda c: replace(
        c, handler=handler,
        verifier=lambda i, r: type(r.external_ref) is type(plain) and r.external_ref == plain,
        reconciler=lambda i, k: CapabilityResult(external_ref=plain),
    )))
    return d, d.approved()[1]


@pytest.mark.parametrize(
    ("ref", "plain"),
    [
        ("R-1", "R-1"),
        (42, 42),
        (Text("R-1"), "R-1"),
        (Ref.A, "R-1"),
        (Number.A, 42),
        (UUID(int=5), "00000000-0000-0000-0000-000000000005"),
    ],
    ids=["text", "number", "text subclass", "enum", "number enum", "uuid"],
)
def test_reference_is_plain(store, ref, plain):
    d, waiting = landed(store, ref, plain)
    assert d.resume(waiting).verified
    assert store.action(waiting.action_id).given_ref == plain
