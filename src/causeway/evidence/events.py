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
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Final

from ..canonical import canonical_json, one_spelling
from ..contracts.action import ActionIntent, named_ids, resource_key
from ..contracts.evidence import EventDomain
from ..contracts.identity import party_key
from ..contracts.policy import Obligation, PublicCode
from ..contracts.store import ActionRecord, EventDraft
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
ACTION_OBSERVED: Final = "tool.action_observed"
REPLY_OBSERVED: Final = "tool.reply_observed"
ACTION_RECONCILED: Final = "tool.action_reconciled"
ACTION_DUPLICATE: Final = "tool.action_duplicate"
ACTION_STALE: Final = "tool.action_stale"
"""It waited for a person and can no longer go ahead: the answer never came, the world
changed, or the run ended. ``why`` tells which."""

# People
APPROVAL_REQUESTED: Final = "human.approval_requested"
CUSTODY_READ: Final = "human.custody_read"
QUEUE_READ: Final = "human.queue_read"
PACKET_OPENED: Final = "human.packet_opened"
SETTLEMENT: Final = "human.settlement"
VOTE_CAST: Final = "human.vote_cast"
EMERGENCY_REVIEW_OPENED: Final = "human.emergency_review_opened"

# Knowledge
RETRIEVAL_WITHDRAWN: Final = "retrieval.withdrawn"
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
EXPORT_REQUESTED: Final = "evidence.export_requested"
EVIDENCE_EXPORTED: Final = "evidence.exported"

SWITCH_CHANGED: Final = "switch.changed"

APP_PREFIX: Final = "app."
"""Events an application defines. They have no open fields at all."""

CHECKPOINT: Final = "store.checkpoint"
STORE_ONLY: Final = frozenset(
    {
        CHECKPOINT,
        CUSTODY_READ,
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
_RUN_IDS: Final = frozenset({"run_ids"})
"""Repeats the ids of runs whose state a store disposed of. ``Platform.begin`` takes no id
that holds a space, but a store may hold a state that was saved without it, and one such id
must not stop every later disposal."""

_VERSIONS = frozenset(
    {
        "workflow",
        "workflow_version",
        "agent_version",
        "policy_version",
        "question_set_version",
    }
)
_STANDING = _VERSIONS | {
    "status",
    "step",
    "steps",
    "tool_calls",
    "active_seconds",
    "model_calls",
    "model_tokens",
    "open_model_calls",
    "unmeasured_model_calls",
}
"""A count that is ``null`` was not taken. ``open_model_calls`` had not ended, and
``unmeasured_model_calls`` ended without anybody saying what they used."""
_ACTION_DONE = frozenset({"capability", "verified", "duration_ms"})

OPEN_FIELDS: Final[Mapping[str, frozenset[str]]] = {
    PLATFORM_STARTED: frozenset(
        {
            "app",
            "agent_version",
            "use_case_id",
            "profile",
            "profile_version",
            "environment",
            "policy_version",
            "policy_digest",
            "policy_packs",
            "registry_digest",
            "capability_ids",
            "formerly",
            "successors",
            "retired",
            "capability_count",
            "model_catalog_digest",
            "model_cards",
            "store_durable",
            "signer_algorithm",
            "tag_key_check",
            "default_retention",
            "judge_offline",
            "code",
            "waivers",
            "waivers_ended",
            # A digest of all rules. Older logs may also hold ``old_workers_until``, which is
            # still shown and no longer decides anything.
            "release",
            "proof",
            "waiting_under_other_build",
        }
    ),
    CHECKPOINT: frozenset(),
    RUN_STARTED: _VERSIONS | {"case_ref", "case_kind", "case_form"},
    RUN_PAUSED: _STANDING,
    RUN_RESUMED: _VERSIONS,
    RUN_FINISHED: _STANDING,
    RUN_FAILED: _STANDING,
    # The first event of every run, also of one without a workflow.
    DELEGATION_MINTED: frozenset(
        {
            "delegation_id",
            "capability_count",
            "purpose",
            "break_glass",
            "agent_version",
            "policy_version",
            "question_set_version",
        }
    ),
    DELEGATION_ATTENUATED: frozenset({"depth", "capabilities"}),
    DELEGATION_REJECTED: frozenset({"public_code"}),
    MODEL_CALLED: frozenset(
        {
            "model_id",
            "model_version",
            "provider",
            "validation_state",
            "purpose",
            "call_id",
            "reserved_tokens",
            "question_count",
            "tokenised_count",
            "withheld_count",
            "clear_label_count",
            "instead_of",
        }
    ),
    # ``null`` for a number of tokens means that the client did not say. What was charged is
    # then the most the call could have used.
    MODEL_ANSWERED: frozenset(
        {
            "model_id",
            "purpose",
            "call_id",
            "input_tokens",
            "output_tokens",
            "charged_tokens",
            "latency_ms",
            "late",
        }
    ),
    # With a ``call_id`` if something was sent, and without one if nothing was.
    MODEL_REFUSED: frozenset(
        {"model_id", "purpose", "public_code", "call_id", "charged_tokens", "latency_ms",
         "lost", "late"}
    ),
    FALSIFICATION_RUN: frozenset({"suite", "verdict", "refuted"}),
    BOARD_DELIBERATED: frozenset({"outcome", "members"}),
    POLICY_EVALUATED: frozenset({"decision_id", "effect", "policy_version", "tier_reached"}),
    # No tier, rule, fact or signal here: each narrows down why it was refused.
    POLICY_DENIED: frozenset({"public_code", "retryable", "closed"}),
    ACTION_PROPOSED: frozenset({"capability", "capability_version", "purpose", "risk_tier",
                                "parties"}),
    ACTION_STARTED: frozenset({"capability", "decision_id", "waiver"}),
    ACTION_SUCCEEDED: _ACTION_DONE,
    ACTION_UNVERIFIED: _ACTION_DONE,
    ACTION_UNKNOWN: frozenset({"cause", "duration_ms"}),
    ACTION_NOT_EXECUTED: frozenset({"duration_ms"}),
    REPLY_OBSERVED: frozenset({"fact", "verified"}),
    ACTION_OBSERVED: frozenset({"fact"}),
    ACTION_RECONCILED: frozenset({"landed", "verified", "read", "fact"}),
    ACTION_DUPLICATE: frozenset({"original_action_id", "case_part"}),
    ACTION_STALE: frozenset({"public_code", "retryable"}),
    APPROVAL_REQUESTED: frozenset({"approval_id", "queue", "quorum"}),
    # Whose requests are waiting, or how one stands. ``returned`` is how many were listed.
    CUSTODY_READ: frozenset({"scope", "target", "returned"}),
    QUEUE_READ: frozenset({"approval_id", "returned"}),
    PACKET_OPENED: frozenset({"approval_id", "packet_digest"}),
    SETTLEMENT: frozenset({"happened"}),
    VOTE_CAST: frozenset({"approval_id", "outcome", "late"}),
    EMERGENCY_REVIEW_OPENED: frozenset({"approval_id", "queue", "review_by"}),
    RETRIEVAL_WITHDRAWN: frozenset({"page"}),
    RETRIEVAL_PERFORMED: frozenset({"returned", "withheld", "pages", "switches"}),
    MEMORY_READ: frozenset(
        {"scope", "purpose", "returned_count", "delegation_id", "public_code", "pages"}
    ),
    MEMORY_WRITTEN: frozenset(
        {"scope", "purpose", "operation", "delegation_id", "public_code"}
    ),
    DISCLOSURE_RECORDED: frozenset({"purpose", "certain"}),
    # Which label it was is restricted. The rest of the platform acts as if nothing happened.
    HIDDEN_VALUE_WRITTEN: frozenset({"purpose"}),
    PROTECTED_READ: frozenset({"ref", "source_event_type", "source_sequence"}),
    PROTECTED_DISPOSED: frozenset(
        {"refs", "count", "action_ids", "action_count", "run_ids", "run_count", "disposed_class"}
    ),
    HOLD_SET: frozenset({"hold_id"}),
    HOLD_LIFTED: frozenset({"hold_id"}),
    EXPORT_REQUESTED: frozenset({"format", "include_protected"}),
    EVIDENCE_EXPORTED: frozenset(
        {"format", "event_count", "include_protected", "head", "request_sequence"}
    ),
    SWITCH_CHANGED: frozenset({"scope", "off"}),
}
"""Only what some code writes. ``tests/test_true_numbers.py`` fails for a field that nothing
fills in: whoever reads the table would take the gap in the record for a zero."""

_APP_TYPE = re.compile(r"app\.[a-z0-9_]+(\.[a-z0-9_]+)*")
_SUBJECT_REF = re.compile(r"[0-9a-f]{64}(?:[0-9a-f]{64})?")


def tag_key_check(tag: Callable[[str, str], str]) -> str:
    """The store and every platform start must agree on this value."""
    return tag("idempotency", "causeway/tag-key/subject")


def resource_tag(tag: Callable[[str, str], str], tenant: str, value: str) -> str:
    """One record key across subjects, including after disposal."""
    return tag("subject", one_spelling(canonical_json(["resource", tenant, resource_key(value)])))


def page_tag(tag: Callable[[str, str], str], tenant: str, citation: str) -> str:
    """A citation may itself name a person. Keep only a keyed reference in the open."""
    return tag("subject", canonical_json(["page", tenant, citation]))


def disclosure(
    record: ActionRecord, fields: frozenset[str] | None, *, certain: bool,
) -> list[EventDraft]:
    """The sender's report, or an explicitly uncertain ceiling when no report arrived."""
    if Obligation.RECORD_DISCLOSURE.value not in record.obligations:
        return []
    intent = record.intent
    ceiling = record.outbound if record.outbound is not None else record.permitted
    payload: dict[str, Any] = {"purpose": intent.purpose, "certain": certain and fields is not None}
    return [EventDraft(
        domain=EventDomain.TOOL, run_id=intent.run_id, tenant=intent.tenant,
        action_id=intent.action_id, actor=intent.principal_id, subject_ref=record.subject_tag,
        event_type=DISCLOSURE_RECORDED, payload=payload, retention_class=record.retention_class,
        protected={
            "subject": intent.subject, "recipient": intent.destination or intent.principal_id,
            "what": sorted(fields if fields is not None else ceiling or ()),
        },
    )]


def subject_ref(signer: Signer, *, tenant: str, subject: str) -> str:
    """Exact reference with a shared prefix for history, custody and holds."""
    return subject_form(signer.tag, tenant, subject)


def subject_form(tag: Callable[[str, str], str], tenant: str, subject: str) -> str:
    tenant, subject = one_spelling(tenant), one_spelling(subject)

    def exact(value: str) -> str:
        if "|" in tenant or "|" in value:
            return tag("subject", f"||{json.dumps([tenant, value])}")
        return tag("subject", f"{tenant}|{value}")

    shared = party_key(subject)
    return exact(shared) + (exact(subject) if shared != subject else "")


def party_forms(tag: Callable[[str, str], str], intent: ActionIntent) -> set[str]:
    """All links used by custody, including the other people named in a record."""
    return {subject_form(tag, intent.tenant, value) for value in named_ids(intent, change=True)}


def hold_target(form: str) -> str:
    check_subject_ref(form)
    return form[:64]


def undo_tag(
    tag: Callable[[str, str], str], tenant: str, party: str | None, value: str,
) -> str:
    """A resource in the history of one party."""
    return tag("subject", canonical_json(["undo", tenant, party, resource_key(value)]))


def party_tag(tag: Callable[[str, str], str], tenant: str, key: str) -> str:
    """Group an action for limits and warnings, separately from its evidence."""
    return tag("party", canonical_json([tenant, key]))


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


def check_app_type(event_type: str) -> None:
    """Refuse a name that is not an application's own."""
    if not _APP_TYPE.fullmatch(event_type):
        raise ContractViolation(
            f"an application records events named {APP_PREFIX}something, in small letters. "
            "Only the platform writes its own"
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
    _check_value(draft.event_type, "run_id", draft.run_id)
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
                ": use a shorter identifier"
            )
        if key not in _RUN_IDS and any(char.isspace() for char in value):
            raise ContractViolation(
                f"{event_type}: open field {key!r} looks like free text: use an identifier"
            )
