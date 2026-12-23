"""Event names, and exactly what each event may say in the open.

The open ledger is read by many people: operators, auditors, dashboards. So every
event type has a closed list of open fields, and anything else must go into the
event's ``protected`` detail. In 0.1 the payload was a free dictionary, and names
and record numbers ended up in it.

Open fields never carry argument values, subject ids, free text, the exact reason
for a denial, label ids or an approver's rationale. Three checks enforce the parts
a machine can see:

* a key that is not listed for the event type is refused;
* a string over 200 characters, or one containing white space, is refused, because
  identifiers have no spaces and prose does;
* a nested mapping is refused, because its inner keys would escape the list.

They cannot tell that a short identifier is really an account number. Whoever adds
a field to ``OPEN_FIELDS`` makes that judgement, which is why it is one table.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final

from ..canonical import canonical_json, one_spelling
from ..contracts.evidence import EventDomain
from ..contracts.policy import PublicCode
from ..contracts.store import EventDraft
from ..errors import ContractViolation

if TYPE_CHECKING:  # pragma: no cover
    from ..authority.signer import Signer
    from ..contracts.delegation import Delegation
    from ..contracts.identity import Principal

PLATFORM: Final = "platform"
"""Run and tenant id on events that belong to the deployment, not to one run."""

# Runs and authority
PLATFORM_STARTED: Final = "platform.started"
"""Which profile, policy and capabilities are in force from here on."""
RUN_STARTED: Final = "run.started"
RUN_PAUSED: Final = "run.paused"
RUN_RESUMED: Final = "run.resumed"
RUN_FINISHED: Final = "run.finished"
RUN_FAILED: Final = "run.failed"
DELEGATION_MINTED: Final = "delegation.minted"
DELEGATION_ATTENUATED: Final = "delegation.attenuated"
DELEGATION_REJECTED: Final = "delegation.rejected"
"""Refused before the guard saw it: the run does not hold the capability, its envelope ran
out, or the workflow step did not declare it. ``why`` cannot help, as there is no action;
the reason is in the protected detail."""

# Models and judgment
MODEL_CALLED: Final = "model.called"
"""Appended before the payload leaves, so a crash cannot hide that data was sent."""
MODEL_ANSWERED: Final = "model.answered"
MODEL_REFUSED: Final = "model.refused"
JUDGMENT_REQUESTED: Final = "judgment.requested"
JUDGMENT_ANSWERED: Final = "judgment.answered"
FALSIFICATION_RUN: Final = "judgment.falsification"
BOARD_DELIBERATED: Final = "judgment.board_deliberated"

# Policy
POLICY_EVALUATED: Final = "policy.evaluated"
POLICY_DENIED: Final = "policy.denied"

# The life of an action
ACTION_PROPOSED: Final = "tool.action_proposed"
ACTION_STARTED: Final = "tool.action_started"
ACTION_SUCCEEDED: Final = "tool.action_succeeded"
ACTION_UNVERIFIED: Final = "tool.action_unverified"
ACTION_UNKNOWN: Final = "tool.action_unknown"
ACTION_NOT_EXECUTED: Final = "tool.action_not_executed"
ACTION_RECONCILED: Final = "tool.action_reconciled"
ACTION_DUPLICATE: Final = "tool.action_duplicate"
ACTION_STALE: Final = "tool.action_stale"
"""It waited for a person and can no longer go ahead: the answer never came, the world
changed, or the run ended. ``why`` tells which."""

# People
APPROVAL_REQUESTED: Final = "human.approval_requested"
QUEUE_READ: Final = "human.queue_read"
PACKET_OPENED: Final = "human.packet_opened"
VOTE_CAST: Final = "human.vote_cast"
EMERGENCY_REVIEW_OPENED: Final = "human.emergency_review_opened"

# Knowledge
RETRIEVAL_PERFORMED: Final = "retrieval.performed"
MEMORY_READ: Final = "memory.read"
MEMORY_WRITTEN: Final = "memory.written"

# Data leaving, and access to restricted detail
DISCLOSURE_RECORDED: Final = "disclosure.recorded"
HIDDEN_VALUE_WRITTEN: Final = "protected.hidden_value_written"
PROTECTED_READ: Final = "protected.read"
PROTECTED_DISPOSED: Final = "protected.disposed"
HOLD_SET: Final = "hold.set"
HOLD_LIFTED: Final = "hold.lifted"
EVIDENCE_EXPORTED: Final = "evidence.exported"

SWITCH_CHANGED: Final = "switch.changed"

APP_PREFIX: Final = "app."
"""Events an application defines. They have no open fields at all."""

STORE_ONLY: Final = frozenset(
    {
        ACTION_STARTED,
        PROTECTED_READ,
        PROTECTED_DISPOSED,
        HOLD_SET,
        HOLD_LIFTED,
        SWITCH_CHANGED,
    }
)
"""Written by the store as part of the change they describe. Nobody else may append
them, or a forged disposal event could explain away deleted evidence."""

MAX_OPEN_STRING: Final = 200
MAX_OPEN_ITEMS: Final = 500
_RUN_IDS: Final = frozenset({"run_ids", "parent_run_id", "child_run_id"})
"""Fields that repeat the id of a run. An application may choose that id, and it may hold a
space. The run was accepted, so a later event that names it has to be accepted too."""

_WORKFLOW = frozenset(
    {
        "workflow",
        "workflow_version",
        "agent_version",
        "purpose",
        "domain",
        "delegation_id",
        "policy_version",
    }
)
_STEPS = frozenset(
    {
        "status",
        "step",
        "steps",
        "tool_calls",
        "elapsed_seconds",
        "cost_usd",
        "error_class",
        "public_code",
    }
)
_DELEGATION = frozenset(
    {
        "delegation_id",
        "parent_hash",
        "depth",
        "capabilities",
        "capability_count",
        "purpose",
        "expires_at",
        "break_glass",
        "child_run_id",
        "key_id",
        "algorithm",
    }
)
_MODEL = frozenset(
    {
        "model_id",
        "model_version",
        "provider",
        "role",
        "purpose",
        "capability",
        "question_set",
        "question_set_version",
        "question_count",
        "call_sequence",
        "input_tokens",
        "output_tokens",
        "latency_ms",
        "cost_usd",
        "tokenised_count",
        "withheld_count",
        "clear_label_count",
        "offline",
        "validation_state",
    }
)
_ACTION = frozenset(
    {
        "capability",
        "capability_version",
        "domain",
        "risk_tier",
        "purpose",
        "action_digest",
        "delegation_id",
        "policy_version",
        "decision_id",
        "approval_id",
        "registry_digest",
        "enhanced",
        "break_glass",
    }
)
_OUTCOME = _ACTION | {
    "result_class",
    "verified",
    "duration_ms",
    "error_class",
    "output_field_count",
}
_APPROVAL = frozenset(
    {
        "approval_id",
        "queue",
        "quorum",
        "capability",
        "risk_tier",
        "action_digest",
        "packet_digest",
        "expires_at",
        "after_the_fact",
    }
)

OPEN_FIELDS: Final[Mapping[str, frozenset[str]]] = {
    PLATFORM_STARTED: frozenset(
        {
            "app",
            "use_case_id",
            "profile",
            "profile_version",
            "environment",
            "policy_version",
            "policy_digest",
            "policy_packs",
            "registry_digest",
            "capability_count",
            "store_durable",
            "signer_algorithm",
            "tag_key_check",
            "default_retention",
            "judge_offline",
        }
    ),
    RUN_STARTED: _WORKFLOW
    | {
        "app",
        "use_case_id",
        "profile",
        "profile_version",
        "environment",
        "registry_digest",
        "break_glass",
        "parent_run_id",
    },
    RUN_PAUSED: _STEPS | {"workflow", "approval_id"},
    RUN_RESUMED: _STEPS | {"workflow", "approval_id"},
    RUN_FINISHED: _WORKFLOW | _STEPS,
    RUN_FAILED: _WORKFLOW | _STEPS,
    DELEGATION_MINTED: _DELEGATION,
    DELEGATION_ATTENUATED: _DELEGATION,
    DELEGATION_REJECTED: frozenset({"public_code"}),
    MODEL_CALLED: _MODEL,
    MODEL_ANSWERED: _MODEL,
    MODEL_REFUSED: _MODEL | {"public_code"},
    JUDGMENT_REQUESTED: _MODEL,
    JUDGMENT_ANSWERED: _MODEL,
    FALSIFICATION_RUN: frozenset(
        {"suite", "suite_version", "verdict", "test_count", "refuted", "model_id"}
    ),
    BOARD_DELIBERATED: frozenset(
        {"case_id", "outcome", "members", "disagreement", "veto", "model_id"}
    ),
    POLICY_EVALUATED: frozenset(
        {
            "capability",
            "capability_version",
            "decision_id",
            "effect",
            "risk_tier",
            "tier_reached",
            "policy_version",
            "obligations",
            "fact_count",
            "action_digest",
            "phase",
        }
    ),
    # No tier, rule, fact or signal here: each narrows down why it was refused.
    POLICY_DENIED: frozenset(
        {
            "capability",
            "capability_version",
            "decision_id",
            "risk_tier",
            "policy_version",
            "public_code",
            "retryable",
            "action_digest",
        }
    ),
    ACTION_PROPOSED: _ACTION,
    ACTION_STARTED: _ACTION,
    ACTION_SUCCEEDED: _OUTCOME,
    ACTION_UNVERIFIED: _OUTCOME,
    ACTION_UNKNOWN: _OUTCOME | {"cause"},
    ACTION_NOT_EXECUTED: _OUTCOME,
    ACTION_RECONCILED: _OUTCOME | {"landed"},
    ACTION_DUPLICATE: _ACTION | {"original_action_id"},
    ACTION_STALE: _ACTION | {"public_code", "retryable"},
    APPROVAL_REQUESTED: _APPROVAL,
    # Whose requests are waiting, or how one stands. ``returned`` is how many were listed.
    QUEUE_READ: frozenset({"approval_id", "returned"}),
    PACKET_OPENED: _APPROVAL | {"packet_digest"},
    VOTE_CAST: _APPROVAL | {"outcome", "auth_strength", "key_id", "late"},
    EMERGENCY_REVIEW_OPENED: _APPROVAL | {"review_by"},
    RETRIEVAL_PERFORMED: frozenset(
        {"purpose", "returned", "withheld", "filter_version", "delegation_id", "index_version"}
    ),
    MEMORY_READ: frozenset(
        {"scope", "purpose", "returned_count", "delegation_id", "public_code"}
    ),
    MEMORY_WRITTEN: frozenset(
        {"scope", "purpose", "operation", "expires_at", "delegation_id", "public_code"}
    ),
    DISCLOSURE_RECORDED: frozenset(
        {"capability", "capability_version", "purpose", "recipient_kind", "field_count", "certain"}
    ),
    # Which label it was is restricted. The rest of the platform acts as if nothing happened.
    HIDDEN_VALUE_WRITTEN: frozenset({"purpose"}),
    PROTECTED_READ: frozenset({"ref", "source_event_type", "source_sequence"}),
    PROTECTED_DISPOSED: frozenset(
        {"refs", "count", "action_ids", "action_count", "run_ids", "run_count", "disposed_class"}
    ),
    HOLD_SET: frozenset({"hold_id"}),
    HOLD_LIFTED: frozenset({"hold_id"}),
    EVIDENCE_EXPORTED: frozenset({"format", "event_count", "include_protected"}),
    SWITCH_CHANGED: frozenset({"scope", "off"}),
}

_APP_TYPE = re.compile(r"app\.[a-z0-9_]+(\.[a-z0-9_]+)*")
_SUBJECT_REF = re.compile(r"[0-9a-f]{64}")


def subject_ref(signer: Signer, *, tenant: str, subject: str) -> str:
    """The keyed reference to one person, for ``EventDraft.subject_ref``.

    Everyone who writes or looks one up must build it the same way, or a person's
    history comes back incomplete with nothing to show for it. The tenant is part of
    it, so two tenants' records about customer 1001 stay apart. An id that holds the
    separator is written another way, or ``a|b`` and ``c`` would be ``a`` and ``b|c``. That
    form has two separators at the start and the ordinary one has a single one, so they
    never meet, and what is on file about ordinary ids is still found. An accent counts the
    same in both of its spellings, or half of a history would be missing.
    """
    tenant, subject = one_spelling(tenant), one_spelling(subject)
    if "|" in tenant or "|" in subject:
        return signer.tag("subject", f"||{json.dumps([tenant, subject])}")
    return signer.tag("subject", f"{tenant}|{subject}")


def reader_refused(reader: Principal, *, run_id: str, tenant: str, **what: str) -> EventDraft:
    """Somebody asked to read what belongs to another tenant. Its owner sees who tried.

    Without the action's id in the open: ``why`` answers why that was refused.
    """
    return EventDraft(
        domain=EventDomain.HUMAN,
        event_type=POLICY_DENIED,
        run_id=run_id,
        tenant=tenant,
        actor=reader.id,
        payload={"public_code": PublicCode.NOT_PERMITTED.value, "retryable": False},
        protected={
            "reason_code": "reader_of_another_tenant",
            "reader_tenant": reader.tenant,
            **what,
        },
    )


def hidden_value_written(
    signer: Signer, body: Delegation, labels: frozenset[str]
) -> EventDraft:
    """An agent wrote a protected value that this run never showed it.

    One such event is often innocent: a person typed the value into the request. Many
    from one person about one subject look like guessing. ``hidden_values_written``
    counts them.
    """
    return EventDraft(
        domain=EventDomain.TOOL,
        event_type=HIDDEN_VALUE_WRITTEN,
        run_id=body.run_id,
        tenant=body.tenant,
        actor=body.principal.id,
        payload={"purpose": body.purpose},
        protected={"labels": sorted(labels), "delegation_id": body.delegation_id},
        subject_ref=(
            subject_ref(signer, tenant=body.tenant, subject=body.subject) if body.subject else None
        ),
    )


def open_fields(event_type: str) -> frozenset[str]:
    """The keys ``event_type`` may show in the open. An unknown type is refused."""
    if _APP_TYPE.fullmatch(event_type):
        return frozenset()
    try:
        return OPEN_FIELDS[event_type]
    except KeyError:
        raise ContractViolation(f"unknown evidence event type {event_type!r}") from None


def check_identifier(name: str, value: str) -> None:
    """Refuse a value that could not be an open field."""
    if not value:
        raise ContractViolation(f"{name} is empty")
    _check_value("store", name, value)


def check_subject_ref(value: str) -> None:
    """Refuse anything but a keyed tag. The likely mistake is the person's real id,
    which the ledger would then print. A tag has one shape, so the mistake shows."""
    if not _SUBJECT_REF.fullmatch(value):
        raise ContractViolation("subject_ref must come from events.subject_ref(), not be the id")


def check_draft(draft: EventDraft) -> dict[str, Any]:
    """Validate one draft and return its open payload as plain JSON values.

    Error messages name the key and never the value: an exception text is logged,
    and the value is exactly what must not be.
    """
    allowed = open_fields(draft.event_type)
    unknown = sorted(str(key) for key in draft.payload if key not in allowed)
    if unknown:
        raise ContractViolation(
            f"{draft.event_type}: {unknown} may not be open fields; put them in protected detail"
        )
    payload: dict[str, Any] = json.loads(canonical_json(draft.payload))
    for key, value in payload.items():
        _check_value(draft.event_type, key, value)
    for name in ("run_id", "tenant", "actor"):
        value = getattr(draft, name)
        _check_text(draft.event_type, name, value)
        if not value or len(value) > MAX_OPEN_STRING:
            raise ContractViolation(f"{draft.event_type}: {name} must be 1 to 200 characters")
    for name in ("action_id", "retention_class"):
        value = getattr(draft, name)
        if value is not None:
            _check_text(draft.event_type, name, value)
            _check_value(draft.event_type, name, value)
    if draft.subject_ref is not None:
        check_subject_ref(draft.subject_ref)
    return payload


def _check_text(event_type: str, name: str, value: object) -> None:
    """A store keeps these as text. A number would come back as text, the hash would no
    longer fit, and the chain would look changed for good."""
    if not isinstance(value, str):
        raise ContractViolation(f"{event_type}: {name} must be text")


def _check_value(event_type: str, key: str, value: Any) -> None:
    if isinstance(value, dict):
        raise ContractViolation(f"{event_type}: open field {key!r} may not be a mapping")
    if isinstance(value, list):
        if len(value) > MAX_OPEN_ITEMS:
            raise ContractViolation(f"{event_type}: open field {key!r} has too many items")
        for item in value:
            if isinstance(item, list):
                raise ContractViolation(f"{event_type}: open field {key!r} is nested")
            _check_value(event_type, key, item)
        return
    if isinstance(value, str):
        if len(value) > MAX_OPEN_STRING:
            raise ContractViolation(
                f"{event_type}: open field {key!r} is over {MAX_OPEN_STRING} characters"
            )
        if key not in _RUN_IDS and any(char.isspace() for char in value):
            raise ContractViolation(
                f"{event_type}: open field {key!r} looks like free text; use an identifier"
            )
