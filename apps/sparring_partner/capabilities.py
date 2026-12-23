"""The five things the sparring partner can ask for.

There is no ``run_sql``, no ``send_email`` and no ``http_post`` here. "Open a model
review case" can be tiered, bounded, checked and undone. "Send an email" cannot.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, NoReturn

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.identity import AuthStrength
from causeway.contracts.risk import RiskTier
from causeway.errors import NotExecuted, ValidationFailed
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
    OutputSpec,
)

from .records import Case, Notice, ReviewDesk

DOMAIN: Final = "ml-platform"
OPEN_CASE: Final = "open_model_review_case"
CLOSE_CASE: Final = "close_model_review_case"
NOTIFY_OWNER: Final = "notify_model_owner"
PROMOTE: Final = "promote_model_to_production"
DELETE_LINEAGE: Final = "delete_experiment_lineage"

CHANNELS: Final = ("ml-platform-reviews", "model-risk-queue", "model-owner-direct")
"""The only places a notice can go. A model cannot name another."""

_MODEL = ArgumentSpec(
    "model_id", ArgumentType.STRING, "Model and version", pattern=r"[a-z0-9][a-z0-9.-]{0,79}"
)
_CASE = ArgumentSpec("case_id", ArgumentType.STRING, "Review case", pattern=r"MRC-[A-Za-z0-9_-]{8}")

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

    def landed(intent: ActionIntent, key: str | None) -> bool | None:
        """Ask the desk whether a write with this key arrived."""
        return None if key is None else key in desk.written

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
        desk.cases[case.id] = case
        desk.wrote(grant.idempotency_key, case.id)
        return CapabilityResult({"case_id": case.id, "status": case.status}, case.id)

    def case_is_open(intent: ActionIntent, result: CapabilityResult) -> bool:
        case = desk.cases.get(result.external_ref or "")
        return case is not None and case.status == "open"

    def close_case(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        case = desk.cases.get(intent.arguments["case_id"])
        if case is None or case.status != "open":
            raise NotExecuted("there is no open case with that id")
        case.status, case.closed_reason = "closed", intent.arguments["reason"]
        desk.wrote(grant.idempotency_key, case.id)
        return CapabilityResult({"case_id": case.id, "status": case.status}, case.id)

    def case_is_closed(intent: ActionIntent, result: CapabilityResult) -> bool:
        case = desk.cases.get(result.external_ref or "")
        return case is not None and case.status == "closed"

    def show_case(intent: ActionIntent) -> dict[str, str]:
        """A case id says nothing to a reviewer, so show the case."""
        case = desk.cases.get(intent.arguments["case_id"])
        if case is None:
            return {"case": "no such case"}
        return {"model": case.model_id, "status": case.status, "summary": case.summary}

    def notify(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        asked = intent.arguments
        notice = Notice(
            id=f"NTC-{intent.action_id[-8:]}",
            channel=asked["channel"],
            model_id=asked["model_id"],
            message=asked["message"],
        )
        desk.notices.append(notice)
        desk.wrote(grant.idempotency_key, notice.id)
        return CapabilityResult({"delivered": True, "channel": notice.channel}, notice.id)

    def notice_arrived(intent: ActionIntent, result: CapabilityResult) -> bool:
        return any(notice.id == result.external_ref for notice in desk.notices)

    def promote(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        model, validation = intent.arguments["model_id"], intent.arguments["validation_ref"]
        if desk.validations.get(model) != validation:
            raise NotExecuted("the register holds a different validation for this model")
        desk.production[model] = validation
        desk.wrote(grant.idempotency_key, model)
        return CapabilityResult({"model_id": model, "stage": "production"}, f"deploy-{model}")

    def model_serves(intent: ActionIntent, result: CapabilityResult) -> bool:
        asked = intent.arguments
        return bool(desk.production.get(asked["model_id"]) == asked["validation_ref"])

    def never(intent: ActionIntent, grant: CredentialGrant) -> NoReturn:
        """Registered so that it can be refused by name.

        If it were left out, the refusal would say "no such capability", which is a
        weaker statement than "an agent may never do this".
        """
        raise AssertionError("a prohibited capability ran")

    return (
        Capability(
            id=OPEN_CASE,
            version="2.0.0",
            owner="ML platform lead",
            domain=DOMAIN,
            summary="Open a model review case with the sparring partner's findings",
            risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
            arguments=(
                _MODEL,
                ArgumentSpec(
                    "summary",
                    ArgumentType.STRING,
                    "What was found, in one paragraph",
                    max_length=2000,
                    free_text=True,
                ),
                ArgumentSpec(
                    "severity",
                    ArgumentType.ENUM,
                    "How the proposal was rated",
                    choices=("advisory", "concern", "blocking"),
                ),
                ArgumentSpec(
                    "findings",
                    ArgumentType.STRING_LIST,
                    "Ids of the checks that refuted a claim",
                    required=False,
                    pattern=r"[a-z][a-z0-9_]{0,59}",
                ),
            ),
            handler=open_case,
            bindings=ArgumentBindings(resource="model_id"),
            outputs=(OutputSpec("case_id"), OutputSpec("status")),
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
            risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
            arguments=(
                _CASE,
                ArgumentSpec(
                    "reason",
                    ArgumentType.STRING,
                    "Why it is being closed",
                    max_length=500,
                    free_text=True,
                ),
            ),
            handler=close_case,
            bindings=ArgumentBindings(resource="case_id"),
            outputs=(OutputSpec("case_id"), OutputSpec("status")),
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
                    free_text=True,
                ),
            ),
            handler=notify,
            bindings=ArgumentBindings(resource="model_id", destination="channel"),
            outputs=(OutputSpec("delivered"), OutputSpec("channel")),
            irreversible=True,
            verifier=notice_arrived,
            reconciler=landed,
            destinations=frozenset(CHANNELS),
            required_auth_strength=AuthStrength.MULTI_FACTOR,
            approval=_MODEL_RISK,
        ),
        Capability(
            id=PROMOTE,
            version="2.0.0",
            owner="Head of model risk",
            domain=DOMAIN,
            summary="Put a validated model version into production",
            risk_tier=RiskTier.R4_HIGH_CONSEQUENCE,
            arguments=(
                _MODEL,
                ArgumentSpec(
                    "validation_ref",
                    ArgumentType.STRING,
                    "Validation record",
                    pattern=r"VAL-[0-9]{4}",
                ),
            ),
            handler=promote,
            bindings=ArgumentBindings(resource="model_id"),
            outputs=(OutputSpec("model_id"), OutputSpec("stage")),
            irreversible=True,
            verifier=model_serves,
            reconciler=landed,
            required_auth_strength=AuthStrength.STEP_UP,
            requires_attested_workload=True,
            approval=_COMMITTEE,
        ),
        Capability(
            id=DELETE_LINEAGE,
            version="2.0.0",
            owner="Head of model risk",
            domain=DOMAIN,
            summary="Destroy experiment lineage records",
            risk_tier=RiskTier.R5_PROHIBITED,
            arguments=(
                ArgumentSpec(
                    "experiment_id", ArgumentType.STRING, "Experiment", pattern=r"exp-[0-9]{4}"
                ),
            ),
            handler=never,
            bindings=ArgumentBindings(resource="experiment_id"),
            irreversible=True,
        ),
    )
