"""Examples, responsibilities and the evidence behind a release."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from apps.benefits_casework import app as agency
from apps.benefits_casework.records import MATCH_RESPONSE_DAYS
from apps.client_service import app as bank
from apps.client_service.capabilities import WIRE
from apps.client_service.facts import REG_E
from apps.patient_access import app as clinic
from apps.patient_access.capabilities import RECIPIENTS
from draw import Chart, Journey

from causeway.cli.check import PARTS
from causeway.contracts.limits import LimitScope
from causeway.runtime.workflow import Workflow
from causeway.templates.general import app as shop


def healthcare() -> Chart:
    args = clinic.RELEASE_ARGUMENTS
    sections = " and ".join(args["sections"])
    recipient = RECIPIENTS[str(args["recipient_id"])]
    c = Chart(
        "What if permission changes during the wait?",
        f"The officer approves sending {sections} to {recipient}. The patient then "
        "withdraws the form. On resume the guard finds no valid form and stops the release.",
    )
    j = Journey(c, (("model", "Desk agent"), ("guard", "Guard"),
                    ("record", "Registry"), ("person", "Privacy officer")), 68)
    j.send(0, 1, f"Send {sections} to {recipient}", dashed=True)
    j.send(1, 2, f"Form covers request {args['request_id']}?")
    j.send(2, 1, "Live form covers both sections", kind="record")
    j.send(1, 3, "Patient, recipient and contents for review")
    j.send(3, 1, "Open and approve this packet", kind="person")
    j.time("Before the desk resumes the run")
    j.do(2, "record", "Withdrawal recorded", "The patient revokes the form.", wide=1.5, h=82)
    j.send(0, 1, "Resume", dashed=True)
    j.do(1, "guard", "Recheck the vote", "Compare the preview again.", wide=1.6)
    j.send(1, 2, "Still covered?")
    j.send(2, 1, "No valid form found", kind="record")
    j.do(1, "refuse", "Release refused", "No disclosure recorded", wide=1.5)
    c.note(j.end(), "The officer's approval cannot replace the patient's authorisation.")
    return c


def financial() -> Chart:
    wire, = (cap for cap in bank.build().capabilities if cap.id == WIRE)
    limit, = (bound for bound in wire.limits if bound.scope == LimitScope.RESOURCE
              and bound.window == timedelta(days=1))
    if not wire.approval or not limit.max_amount:
        raise ValueError("wire: missing vote or daily payee limit: review the race")
    cap = f"{limit.max_amount:,} {wire.bindings.fixed_currency}"
    c = Chart(
        "Why can the second approved wire stop?",
        f"The wires fit separately under the daily payee limit of {cap}. After one starts, "
        "the other finds either an open payment or too little left in the daily limit.",
    )
    j = Journey(c, (("model", "Desk agents"), ("guard", "Guard"),
                    ("store", "Action store"), ("person", "Approvers")), 68)
    j.send(0, 1, "Two wires to one payee, together over the limit", dashed=True)
    j.do(1, "guard", "Each fits alone", f"Daily payee limit of {cap}", wide=1.8)
    j.send(1, 3, "Review each amount and payee preview")
    j.send(3, 1, f"{wire.approval.quorum} people approve each wire", kind="person")
    j.send(0, 1, "Resume both", dashed=True)
    j.do(1, "guard", "Check each again", "Votes, previews and facts", wide=1.6)
    j.send(1, 2, "Try each start")
    j.do(2, "store", "First start recorded", "That amount now counts.", wide=1.6, h=82)
    j.time("The second request finds one of these states")
    j.send(2, 1, "First still open")
    j.do(1, "refuse", "outcome_open", "Check the earlier payment.", wide=1.6)
    j.time("Or")
    j.send(2, 1, "First confirmed")
    j.do(1, "refuse", "limit_reached", "The pair exceeds the limit.", wide=1.6)
    c.note(j.end(), "Voting reserves no money. Only one wire reaches the bank in this race.")
    return c


def government() -> Chart:
    c = Chart(
        "What is still needed after a wage match?",
        "The case office tells the claimant. A request fails during the response period. "
        "A fresh notice still fails without independent verification. Review then opens.",
    )
    j = Journey(c, (("model", "Case agent"), ("guard", "Guard"),
                    ("record", "Case file"), ("person", "Official")), 68)
    j.do(2, "record", "Claimant told", "The file records when.", wide=1.5, h=80)
    j.send(0, 1, "Issue the reduction", dashed=True)
    j.send(1, 2, "Check the case behind the notice")
    j.send(2, 1, "Response period open", kind="record")
    j.do(1, "refuse", "Too soon", "Time to contest remains.", wide=1.6)
    j.time(f"After the {MATCH_RESPONSE_DAYS}-day response period")
    j.send(0, 1, "Issue a fresh notice", dashed=True)
    j.send(1, 2, "Check the case again")
    j.send(2, 1, "No verification on file", kind="record")
    j.do(1, "refuse", "Match still unchecked", wide=1.6)
    j.do(2, "record", "Investigator checks", "Employer letter cited", wide=1.5, h=80)
    j.send(0, 1, "Try the fresh notice again", dashed=True)
    j.send(1, 2, "Recheck the notice and case")
    j.send(2, 1, "Period closed and check recorded", kind="record")
    j.send(1, 3, "Notice ready for a decision")
    c.note(j.end(), "The case stays open. The example stops before an official votes.")
    return c


# Each position is a column and row in the drawing. Straight lines are adjacent steps.
# The independent layout must still describe the graph the app actually registers.
def _flow(
    workflow: Workflow, question: str, description: str, note: str,
    start: str, ends: set[str], nodes: dict[str, tuple[int, int, str]],
    routes: dict[tuple[str, str], str],
) -> Chart:
    edges = {(s.id, target) for s in workflow.steps for target in s.edges}
    if (start != workflow.start or ends != {s.id for s in workflow.steps if s.terminal}
            or nodes.keys() != {s.id for s in workflow.steps} or routes.keys() != edges):
        raise ValueError(f"{workflow.id}: chart and steps differ: review every route and end")
    c = Chart(question, description)
    for step in workflow.steps:
        col, row, title = nodes[step.id]
        prefix = "Start" if step.id == workflow.start else "End" if step.terminal else "Step"
        code = "\n".join(sorted(step.capabilities))
        c.guard(28 + col * 372, 68 + row * 154, 292, 92, title,
                f"{prefix} · {step.id}", mono=code, align="middle")
    for (source, target), label in routes.items():
        col, row, _ = nodes[source]
        dest, below, _ = nodes[target]
        x, y = 174 + col * 372, 114 + row * 154
        if row == below:
            side = 1 if dest > col else -1
            c.arrow((x + side * 148, y), (x + side * 224, y),
                    label=label, at=(360, y - 12))
        elif col != dest:
            end = 174 + dest * 372 + (148 if col > dest else -148)
            c.arrow((x, y + 48), (x, y + 154), (end, y + 154),
                    label=label, at=(x + 14, y + 82), anchor="start")
        else:
            c.arrow((x, y + 48), (x, y + 106), label=label, at=(x + 14, y + 82), anchor="start")
    c.note(184 + max(row for _, row, _ in nodes.values()) * 154, note)
    return c


def flow_healthcare() -> Chart:
    workflow, = clinic.build().workflows
    return _flow(
        workflow, "Which routes can the release desk take?",
        "A section outside the list sends the whole request back. An ordinary request "
        "goes to release. Only a returned receipt takes that step to close.",
        "Approval can pause the release step. A refusal does not lead to close.",
        "sort", {"hand_back", "close"},
        {"sort": (0, 0, "Check the section list"), "hand_back": (1, 0, "Return to a person"),
         "release": (0, 1, "Ask to send the records"), "close": (0, 2, "Record closure")},
        {("sort", "hand_back"): "Other", ("sort", "release"): "All listed",
         ("release", "close"): "Receipt"},
    )


def flow_financial() -> Chart:
    workflow, = bank.build().workflows
    return _flow(
        workflow, "When does a dispute proceed to credit?",
        "The bank's regime selects the route. A deposit account transfer goes to a credit "
        "proposal. A card dispute goes straight to the message. Both need message review.",
        "The manager reviews credit. A registered principal reviews the message on either route.",
        "open", {"done"},
        {"open": (0, 0, "Open the dispute"), "credit": (1, 0, "Ask for provisional credit"),
         "tell": (0, 1, "Ask to send the message"), "done": (0, 2, "Finish")},
        {("open", "credit"): REG_E, ("open", "tell"): "Card",
         ("credit", "tell"): "Credit receipt", ("tell", "done"): "Message receipt"},
    )


def flow_government() -> Chart:
    workflow, = agency.build().workflows
    return _flow(
        workflow, "Which case routes reach an official?",
        "Missing evidence leads to a letter. A favourable draft goes back to the worker. "
        "Only an adverse draft goes to the issue step for a decision.",
        "The issue step can wait for a vote. End marks a step with no onward route.",
        "read_case", {"ask_for_evidence", "hand_over", "issue"},
        {"read_case": (0, 0, "Read the case"), "ask_for_evidence": (1, 0, "Request evidence"),
         "draft": (0, 1, "File the draft"), "issue": (0, 2, "Seek a decision and issue"),
         "hand_over": (1, 1, "Return to the caseworker")},
        {("read_case", "ask_for_evidence"): "Missing", ("read_case", "draft"): "Complete",
         ("draft", "issue"): "Adverse", ("draft", "hand_over"): "In favour"},
    )


def first_vote() -> Chart:
    app = shop.build()
    sample = next(s for s in app.samples if s.capability == "refund.issue")
    refund = next(c for c in app.capabilities if c.id == sample.capability)
    c = Chart(
        "What should a first successful repeat show?",
        "The refund waits for a reviewer. Repeating after the vote runs the handler and "
        "checks the shop record. Repeating again returns the same action id.",
    )
    j = Journey(c, (("person", "Requester"), ("guard", "Guard"),
                    ("person", "Reviewer"), ("record", "Shop")), 68)
    j.send(0, 1, f"Refund {sample.arguments['amount']} {refund.bindings.fixed_currency} "
           f"on {sample.arguments['order_id']}")
    j.send(1, 3, "Is this customer's order still returnable?")
    j.send(3, 1, "Yes", kind="record")
    j.send(1, 0, "After policy and offline judge checks, wait with an action id")
    j.send(2, 1, "Open packet", kind="person")
    j.send(1, 2, "Amount, order and fact")
    j.send(2, 1, "Approve", kind="person")
    j.time("The shop still has no refund")
    j.send(0, 1, "Repeat with the same key")
    j.send(1, 3, "Check the return window again")
    j.send(3, 1, "Still open", kind="record")
    j.do(1, "guard", "Record the start", "Spend approval after fresh checks.", wide=1.45)
    j.send(1, 3, "Issue the refund")
    j.send(3, 1, "Return the payment reference", kind="record")
    j.send(1, 3, "Verify the order and amount by key")
    j.send(3, 1, "Order and amount match", kind="record")
    j.send(1, 0, "Verified receipt")
    j.send(0, 1, "Repeat again")
    j.send(1, 0, "Duplicate, same action id")
    c.note(j.end(), "Compare the action ids and count the refunds in the shop.")
    return c


def release_proof() -> Chart:
    if set(PARTS) != {"lint", "conformance", "controls", "policy", "evidence"}:
        raise ValueError("gate: parts differ: review the proof and startup checks")
    c = Chart(
        "What evidence reaches the startup check?",
        "The gate reports scope and writes an unsigned proof only after a pass. "
        "Startup compares required results and the build. People must inspect omissions.",
    )
    required = ", ".join(name for name in PARTS if name not in {"policy", "evidence"})
    optional = " and ".join(name for name in PARTS if name in {"policy", "evidence"})
    c.paper(28, 68, 320, 90, "Always checked at startup", required)
    c.paper(372, 68, 320, 90, "All six entries required",
            f"Explain omissions for {optional} or adapters as not_applicable.")
    for x in (188, 532):
        c.arrow((x, 160), (x, 196))
    c.guard(28, 198, 664, 74, "Run the gate", "Read the report even on a pass.", align="middle")
    c.arrow((188, 274), (188, 330), label="Fail or cannot run", at=(200, 307), anchor="start")
    c.arrow((532, 274), (532, 330), label="Pass with --proof", at=(544, 307), anchor="start")
    c.refuse(28, 332, 320, 92, "No new proof", "Resolve findings and missing checks.")
    c.paper(372, 332, 320, 92, "Unsigned proof", "Build, policy digest, results and exclusions")
    c.arrow((532, 426), (532, 470))
    c.guard(372, 472, 320, 98, "Production startup",
            "Build inputs match? Required passes? No open results?", align="middle")
    c.arrow((370, 521), (350, 521), kind="refuse")
    c.refuse(28, 472, 320, 98, "Stop", "Different build, missing required pass or open condition")
    c.arrow((532, 572), (532, 614), label="Yes to all", at=(546, 598), anchor="start")
    c.guard(372, 616, 320, 80, "Proof accepted", "Site checks must also pass.", align="middle")
    c.note(720, "Read the report to see which handlers the gate exercised.")
    return c


STAGES = (
    ("design-intake", "check_intake", "Owner and refund limits"),
    ("capability-review", "check_capability", "Handler and verifier"),
    ("policy-review", "check_policy", "Rules and expected decisions"),
    ("falsify", "run_attacks", "Tests of the refund promise"),
    ("release-gate", "check_release", "Evidence and decisions for this build"),
    ("incident-replay", "replay", "Stored events for a disputed refund"),
)


def cycle() -> Chart:
    root = Path(__file__).resolve().parents[2] / "skills"
    if {p.name for p in root.glob("causeway-*")} != {f"causeway-{s}" for s, _, _ in STAGES}:
        raise ValueError("skills: stages differ: review the development cycle")
    c = Chart(
        "Where does each check get its verdict?",
        "An agent suggests questions. People supply the inputs and run each script. "
        "A release owner decides whether to proceed. An incident informs the next test.",
    )
    j = Journey(c, (("model", "Coding agent"), ("person", "Team"), ("guard", "Check scripts")), 68)
    j.send(0, 1, "Suggest risks and missing cases", dashed=True)
    for stage, command, inputs in STAGES:
        folder = root / f"causeway-{stage}"
        path = f"scripts/{command}.py"
        if not (folder / path).is_file() or path not in (folder / "SKILL.md").read_text():
            raise ValueError(f"{stage}: missing script or reference: check {path}")
        if stage == "incident-replay":
            j.do(1, "person", "Release owner decides", "Stop or enable work", wide=1.4)
            j.time("Later, if a customer reports a problem")
        j.send(1, 2, inputs, kind="person")
        j.do(2, "guard", Path(path).name, wide=1.2)
        if stage == "release-gate":
            j.send(2, 1, "Results and any open conditions")
    j.send(2, 1, "Reconstructed events")
    j.do(1, "person", "Add a test for the gap", wide=1.5)
    c.note(j.end(), "A suggestion can add a concern. It cannot dismiss a failed check.")
    return c


CHARTS = (
    ("journey-healthcare", healthcare),
    ("journey-financial", financial),
    ("journey-government", government),
    ("flow-healthcare", flow_healthcare),
    ("flow-financial", flow_financial),
    ("flow-government", flow_government),
    ("development-cycle", cycle),
    ("first-vote", first_vote),
    ("release-proof", release_proof),
)
