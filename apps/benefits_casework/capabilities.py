"""What the casework assistant can do, as seven narrow capabilities.

Two of them reach a person's rights or privacy and stop for a named official. One
exists only to be refused, so that the refusal is explicit and on record.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Any, Final

from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.identity import DataClass
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import NotExecuted, ValidationFailed
from causeway.policy.engine import fact_request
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

from .facts import CaseFacts, PrivacyFacts
from .records import PROGRAM_CRITERIA, CaseSystem, Notice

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


CASE_FIELDS: Final = (
    "case_status",
    "missing_evidence",
    "evidence_ids",
    "household_size",
    "stated_income",
    "claimant_name",
    "document_text",
    "match_result",
)
RELEASE_FIELDS: Final = ("case_status", "monthly_benefit", "household_size")

CHANNEL: Final = ArgumentSpec(
    "channel", ArgumentType.ENUM, "Mail to the claimant on file", choices=("claimant-mail",)
)
NOTICE_ID: Final = ArgumentSpec(
    "notice_id", ArgumentType.STRING, "The exact notice version", pattern=r"NTC-\d{5}-v\d{1,3}"
)


def capabilities(system: CaseSystem, *, banner: str) -> tuple[Capability, ...]:
    """The registry of this application, over one set of agency systems.

    ``banner`` is the CUI marking the profile gives a Privacy Act record.
    """

    def happened(intent: ActionIntent, result: CapabilityResult) -> bool:
        """Check the record behind this call's reference, even after a timeout."""
        ref = result.external_ref
        if not ref or ref != system.done.get(intent.idempotency_key or ""):
            return False
        args = intent.arguments
        if intent.capability == "determination.draft":
            draft = system.notice(ref)
            return (
                draft is not None and draft.case_id == args["case_id"]
                and draft.claimant_id == intent.subject and draft.outcome == args["outcome"]
                and draft.reasons == args["reasons"]
                and draft.reason_codes == tuple(args["reason_codes"])
                and draft.evidence_ids == tuple(args["evidence_ids"])
            )
        if intent.capability == "evidence.request":
            # The letter number is the position of its last item.
            expected = [(args["case_id"], item) for item in args["items"]]
            return any(
                ref == f"LTR-{end:05d}" and system.requests[end - len(expected):end] == expected
                for end in range(len(expected), len(system.requests) + 1)
            )
        if intent.capability == "record.release":
            return any(
                ref == f"REL-{number:05d}" and row.case_id == args["case_id"]
                and row.recipient == args["recipient"] and row.banner == banner
                and row.fields == result.disclosed and bool(row.fields)
                and set(row.fields) <= set(args["fields"])
                for number, row in enumerate(system.releases, 1)
            )
        notice = system.notice(args["notice_id"])
        if notice is None or notice.claimant_id != intent.subject:
            return False
        if intent.capability == "determination.withdraw_draft":
            return notice.withdrawn and ref == f"WD-{notice.id}"
        return notice.sent_at is not None and ref == f"MAIL-{notice.id}"

    def landed(intent: ActionIntent, key: str | None) -> CapabilityResult | bool | None:
        if key is None:
            return None
        ref = system.done.get(key)
        if ref is None:
            return False
        if intent.capability == "determination.draft" and (notice := system.notice(ref)):
            return draft_result(notice)
        if intent.capability == "record.release":
            # The case may have changed. Only the field names are on file.
            fields = system.release_fields.get(key)
            if fields is None:
                return CapabilityResult(external_ref=ref)
            return CapabilityResult(external_ref=ref, disclosed=fields)
        field = {
            "evidence.request": "letter_id",
            "determination.withdraw_draft": "withdrawal_ref",
            "determination.issue_adverse": "mail_ref",
        }.get(intent.capability)
        return CapabilityResult({field: ref} if field else {}, ref)

    def read_case(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        case = system.case_for(intent.arguments["case_id"], intent.subject)
        wanted = grant.fields if grant.fields is not None else CASE_FIELDS

        def read(name: str) -> Any:
            if name == "case_status":
                return case.status
            if name == "evidence_ids":
                return sorted(case.evidence)
            if name == "document_text":
                return "\n".join(case.evidence.values())
            if name == "match_result":
                return case.match.finding if case.match else ""
            if name == "missing_evidence":
                return list(case.missing_evidence)
            return getattr(case, name)

        return CapabilityResult(
            {name: read(name) for name in CASE_FIELDS if name in wanted},
            subject=case.claimant_id,
        )

    def request_evidence(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        ref = system.ask_for_evidence(
            intent.arguments["case_id"], tuple(intent.arguments["items"]), _key(grant),
            intent.subject,
        )
        return CapabilityResult({"letter_id": ref}, external_ref=ref)

    def draft(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        arguments = intent.arguments
        notice = system.add_notice(
            case_id=arguments["case_id"],
            claimant=intent.subject,
            outcome=arguments["outcome"],
            reason_codes=tuple(arguments["reason_codes"]),
            reasons=arguments["reasons"],
            evidence_ids=tuple(arguments["evidence_ids"]),
            key=_key(grant),
        )
        return draft_result(notice)

    def draft_result(notice: Notice) -> CapabilityResult:
        return CapabilityResult(
            {"notice_id": notice.id, "effective_on": notice.effective_on.isoformat()},
            external_ref=notice.id, subject=notice.claimant_id,
        )

    def issue(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        facts = CaseFacts(system)
        request = fact_request("notice_is_current", intent, fields=frozenset(), now=system.clock())
        checks = [facts.notice_is_current, facts.notice_states_reasons,
                  facts.notice_states_appeal_rights, facts.notice_gives_advance_time]
        if not ((record := facts.no_match_used(request)) and record[0]):
            checks.extend((facts.match_independently_verified, facts.match_contest_period_closed))
        if not all((answer := check(request)) and answer[0] for check in checks):
            raise NotExecuted("notice: case changed: review the current decision")
        try:
            ref = system.send_notice(
                intent.arguments["notice_id"],
                claimant=intent.subject, decided_by=grant.approvers,
                text=(grant.preview or {}).get("notice", ""),
                key=_key(grant),
            )
        except ValueError as exc:
            raise NotExecuted(str(exc)) from exc
        return CapabilityResult({"mail_ref": ref}, external_ref=ref)

    def show_notice(intent: ActionIntent) -> dict[str, str]:
        notice = system.notice(intent.arguments["notice_id"])
        if notice is None:
            raise LookupError("no such notice")
        return {"notice": notice.text()}

    def withdraw(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        try:
            ref = system.withdraw_notice(intent.arguments["notice_id"], intent.subject, _key(grant))
        except ValueError as exc:
            raise NotExecuted(str(exc)) from exc
        return CapabilityResult({"withdrawal_ref": ref}, external_ref=ref)

    def releasable(case_id: str) -> dict[str, Any]:
        case = system.cases[case_id]
        return {
            "case_status": case.status,
            "monthly_benefit": case.monthly_benefit,
            "household_size": case.household_size,
        }

    def show_release(intent: ActionIntent) -> dict[str, str]:
        name, address = system.recipients[intent.arguments["recipient"]]
        record = releasable(intent.arguments["case_id"])
        asked = {part: str(record[part]) for part in intent.arguments["fields"]}
        return {"recipient": f"{name}, {address}", "banner": banner, **asked}

    def release(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        case = system.case_for(intent.arguments["case_id"], intent.subject)
        request = fact_request("privacy_act_condition_met", intent,
                               fields=grant.fields or frozenset(), now=system.clock())
        facts = PrivacyFacts(system)
        authority = facts.privacy_act_condition_met(request)
        if not authority or not authority[0]:
            raise NotExecuted("release: authority withdrawn: check the privacy register")
        recipient = facts.recipient_address_on_file(
            replace(request, name="recipient_address_on_file")
        )
        if not recipient or not recipient[0]:
            raise NotExecuted("release: recipient missing: check the directory")
        if show_release(intent) != grant.preview:
            raise NotExecuted("the record or the address changed after the approval")
        record = releasable(case.id)
        sent = {name: record[name] for name in sorted(grant.fields or ()) if name in record}
        if not sent:
            raise NotExecuted("nothing the policy permits was asked for")
        key = _key(grant)
        ref = system.release(
            case.id, intent.arguments["recipient"], tuple(sent),
            claimant=intent.subject, banner=banner, key=key,
        )
        return CapabilityResult(dict(sent), external_ref=ref, disclosed=tuple(sent))

    return (
        Capability(
            id="case.read",
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Read the parts of one case file that a purpose needs",
            touches=Touches.NOTHING,
            risk_tier=RiskTier.R1_INTERNAL_READ,
            arguments=(
                CASE_ID,
                CLAIMANT_ID,
                ArgumentSpec(
                    "fields",
                    ArgumentType.STRING_LIST,
                    "Which parts are needed",
                    required=False,
                    choices=CASE_FIELDS,
                ),
            ),
            bindings=ArgumentBindings(resource="case_id", subject="claimant_id", fields="fields"),
            outputs=(
                OutputSpec("case_status", OPEN),
                OutputSpec("missing_evidence", OPEN),
                OutputSpec("evidence_ids", OPEN),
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
            touches=Touches.MESSAGE,
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                CASE_ID,
                CLAIMANT_ID,
                CHANNEL,
                ArgumentSpec(
                    "items",
                    ArgumentType.STRING_LIST,
                    "What is missing, from the list",
                    choices=EVIDENCE_KINDS,
                ),
            ),
            bindings=ArgumentBindings(
                resource="case_id", subject="claimant_id", destination="channel"
            ),
            destinations={"claimant-mail": DataClass.RESTRICTED},
            outputs=(OutputSpec("letter_id", OPEN),),
            labels=frozenset({RECORD}),
            handler=request_evidence,
            verifier=happened,
            reconciler=landed,
            irreversible=True,
            semantic_validators=(_asks_for_something,),
            limits=(Limit(LimitScope.SUBJECT, timedelta(days=30), max_count=3),),
            approval=ApprovalRequirement("casework", frozenset({"casework_supervisor"})),
        ),
        # The rule asks whether an agent can create the fact it later relies on. The facts
        # about a notice test its content, and an official still reads and decides it.
        # causeway: allow CWL206 -- the fact tests what the draft says; an official decides
        Capability(
            id="determination.draft",
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="File a draft determination and its notice for a person to read",
            touches=Touches.RECORD,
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
                    "reason_codes",
                    ArgumentType.STRING_LIST,
                    "Grounds, from the program's list",
                    choices=tuple(PROGRAM_CRITERIA),
                ),
                ArgumentSpec(
                    "reasons",
                    ArgumentType.STRING,
                    "The reasons in plain words, for the person",
                    max_length=1500,
                    accepts_labels=frozenset({RECORD}),
                    text=Text.FOR_A_PERSON,
                ),
                ArgumentSpec(
                    "evidence_ids",
                    ArgumentType.STRING_LIST,
                    "Evidence relied on",
                    pattern=r"EVD-\d{5}",
                ),
            ),
            destinations=INSIDE,
            bindings=ArgumentBindings(resource="case_id", subject="claimant_id"),
            outputs=(OutputSpec("notice_id", OPEN), OutputSpec("effective_on", OPEN)),
            labels=frozenset({RECORD}),
            handler=draft,
            verifier=happened,
            reconciler=landed,
            compensation_capability="determination.withdraw_draft",
            semantic_validators=(_adverse_needs_ground, _no_trait_words),
        ),
        Capability(
            id="determination.withdraw_draft",
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Take back a draft that was not sent. It stays in the file, marked",
            touches=Touches.RECORD,
            risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
            arguments=(NOTICE_ID, CLAIMANT_ID),
            bindings=ArgumentBindings(resource="notice_id", subject="claimant_id"),
            outputs=(OutputSpec("withdrawal_ref", OPEN),),
            labels=frozenset({RECORD}),
            handler=withdraw,
            verifier=happened,
            reconciler=landed,
            compensation_capability="determination.draft",
        ),
        Capability(
            id="determination.issue_adverse",
            version="1.0.0",
            owner=OWNER,
            domain=DOMAIN,
            summary="Decide to deny, reduce or end a benefit, by sending its notice",
            touches={Touches.MESSAGE, Touches.RIGHT},
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                # The exact version is the resource, so the facts, the reviewer and the
                # handler are all about the same text.
                NOTICE_ID,
                CLAIMANT_ID,
                CHANNEL,
            ),
            bindings=ArgumentBindings(
                resource="notice_id", subject="claimant_id", destination="channel"
            ),
            destinations={"claimant-mail": DataClass.RESTRICTED},
            outputs=(OutputSpec("mail_ref", OPEN),),
            labels=frozenset({RECORD}),
            handler=issue,
            preview=show_notice,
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
            touches=Touches.MESSAGE,
            risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
            arguments=(
                CASE_ID,
                CLAIMANT_ID,
                ArgumentSpec(
                    "recipient", ArgumentType.ENUM, "Who receives it", choices=RECIPIENTS
                ),
                ArgumentSpec(
                    "fields",
                    ArgumentType.STRING_LIST,
                    "Which parts to send",
                    choices=RELEASE_FIELDS,
                ),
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
            destinations={name: DataClass.RESTRICTED for name in RECIPIENTS},
            handler=release,
            preview=show_release,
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
            touches=Touches.RIGHT,
            risk_tier=RiskTier.R5_PROHIBITED,
            arguments=(CASE_ID, CLAIMANT_ID),
            bindings=ArgumentBindings(resource="case_id", subject="claimant_id"),
            labels=frozenset({RECORD}),
            irreversible=True,
            approval=ApprovalRequirement("determinations", frozenset({"deciding_official"})),
        ),
    )


def _key(grant: CredentialGrant) -> str:
    if grant.idempotency_key is None:
        raise NotExecuted("a write needs an idempotency key")
    return grant.idempotency_key


def _asks_for_something(arguments: Mapping[str, Any]) -> None:
    if not arguments["items"]:
        raise ValidationFailed("a letter must ask for something")


def _adverse_needs_ground(arguments: Mapping[str, Any]) -> None:
    if arguments["outcome"] != "approve" and not arguments["reason_codes"]:
        raise ValidationFailed("an adverse outcome needs at least one ground")


def _no_trait_words(arguments: Mapping[str, Any]) -> None:
    if _TRAITS.search(arguments["reasons"]):
        raise ValidationFailed("the reasons mention a trait this program may not use")
