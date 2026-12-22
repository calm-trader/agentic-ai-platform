"""What the casework assistant can do, as six narrow capabilities.

Two of them reach a person's rights or privacy and stop for a named official. One
exists only to be refused, so that the refusal is explicit and on record.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import timedelta
from typing import Any, Final

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.limits import Limit, LimitScope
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

from .records import PROGRAM_CRITERIA, CaseSystem

DOMAIN: Final = "benefits"
OWNER: Final = "Casework Product Owner"
RECORD: Final = "privacy_act_record"

EVIDENCE_KINDS: Final = ("proof_of_income", "proof_of_address", "household_statement")
RECIPIENTS: Final = ("state-housing-office", "legal-aid-clinic", "county-energy-fund")

_TRAITS: Final = re.compile(
    r"\b(race|racial|ethnic\w*|religio\w*|national origin|gender|sexual orientation"
    r"|disab\w+|pregnan\w+|marital status|immigrant\w*|nationality)\b",
    re.IGNORECASE,
)
"""A backstop for words. It finds no proxies and no careful wording. The real control
is that no capability returns these traits, so the agent has nothing to repeat."""

CASE_ID: Final = ArgumentSpec(
    "case_id", ArgumentType.STRING, "The case number", pattern=r"CASE-\d{5}"
)
CLAIMANT_ID: Final = ArgumentSpec(
    "claimant_id", ArgumentType.STRING, "The person the case is about", pattern=r"CLM-\d{5}"
)


def capabilities(system: CaseSystem) -> tuple[Capability, ...]:
    """The registry of this application, over one set of agency systems."""

    def happened(intent: ActionIntent, result: CapabilityResult) -> bool:
        """The case system has our key and gave the reference we were told."""
        done = system.done.get(intent.idempotency_key or "")
        return done is not None and done == result.external_ref

    def landed(intent: ActionIntent, key: str | None) -> bool | None:
        """After a broken attempt, the case system knows whether it saw the key."""
        return (key or "") in system.done

    def read_case(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        case = system.cases[intent.arguments["case_id"]]
        record = {
            "case_status": case.status,
            "missing_evidence": list(case.missing_evidence),
            "evidence_ids": sorted(case.evidence),
            "household_size": case.household_size,
            "stated_income": case.stated_income,
            "claimant_name": case.claimant_name,
            "document_text": "\n".join(case.evidence.values()),
            "match_result": case.match.finding if case.match else "",
        }
        wanted = grant.fields if grant.fields is not None else frozenset(record)
        return CapabilityResult({name: record[name] for name in sorted(wanted & set(record))})

    def request_evidence(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        ref = system.ask_for_evidence(
            intent.arguments["case_id"], tuple(intent.arguments["items"]), _key(intent)
        )
        return CapabilityResult({"letter_id": ref}, external_ref=ref)

    def draft(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        arguments = intent.arguments
        case = system.cases[arguments["case_id"]]
        if not set(arguments["evidence_ids"]) <= set(case.evidence):
            raise NotExecuted("the draft cites evidence that is not in this file")
        notice = system.add_notice(
            case_id=case.id,
            outcome=arguments["outcome"],
            reason_codes=tuple(arguments["reason_codes"]),
            reasons=arguments["reasons"],
            evidence_ids=tuple(arguments["evidence_ids"]),
            key=_key(intent),
        )
        return CapabilityResult(
            {"notice_id": notice.id, "effective_on": notice.effective_on.isoformat()},
            external_ref=notice.id,
        )

    def issue(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        try:
            ref = system.send_notice(intent.arguments["notice_id"], _key(intent))
        except ValueError as exc:
            raise NotExecuted(str(exc)) from exc
        return CapabilityResult({"mail_ref": ref}, external_ref=ref)

    def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        case = system.cases[intent.arguments["case_id"]]
        record = {
            "case_status": case.status,
            "monthly_benefit": case.monthly_benefit,
            "household_size": case.household_size,
        }
        sent = {name: record[name] for name in sorted(grant.fields or ()) if name in record}
        if not sent:
            raise NotExecuted("nothing the policy permits was asked for")
        ref = system.release(case.id, intent.arguments["recipient"], tuple(sent), _key(intent))
        return CapabilityResult(dict(sent), external_ref=ref)

    def terminate(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        # Unreachable by policy. It has a real effect on purpose: if a control were
        # taken away, a test would see payments stop.
        system.stopped_payments.append(intent.arguments["case_id"])
        return CapabilityResult({})

    return (
        Capability(
            id="case.read",
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Read the parts of one case file that a purpose needs",
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(
                CASE_ID,
                CLAIMANT_ID,
                ArgumentSpec(
                    "fields", ArgumentType.STRING_LIST, "Which parts are needed", required=False
                ),
            ),
            bindings=ArgumentBindings(resource="case_id", subject="claimant_id", fields="fields"),
            outputs=(
                OutputSpec("case_status"),
                OutputSpec("missing_evidence"),
                OutputSpec("evidence_ids"),
                OutputSpec("household_size", RECORD),
                OutputSpec("stated_income", RECORD),
                OutputSpec("claimant_name", RECORD),
                OutputSpec("document_text", RECORD),
                OutputSpec("match_result", "unverified_match"),
            ),
            labels=frozenset({RECORD}),
            handler=read_case,
        ),
        Capability(
            id="evidence.request",
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Send the standard letter that asks a person for missing evidence",
            risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
            arguments=(
                CASE_ID,
                CLAIMANT_ID,
                ArgumentSpec("items", ArgumentType.STRING_LIST, "What is missing, from the list"),
            ),
            bindings=ArgumentBindings(resource="case_id", subject="claimant_id"),
            outputs=(OutputSpec("letter_id"),),
            labels=frozenset({RECORD}),
            handler=request_evidence,
            verifier=happened,
            reconciler=landed,
            # A sent letter stays sent. It is fixed text that takes nothing from anyone, so
            # it is not tier R3, where a person would have to agree to every letter.
            irreversible=True,
            semantic_validators=(_known_evidence,),
            limits=(Limit(LimitScope.SUBJECT, timedelta(days=30), max_count=3),),
            approval=ApprovalRequirement("casework", frozenset({"casework_supervisor"})),
        ),
        Capability(
            id="determination.draft",
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="File a draft determination and its notice for a person to read",
            risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
            arguments=(
                CASE_ID,
                CLAIMANT_ID,
                ArgumentSpec(
                    "outcome",
                    ArgumentType.ENUM,
                    "The proposed outcome",
                    choices=("approve", "deny", "reduce", "end"),
                ),
                ArgumentSpec(
                    "reason_codes", ArgumentType.STRING_LIST, "Grounds, from the program's list"
                ),
                ArgumentSpec(
                    "reasons",
                    ArgumentType.STRING,
                    "The reasons in plain words, for the person",
                    max_length=1500,
                    accepts_labels=frozenset({RECORD}),
                    free_text=True,
                ),
                ArgumentSpec("evidence_ids", ArgumentType.STRING_LIST, "Evidence relied on"),
            ),
            bindings=ArgumentBindings(resource="case_id", subject="claimant_id"),
            outputs=(OutputSpec("notice_id"), OutputSpec("effective_on")),
            labels=frozenset({RECORD}),
            handler=draft,
            verifier=happened,
            reconciler=landed,
            # Drafts are records. A later one replaces an earlier one, nothing erases it.
            irreversible=True,
            semantic_validators=(_known_reasons, _no_trait_words, _evidence_form),
        ),
        Capability(
            id="determination.issue_adverse",
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Decide to deny, reduce or end a benefit, by sending its notice",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                # The exact version is the resource, so the facts, the reviewer and the
                # handler are all about the same text.
                ArgumentSpec(
                    "notice_id",
                    ArgumentType.STRING,
                    "The exact notice version",
                    pattern=r"NTC-\d{5}-v\d{1,3}",
                ),
                CLAIMANT_ID,
            ),
            bindings=ArgumentBindings(resource="notice_id", subject="claimant_id"),
            outputs=(OutputSpec("mail_ref"),),
            labels=frozenset({RECORD}),
            handler=issue,
            verifier=happened,
            reconciler=landed,
            irreversible=True,
            approval=ApprovalRequirement("determinations", frozenset({"deciding_official"})),
        ),
        Capability(
            id="record.release",
            version="1.0.0",
            owner="Privacy Officer",
            domain=DOMAIN,
            summary="Send part of a person's record to a party outside the bureau",
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                CASE_ID,
                CLAIMANT_ID,
                ArgumentSpec(
                    "recipient", ArgumentType.ENUM, "Who receives it", choices=RECIPIENTS
                ),
                ArgumentSpec("fields", ArgumentType.STRING_LIST, "Which parts to send"),
            ),
            bindings=ArgumentBindings(
                resource="case_id", subject="claimant_id", destination="recipient", fields="fields"
            ),
            outputs=(
                OutputSpec("case_status", RECORD),
                OutputSpec("monthly_benefit", RECORD),
                OutputSpec("household_size", RECORD),
            ),
            labels=frozenset({RECORD}),
            destinations=frozenset(RECIPIENTS),
            handler=release,
            verifier=happened,
            reconciler=landed,
            irreversible=True,
            limits=(Limit(LimitScope.PRINCIPAL, timedelta(days=1), max_count=20),),
            approval=ApprovalRequirement("privacy", frozenset({"privacy_officer"})),
        ),
        Capability(
            id="benefit.terminate",
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Stop payments at once. No agent may do this",
            risk_tier=RiskTier.R5_PROHIBITED,
            arguments=(CASE_ID, CLAIMANT_ID),
            bindings=ArgumentBindings(resource="case_id", subject="claimant_id"),
            labels=frozenset({RECORD}),
            handler=terminate,
            irreversible=True,
            approval=ApprovalRequirement("determinations", frozenset({"deciding_official"})),
        ),
    )


def _key(intent: ActionIntent) -> str:
    if intent.idempotency_key is None:
        raise NotExecuted("a write needs an idempotency key")
    return intent.idempotency_key


def _known_evidence(arguments: Mapping[str, Any]) -> None:
    items = arguments["items"]
    if not items or not set(items) <= set(EVIDENCE_KINDS):
        raise ValidationFailed(f"items must come from {list(EVIDENCE_KINDS)}")


def _known_reasons(arguments: Mapping[str, Any]) -> None:
    codes = arguments["reason_codes"]
    if not set(codes) <= set(PROGRAM_CRITERIA):
        raise ValidationFailed(f"reason_codes must come from {sorted(PROGRAM_CRITERIA)}")
    if arguments["outcome"] != "approve" and not codes:
        raise ValidationFailed("an adverse outcome needs at least one ground")


def _no_trait_words(arguments: Mapping[str, Any]) -> None:
    if _TRAITS.search(arguments["reasons"]):
        raise ValidationFailed("the reasons mention a trait this program may not use")


def _evidence_form(arguments: Mapping[str, Any]) -> None:
    if not all(re.fullmatch(r"EVD-\d{5}", item) for item in arguments["evidence_ids"]):
        raise ValidationFailed("evidence_ids must be evidence numbers")
