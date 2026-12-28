"""Draw charts in ``docs/charts``. Run ``python docs/tools/charts.py [--check] [name ...]``.

Each function answers the one question in its title. Where a chart shows something the
code also defines, such as the guard's steps or the states of an action, it takes it
from the code and fails if a part is missing, so the picture cannot drift.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(Path(__file__).parent), str(ROOT)]

import charts_effects  # noqa: E402
import charts_guard  # noqa: E402
import charts_models  # noqa: E402
import charts_practice  # noqa: E402
import charts_records  # noqa: E402
import charts_runtime  # noqa: E402
from draw import MUTED, SMALL, Chart  # noqa: E402

from causeway.contracts.action import ExecutionReceipt, ResultClass  # noqa: E402
from causeway.contracts.risk import RiskTier  # noqa: E402
from causeway.contracts.store import TRANSITIONS, ActionStatus  # noqa: E402
from causeway.gateway.transaction_guard import COMMIT_STEPS, ENTRY_STEPS  # noqa: E402
from causeway.stores._rules import settled_receipt  # noqa: E402

CHARTS: dict[str, Callable[[], Chart]] = {}


def chart(name: str) -> Callable[[Callable[[], Chart]], Callable[[], Chart]]:
    """Register a chart under its file name."""

    def keep(draw: Callable[[], Chart]) -> Callable[[], Chart]:
        if name in CHARTS:
            raise ValueError(f"duplicate chart name {name!r}")
        CHARTS[name] = draw
        return draw

    return keep


@chart("legend")
def legend() -> Chart:
    c = Chart("How do I read these charts?",
              "Dashed arrows carry untrusted input. Amber marks input from a person, "
              "green a reply from a system of record and red a stop or refusal.", height=390)
    w, h = 214, 74
    xs = (28, 253, 478)
    c.person(xs[0], 66, w, h, "Person", "staff or reviewer")
    c.model(xs[1], 66, w, h, "Model or agent", "treat as untrusted")
    c.guard(xs[2], 66, w, h, "Code", "a check or operation")
    c.record(xs[0], 158, w, h, "System of record", "yours, outside us")
    c.store(xs[1], 158, w, h, "Store", "what Causeway keeps")
    c.refuse(xs[2], 158, w, h, "Stop or refusal", "read which step stopped")
    c.paper(xs[0], 250, w, 62, "Document", "receipt, rules, notice")
    c.arrow((262, 268), (330, 268), dashed=True)
    c.text(344, 273, "untrusted input", size=SMALL)
    c.arrow((262, 298), (330, 298))
    c.text(344, 303, "a step, a call or a transfer of data", size=SMALL)
    for x, kind, meaning in (
        (28, "person", "from a person"),
        (253, "record", "from a record"),
        (478, "refuse", "a stop or refusal"),
    ):
        c.arrow((x, 350), (x + 68, 350), kind=kind)
        c.text(x + 82, 355, meaning, size=SMALL)
    return c


def _in_order(steps: tuple[str, ...], *shown: str) -> None:
    """An overview can leave steps out, but cannot move one past another."""
    if tuple(step for step in steps if step in shown) != shown:
        raise ValueError(f"guard steps differ from the drawing: {shown}")


@chart("architecture")
def architecture() -> Chart:
    _in_order(ENTRY_STEPS, "verify_delegation", "normalise_arguments", "derive_intent",
              "gather_facts", "decide_without_model", "ask_guardrail_judge",
              "decide_with_signals", "require_approval")
    _in_order(COMMIT_STEPS, "reverify_authority", "recheck_approval", "recheck_world",
              "mint_credential", "commit_start", "run_handler", "check_result",
              "verify_effect", "record_outcome")
    c = Chart(
        "How does a request reach your system?",
        "An agent proposes. A suite and a board can turn model answers into advice. "
        "The guard checks authority, rules, records and required votes. It obtains a grant "
        "and records the start before calling the handler. The store links each action state "
        "change to an event in one chain. The outcome is a separate write. "
        "The guard answers the application, which returns a public reply to the agent.",
    )
    c.zone(20, 62, 680, 230, "Proposal", "model")
    c.model(36, 110, 176, 82, "Agent", "Asks for an action.\nGets a public reply.")
    c.guard(250, 110, 220, 158, "Application run",
            "Uses signed delegation.\nA workflow can guide the steps.\n"
            "The app can pass on board signals.",
            align="middle")
    c.arrow((214, 134), (248, 134), dashed=True)
    c.arrow((248, 170), (214, 170))
    c.text(596, 118, "Model answers", bold=True, anchor="middle")
    c.arrow((596, 132), (596, 182), dashed=True)
    c.guard(508, 184, 176, 84, "Suite and board", "Optional checks for advice", align="middle")
    c.arrow((506, 226), (472, 226), dashed=True)
    c.para(42, 222, 166, "Advice can tighten a decision. It cannot authorise a call.",
           size=SMALL, anchor="middle")
    c.zone(20, 318, 680, 524, "Execution", "guard")
    c.arrow((278, 270), (278, 356), label="request", at=(290, 311), anchor="start")
    c.arrow((442, 356), (442, 270), label="answer", at=(430, 311), anchor="end")
    c.record(36, 374, 176, 122, "Your records", "Supply current facts when policy requires them")
    c.guard(36, 556, 176, 80, "Broker", "Issues a narrow grant", align="middle")
    c.model(508, 358, 176, 78, "Judge", "Risk signals when needed")
    c.person(508, 454, 176, 84, "Reviewer", "Votes if required")
    c.guard(250, 358, 220, 164, "Transaction guard",
            "Check rights and typed inputs. Apply policy to facts, then consider signals."
            "\nRefuse, wait or proceed.", align="middle")
    c.arrow((278, 524), (278, 552))
    c.arrow((442, 552), (442, 524))
    c.guard(250, 554, 220, 104, "Guard at execution",
            "Recheck permission. Get a grant. Record the start.", align="middle")
    for y in (435, 596):
        c.arrow((214, y), (248, y))
    c.arrow((506, 397), (472, 397), dashed=True)
    c.arrow((472, 482), (506, 482))
    c.arrow((506, 510), (472, 510))
    c.arrow((472, 596), (506, 596))
    c.store(508, 556, 176, 170, "Shared store",
            "Each state change and its event are written together.\nOne linked chain of evidence.")
    c.arrow((272, 660), (272, 716))
    c.arrow((448, 716), (448, 660))
    c.text(288, 681, "intent and grant", size=SMALL)
    c.text(432, 705, "result to check", size=SMALL, anchor="end")
    c.guard(250, 718, 220, 100, "Your handler", "Calls the outside system", align="middle")
    c.record(36, 718, 176, 100, "Your system", "Makes its own change")
    c.arrow((248, 752), (214, 752))
    c.arrow((214, 784), (248, 784))
    c.para(512, 756, 168, "The guard checks and records the outcome separately.",
           size=SMALL, anchor="middle")
    c.note(864, "A start leaves the result open. Check your system before trying again.")
    return c


@chart("proposal-boundary")
def boundary() -> Chart:
    _in_order(ENTRY_STEPS, "verify_delegation", "normalise_arguments", "derive_intent",
              "precheck_policy", "require_approval")
    c = Chart(
        "What crosses from a proposal into execution?",
        "A model supplies a name and arguments. Application code narrows the signed "
        "delegation. The guard derives the intent and checks permission. Only a recorded "
        "start lets the handler receive the intent and grant.",
    )
    c.zone(28, 65, 228, 315, "Proposal", "model")
    c.model(38, 112, 208, 86, "Agent", "asks for a refund")
    c.para(47, 241, 190, "The agent can suggest an order and amount. "
           "It cannot supply an approval or a policy decision.")
    c.zone(354, 65, 338, 315, "Execution", "guard")
    c.guard(360, 110, 314, 90, "Check the call",
            "Check signed rights and derive the amount from the arguments.")
    c.arrow((248, 155), (358, 155), dashed=True)
    c.text(305, 133, "name +", anchor="middle", size=SMALL)
    c.text(305, 181, "arguments", anchor="middle", size=SMALL)
    c.guard(360, 236, 314, 114, "Guard",
            "Apply policy. Wait for required votes. Recheck facts. Get a grant. Record the start.")
    c.arrow((517, 202), (517, 234))
    c.arrow((517, 352), (517, 418), label="if started", at=(530, 402), anchor="start")
    c.guard(360, 420, 314, 80, "Handler", "receives the intent and grant")
    c.record(28, 420, 240, 80, "Payment system", "must check access")
    c.arrow((358, 460), (270, 460))
    c.note(526, "This boundary works only for calls the application routes through it.")
    return c


@chart("l0-idea")
def idea() -> Chart:
    _in_order(ENTRY_STEPS, "gather_facts", "decide_without_model", "ask_guardrail_judge",
              "decide_with_signals", "require_approval")
    c = Chart(
        "Who supplies each input?",
        "The agent proposes. Where needed, providers supply facts, a judge supplies signals "
        "and a reviewer votes. Code can refuse, wait or record a start with the outcome open.",
    )
    c.model(28, 74, 155, 86, "Agent", "proposal")
    c.record(197, 74, 155, 86, "Records", "required facts")
    c.model(366, 74, 155, 86, "Judge", "risk signals")
    c.person(535, 74, 157, 86, "Reviewer", "a vote")
    for x, caption in zip((28, 197, 366, 535), (
        "What to ask for", "If the call needs them",
        "When the guard asks", "Only if needed",
    ), strict=True):
        c.para(x, 188, 155, caption, size=SMALL, colour=MUTED, anchor="middle")
        c.arrow((x + 78, 222), (x + 78, 256), dashed=x in (28, 366))
    c.guard(28, 258, 664, 76, "The guard applies the rules",
            "A model cannot fill in a missing fact or grant permission.", align="middle")
    for x in (132, 360, 588):
        c.arrow((x, 336), (x, 378))
    c.refuse(28, 380, 208, 92, "Denied", "No start")
    c.paper(256, 380, 208, 92, "Waiting", "Review still open")
    c.paper(484, 380, 208, 92, "Started", "Outcome still open")
    c.note(496, "A vote can let the guard check again. The vote itself starts nothing.")
    return c


@chart("l1-context")
def context() -> Chart:
    c = Chart(
        "Where do identity and data cross a boundary?",
        "Sign-in supplies the principal. A run can use a guarded action, filtered reference "
        "search or a governed model call. Reviewers vote on packets. The deployment decides "
        "which processes can reach the records.",
    )
    c.person(28, 74, 200, 74, "Staff", "sign in")
    c.model(260, 74, 200, 74, "Agent", "suggests a call")
    c.person(492, 74, 200, 74, "Reviewer", "opens a packet")
    c.arrow((128, 150), (128, 214), label="identity", at=(140, 188), anchor="start")
    c.arrow((360, 150), (360, 214), dashed=True)
    c.arrow((592, 150), (592, 214), label="vote", at=(605, 188), anchor="start")
    c.guard(28, 216, 432, 86, "Application run",
            "Uses the purpose, subject and tools the app sets.", align="middle")
    c.guard(492, 216, 200, 86, "Review service", "checks the voter", align="middle")
    c.guard(28, 376, 200, 94, "Model gateway", "checks clearance and masks values")
    c.guard(260, 376, 200, 94, "Search", "filters before matching")
    c.guard(492, 376, 200, 94, "Guard", "checks calls and results")
    for x in (128, 360):
        c.arrow((x, 304), (x, 374))
    c.arrow((564, 374), (564, 304), label="ask for vote", at=(573, 329), anchor="start")
    c.arrow((664, 304), (664, 374), label="votes on file", at=(652, 359), anchor="end")
    c.arrow((430, 304), (430, 340), (530, 340), (530, 374))
    c.model(28, 520, 200, 84, "Provider", "receives input")
    c.paper(260, 520, 200, 84, "Reference pages", "untrusted text")
    c.record(492, 520, 200, 84, "Your systems", "via your handler")
    c.arrow((128, 472), (128, 518))
    c.arrow((360, 518), (360, 472), dashed=True)
    c.arrow((560, 472), (560, 518))
    c.arrow((624, 518), (624, 472))
    c.note(632, "The application chooses the route. Your deployment controls direct access.")
    return c


@chart("request-terms")
def terms() -> Chart:
    _in_order(ENTRY_STEPS, "normalise_arguments", "answer_repeat", "open_action")
    c = Chart(
        "How much of a request is on file?",
        "A run can contain several proposals. An early refusal can leave only an event. "
        "A stored action may wait or start. The receipt can come later or be missing.",
    )
    c.paper(28, 74, 192, 84, "Run", "identity and purpose")
    c.model(264, 74, 192, 84, "Agent", "proposal")
    c.guard(500, 74, 192, 84, "Guard", "initial checks")
    c.arrow((222, 116), (262, 116))
    c.arrow((458, 116), (498, 116), dashed=True)
    c.refuse(500, 226, 192, 100, "Early refusal", "an event can exist without an action")
    c.arrow((596, 160), (596, 224), kind="refuse")
    c.store(264, 226, 192, 100, "New action", "may wait or start")
    c.arrow((524, 160), (524, 192), (360, 192), (360, 224))
    c.paper(28, 226, 192, 100, "Possible receipt", "result and checks")
    c.arrow((262, 276), (222, 276))
    c.note(352, "A missing receipt cannot tell you whether the handler ran.")
    return c


@chart("control-points")
def controls() -> Chart:
    from causeway.contracts.risk import FLOOR, Touches
    from causeway.templates.general.app import build

    _in_order(COMMIT_STEPS, "recheck_approval", "commit_start", "run_handler",
              "check_result", "verify_effect", "record_outcome")
    app = build()
    refund = next(cap for cap in app.capabilities if Touches.MONEY in cap.touches)
    sample = next(case for case in app.samples if case.capability == refund.id)
    amount = sample.arguments["amount"]
    order = sample.arguments["order_id"]
    currency = refund.bindings.fixed_currency
    c = Chart(
        "Where can one refund go wrong?",
        "Follow a refund from writing the tool to checking the shop record. Each side path "
        "shows a different mistake. A failed check stops confirmation but cannot reverse "
        "the payment.",
    )
    stages = (
        ("Written", "The tool takes an amount. Policy reads that same argument.",
         "Two amounts", "There is no second amount to give policy."),
        ("Registered",
         f"The tool declares MONEY. The minimum tier is {FLOOR[Touches.MONEY].label}.",
         "Risk set too low", "Registration rejects a lower tier."),
        ("Started up", "In production mode the app needs proof for its build.",
         "Proof lists different files", "The service refuses to start."),
        ("Before the call", f"Ask for {amount} {currency} on {order}. Check the vote and "
         "the order again before recording the start.",
         "Return window closed", "If the recheck finds it closed, the handler never runs."),
        ("After the call", "The shop records the refund. The verifier looks up the key "
         "and compares order and amount.",
         "Wrong amount on file", f"The result is {ActionStatus.UNVERIFIED}. Withhold "
         "confirmation and investigate."),
    )
    for i, (stage, detail, mistake, response) in enumerate(stages):
        y = 66 + i * 142
        c.guard(28, y, 324, 110, stage, detail)
        if i:
            c.arrow((190, y - 30), (190, y - 2))
        last = i == len(stages) - 1
        c.arrow((354, y + 55), (404, y + 55), kind="paper" if last else "refuse")
        result = c.paper if last else c.refuse
        result(406, y, 286, 110, mistake, response)
    c.note(772, "Follow the left path down. Each turn to the right shows a separate "
           "mistake. A failed check cannot reverse a payment.")
    return c


@chart("where-to-run")
def where() -> Chart:
    c = Chart(
        "What does a separate process protect?",
        "The pipe carries tool calls. Separate file, key and network rights "
        "can limit what the agent reaches directly. Handlers remain trusted.",
    )
    c.zone(28, 68, 316, 286, "Shared rights", "guard")
    c.zone(376, 68, 316, 112, "Agent identity", "model")
    c.zone(376, 224, 316, 130, "Restricted service identity", "guard")
    for x in (46, 394):
        c.model(x, 106, 280, 58, "Agent code")
        c.guard(x, 211 if x == 46 else 268, 280, 60, "Guard and handlers", align="middle")
    c.store(46, 295, 250, 52, "Action records")
    c.arrow((90, 166), (90, 209), dashed=True, label="library call", at=(101, 191), anchor="start")
    c.arrow((90, 273), (90, 293))
    c.arrow((328, 135), (334, 135), (334, 321), (298, 321), dashed=True)
    c.text(319, 287, "can bypass the guard", size=SMALL, anchor="end")
    c.arrow((639, 166), (639, 266), dashed=True, label="tool request over a pipe",
            at=(622, 209), anchor="end")
    y = c.table(378, ("What is at risk?", "Shared rights", "Separate rights"), (
        ("Direct access by agent code", "Possible", "Limit at the host"),
        ("Misuse inside a handler", "Still possible", "Still possible"),
        ("Changes to old events", "Check an anchor", "Check an anchor"),
    ), widths=(254, 190, 220))
    c.note(y + 12, "An anchor covers a prefix of the event chain. It excludes working rows.")
    return c


_GROUPS = (
    ("Entry and assembly", "sdk adapters runtime registry profiles templates"),
    ("Decisions and calls", "contracts authority policy human gateway protect"),
    ("Knowledge and advice", "knowledge judgment verify"),
    ("History", "stores evidence"),
    ("Inspection and release", "cli lint conformance failures"),
)


@chart("component-map")
def components() -> Chart:
    packages = [name for _, names in _GROUPS for name in names.split()]
    found = {p.parent.name for p in (ROOT / "src/causeway").glob("*/__init__.py")}
    if set(packages) != found or len(packages) != len(found):
        raise ValueError(f"package groups differ from source: {packages} versus {sorted(found)}")
    c = Chart(
        "Where do build, execution and inspection meet?",
        "The application specification feeds both the platform and CLI checks. "
        "Runs call the guard. The guard writes to the shared store, which supplies "
        "evidence to inspectors. The table lists every direct package.",
    )
    c.paper(28, 74, 180, 74, "AppSpec", "declarations")
    c.guard(270, 74, 180, 74, "Platform.build", "builds the platform", align="middle")
    c.guard(512, 74, 180, 74, "Run", "requests work", align="middle")
    c.guard(28, 210, 180, 86, "CLI checks", "inspect and test", align="middle")
    c.store(270, 210, 180, 86, "Store", "state and events")
    c.guard(512, 210, 180, 86, "Guard", "starts actions", align="middle")
    c.arrow((210, 111), (268, 111))
    c.arrow((452, 111), (510, 111), label="begin", at=(481, 100))
    for x in (118, 602):
        c.arrow((x, 150), (x, 208))
    c.arrow((510, 253), (452, 253))
    c.arrow((268, 253), (210, 253))
    c.text(239, 243, "events", anchor="middle", size=SMALL)
    y = c.table(320, ("Responsibility", "Packages"), _GROUPS, widths=(208, 456))
    c.note(y + 10, "These are Python packages. Your deployment chooses where they run.")
    return c


def _settlements() -> frozenset[ActionStatus]:
    """Exercise both answers on a single call and at either position in a list."""
    sample = ExecutionReceipt(
        action_id="action", action_digest="digest", run_id="run", capability="lend",
        risk_tier=RiskTier.R2_REVERSIBLE_WRITE, result_class=ResultClass.UNVERIFIED,
        executed_at=datetime(2000, 1, 1, tzinfo=UTC), policy_version="version",
        decision_id="decision", evidence_ref="event",
    )
    moves = set()
    for receipt in (sample, replace(sample, items=2, items_done=0),
                    replace(sample, items=2, items_done=1)):
        for happened in (True, False):
            status, result = settled_receipt(receipt, happened)
            if happened and result.verified is not None:
                raise ValueError("settlement and verification differ")
            moves.add(status)
    return frozenset(moves)


def _check_columns(
    before: ActionStatus, lookup: tuple[ActionStatus, ...], person: tuple[ActionStatus, ...],
) -> None:
    # _check_landed accepts a conclusive absence only from UNKNOWN. A human
    # settlement is a separate route to NOT_EXECUTED from UNVERIFIED.
    s = ActionStatus
    allowed = TRANSITIONS[before]
    if before is s.UNVERIFIED:
        allowed = allowed - {s.NOT_EXECUTED}
    if set(lookup) != allowed or set(person) != _settlements():
        raise ValueError(f"lookup or settlement moves differ for {before}")


@chart("l4-states")
def states() -> Chart:
    s = ActionStatus
    c = Chart(
        "What can happen next to this action?",
        "A proposal can wait, start or be denied. Waiting can also lapse. After a start, "
        "delivery and verification can differ. A person can confirm the last item and "
        "leave a succeeded list with a pending check.",
    )

    def title(state: ActionStatus) -> str:
        return state.value.replace("_", " ").capitalize()

    c.guard(246, 76, 228, 64, title(s.PROPOSED), "request stored", align="middle")
    c.refuse(28, 192, 180, 82, title(s.DENIED), "closed before start")
    c.paper(246, 192, 228, 82, title(s.WAITING), "await votes or resume")
    c.refuse(512, 192, 160, 82, title(s.STALE), "wait closed after expiry or recheck")
    c.guard(246, 336, 228, 68, title(s.STARTED), "call may be in flight", align="middle")
    drawn: set[tuple[ActionStatus, ActionStatus]] = set()

    def move(before: ActionStatus, after: ActionStatus, *points: tuple[int, int]) -> None:
        drawn.add((before, after))
        c.arrow(*points, kind="refuse" if after in (s.DENIED, s.STALE, s.NOT_EXECUTED) else "")

    move(s.PROPOSED, s.DENIED, (244, 108), (118, 108), (118, 190))
    move(s.PROPOSED, s.WAITING, (360, 142), (360, 190))
    move(s.PROPOSED, s.STARTED, (476, 108), (692, 108), (692, 370), (476, 370))
    c.text(492, 96, "no review needed", size=SMALL)
    move(s.WAITING, s.DENIED, (244, 233), (210, 233))
    move(s.WAITING, s.STALE, (476, 233), (510, 233))
    move(s.WAITING, s.STARTED, (360, 276), (360, 334))
    c.text(374, 310, "votes and fresh checks", size=SMALL)
    ends = (
        (s.SUCCEEDED, "delivered or read"),
        (s.PART_DONE, "list stopped early"),
        (s.UNVERIFIED, "check failed or pending"),
        (s.UNKNOWN, "outcome in doubt"),
        (s.NOT_EXECUTED, "no effect"),
    )
    for index, (state, body) in enumerate(ends):
        x = 28 + index * 135
        shape = c.refuse if state is s.NOT_EXECUTED else c.paper
        shape(x, 482, 124, 100, title(state), body)
        distance = index - 2
        start = 360 + 43 * distance
        turn = 470 - 20 * abs(distance)
        move(s.STARTED, state, (start, 406), (start, turn), (x + 62, turn), (x + 62, 480))

    by_person = (s.UNVERIFIED, s.PART_DONE, s.SUCCEEDED, s.NOT_EXECUTED)
    rows = (
        (s.UNKNOWN, (s.SUCCEEDED, s.PART_DONE, s.UNVERIFIED, s.NOT_EXECUTED)),
        (s.UNVERIFIED, (s.SUCCEEDED, s.PART_DONE, s.UNVERIFIED)),
    )
    labels = []
    for before, lookup in rows:
        _check_columns(before, lookup, by_person)
        drawn.update((before, after) for after in (*lookup, *by_person))
        labels.append((title(before), *(
            ", ".join(title(after).lower() for after in moves).capitalize()
            for moves in (lookup, by_person)
        )))
    real = {(a, b) for a, after in TRANSITIONS.items() for b in after}
    if {state for pair in drawn for state in pair} != set(ActionStatus):
        raise ValueError("the action states and the drawing differ")
    if drawn != real:
        raise ValueError(f"the chart and TRANSITIONS differ: {drawn ^ real}")
    c.rule(602)
    y = c.table(608, ("From", "By lookup", "By human settlement"), labels,
                widths=(116, 274, 274))
    c.note(y + 12, "A person can confirm the last item and make a list succeed. "
           "Only a check can verify it. If a lookup is inconclusive, the state can stay unchanged.")
    return c


# Each writer lists (file stem, drawing function) pairs in one module.
# Register here so running the script and importing it use the same collection.
for module in (
    charts_effects, charts_guard, charts_models, charts_practice, charts_records, charts_runtime,
):
    for stem, factory in module.CHARTS:
        chart(stem)(factory)


def main(arguments: list[str]) -> int:
    """Draw everything, or with ``--check`` report files that are out of date."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("names", nargs="*", help="chart names without .svg (default: all)")
    options = parser.parse_args(arguments)
    unknown = set(options.names) - CHARTS.keys()
    if unknown:
        parser.error(f"unknown charts: {', '.join(sorted(unknown))}")
    folder, stale = ROOT / "docs" / "charts", []
    for name in options.names or CHARTS:
        draw = CHARTS[name]
        path, svg = folder / f"{name}.svg", draw().svg()
        if options.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != svg:
                stale.append(path.name)
        else:
            path.write_text(svg, encoding="utf-8")
    if stale:
        print("out of date, run python docs/tools/charts.py:", ", ".join(stale))
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
