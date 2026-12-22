"""What is stored comes back equal, and a stored file can never run code."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

import pytest

from causeway.canonical import CanonicalEncodingError, digest
from causeway.contracts.identity import AuthStrength
from causeway.contracts.risk import RiskTier
from causeway.contracts.store import ActionRecord, ActionStatus
from causeway.errors import ContractViolation
from causeway.stores import codec
from store_helpers import EMERGENCY, NOW, SIGNER, approval_for, receipt_for, record, vote_on


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        1,
        2**80,
        0.1,
        -0.0,
        "caf\u0065\u0301 \U0001f600 \x00 \u2028",
        Decimal("0.10"),
        Decimal("1E+3"),
        Decimal("-0"),
        NOW,
        b"\x00\xff",
        [1, (2, [3])],
        frozenset({"b", "a"}),
        frozenset({Decimal("1.0"), "1.0"}),
        AuthStrength.STEP_UP,
        ActionStatus.WAITING,
        {"$decimal": "1"},
        {"$type": "ActionRecord", "fields": {}},
        {"$map": {"a": 1}, "b": Decimal(1)},
        {"nested": {"$enum": [1, {"$set": []}]}},
    ],
)
def test_every_value_comes_back_equal_and_of_the_same_type(value: Any) -> None:
    back = codec.loads(codec.dumps(value), type(value))
    assert back == value
    assert type(back) is type(value)
    assert str(back) == str(value) or isinstance(value, frozenset)
    assert digest(back) == digest(value)


def test_a_time_in_another_zone_is_the_same_moment() -> None:
    there = datetime(2026, 7, 1, 9, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    back = codec.loads(codec.dumps(there), datetime)
    assert back == there
    assert back.tzinfo is UTC


def test_records_keep_their_digests_and_signatures() -> None:
    item = record(break_glass=EMERGENCY)
    for value in (item, receipt_for(item), approval_for(item), vote_on(approval_for(item))):
        assert codec.loads(codec.dumps(value), type(value)) == value
    signed = codec.loads(codec.dumps(item), ActionRecord).delegation
    assert signed.body.break_glass == EMERGENCY
    assert signed.body.constraints.max_risk_tier is RiskTier.R3_CUSTOMER_IMPACT
    assert SIGNER.verify("delegation", signed.body, signed.signature, signed.key_id)


def test_the_text_is_the_same_for_equal_values() -> None:
    assert codec.dumps({"a": frozenset("xyz"), "b": 1}) == codec.dumps(
        {"b": 1, "a": frozenset("zyx")}
    )


class Stranger(Enum):
    """Not a contract type."""

    A = 1


@pytest.mark.parametrize(
    "value",
    [object(), Stranger.A, float("nan"), Decimal("NaN"), {1: "a"}, "\ud800", datetime(2026, 1, 1)],
)
def test_what_cannot_be_stored_faithfully_is_refused(value: Any) -> None:
    with pytest.raises(CanonicalEncodingError):
        codec.dumps(value)


@pytest.mark.parametrize(
    "text",
    [
        "{",
        '{"$type": "Popen", "fields": {"args": "id"}}',
        '{"$type": "os.system", "fields": {}}',
        '{"$type": "RiskTier", "fields": {}}',
        '{"$type": "ActionRecord", "fields": {}}',
        '{"$type": "Principal", "fields": {"id": "x", "extra": 1}}',
        '{"$enum": ["Principal", "id"]}',
        '{"$enum": ["RiskTier", "__class__"]}',
        '{"$decimal": "abc"}',
        '{"$decimal": "1", "x": 2}',
        '{"$unknown": 1}',
        '"only text"',
    ],
)
def test_a_tampered_record_is_an_error_and_nothing_else(text: str) -> None:
    with pytest.raises(ContractViolation):
        codec.loads(text, ActionRecord)


def test_the_form_is_plain_json() -> None:
    assert json.loads(codec.dumps(Decimal("1.5"))) == {"$decimal": "1.5"}
