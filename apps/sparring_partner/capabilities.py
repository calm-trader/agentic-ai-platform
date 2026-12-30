"""The things the sparring partner can ask for.

There is no ``run_sql``, no ``send_email`` and no ``http_post`` here. "Open a model
review case" can be tiered, bounded, checked and undone. "Send an email" cannot.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.identity import AuthStrength, DataClass
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import NotExecuted, ValidationFailed
from causeway.registry.capability import (
    INSIDE,
    OPEN,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
    Text,
)

from .facts import VALIDATION_STANDS
from .records import Case, Notice, ReviewDesk

DOMAIN: Final = "ml-platform"
READ_CASE: Final = "read_model_review_case"
OPEN_CASE: Final = "open_model_review_case"
CLOSE_CASE: Final = "close_model_review_case"
NOTIFY_OWNER: Final = "notify_model_owner"
PROMOTE: Final = "promote_model_to_production"
DELETE_LINEAGE: Final = "delete_experiment_lineage"

CHANNELS: Final = ("ml-platform-reviews", "model-risk-queue", "model-owner-direct")
"""The only places a notice can go. A model cannot name another."""

_MODEL = ArgumentSpec(
    "model_id", ArgumentType.STRING, "Model and version",
    pattern=r"[a-z][a-z0-9.-]{0,69}-v[0-9]{1,8}"
)
_CASE = ArgumentSpec("case_id", ArgumentType.STRING, "Review case", pattern=r"MRC-[A-Za-z0-9_-]{8}")

FINDINGS = ArgumentSpec(
    "findings", ArgumentType.STRING_LIST, "Review findings and unsupported claim ids",
    required=False, any_script=True,
    pattern=r"[a-z]{1,16}(?:_[a-z]{1,16}){0,5}|unsupported:[\w.-]{1,96}",
)

_CASE_REVIEW = ApprovalRequirement("ml-platform-reviews", frozenset({"model-risk-approver"}))
_MODEL_RISK = ApprovalRequirement("model-risk-queue", frozenset({"model-risk-approver"}))
_COMMITTEE = ApprovalRequirement("model-risk-queue", frozenset({"model-risk-committee"}))
"""Promotion is approved by people whose role cannot ask for one."""


def _say_what_blocks(arguments: Mapping[str, Any]) -> None:
    """A case that blocks a model must name what blocks it, or nobody can review it."""
    if arguments.get("severity") == "blocking" and not arguments.get("findings"):
        raise ValidationFailed("a blocking review case must list the findings that block it")


def capabilities(desk: ReviewDesk) -> tuple[Capability, ...]:
    """The capabilities, over one desk."""

    def landed(intent: ActionIntent, key: str | None) -> CapabilityResult | bool | None:
        """Ask the desk whether a write with this key arrived."""
        return None if key is None else desk.written.get(key, False)

    def open_case(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        asked = intent.arguments
        case = Case(
            id=f"MRC-{intent.action_id[-8:]}",
            model_id=asked["model_id"],
            summary=asked["summary"],
            severity=asked["severity"],
            findings=tuple(asked.get("findings", ())),
            opened_by=intent.principal_id,
        )
        with desk.lock:
            if case.model_id not in desk.proposals:
                raise NotExecuted("proposal: withdrawn: choose a proposal on file")
            desk.cases[case.id] = case
            result = CapabilityResult({"case_id": case.id, "status": case.status}, case.id)
            return desk.wrote(grant.idempotency_key, result)

    def read_case(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        with desk.lock:
            matches = [c for c in desk.cases.values()
                       if c.model_id == intent.resource and c.status == "open"]
            if len(matches) != 1:
                raise NotExecuted("review: no unique open case: ask the review desk")
            return CapabilityResult({"case_id": matches[0].id}, matches[0].id)

    def case_is_open(intent: ActionIntent, result: CapabilityResult) -> bool:
        case = desk.cases.get(result.external_ref or "")
        return case is not None and case.model_id == intent.resource and case.status == "open"

    def close_case(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        with desk.lock:
            case = desk.cases.get(intent.arguments["case_id"])
            if case is None or case.id != intent.resource:
                raise NotExecuted("case: unknown id: choose an open case")
            if grant.preview is not None and show_case(intent) != grant.preview:
                raise NotExecuted("case: changed since review: read the current case")
            case.close(intent.principal_id, intent.arguments["reason"])
            result = CapabilityResult({"case_id": case.id, "status": case.status}, case.id)
            return desk.wrote(grant.idempotency_key, result)

    def case_is_closed(intent: ActionIntent, result: CapabilityResult) -> bool:
        case = desk.cases.get(result.external_ref or "")
        return (case is not None and case.id == intent.resource and case.status == "closed"
                and case.opened_by_requester(intent.principal_id))

    def show_case(intent: ActionIntent) -> dict[str, str]:
        """A case id says nothing to a reviewer, so show the case."""
        case = desk.cases.get(intent.arguments["case_id"])
        if case is None:
            return {"case": "no such case"}
        return {
            "model": case.model_id, "status": case.status, "summary": case.summary,
            "severity": case.severity, "findings": ", ".join(case.findings),
        }

    def notify(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        asked = intent.arguments
        notice = Notice(
            id=f"NTC-{intent.action_id[-8:]}",
            channel=asked["channel"],
            model_id=asked["model_id"],
            message=asked["message"],
        )
        with desk.lock:
            desk.notices.append(notice)
            result = CapabilityResult({"delivered": True, "channel": notice.channel}, notice.id)
            return desk.wrote(grant.idempotency_key, result)

    def notice_arrived(intent: ActionIntent, result: CapabilityResult) -> bool:
        ref = result.external_ref or ""
        return any(
            notice.id == ref and notice.model_id == intent.resource
            and notice.channel == intent.destination
            and notice.message == intent.arguments["message"]
            for notice in desk.notices
        )

    def promote(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        model, validation = intent.arguments["model_id"], intent.arguments["validation_ref"]
        with desk.lock:
            if desk.validation_for(model, validation) is None:
                raise NotExecuted("validation: changed: use the current reference")
            desk.production[model] = validation
            result = CapabilityResult({"model_id": model, "stage": "production"}, f"deploy-{model}")
            return desk.wrote(grant.idempotency_key, result)

    def model_serves(intent: ActionIntent, result: CapabilityResult) -> bool:
        asked = intent.arguments
        return bool(desk.production.get(asked["model_id"]) == asked["validation_ref"])

    return (
        Capability(
            id=READ_CASE,
            version="1.0.0",
            owner="ML platform lead",
            domain=DOMAIN,
            summary="Find the open review for this proposal",
            touches=Touches.NOTHING,
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(_MODEL,),
            handler=read_case,
            bindings=ArgumentBindings(resource="model_id"),
            outputs=(OutputSpec("case_id", OPEN),),
            verifier=case_is_open,
        ),
        Capability(
            id=OPEN_CASE,
            version="2.0.0",
            owner="ML platform lead",
            domain=DOMAIN,
            summary="Open a model review case with the sparring partner's findings",
            touches=Touches.RECORD,
            risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
            arguments=(
                _MODEL,
                ArgumentSpec(
                    "summary",
                    ArgumentType.STRING,
                    "What was found, in one paragraph",
                    max_length=2000,
                    text=Text.FOR_A_PERSON,
                ),
                ArgumentSpec(
                    "severity",
                    ArgumentType.ENUM,
                    "How the proposal was rated",
                    choices=("advisory", "concern", "blocking"),
                ),
                FINDINGS,
            ),
            destinations=INSIDE,
            handler=open_case,
            bindings=ArgumentBindings(resource="model_id"),
            outputs=(OutputSpec("case_id", OPEN), OutputSpec("status", OPEN)),
            compensation_capability=CLOSE_CASE,
            verifier=case_is_open,
            reconciler=landed,
            semantic_validators=(_say_what_blocks,),
            approval=_CASE_REVIEW,
        ),
        Capability(
            id=CLOSE_CASE,
            version="2.0.0",
            owner="ML platform lead",
            domain=DOMAIN,
            summary="Close a model review case that was opened in error",
            touches=Touches.RECORD,
            risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
            arguments=(
                _CASE,
                ArgumentSpec(
                    "reason",
                    ArgumentType.STRING,
                    "Why it is being closed",
                    max_length=500,
                    text=Text.FOR_A_PERSON,
                ),
            ),
            destinations=INSIDE,
            handler=close_case,
            bindings=ArgumentBindings(resource="case_id"),
            outputs=(OutputSpec("case_id", OPEN), OutputSpec("status", OPEN)),
            compensation_capability=OPEN_CASE,
            verifier=case_is_closed,
            reconciler=landed,
            approval=_CASE_REVIEW,
            preview=show_case,
        ),
        Capability(
            id=NOTIFY_OWNER,
            version="2.0.0",
            owner="ML platform lead",
            domain=DOMAIN,
            summary="Tell a model's owner that their proposal needs attention",
            touches=Touches.MESSAGE,
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                _MODEL,
                ArgumentSpec(
                    "channel", ArgumentType.ENUM, "Where the notice goes", choices=CHANNELS
                ),
                ArgumentSpec(
                    "message",
                    ArgumentType.STRING,
                    "What the owner needs to know",
                    max_length=1500,
                    text=Text.FOR_A_PERSON,
                ),
            ),
            handler=notify,
            bindings=ArgumentBindings(resource="model_id", destination="channel"),
            outputs=(OutputSpec("delivered", OPEN), OutputSpec("channel", OPEN)),
            irreversible=True,
            verifier=notice_arrived,
            reconciler=landed,
            destinations={channel: DataClass.INTERNAL for channel in CHANNELS},
            required_auth_strength=AuthStrength.MULTI_FACTOR,
            approval=_MODEL_RISK,
        ),
        Capability(
            id=PROMOTE,
            version="2.0.0",
            owner="Head of model risk",
            domain=DOMAIN,
            summary="Put a validated model version into production",
            touches=Touches.SYSTEM,
            risk_tier=RiskTier.R4_HIGH_CONSEQUENCE,
            arguments=(
                _MODEL,
                ArgumentSpec(
                    "validation_ref",
                    ArgumentType.STRING,
                    "Validation record",
                    pattern=r"VAL-[0-9]{4}",
                    resolves=VALIDATION_STANDS,
                ),
            ),
            handler=promote,
            bindings=ArgumentBindings(resource="model_id"),
            outputs=(OutputSpec("model_id", OPEN), OutputSpec("stage", OPEN)),
            irreversible=True,
            verifier=model_serves,
            reconciler=landed,
            required_auth_strength=AuthStrength.STEP_UP,
            requires_attested_workload=True,
            approval=_COMMITTEE,
        ),
        # Declared so that it can be refused by name. If it were left out, the refusal
        # would say "no such capability", which is weaker than "an agent may never do this".
        Capability(
            id=DELETE_LINEAGE,
            version="2.0.0",
            owner="Head of model risk",
            domain=DOMAIN,
            summary="Destroy experiment lineage records",
            touches=Touches.SYSTEM,
            risk_tier=RiskTier.R5_PROHIBITED,
            arguments=(
                ArgumentSpec(
                    "experiment_id", ArgumentType.STRING, "Experiment", pattern=r"exp-[0-9]{4}"
                ),
            ),
            bindings=ArgumentBindings(resource="experiment_id"),
            irreversible=True,
        ),
    )
