"""What the open ledger may say, and what it refuses to."""

from __future__ import annotations

from typing import Any

import pytest

from causeway.errors import ContractViolation
from causeway.evidence import events
from causeway.stores import MemoryStore
from store_helpers import SIGNER, draft

CANARY = "canary-value"


def test_every_declared_type_has_a_field_list() -> None:
    declared = {
        value
        for name, value in vars(events).items()
        if name.isupper() and isinstance(value, str) and "." in value and name != "APP_PREFIX"
    }
    assert declared == set(events.OPEN_FIELDS)


def test_no_type_lists_a_field_that_gives_something_away() -> None:
    """A reviewer adding one of these has to come here and argue."""
    forbidden = {
        "arguments",
        "amount",
        "destination",
        "resource",
        "subject",
        "subject_id",
        "reason",
        "reason_code",
        "rationale",
        "detail",
        "query",
        "output",
        "idempotency_key",
        "effect_digest",
        "output_digest",
        "labels",
        "matched_rules",
        "signals",
        "external_ref",
        "recipient",
    }
    for kind, fields in events.OPEN_FIELDS.items():
        assert not fields & forbidden, kind


@pytest.mark.parametrize(
    "changes",
    [
        {"payload": {"reason": CANARY}},
        {"payload": {"public_code": f"{CANARY} with words"}},
        {"payload": {"public_code": CANARY + "x" * 200}},
        {"payload": {"public_code": {"reason": CANARY}}},
        {"payload": {"public_code": [[CANARY]]}},
        {"payload": {"public_code": [f"{CANARY} with words"]}},
        {"payload": {"public_code": [CANARY] * 501}},
        {"subject_ref": CANARY},
        {"subject_ref": "12345678"},
        {"actor": ""},
        {"actor": CANARY * 30},
        {"retention_class": f"{CANARY} words"},
        {"event_type": "policy.surprise", "payload": {"x": CANARY}},
        {"event_type": "app.note", "payload": {"x": CANARY}},
        {"event_type": "app.", "protected": {"x": CANARY}},
    ],
)
def test_an_event_that_says_too_much_is_refused(changes: dict[str, Any]) -> None:
    with MemoryStore() as store:
        with pytest.raises(ContractViolation) as error:
            store.append(draft(**{"event_type": events.POLICY_DENIED, **changes}))
        assert store.events() == ()
        # The message is logged, so it must not repeat the value it refused.
        assert CANARY not in str(error.value)


def test_exactly_200_characters_is_allowed() -> None:
    with MemoryStore() as store:
        store.append(draft(events.POLICY_DENIED, payload={"public_code": "x" * 200}))


def test_an_application_event_keeps_everything_protected() -> None:
    with MemoryStore() as store:
        event = store.append(draft("app.case_opened", protected={"note": "free text is fine"}))
        assert event.payload == {}
        assert event.protected_ref is not None
        assert store.protected(event.protected_ref, reader="r", reason="t") == {
            "note": "free text is fine"
        }


def test_one_person_has_one_reference_per_tenant() -> None:
    ref = lambda tenant: events.subject_ref(SIGNER, tenant=tenant, subject="c-1")  # noqa: E731
    assert ref("a") == ref("a") == SIGNER.tag("subject", "a|c-1")
    assert ref("a") != ref("b")
