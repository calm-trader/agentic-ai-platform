"""What the open ledger may say, and what it refuses to."""

from __future__ import annotations

from typing import Any

import pytest

from causeway.errors import ContractViolation
from causeway.evidence import events
from causeway.stores import MemoryStore
from store_helpers import SIGNER, draft, reader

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
        assert store.protected(event.protected_ref, reader=reader(), reason="t") == {
            "note": "free text is fine"
        }


@pytest.mark.parametrize("name", ["run_id", "tenant", "actor", "action_id", "retention_class"])
def test_what_a_store_keeps_as_text_has_to_be_text(name: str) -> None:
    """A number came back as text, and then the chain looked changed for good."""
    with MemoryStore() as store:
        with pytest.raises(ContractViolation, match=f"{name} must be text"):
            store.append(draft(events.RUN_STARTED, **{name: 7}))
        store.append(draft(events.RUN_STARTED))
        store.verify()


def test_one_person_has_one_reference_per_tenant() -> None:
    ref = lambda tenant: events.subject_ref(SIGNER, tenant=tenant, subject="c-1")  # noqa: E731
    assert ref("a") == ref("a") == SIGNER.tag("subject", "a|c-1")
    assert ref("a") != ref("b")


@pytest.mark.parametrize(
    ("kind", "fields"),
    [
        (events.RUN_STARTED, "workflow workflow_version"),
        (events.RUN_RESUMED, "workflow"),
        (events.RUN_PAUSED, "status step"),
        (events.RUN_FINISHED, "status step steps"),
        (events.RUN_FAILED, "status step steps"),
        (events.DELEGATION_ATTENUATED, "depth capabilities"),
        (events.ACTION_PROPOSED, "capability capability_version risk_tier purpose"),
        (events.ACTION_SUCCEEDED, "capability verified duration_ms"),
        (events.ACTION_UNVERIFIED, "capability verified duration_ms"),
        (events.ACTION_UNKNOWN, "cause duration_ms"),
        (events.ACTION_RECONCILED, "landed"),
        (events.ACTION_DUPLICATE, "original_action_id"),
        (events.POLICY_EVALUATED, "decision_id effect policy_version tier_reached"),
        (events.POLICY_DENIED, "public_code retryable"),
        (events.APPROVAL_REQUESTED, "approval_id queue quorum"),
        (events.VOTE_CAST, "approval_id outcome"),
        (events.EMERGENCY_REVIEW_OPENED, "approval_id review_by"),
        (events.DISCLOSURE_RECORDED, "purpose certain"),
        (events.FALSIFICATION_RUN, "suite verdict refuted"),
        (events.BOARD_DELIBERATED, "outcome members"),
        (events.RETRIEVAL_PERFORMED, "returned withheld"),
        (events.MODEL_ANSWERED, "model_id input_tokens output_tokens"),
        (events.MEMORY_WRITTEN, "operation public_code"),
    ],
)
def test_the_fields_the_guard_and_workflow_write_are_allowed(kind: str, fields: str) -> None:
    """A field dropped from the table would stop an action in the middle."""
    events.check_draft(draft(kind, payload=dict.fromkeys(fields.split(), "x")))
