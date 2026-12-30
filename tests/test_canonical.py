"""Canonical encoding is what every digest, signature and approval rests on."""

from __future__ import annotations

from datetime import UTC, datetime, timezone
from decimal import Decimal

import pytest

from causeway.canonical import CanonicalEncodingError, canonical_json, digest, one_spelling


def test_key_order_does_not_change_the_digest() -> None:
    """Two spellings of the same object are the same action."""
    assert digest({"a": 1, "b": 2}) == digest({"b": 2, "a": 1})


def test_set_order_does_not_change_the_digest() -> None:
    """Membership is what a set means, so its ordering must not matter."""
    assert digest({"x": {"a", "b"}}) == digest({"x": {"b", "a"}})


def test_decimals_are_encoded_as_strings() -> None:
    """Money must not round-trip through binary floating point."""
    assert canonical_json({"amount": Decimal("10.10")}) == '{"amount":"10.10"}'


def test_two_spellings_of_one_accent_are_two_texts() -> None:
    """Access checks tell them apart, so one signature may not stand for both."""
    composed = "café"  # e with acute
    decomposed = "café"  # e + combining acute
    assert composed != decomposed
    assert digest({"name": composed}) != digest({"name": decomposed})
    assert digest({composed: 1, decomposed: 2}) != digest({composed: 2})  # nor is one lost
    assert one_spelling(composed) == one_spelling(decomposed)


def test_naive_datetimes_are_refused() -> None:
    """An ambiguous timestamp must not be signable."""
    with pytest.raises(CanonicalEncodingError, match="naive datetimes"):
        canonical_json({"at": datetime(2026, 1, 1)})


def test_timezones_are_normalised_to_utc() -> None:
    """The same instant in two zones is the same instant."""
    from datetime import timedelta

    utc = datetime(2026, 1, 1, 12, tzinfo=UTC)
    elsewhere = datetime(2026, 1, 1, 14, tzinfo=timezone(timedelta(hours=2)))
    assert digest({"at": utc}) == digest({"at": elsewhere})


def test_non_finite_floats_are_refused() -> None:
    """NaN has no canonical encoding and no business in a signed payload."""
    with pytest.raises(CanonicalEncodingError, match="non-finite"):
        canonical_json({"x": float("nan")})


def test_digests_are_self_describing() -> None:
    """Stored evidence records which algorithm produced it."""
    assert digest({"a": 1}).startswith("sha256:")


@pytest.mark.parametrize("value", ["\ud83d", {"\udfff": 1}, ["bad\ud800"]])
def test_broken_text(value):
    from causeway.canonical import canonical_bytes

    for encode in (canonical_json, canonical_bytes, digest):
        with pytest.raises(CanonicalEncodingError, match="text: broken character: use Unicode"):
            encode(value)


def test_whole_text():
    from causeway.canonical import canonical_bytes

    assert canonical_bytes("大阪\r\n😀") == '"大阪\\r\\n😀"'.encode()


def test_no_offset():
    from datetime import tzinfo

    class Unknown(tzinfo):
        def utcoffset(self, dt):
            return None

    with pytest.raises(CanonicalEncodingError, match="naive datetimes"):
        canonical_json(datetime(2026, 1, 1, tzinfo=Unknown()))


def test_utc_range():
    from datetime import timedelta

    with pytest.raises(CanonicalEncodingError, match="UTC range"):
        canonical_json(datetime.min.replace(tzinfo=timezone(timedelta(hours=1))))


def test_fold():
    from dataclasses import replace
    from zoneinfo import ZoneInfo

    from store_helpers import record

    first = datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/New_York"))
    second = first.replace(fold=1)
    body = replace(record().delegation.body, issued_at=first, expires_at=second)
    assert body.is_live(now=first)
    assert not body.is_live(now=second)
    from causeway.canonical import utc

    assert utc(second).hour - utc(first).hour == 1


def test_ordinary_delegation():
    from store_helpers import record

    body = record().delegation.body
    assert body.is_live(now=body.issued_at)
    assert not body.is_live(now=body.expires_at)


def test_id_order(monkeypatch):
    from causeway import ids

    monkeypatch.setattr(ids.time, "time_ns", lambda: 123456)
    letters = iter("Z" * 16 + "0" * 16)
    monkeypatch.setattr(ids.secrets, "choice", lambda _: next(letters))
    a, b = ids.new_action_id(), ids.new_action_id()
    assert a[:14] == b[:14] and a > b
    assert "sequence" in ids.__doc__


def test_bad_offset():
    from datetime import tzinfo

    class Broken(tzinfo):
        def utcoffset(self, dt):
            return 1

    with pytest.raises(CanonicalEncodingError, match="UTC"):
        canonical_json(datetime(2026, 1, 1, tzinfo=Broken()))


def test_extreme_leeway():
    from dataclasses import replace
    from datetime import timedelta

    from store_helpers import record

    end = datetime.max.replace(tzinfo=UTC)
    body = replace(record().delegation.body, expires_at=end)
    assert body.is_live(now=end, leeway=timedelta(seconds=1))
    assert not body.is_live(now=end)
