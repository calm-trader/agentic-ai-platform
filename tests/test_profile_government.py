"""The government profile says what is true today, and its rules do what it says."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

import causeway
import causeway.templates
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.facts import Fact, FactCondition, FactRequest
from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from causeway.contracts.labels import Fallback
from causeway.contracts.risk import RiskTier, Touches
from causeway.errors import PolicyDenied
from causeway.gateway.facts import answer
from causeway.judgment.offline import OfflineSystemOne
from causeway.policy.pack import PackKind, PolicyPack, Rule, RuleEffect, RuleQuery
from causeway.profiles import load_profile
from causeway.registry.capability import ArgumentBindings, Capability, CapabilityResult
from causeway.sdk.app import NOBODY, AppSpec, UseCase
from causeway.sdk.platform import Platform
from policy_kit import CASE_ID

FILES = Path(causeway.__file__).parent / "profiles" / "government"
INTERNAL = (
    "benefits_administration",
    "eligibility_determination",
    "continuing_review",
    "claimant_service",
    "appeal_review",
    "computer_matching",
    "program_integrity",
)


def controls() -> dict[str, dict[str, Any]]:
    raw = json.loads((FILES / "controls.json").read_text(encoding="utf-8"))
    return {control["id"]: control for control in raw["controls"]}


def everything() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in FILES.glob("*.json"))


def test_the_profile_loads_and_has_a_readable_number_of_controls() -> None:
    profile = load_profile("government")
    assert profile.id == "government"
    assert 15 <= len(controls()) <= 25


def test_every_rule_and_label_points_at_a_control() -> None:
    profile = load_profile("government")
    known = set(controls())
    assert {rule.source for rule in profile.guardrails.rules} <= known
    assert {label.source for label in profile.labels.all()} <= known


def test_a_guardrail_never_allows() -> None:
    rules = load_profile("government").guardrails.rules
    assert all(rule.effect is not RuleEffect.ALLOW for rule in rules)


@pytest.mark.parametrize("internal", INTERNAL)
def test_routine_use_is_never_a_narrowing_of_an_internal_purpose(internal: str) -> None:
    purposes = load_profile("government").purposes
    assert not purposes.may_narrow(internal, "disclosure_routine_use")
    assert not purposes.may_narrow("disclosure_routine_use", internal)
    assert purposes.may_narrow("outside_disclosure", "disclosure_routine_use")


def test_matching_and_fraud_review_never_narrow_to_a_decision() -> None:
    purposes = load_profile("government").purposes
    for start in ("computer_matching", "program_integrity", "claimant_service"):
        assert not purposes.may_narrow(start, "eligibility_determination")


def test_hidden_and_forbidden_labels_are_not_shown_even_as_tokens() -> None:
    labels = load_profile("government").labels
    for name in ("law_enforcement", "prohibited_factor", "classified"):
        assert labels.get(name).fallback is Fallback.WITHHOLD
    assert not labels.get("classified").storable


def test_labels_carry_the_banner_from_the_registry() -> None:
    labels = load_profile("government").labels
    assert labels.get("privacy_act_record").marking == "CUI"
    assert labels.get("federal_tax_information").marking == "CUI//SP-TAX"


def test_rescinded_memos_are_named_only_as_rescinded() -> None:
    for control in controls().values():
        for old in ("M-21-31", "M-22-18", "M-23-16"):
            assert old not in control["source"]
            if old in control["requirement"]:
                assert "rescinded" in control["requirement"]


def test_what_a_library_cannot_give_is_the_agencys_job() -> None:
    known = controls()
    for name in ("GOV-FED-01", "GOV-CRY-01", "GOV-AI-05"):
        assert known[name]["coverage"] == "organisation"
        assert not known[name].get("checks")
    assert "does not provide one" in known["GOV-CRY-01"]["you_must"]
    # In use since July 2026, and mandatory later. Both dates have to be there.
    fedramp = known["GOV-FED-01"]
    assert fedramp["status"] == "in_force"
    assert "since 4 July 2026" in fedramp["requirement"]
    assert "mandatory for all stakeholders from 1 January 2027" in fedramp["requirement"]


def test_what_people_have_to_do_is_not_called_enforced() -> None:
    """Training people, and knowing who runs a model endpoint, are not things code can refuse."""
    known = controls()
    for name, limit in (
        ("GOV-AI-02", "does not check training"),
        ("GOV-CUI-02", "cannot see whether an endpoint is under agency control"),
    ):
        assert known[name]["coverage"] == "supported"
        assert limit in known[name]["mechanism"]


def test_an_enforced_control_names_a_check_and_every_control_names_your_part() -> None:
    for control in controls().values():
        assert control["you_must"].strip()
        assert control["url"].startswith("https://")
        assert control["status_date"] == "2026-12-23"
        if control["coverage"] == "enforced":
            assert control["checks"]
        for check in control.get("checks", []):
            assert re.fullmatch(r"CW-[A-Z]+-\d\d", check)


def test_no_claim_the_library_cannot_make() -> None:
    text = everything().lower()
    for claim in ("compliant", "tamper-proof", "de-identified", "fips validated", "fedramp ready"):
        assert claim not in text
    assert "\u2014" not in everything()


def test_case_records_have_no_invented_period() -> None:
    raw = json.loads((FILES / "profile.json").read_text(encoding="utf-8"))
    periods = {item["id"]: item["days"] for item in raw["retention"]}
    assert periods["adjudication_record"] is None
    assert periods["disclosure_accounting"] is None
    assert periods["security_event_log"] >= 30 * 30


# -- the label rules, on a platform with one capability that touches one label ----


class SaysYes:
    """Every fact the profile asks for holds, except an authority for tax data."""

    def __init__(self, names: frozenset[str]) -> None:
        self._names = names

    @property
    def names(self) -> frozenset[str]:
        return self._names

    def fetch(self, request: FactRequest) -> Fact | None:
        if request.name == "tax_authority_on_file":
            return None
        return answer(request, holds=True, source="test", ref="record-1")


def note_taker(label: str, ran: list[str]) -> Platform:
    """A platform that files a note about data with ``label``."""

    def handler(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        ran.append(intent.action_id)
        return CapabilityResult({})

    profile = load_profile("government")
    pack = PolicyPack(
        name="notes",
        version="1",
        kind=PackKind.DOMAIN,
        owns_domains=frozenset({"notes"}),
        rules=(Rule(
            "file-note", RuleEffect.ALLOW, capabilities=frozenset({"note.file"}),
            facts=(FactCondition("case.exists"),),
        ),),
    )
    asked = {fact.name for rule in profile.guardrails.rules for fact in rule.facts}
    note = Capability(
        id="note.file", version="1", owner="Test Owner", domain="notes", summary="File a note",
        touches=Touches.RECORD, risk_tier=RiskTier.R2_REVERSIBLE_WRITE,
        arguments=(CASE_ID,), bindings=ArgumentBindings(resource="case_id"),
        labels=frozenset({label}), handler=handler,
        verifier=lambda intent, result: True, compensation_capability="note.remove",
    )
    undo = replace(note, id="note.remove", summary="Remove a note",
                   compensation_capability="note.file")
    return Platform.build(
        AppSpec(
            tenants=frozenset({"t"}),
            name="notes",
            version="1.0.0",
            profile=profile,
            use_case=UseCase("T-1", "Notes", "Test Owner", "high-impact", date(2027, 6, 30)),
            capabilities=(note, undo),
            domain_packs=(pack,),
            fact_providers=(SaysYes(frozenset(asked | {"case.exists"})),),
        ),
        judge=OfflineSystemOne(),
    )


def caseworker() -> Principal:
    return Principal(
        id="caseworker-1",
        kind=PrincipalKind.HUMAN,
        tenant="t",
        auth_strength=AuthStrength.HARDWARE_BOUND,
        authenticated_at=datetime.now(UTC),
    )


def file_note(platform: Platform, purpose: str) -> None:
    workload = WorkloadIdentity("notes", "1", "sandbox", attested=True)
    run = platform.begin(
        principal=caseworker(), workload=workload, purpose=purpose,
        capabilities=frozenset({"note.file"}), subject=NOBODY,
    )
    run.act("note.file", {"case_id": "r1"}, key="note")


@pytest.mark.parametrize(
    ("label", "purpose", "reason"),
    [
        ("classified", "claimant_service", "classified_out_of_scope"),
        ("prohibited_factor", "eligibility_determination", "prohibited_factor"),
        ("prohibited_factor", "appeal_review", "prohibited_factor"),
        ("unverified_match", "continuing_review", "unverified_match"),
        ("federal_tax_information", "claimant_service", "fact_missing:tax_authority_on_file"),
    ],
)
def test_a_label_stops_the_action(label: str, purpose: str, reason: str) -> None:
    ran: list[str] = []
    platform = note_taker(label, ran)
    with pytest.raises(PolicyDenied) as refusal:
        file_note(platform, purpose)
    assert refusal.value.action_id is not None
    why = platform.why(refusal.value.action_id, reader=caseworker(), reason="test")
    assert why.partition(": ")[0] == reason
    assert not ran


@pytest.mark.parametrize(
    ("label", "purpose"),
    [
        ("privacy_act_record", "eligibility_determination"),
        ("unverified_match", "computer_matching"),
    ],
)
def test_the_same_note_is_filed_when_the_label_allows_it(label: str, purpose: str) -> None:
    ran: list[str] = []
    file_note(note_taker(label, ran), purpose)
    assert len(ran) == 1


@pytest.mark.parametrize(
    ("purpose", "held"),
    [
        ("eligibility_determination", True),
        ("continuing_review", True),
        ("appeal_review", True),
        ("computer_matching", True),
        ("program_integrity", True),
        ("claimant_service", False),
    ],
)
def test_where_the_notice_facts_are_asked(purpose: str, held: bool) -> None:
    """A change to a right needs them, except when serving that person. The
    starter works there, so its README has to say so."""
    profile = load_profile("government")
    (rule,) = [
        r for r in profile.guardrails.rules if r.id == "gov-adverse-determination-due-process"
    ]
    purposes = [p.id for p in profile.purposes.all()]
    line = frozenset(p for p in purposes if profile.purposes.may_narrow(p, purpose))
    query = RuleQuery(
        touches=frozenset({Touches.RIGHT}),
        capability="payment.suspend",
        domain="benefits",
        roles=frozenset(),
        purpose=purpose,
        purpose_line=line,
        labels=frozenset(),
        amount=None,
        risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
    )
    assert rule.matches(query) is held
    assert not rule.matches(replace(query, touches=frozenset()))  # Tier alone is not enough.
    if not held:
        starter = Path(causeway.templates.__file__).parent / "government" / "README.md"
        assert f"`{purpose}` asks for none of them" in " ".join(starter.read_text().split())


def test_requesting_evidence_is_not_a_determination() -> None:
    profile = load_profile("government")
    rule = next(rule for rule in profile.guardrails.rules
                if rule.id == "gov-adverse-determination-due-process")
    query = RuleQuery(
        capability="evidence.request", domain="benefits", roles=frozenset(),
        purpose="appeal_review", purpose_line=frozenset({"appeal_review"}),
        labels=frozenset(), amount=None, risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
        touches=frozenset({Touches.MESSAGE}),
    )
    assert not rule.matches(query)


class Appeals:
    names = frozenset({
        "ai_use_authorized", "notice_states_reasons", "notice_states_appeal_rights",
        "match_contest_period_closed", "match_independently_verified", "no_match_used",
    })

    def __init__(self, evidence: str) -> None:
        self.evidence = evidence
        self.asked: list[str] = []

    def fetch(self, request: FactRequest) -> Fact | None:
        self.asked.append(request.name)
        if request.resource != "r40":
            return None
        if request.name.startswith("match_"):
            return None
        fact = answer(request, holds=True, source="appeals", ref="receipts-r40")
        if request.name != "no_match_used":
            return fact
        if self.evidence == "wrong":
            return replace(fact, request_digest="other")
        if self.evidence == "expired":
            return replace(fact, expires_at=request.at)
        if self.evidence == "missing":
            return None
        return replace(fact, holds=self.evidence == "receipts")


def appeal(files: Appeals, *more: FactCondition) -> Platform:
    from causeway.contracts.human import ApprovalRequirement

    restore = Capability(
        id="appeal.restore", version="1", owner="Appeals", domain="agency",
        summary="Restore a benefit", touches=Touches.RIGHT, irreversible=True,
        arguments=(CASE_ID,), bindings=ArgumentBindings(resource="case_id"),
        handler=lambda *_: CapabilityResult(external_ref="r40"),
        verifier=lambda intent, result: result.external_ref == intent.resource,
        reconciler=lambda *_: None,
        approval=ApprovalRequirement("appeals", frozenset({"official"})),
    )
    allow = Rule("appeal", RuleEffect.ALLOW, capabilities=frozenset({restore.id}),
                 purposes=frozenset({"appeal_review"}), facts=more)
    pack = PolicyPack("agency", "1", PackKind.DOMAIN, (allow,), frozenset({"agency"}))
    return Platform.build(AppSpec(
        name="agency", version="1", profile=load_profile("government"),
        use_case=UseCase("A-1", "Appeals", "Office", "high-impact", date.max),
        capabilities=(restore,), domain_packs=(pack,), fact_providers=(files,),
        tenants=frozenset({"t"}),
    ))


def clerk(platform: Platform) -> Any:
    return platform.begin(
        principal=caseworker(), workload=WorkloadIdentity("agency", "1", "sandbox", attested=True),
        purpose="appeal_review", subject=NOBODY, capabilities=frozenset({"appeal.restore"}),
    )


def test_appeal_without_match() -> None:
    from causeway.contracts.human import DecisionOutcome
    from causeway.errors import ApprovalRequired

    files = Appeals("receipts")
    with appeal(files) as platform:
        run = clerk(platform)
        with pytest.raises(ApprovalRequired) as pause:
            run.act("appeal.restore", {"case_id": "r40"}, key="rent")
        official = replace(caseworker(), id="reviewer", roles=frozenset({"official"}))
        item = platform.approvals.look(pause.value.approval_id, reader=official, reason="decide")
        assert any("no_match_used" in fact for fact in item.packet.facts)
        platform.approvals.vote(
            approval_id=item.approval_id, approver=official, outcome=DecisionOutcome.APPROVED,
            packet_digest=item.packet_digest, now=platform.clock(),
        )
        assert run.act("appeal.restore", {"case_id": "r40"}, key="rent").verified
        assert not any(name.startswith("match_") for name in files.asked)


@pytest.mark.parametrize("evidence", ["missing", "wrong", "expired", "match"])
def test_no_match_needs_a_record(evidence: str) -> None:
    with appeal(Appeals(evidence)) as platform:
        run = clerk(platform)
        with pytest.raises(PolicyDenied) as denied:
            run.act("appeal.restore", {"case_id": "r40"}, key="rent")
        why = platform.why(denied.value.action_id, reader=caseworker(), reason="test")
        assert why.partition(": ")[0] == (
            "fact_missing:match_contest_period_closed"
        )
        decision = platform.guard.simulate(
            capability_id="appeal.restore", arguments={"case_id": "r40"},
            delegation=run.delegation, facts={"ai_use_authorized": True},
        )
        assert "no_match_used" in decision.explanation


def test_no_match_cannot_lift_a_separate_demand() -> None:
    with appeal(Appeals("receipts"), FactCondition("match_independently_verified")) as platform:
        with pytest.raises(PolicyDenied) as denied:
            clerk(platform).act("appeal.restore", {"case_id": "r40"}, key="rent")
        why = platform.why(denied.value.action_id, reader=caseworker(), reason="test")
        assert why.partition(": ")[0] == (
            "fact_missing:match_independently_verified"
        )


def test_a_desk_that_never_uses_matches() -> None:
    from causeway.errors import ApprovalRequired

    files = Appeals("receipts")
    files.names = frozenset(name for name in files.names if not name.startswith("match_"))
    with appeal(files) as platform, pytest.raises(ApprovalRequired):
        clerk(platform).act("appeal.restore", {"case_id": "r40"}, key="rent")


def test_notice_is_unconditional() -> None:
    rules = load_profile("government").guardrails.rules
    notice, match = [r for r in rules if r.source == "GOV-DP-01"]
    assert notice.unless is None
    assert {f.name for f in notice.facts} == {
        "notice_states_reasons", "notice_states_appeal_rights"
    }
    assert match.unless == FactCondition("no_match_used")
    assert match.purposes == notice.purposes and match.touches == notice.touches
    assert {f.name for f in match.facts} == {
        "match_independently_verified", "match_contest_period_closed"
    }


def test_missing_providers_name_both_paths() -> None:
    from causeway.errors import ProfileViolation

    files = Appeals("missing")
    files.names -= {"no_match_used"}
    with appeal(files):
        pass
    files.names -= {"match_contest_period_closed"}
    with pytest.raises(ProfileViolation, match=r"match_contest_period_closed.*or.*no_match_used"):
        appeal(files)


def test_appeal_hint() -> None:
    from causeway.evidence import events

    with appeal(Appeals("missing")) as platform:
        run = clerk(platform)
        with pytest.raises(PolicyDenied) as denied:
            run.act("appeal.restore", {"case_id": "r40"}, key="rent")
        reason = platform.why(denied.value.action_id, reader=caseworker(), reason="Review")
        event = next(e for e in platform.store.events(run_id=run.run_id)
                     if e.event_type == events.POLICY_DENIED)
        detail = platform.store.protected(event.protected_ref, reader=caseworker(), reason="Read")
        assert "no_match_used" in reason and detail["detail"] in reason


def test_security_logs_cover_thirty_months() -> None:
    from calendar import monthrange
    from datetime import timedelta

    # Every start date in one full Gregorian cycle. Clip to the last day of the month.
    def elapsed(start: date) -> timedelta:
        year, month = divmod(start.month - 1 + 30, 12)
        end_year = start.year + year
        day = min(start.day, monthrange(end_year, month + 1)[1])
        return date(end_year, month + 1, day) - start

    first = date(2000, 1, 1)
    cycle = (date(2400, 1, 1) - first).days
    longest = max(elapsed(first + timedelta(days=n)) for n in range(cycle))
    assert longest == date(2025, 9, 1) - date(2023, 3, 1)
    assert elapsed(date(2021, 8, 31)) == date(2024, 2, 29) - date(2021, 8, 31)
    schedule = load_profile("government").retention_days
    assert schedule["security_event_log"] == longest.days
    assert schedule["transitory"] == 180
    assert schedule["access_record_special"] is None
