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


def test_only_output_names_mark_old_tags() -> None:
    from dataclasses import replace

    from causeway.contracts.store import undo_states
    from test_undo import action, back

    old = replace(action(1, "", reference="previous"), output_names=None)
    body = codec.dumps(old)
    assert "legacy_tags" not in body
    restored = codec.loads(body, ActionRecord)
    assert undo_states([restored, back(2, "previous")])["1"] == "unclear"


def test_stored_form() -> None:
    """Pin the SQL, wire fields, enum values, encoder and comparison tags to a version."""
    import hashlib
    import inspect
    from dataclasses import fields, is_dataclass

    from causeway import strict
    from causeway.authority.signer import keyed_tag
    from causeway.contracts.action import resource_key
    from causeway.contracts.identity import party_key, person_key, subject_key
    from causeway.contracts.limits import limit_key
    from causeway.evidence import events
    from causeway.stores import _custody, _rules, _sql

    records = {
        name: [(f.name, str(f.type), dict(f.metadata)) for f in fields(kind)]
        if is_dataclass(kind) else [(e.name, e.value) for e in kind]
        for name, kind in codec.STORABLE.items()
    }
    tags = [inspect.getsource(f) for f in (
        codec._encode, _rules.review_scope, resource_key, party_key, subject_key, keyed_tag,
        events.subject_ref, events.subject_form, events.hold_target, events.tag_key_check,
        events.page_tag, _custody.install,
        events.party_tag, events.resource_tag, events.undo_tag,
        limit_key, person_key, strict.comparison, strict._spelling, _sql.SqlStore._principal_tag,
    )]
    additions = {
        "Effective", "OwnerKey", "RequestKey", "When", "BoardAdvice", "BoardOutcome",
        "Premise", "Quote", "Rendered",
    }
    removed = {
        "Manifest", "ReleaseKey", "Live", "Deadline", "StartEvidence",
        "Observation", "Verification", "Delivery",
    }
    assert additions <= records.keys()
    assert removed.isdisjoint(records)
    duration = ('    if isinstance(value, timedelta):\n'
                '        return {"$duration_us": value // timedelta(microseconds=1)}\n')
    assert tags[0].count(duration) == 1
    from causeway.canonical import utc
    from causeway.contracts.delegation import Delegation
    from causeway.contracts.identity import Identity

    tags.extend(inspect.getsource(f) for f in (Identity, utc, Delegation, _sql.SqlStore._owner_tag))
    schema = [_sql.SCHEMA, _custody.SCHEMA, _custody._TABLES]
    full = json.dumps([*schema, records, tags], sort_keys=True)
    found = hashlib.sha256(full.encode()).hexdigest()
    assert _sql.SCHEMA_VERSION == 11
    assert found == _sql.STORED_FORMS[_sql.SCHEMA_VERSION], (
        f"stored form: changed: raise SCHEMA_VERSION and append {found} "
        "under the new version in STORED_FORMS. Older stores will be refused."
    )


@pytest.mark.parametrize("raw", [
    '{"$enum":[]}', '{"$enum":["ActionStatus","DENIED",0]}', '{"$decimal":"NaN"}',
    '{"$decimal":1}', '{"x":{"a":1,"a":0}}', '1e9999', 'Infinity', '"\\ud800"',
    '{"$set":[1,1]}', '{"$tuple":"ab"}', '{"$duration_us":true}', '{"$duration_us":1.5}',
    '{"$duration_us":123456789012345678901234}', '{"$datetime":"2026-01-01"}',
])
def test_bad_tags(raw):
    with pytest.raises(ContractViolation, match="stored"):
        codec.loads(raw, object)


def test_record_shape():
    from store_helpers import PERSON

    raw = json.loads(codec.dumps(PERSON))
    with pytest.raises(ContractViolation):
        codec.loads(json.dumps(raw | {"other": 0}), object)
    raw["fields"]["unexpected"] = "value"
    with pytest.raises(ContractViolation):
        codec.loads(json.dumps(raw), object)
    with pytest.raises(ContractViolation):
        codec.loads("true", int)


def test_literal_map():
    value = {"$duration_us": False, "inner": {"$type": "Principal", "fields": {}}}
    assert codec.loads(codec.dumps(value), dict) == value


@pytest.mark.parametrize("duration", [timedelta.min, timedelta.max, timedelta(0),
                                      timedelta(microseconds=-1)])
def test_duration_limits(duration):
    raw = codec.dumps(duration)
    assert json.loads(raw) == {"$duration_us": duration // timedelta(microseconds=1)}
    assert codec.loads(raw, timedelta) == duration


def test_duration_window(tmp_path):
    from causeway.contracts.limits import Limit, LimitCheck, LimitScope
    from causeway.stores import MemoryStore, SqliteStore

    cap = Limit(LimitScope.TENANT, timedelta(days=1), max_count=1)
    check = LimitCheck(cap, "t", "read", "t", None, None)
    state = {"cap": cap, "check": check, "$decimal": "letters", "names": "大阪\r\nनमस्ते"}
    with MemoryStore(clock=lambda: NOW) as store:
        store.swap_run("r", state, was=None)
        assert store.load_run("r") == state
    path = tmp_path / "window.db"
    with SqliteStore(path, clock=lambda: NOW) as writer:
        writer.swap_run("r", state, was=None)
    with SqliteStore(path, clock=lambda: NOW) as reader:
        assert reader.load_run("r") == state


def test_enum_container():
    from dataclasses import replace

    from causeway.contracts.risk import Touches

    saved = replace(record(), touches=frozenset({Touches.MONEY}))
    raw = json.loads(codec.dumps(saved))
    assert codec.loads(json.dumps(raw), ActionRecord) == saved
    for wrong in (["money"], {"$tuple": []}, {"$set": ["money"]}, "money"):
        raw["fields"]["touches"] = wrong
        with pytest.raises(ContractViolation, match="stored"):
            codec.loads(json.dumps(raw), ActionRecord)
    raw["fields"]["touches"] = None
    assert codec.loads(json.dumps(raw), ActionRecord).touches is None


@pytest.mark.parametrize("field", ["item", "item_index", "items_argument"])
def test_old_intent_is_not_a_single_dispatch(field):
    intent = record().intent
    encoded = json.loads(codec.dumps(intent))
    encoded["fields"][field] = "ids"
    with pytest.raises(ContractViolation):
        codec.loads(json.dumps(encoded), type(intent))
