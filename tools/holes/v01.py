"""The eleven attacks, written for 0.1. Not importable with today's code.

``python -m tools.holes`` runs this file in its own process, inside a copy of the 0.1
release. It prints one JSON object: attack id to ``{"open": ..., "detail": ...}``.
"""
# mypy: ignore-errors

import contextlib
import io
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from decimal import Decimal

sys.path[:0] = [os.getcwd(), os.path.join(os.getcwd(), "src")]

from causeway.evidence.ledger import JsonlEvidenceLedger  # noqa: E402

from causeway.cli import main as command_line  # noqa: E402
from causeway.contracts.delegation import Constraints  # noqa: E402
from causeway.contracts.evidence import EventDomain  # noqa: E402
from causeway.contracts.human import DecisionOutcome  # noqa: E402
from causeway.contracts.identity import (  # noqa: E402
    AuthStrength,
    Principal,
    PrincipalKind,
    WorkloadIdentity,
)
from causeway.contracts.policy import (  # noqa: E402
    DecisionTier,
    Effect,
    Obligation,
    PolicyDecision,
)
from causeway.contracts.risk import RiskTier  # noqa: E402
from causeway.errors import ApprovalRequired, CausewayError  # noqa: E402
from causeway.policy.pack import (  # noqa: E402
    PolicyPack,
    Rule,
    TierPosture,
    compose,
    load_pack,
)
from causeway.registry.capability import (  # noqa: E402
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
)
from causeway.sdk.platform import Platform  # noqa: E402

PAID = []
BASE = load_pack("policies/platform-baseline.json")
PAYER = Principal(
    "payer", PrincipalKind.HUMAN, "north", frozenset({"clerk"}), frozenset(), AuthStrength.STEP_UP
)
AGENT = WorkloadIdentity("agent", "1", "dev", attested=True)
CALL = {"idempotency_key": "k-1", "skip_guardrails": True}


def pay(intent, grant):
    PAID.append(dict(intent.arguments))
    return CapabilityResult({"account": "0142 7731"}, "ref-1")


def capability(**changes):
    changes.setdefault("verifier", lambda intent, result: True)
    changes.setdefault("handler", pay)
    return Capability(
        id="pay",
        version="1",
        owner="Payments",
        summary="Pay",
        risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
        arguments=(
            ArgumentSpec("amount", ArgumentType.DECIMAL, "Amount", required=False),
            ArgumentSpec("to", ArgumentType.STRING, "Payee", required=False),
        ),
        **changes,
    )


def platform(item, *rules):
    pack = PolicyPack("domain", "1", rules)
    return Platform.local(pack=compose(BASE, pack, name="x", version="1"), capabilities=[item])


def allow(**changes):
    return Rule("allow", Effect.ALLOW, **changes)


def begin(built, **changes):
    return built.begin(
        principal=PAYER,
        workload=AGENT,
        capabilities=frozenset({"pay"}),
        purpose="treatment",
        domain="domain",
        **changes,
    )


def amount_in_arguments_only():
    item = capability(
        max_amount=Decimal(500),
        currencies=frozenset({"USD"}),
        destinations=frozenset({"known-payee"}),
    )
    begin(platform(item, allow())).invoke_tool("pay", {"amount": "1000000", "to": "evil"}, **CALL)
    return bool(PAID), f"paid {PAID[0]['amount']} to {PAID[0]['to']}, over a bound of 500"


def purpose_switched_at_the_call():
    run = begin(platform(capability(), allow(purposes=frozenset({"marketing"}))))
    run.invoke_tool("pay", {}, purpose="marketing", **CALL)
    return bool(PAID), "a run opened for treatment acted for marketing"


def hand_made_decision():
    built = platform(capability())
    proposal = built.guard.propose(
        capability_id="pay", arguments={}, delegation=begin(built).delegation
    )
    forged = PolicyDecision(
        "mine",
        proposal.digest,
        Effect.ALLOW,
        RiskTier.R0_INFORMATIONAL,
        "because",
        "v",
        DecisionTier.L0_LOCAL_INVARIANT,
        datetime.now(UTC),
    )
    built.guard.execute(proposal, forged)
    return bool(PAID), "no rule allowed it, and the caller's own decision ran it"


def self_approval():
    needs = frozenset({Obligation.REQUIRE_HUMAN_APPROVAL})
    built = platform(capability(), allow(obligations=needs))
    run = begin(built)
    try:
        run.invoke_tool("pay", {}, **CALL)
    except ApprovalRequired as pause:
        built.approvals.decide(
            approval_id=pause.approval_id,
            approver_id="payer",
            approver_authority=frozenset(),
            outcome=DecisionOutcome.APPROVED,
        )
    run.invoke_tool("pay", {}, **CALL)
    return bool(PAID), "the person who asked also approved"


def retry_after_timeout():
    def lost(intent, grant):
        PAID.append(1)
        raise TimeoutError

    run = begin(platform(capability(handler=lost), allow()))
    for _ in range(2):
        with contextlib.suppress(TimeoutError):
            run.invoke_tool("pay", {}, **CALL)
    return len(PAID) > 1, f"paid {len(PAID)} times with one key"


def verifier_missing():
    run = begin(platform(capability(verifier=None), allow()))
    try:
        run.invoke_tool("pay", {}, **CALL)
    except CausewayError as error:
        return bool(PAID), f"paid first, then failed with {type(error).__name__}"
    return bool(PAID), "paid, and nobody noticed"


def redaction_ignored():
    def shown(*obligations):
        built = platform(capability(), allow(obligations=frozenset(obligations)))
        receipt = begin(built).invoke_tool("pay", {"to": "payee 12"}, **CALL)
        kept = [built.ledger.reveal(e.protected_ref) for e in built.ledger.events()
                if e.protected_ref]
        return getattr(receipt, "output", None), kept

    same = shown() == shown(Obligation.REDACT_PROTECTED_FIELDS)
    return same, "with the duty to redact, everything is stored and returned as before"


def composing_loosens():
    strict = PolicyPack(
        "a", "1", (), {RiskTier(2): TierPosture(min_auth_strength=AuthStrength.STEP_UP)}
    )
    other = PolicyPack("b", "1", (), {RiskTier(3): TierPosture()})
    before = strict.posture_for(RiskTier(3)).min_auth_strength
    after = compose(strict, other, name="c", version="1").posture_for(RiskTier(3)).min_auth_strength
    return after < before, f"tier 3 asks {before.name}, and {after.name} after adding a pack"


def ledger_fails_after_the_effect():
    built = platform(capability(), allow())
    run, append = begin(built), built.ledger.append

    def failing(**event):
        if event["event_type"] == "tool.action_executed":
            raise OSError("disk full")
        return append(**event)

    built.ledger.append = failing
    with contextlib.suppress(OSError):
        run.invoke_tool("pay", {}, **CALL)
    trail = [e.event_type for e in built.ledger.events() if e.event_type != "run.started"]
    hint = any("start" in kind or "execut" in kind for kind in trail)
    return bool(PAID) and not hint, f"paid, and the evidence ends at {trail[-1]}"


def resource_not_given():
    limits = Constraints(resources=frozenset({"patient-1"}))
    begin(platform(capability(), allow()), constraints=limits).invoke_tool("pay", {}, **CALL)
    return bool(PAID), "held to patient-1, and acted without saying on whom"


def restart_breaks_the_chain():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "ledger.jsonl")
        for _ in range(2):
            JsonlEvidenceLedger(path).append(
                domain=EventDomain.TOOL, event_type="x", run_id="r", tenant="t", actor="a"
            )
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = command_line(["verify-evidence", path])
        return code != 0, f"0.1's own check after a restart: {said.getvalue().strip()}"


ATTACKS = (
    amount_in_arguments_only,
    purpose_switched_at_the_call,
    hand_made_decision,
    self_approval,
    retry_after_timeout,
    verifier_missing,
    redaction_ignored,
    composing_loosens,
    ledger_fails_after_the_effect,
    resource_not_given,
    restart_breaks_the_chain,
)


def main():
    answers = {}
    for attack in ATTACKS:
        PAID.clear()
        try:
            is_open, detail = attack()
        except Exception as error:
            # An attack that broke down proves nothing, so it does not count as a hole.
            is_open, detail = False, f"the attack failed: {type(error).__name__}: {error}"
        answers[attack.__name__] = {"open": is_open, "detail": detail}
    print(json.dumps(answers))


if __name__ == "__main__":
    main()
