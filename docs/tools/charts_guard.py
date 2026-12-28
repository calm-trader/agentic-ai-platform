"""From delegated authority to a recorded outcome."""

from __future__ import annotations

import json
from pathlib import Path

from apps.patient_access.app import build
from apps.patient_access.capabilities import READ_CHART, REFILL
from draw import MUTED, SMALL, Chart, Journey

from causeway.authority.issuer import DEFAULT_LIFETIME
from causeway.contracts.policy import Effect
from causeway.contracts.store import ActionStatus
from causeway.gateway.transaction_guard import COMMIT_STEPS, ENTRY_STEPS
from causeway.human.decisions import DEFAULT_VALIDITY, DEFAULT_WINDOW
from causeway.policy.diff import ChangeKind, diff
from causeway.policy.pack import PackKind, RuleEffect, load_pack
from causeway.registry.capability import ArgumentSpec, ArgumentType

# These are the steps each part of the picture explains, independent of the source order.
Groups = tuple[tuple[str, ...], ...]
ENTRY_GROUPS: Groups = (
    ("verify_delegation", "find_capability", "check_switches"),
    ("resolve_tokens", "normalise_arguments", "derive_intent", "match_subject",
     "resolve_statement", "check_labels"),
    ("require_key", "answer_repeat", "open_action"),
    ("precheck_policy", "gather_facts", "decide_without_model"),
    ("ask_guardrail_judge", "decide_with_signals"),
    ("discharge_obligations", "require_approval"),
)
COMMIT_GROUPS: Groups = (
    ("reverify_authority", "recheck_approval"),
    ("recheck_world", "recheck_switches"),
    ("mint_credential", "open_emergency_review"),
    ("commit_start",),
    ("run_handler", "check_result", "verify_effect"),
    ("release_output", "record_outcome"),
)


def _check(groups: Groups, steps: tuple[str, ...]) -> None:
    if tuple(step for group in groups for step in group) != steps:
        raise ValueError("the chart and the guard steps differ in content or order")


def one_action() -> Chart:
    _check(ENTRY_GROUPS, ENTRY_STEPS)
    refill = next(s for s in build().samples if s.capability == REFILL)
    c = Chart(
        "How far can a proposal get before a vote?",
        "A repeat can return early. A new refill needs permission, two clinic facts and a "
        "check for unsafe input before a prescriber gets a packet. "
        "Nobody has requested a refill from the pharmacy yet.",
    )
    j = Journey(c, (("model", "Agent or judge"), ("guard", "Guard"), ("record", "Clinic")), 64)
    j.send(0, 1, f"Ask for a refill of {refill.arguments['prescription_id']}", dashed=True)
    j.do(1, "guard", "Check authority",
         "Verify the signature and scope. Find the tool and check stops.",
         wide=1.55)
    j.do(1, "guard", "Check for an exact repeat with tokens",
         "The same run may resume or get a result before restoring hidden values.", wide=1.55)
    j.do(1, "guard", "Bind a new request",
         "Restore tokens. Check arguments, patient, any cited action and data labels.", wide=1.55)
    j.send(1, 0, "If a repeat returns a result, stop here.")
    j.do(1, "store", "New request", "Save the proposal and spend its nonce.", wide=1.35)
    j.do(1, "guard", "Check permission", "Does policy let this coordinator ask?", wide=1.55)
    j.send(1, 2, "Check the care team and the prescription.")
    j.send(2, 1, "The coordinator treats this patient. The order qualifies.")
    j.do(1, "guard", "Check the facts first", "A refusal here keeps the request from the judge.",
         wide=1.55)
    j.send(1, 0, "Ask the judge for risk scores.")
    j.do(0, "model", "Judge when required", "Check for hidden instructions and disclosure.",
         wide=1.4, h=94)
    j.send(0, 1, "Return risk signals.", dashed=True)
    j.do(1, "store", f"Action is {ActionStatus.WAITING}",
         "Check scores, duties, the run and limits. Save the packet.", wide=1.5, h=100)
    j.send(1, 0, "Pause for a prescriber.")
    c.note(j.end(), "No refill has gone out. A sweep can close an expired wait. "
                    "A no needs a vote.")
    return c


def commit_action() -> Chart:
    _check(COMMIT_GROUPS, COMMIT_STEPS)
    c = Chart(
        "What can still stop an approved action?",
        "The guard checks the build, votes, preview and facts, then obtains a grant. The store "
        "can still refuse the start. A lost reply after the handler runs leaves doubt.",
    )
    j = Journey(c, (("store", "Store"), ("guard", "Guard"), ("record", "Clinic")), 64)
    j.time("The caller repeats the waiting request")
    j.send(1, 0, "Load the action by id.")
    j.send(0, 1, "Return the stored request.")
    j.do(1, "guard", "Find the tool and check stops",
         "Verify the envelope at proposal time. Check the version and build.", wide=1.6)
    j.send(1, 0, "Read the approval and votes.")
    j.send(0, 1, "Return the packet and signed votes.")
    j.do(1, "guard", "Verify signatures and digests",
         "Count live votes. Compare fields and preview.", wide=1.6)
    j.send(1, 2, "Ask for current facts.")
    j.send(2, 1, "The order is still refillable.")
    j.do(1, "guard", "Decide again", "Reuse the signals. Check the duties and stop switches.",
         wide=1.6)
    j.do(1, "guard", "Get a grant", "Check its scope, key, fields and expiry.",
         wide=1.6)
    j.send(1, 0, "Request a start.")
    j.do(0, "store", "One transaction", "Check stops, limits, conflicts and expiry. "
         "Spend approval and record the start together.", wide=1.5, h=136)
    j.send(0, 1, f"Return {ActionStatus.STARTED} on success.")
    j.time("If the store refuses, the handler gets nothing")
    j.do(1, "guard", "Check grant expiry once more",
         "If it has expired, record no execution.", wide=1.55)
    j.send(1, 2, "Outside the transaction, the handler checks the order and requests a refill.")
    j.send(2, 1, "Return a reference.")
    j.do(1, "guard", "Check the result", "Compare any returned subject and tenant.", wide=1.6)
    j.send(1, 2, "Is the request key on file?")
    j.send(2, 1, "Yes. The clinic recorded the request.")
    j.send(1, 0, "After filtering output, save the outcome and receipt.")
    j.time("Alternative if the handler lost the reply before verification")
    j.send(1, 0, f"Try to record {ActionStatus.UNKNOWN}.")
    c.note(j.end(), "If the reply is lost, check the clinic record. Starting again could "
                    "spend another refill.")
    return c


def delegation() -> Chart:
    app = build()
    read = next(s for s in app.samples if s.capability == READ_CHART)
    purpose = app.profile.purposes.require("treatment.care_coordination")
    if purpose.parent != read.purpose or "physician" not in read.principal.roles:
        raise ValueError("the clinic example no longer matches the helper's scope")
    minutes = int(DEFAULT_LIFETIME.total_seconds() / 60)
    c = Chart(
        "What can a helper pass on?",
        "A physician delegates a chart read. The helper keeps the patient and capability, "
        "narrows the purpose and shares the run budget. Policy can still deny that purpose.",
    )
    c.zone(28, 66, 664, 478, "Run with a signed delegation", "guard")
    c.person(48, 106, 194, 52, "Physician")
    c.para(262, 124, 394, f"{read.purpose} for {read.subject}\n{READ_CHART}", size=SMALL)
    c.para(48, 190, 610, f"Default lifetime of {minutes} minutes. One budget for the whole run.",
           size=SMALL, colour=MUTED)
    c.zone(48, 214, 624, 310, "Helper in the same run", "model")
    c.para(66, 268, 586, f"Same patient and tool. Purpose narrows to {purpose.id}.", size=SMALL)
    c.zone(68, 292, 584, 126, "Envelope for one proposal", "guard")
    c.para(86, 348, 550, f"Only {READ_CHART} for {read.subject}.\n"
           "Saving the proposal spends the nonce, the envelope's one-use value.", size=SMALL)
    c.refuse(68, 438, 278, 66, "Refused at creation", "Add a refill capability")
    c.refuse(374, 438, 278, 66, "Outside clinic policy", "Read for care coordination")
    c.note(566, "A helper can keep equal scope. A narrower purpose still needs an allow "
                "rule of its own.")
    return c


def decision() -> Chart:
    c = Chart(
        "Which checks can prevent permission?",
        "A prohibition, a missing allow, a failed bound, missing proof or unsafe signals "
        "can deny. A surviving request may need review even after policy allows it.",
    )
    steps = (
        ("Check the proposal", "Right run, person, purpose and tenant? No prohibition?"),
        ("Combine the rules", "At least one allow and no deny?"),
        ("Check applicable bounds and duties",
         "Amount, channel and scope fit? Enough proof of identity and a basis to act?"),
        ("Read the records", "Does each required fact give a fresh yes for this request?"),
        ("Apply signals", "Are required scores present and valid? Below the denial thresholds?"),
    )
    for i, (title, detail) in enumerate(steps):
        y = 66 + 118 * i
        c.guard(28, y, 394, 94, title, detail)
        if i:
            c.arrow((225, y - 22), (225, y - 2))
        end = 349 + (i - 2) * 25
        c.arrow((424, y + 47), (538, end), kind="refuse")
    c.refuse(540, 278, 152, 142, Effect.DENY.name, "A required check failed.")
    c.arrow((166, 634), (166, 676))
    c.arrow((326, 634), (326, 654), (534, 654), (534, 676))
    c.paper(28, 678, 308, 82, Effect.ALLOW.name, "Enforce remaining duties.")
    c.paper(382, 678, 310, 82, Effect.REVIEW.name, "Seek human approval.")
    c.note(784, "A concern can trigger review below the denial threshold. An address warning "
           "can still send an allowed payment to a reviewer.")
    return c


def action_identity() -> Chart:
    c = Chart(
        "What identifies a repeat or a new vote?",
        "A scoped key finds the earlier request. Its tag and subject test the repeat. "
        "The vote binds the exact action digest and the packet digest. The receipt names "
        "the action digest and the decision used at start.",
    )
    c.model(162, 66, 396, 62, "Agent proposes a permit refund", "Caller key and arguments")
    for x in (194, 526):
        c.arrow((x, 130), (x, 168), dashed=True)
    c.guard(28, 170, 312, 100, "Look up the caller key",
            "Use the gateway, tenant, capability and requester to find its holder.")
    c.guard(380, 170, 312, 100, "Bind the actual values",
            "Restore and validate. Bind applicant, permit and fee in USD.")
    c.arrow((184, 272), (184, 306))
    c.arrow((536, 272), (536, 306))
    c.paper(28, 308, 312, 108, "Request tag on file",
            "Tool, purpose and arguments as submitted, with tokens identified")
    c.paper(380, 308, 312, 108, "Action digest",
            "Effect including version and bound values, plus run, random salt and build")
    c.arrow((184, 418), (184, 452))
    c.arrow((536, 418), (536, 452))
    c.guard(28, 454, 312, 108, "Test the repeat",
            "The tag and subject must both match. A changed fee conflicts.")
    c.guard(380, 454, 312, 108, "New proposal under review",
            "After policy checks, a vote binds this digest and the packet digest.")
    c.arrow((184, 564), (184, 596))
    c.arrow((536, 564), (536, 596))
    c.store(28, 598, 312, 98, "Match", "Consult the original action.")
    c.paper(380, 598, 312, 98, "After recheck, start and payment",
            "The receipt names the action digest and start decision.")
    amount = ArgumentSpec("amount", ArgumentType.DECIMAL, "In dollars")
    held = amount.normalise("80")
    rows = []
    for asked in ("80.00", "81"):
        value = amount.normalise(asked)
        result = "Repeat" if value == held else "Conflict"
        rows.append((asked, str(value), result))
    c.text(28, 734, f"After paying {held} USD, repeat with the same key and change only the fee.",
           bold=True)
    end = c.table(748, ("Fee submitted", "Decimal value", "Key check"), rows,
                  widths=(225, 225, 214))
    c.note(end + 8, "A new proposal needs its own decision, even for the same fee.")
    return c


def approval_build() -> Chart:
    c = Chart(
        "Will an old vote work after a deployment?",
        "Both paths start with a signed vote. The same build can resume after fresh checks. "
        "A changed handler makes the pending action stale on the new worker.",
    )
    j = Journey(c, (("person", "Reviewer"), ("guard", "Guard"), ("store", "Store")), 64)
    j.send(1, 2, "Save action and packet digests.")
    j.send(0, 1, "Ask to open the packet.")
    j.send(1, 2, "Record who opened the packet.")
    j.send(1, 0, "Show the packet and its digest.")
    j.send(0, 1, "Vote on the digest shown.")
    j.send(1, 2, "After checking eligibility and the packet, save the signed vote.")
    j.time("Another worker takes up the waiting action")
    j.send(1, 2, "On resume, load the waiting action.")
    j.send(2, 1, "Return the intent with its build.")
    j.do(1, "guard", "Same build",
         "Check vote signatures, quorum, preview, facts, policy and stops.",
         wide=1.6)
    j.send(1, 2, "With a valid grant, seek a start.")
    j.do(2, "store", "Check again", "Spend approval and record the start together.", wide=1.4,
         h=108)
    j.send(2, 1, "Return the started action.")
    j.time("Alternative path from the same wait")
    j.do(1, "refuse", "Changed handler source", "Different build. Resume stops before the handler.",
         wide=1.6)
    j.send(1, 2, "Close the waiting action as stale.")
    hours = DEFAULT_WINDOW.total_seconds() / 3600
    minutes = DEFAULT_VALIDITY.total_seconds() / 60
    c.note(j.end(), f"By default, the request lasts {hours:g} hours. A yes lasts up to "
                    f"{minutes:g} minutes and cannot extend that window.")
    return c


def pack_change() -> Chart:
    guide = Path(__file__).resolve().parents[1] / "guides" / "build-a-capability.md"
    raw = guide.read_text(encoding="utf-8").split("```json file permits.json\n")[1]
    document = json.loads(raw.split("\n```")[0])
    old = load_pack(document)
    (rule,) = [r for r in document["rules"] if r["id"] == "clerk-refunds-withdrawn-permits"]
    rule["facts"][0]["max_age_seconds"] = 86400
    del rule["obligations"]
    document["version"] = "2"
    changes = diff(old, load_pack(document))
    if [change.kind for change in changes] != [
        ChangeKind.WIDENING, ChangeKind.WIDENING, ChangeKind.NEUTRAL,
    ]:
        raise ValueError("the permit exercise no longer widens both conditions")
    c = Chart(
        "What would the edited permit rule let through?",
        "Compare the packs to find weaker conditions. Simulate the refund with the rest of "
        "the app to see why it still waits. Check the age change against a real record.",
    )
    c.paper(28, 68, 308, 94, f"Original {old.kind} pack", "Fresh fact and supervisor approval")
    c.paper(384, 68, 308, 94, f"Edited {RuleEffect(rule['effect'])} rule",
            "Older fact and no explicit vote")
    for x in (182, 538):
        c.arrow((x, 164), (x, 200))
    c.guard(90, 202, 540, 80, "Compare the files", "policy diff flags both changes as widening.")
    c.arrow((360, 284), (360, 318))
    c.guard(90, 320, 540, 96, "Simulate both versions for each role",
            f"Apply the {PackKind.COMPOSED} policy with assumed facts. "
            "Leave model scores out of this test.")
    c.arrow((182, 418), (182, 454))
    c.arrow((538, 418), (538, 454))
    c.paper(28, 456, 308, 100, "Withdrawn permit", "Clerk with a fresh yes. "
            f"Both versions give {Effect.REVIEW.name}.")
    c.paper(384, 456, 308, 100, "Visitor instead of clerk", "No matching allow. "
            f"Both versions give {Effect.DENY.name}.")
    c.arrow((182, 558), (182, 594))
    c.arrow((538, 558), (538, 594))
    c.person(90, 596, 540, 86, "Policy owner", "Test an older answer against a reinstated "
             "permit before accepting the change.")
    c.note(704, "Simulation assumes a fresh answer. Try an older one separately.")
    return c


CHARTS = (
    ("l3-one-action", one_action),
    ("commit-action", commit_action),
    ("l4-delegation", delegation),
    ("l4-decision", decision),
    ("action-identity", action_identity),
    ("approval-build", approval_build),
    ("pack-change", pack_change),
)
