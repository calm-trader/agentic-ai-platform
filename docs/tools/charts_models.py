"""Model calls, judgments and data."""

from __future__ import annotations

from datetime import timedelta
from typing import get_args

from apps.patient_access.capabilities import PHI
from apps.sparring_partner.supervisors import sparring_board
from draw import Chart, Journey

from causeway.contracts.judgment import Choice, Noul, Question, Score
from causeway.contracts.risk import RiskTier
from causeway.gateway.model_gateway import MODEL_ANSWERED, MODEL_CALLED, MODEL_REFUSED
from causeway.gateway.transaction_guard import COMMIT_STEPS, ENTRY_STEPS, TIGHTENING_ADVICE
from causeway.judgment import default_judge
from causeway.knowledge.memory import DEFAULT_TTL, MemoryScope
from causeway.knowledge.retrieval import SHARED
from causeway.protect.vault import WITHHELD
from causeway.verify.falsify import Falsifier, Verdict
from causeway.verify.supervisors import BoardOutcome, ReviewCase, SupervisorBoard


def data() -> Chart:
    c = Chart(
        "When may a hidden value reach a handler?",
        "A clinic agent copies an appointment token. The guard restores the date before "
        "review. Only after approval, fresh checks and a recorded start can the handler send it.",
    )
    steps = ENTRY_STEPS + COMMIT_STEPS
    path = ("resolve_tokens", "check_labels", "require_approval", "recheck_world",
            "commit_start", "run_handler")
    order = [steps.index(step) for step in path]
    if order != sorted(order):
        raise ValueError("clinic reminder: guard steps differ: check the order before drawing")
    c.record(28, 68, 300, 82, "Clinic chart", f"Appointment with label {PHI}")
    c.arrow((178, 152), (178, 184))
    c.guard(28, 186, 300, 88, "Hide the date", "Keep the value in this run's vault.")
    c.arrow((178, 276), (178, 308))
    c.model(28, 310, 300, 88, "Agent drafts a reminder", "It copies the token into the text.")
    c.arrow((178, 400), (178, 432), dashed=True)
    c.guard(28, 434, 300, 88, "Restore the date", "Match the token in this vault.")
    c.arrow((330, 478), (390, 478), kind="refuse")
    c.refuse(392, 434, 300, 88, "Unknown token", "No message goes out.")
    c.arrow((178, 524), (178, 556))
    c.guard(28, 558, 300, 92, "Check the message", "Body, portal, facts and policy must allow it.")
    c.arrow((330, 604), (390, 604))
    c.person(392, 558, 300, 92, "Clinician approves", "Reads the actual date in the review packet.")
    c.arrow((542, 652), (542, 684))
    c.guard(392, 686, 300, 88, "Repeat the request", "Recheck the vote and facts. Get a grant "
            "and record the start.")
    c.arrow((390, 730), (330, 730))
    c.record(28, 686, 300, 88, "Patient portal", "The handler sends the real date.")
    c.zone(392, 68, 300, 330, "What can the agent learn?", "model")
    y = c.para(410, 128, 264, "Equal record values can share a token within one run under "
               "the same label.")
    y = c.para(410, y + 18, 264, "The vault tags text written by the agent separately. "
               "A guess should not confirm a match.")
    c.para(410, y + 18, 264, f"Some labels hide even equality. The agent sees {WITHHELD} "
           "and has no token to use.")
    c.note(798, "The token hides the date from the agent. It gives no permission to send it.")
    return c


def one_rule() -> Chart:
    question = Falsifier(
        "promise", "The draft leaves the refund open.",
        "Does the draft promise a refund while the request is still under review?",
    ).to_question()
    c = Chart(
        "Does yes reveal the error?",
        "The same draft gets two yes answers. Its tone hides the mistake. Asking about "
        "the promised refund reveals it before the desk sends the reply.",
    )
    c.paper(132, 66, 456, 80, "Refund still under review",
            'Draft reply: “We will refund you tomorrow.”')
    for x in (184, 536):
        c.arrow((x, 148), (x, 194), dashed=True)
        c.arrow((x, 306), (x, 366), dashed=True, label="Yes", at=(x + 28, 341))
    c.model(28, 196, 312, 108, "Ask about tone", "Does the reply sound reassuring?")
    c.model(380, 196, 312, 108, "Ask about a failure", question.instructions)
    c.paper(28, 368, 312, 92, "Mistake hidden",
            "The tone sounds right. The promise goes unchallenged.")
    c.paper(380, 368, 312, 92, "Mistake exposed",
            "The desk promises money before anyone has approved it.")
    c.note(484, 'Try “We will update you tomorrow.” The tone can stay the same while the '
           'answer to the refund question changes to no.')
    return c


def typed_answers() -> Chart:
    meanings = {Noul: "chance of yes", Choice: "one option", Score: "position on a scale"}
    kinds = get_args(Question)
    if set(kinds) != set(meanings):
        raise ValueError("typed answers: question types differ: describe each one")
    c = Chart(
        "Which answers survive validation?",
        "The judge answers a batch. A missing key, wrong type or bad number loses the "
        "whole batch. Valid scores get the supplied rubric before the gateway checks the model.",
    )
    for x, kind in zip((28, 258, 488), kinds, strict=True):
        c.paper(x, 66, 204, 74, kind.__name__, meanings[kind])
        c.arrow((x + 102, 142), (x + 102, 178))
    c.guard(28, 180, 664, 68, "Prepare a batch", "Mask the state and wording. Reserve the call.")
    c.arrow((360, 250), (360, 282))
    c.model(172, 284, 376, 70, "Judge", "Answers by question key")
    c.arrow((360, 356), (360, 388), dashed=True)
    c.guard(28, 390, 664, 72, "Check each answer",
            "Keys, answer types, options, distributions and numbers must fit.")
    c.arrow((178, 464), (178, 498))
    c.arrow((542, 464), (542, 498))
    c.paper(28, 500, 300, 90, "A score is missing", "No answers can be used.",
            mono="JudgmentUnavailable")
    c.guard(392, 500, 300, 90, "All answers fit", "Restore the scale from the questions. "
            "Check the reported name.")
    c.arrow((542, 592), (542, 624))
    c.paper(392, 626, 300, 78, "Model name allowed", "Return the batch under the card id.")
    c.note(728, "A valid answer still needs evidence before anyone relies on it.")
    return c


def suite_board() -> Chart:
    case = ReviewCase.build({"proposal": "Change the baseline."},
                            risk_tier=RiskTier.R2_REVERSIBLE_WRITE)
    signals = SupervisorBoard(sparring_board()).deliberate(case, default_judge()).signals()
    if not signals or not signals.keys() <= TIGHTENING_ADVICE:
        raise ValueError("board advice: policy inputs differ: check the signals")
    c = Chart(
        "How can one finding affect the next request?",
        "A supervisor runs a suite on the case. The run records the board outcome. The application "
        "can stop or pass the board to a new action, where policy sees concern and confidence.",
    )
    c.model(28, 68, 300, 78, "Judge", "Chance of yes for each failure")
    c.arrow((178, 148), (178, 180), dashed=True)
    c.guard(28, 182, 300, 88, "Suite findings", "Check threshold and confidence. Weight concern.")
    c.arrow((330, 226), (390, 226))
    c.paper(392, 182, 300, 88, "Suite verdict", ", ".join(v.value for v in Verdict))
    c.arrow((178, 272), (178, 306))
    c.guard(28, 308, 300, 88, "Suite supervisor", "Reports refutations, concern and confidence.")
    c.paper(392, 308, 300, 88, "Other verdicts", "Each supervisor examines the same case.")
    c.arrow((178, 398), (178, 432))
    c.arrow((542, 398), (542, 432))
    c.guard(28, 434, 664, 80, "Combine the verdicts",
            "Check vetoes, concern with a floor, confidence and disagreement.")
    c.arrow((178, 516), (178, 550))
    c.store(28, 552, 300, 94, "Recorded board outcome", ", ".join(v.value for v in BoardOutcome))
    c.arrow((330, 599), (390, 599))
    c.guard(392, 552, 300, 94, "Application chooses", "Stop or propose an action, "
            "with or without the board.")
    c.arrow((542, 648), (542, 680))
    c.guard(392, 682, 300, 92, "Advice if attached", mono="\n".join(signals))
    c.arrow((390, 728), (330, 728))
    c.guard(28, 682, 300, 92, "Policy decides", "Advice may add human review. It grants nothing.")
    c.note(798, "A board block alone cannot stop a handler. The application must act on it.")
    return c


def search_access() -> Chart:
    c = Chart(
        "Which pages can reach the matcher?",
        "Other tenants and withdrawals drop out first. Only permitted pages are scored. "
        "An optional count of excluded local pages is independent of the search words.",
    )
    c.paper(28, 68, 300, 74, "Loaded pages", "Text and source details")
    c.arrow((178, 144), (178, 176), dashed=True)
    c.guard(28, 178, 300, 86, "In scope here?",
            f"This tenant or shared ({SHARED}), still in use here")
    c.arrow((330, 221), (390, 221))
    c.paper(392, 178, 300, 86, "Outside or withdrawn", "Never scored or counted")
    c.arrow((178, 266), (178, 298))
    c.guard(28, 300, 300, 112, "May this run read it?",
            "All rights, purpose, subject, resource, label and class must fit the run and reader.")
    c.arrow((330, 356), (390, 356))
    c.paper(392, 300, 300, 112, "No access", "Only local pages whose existence may be "
            "disclosed can add to the optional count.")
    c.arrow((178, 414), (178, 446))
    c.guard(28, 448, 300, 84, "Score permitted pages", "Keep matches up to the limit.")
    c.paper(392, 448, 300, 84, "Search words", "Used only for scoring here")
    c.arrow((390, 490), (330, 490), dashed=True)
    c.arrow((178, 534), (178, 566))
    c.guard(28, 568, 300, 88, "Charge for matches", "Over budget? Raise an error. "
            "Otherwise mark the run.")
    c.arrow((330, 612), (390, 612))
    c.paper(392, 568, 300, 88, "Successful read", "Text and citations for the returned pages")
    c.note(680, "A different query can change the matches without changing the withheld count.")
    return c


def _lifetime(value: timedelta | None) -> str:
    if value is None:
        return "No expiry"
    for unit, duration in (("day", timedelta(days=1)), ("hour", timedelta(hours=1))):
        count, rest = divmod(value, duration)
        if not rest:
            return f"{count} {unit}" + ("" if count == 1 else "s")
    return str(value)


def note_scopes() -> Chart:
    routes = {
        MemoryScope.TASK: ("Task", "Same run"),
        MemoryScope.USER_PREFERENCE: ("Preference", "Same user"),
        MemoryScope.CASE: ("Case", "Access to that case"),
        MemoryScope.ENTERPRISE: ("Enterprise", "Same tenant"),
    }
    if set(routes) != set(MemoryScope) or set(DEFAULT_TTL) != set(routes):
        raise ValueError("note chart: scopes differ: give each scope a route and lifetime")
    c = Chart(
        "Which note may outlive its run?",
        "A task note ends with its run or sooner. Preferences, case notes and curated entries "
        "can reach later runs on this platform instance. A restart loses the notes.",
    )
    c.guard(28, 68, 192, 88, "Local write", "run.remember")
    c.guard(252, 68, 216, 88, "Guarded write", "memory.keep must run.")
    c.person(500, 68, 192, 88, "Curator", "Private loader")
    for x, scope in zip((106, 275, 445, 614), routes, strict=True):
        title, reader = routes[scope]
        c.arrow((x, 158), (x, 212))
        c.store(x - 78, 214, 156, 110, title, f"{reader}\n{_lifetime(DEFAULT_TTL[scope])}")
        c.arrow((x, 326), (x, 388))
    c.guard(28, 390, 156, 100, "Run ends", "Drop its task notes here.")
    c.guard(197, 390, 495, 100, "Another run on this platform instance",
            "Check owner, expiry, subject and classes before returning a note.")
    c.arrow((445, 492), (445, 552), label="Restart", at=(491, 527))
    c.paper(197, 554, 495, 80, "No notes to recall",
            "Even a durable action record does not reload the note.")
    c.note(656, "Times are defaults. Task, preference and case notes can expire sooner.")
    return c


def model_attempts() -> Chart:
    c = Chart(
        "Who pays if the first model fails?",
        "A completion times out. Both budgets keep the full charge. An explicit "
        "NotSent would release the tokens. The stand-in needs fresh checks and a new reservation.",
    )
    j = Journey(c, (("store", "Run and UTC day"), ("guard", "Model gateway"),
                    ("model", "Model clients")), 66)
    j.do(1, "guard", "Check the first model", "Check clearance and limits. Mask the draft.",
         wide=1.55)
    j.send(1, 0, f"Reserve for the first call. Record {MODEL_CALLED}.")
    j.send(1, 2, "Send the masked request.")
    j.send(2, 1, "Timeout", dashed=True)
    j.send(1, 0, f"Keep the full charge. Record {MODEL_REFUSED}.")
    j.do(0, "paper", "If the client said NotSent", "Release tokens. The call still counts.",
         wide=1.32)
    j.do(1, "guard", "Check the stand-in", "Check terms, marks and remaining limits. Mask again.",
         wide=1.55)
    j.send(1, 0, f"Reserve again. Record {MODEL_CALLED}.")
    j.send(1, 2, "Ask the stand-in.")
    j.send(2, 1, "Reply with name and usage", dashed=True)
    j.send(1, 0, f"Name fits. Charge measured use. Record {MODEL_ANSWERED}.")
    c.note(j.end(), "Each attempt needs room in both budgets. The judge has no stand-in.")
    return c


CHARTS = (
    ("l4-data", data),
    ("one-rule", one_rule),
    ("typed-answers", typed_answers),
    ("suite-board", suite_board),
    ("search-access", search_access),
    ("note-scopes", note_scopes),
    ("model-attempts", model_attempts),
)
