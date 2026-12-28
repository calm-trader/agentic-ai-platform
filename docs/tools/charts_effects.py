"""Statements, reports, parties and lists."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from draw import Chart, Journey

from causeway.contracts.action import ActionIntent, named_ids
from causeway.contracts.risk import FLOOR, Touches
from causeway.contracts.store import TRANSITIONS, ActionStatus, Undo
from causeway.registry.capability import ArgumentBindings
from causeway.sdk.report import _WORDS, ReportLine, RunReport
from causeway.sdk.speech import When
from causeway.stores._sql import _ADDRESS_WINDOW
from causeway.templates.general.app import build as shop


def capability_design() -> Chart:
    c = Chart(
        "What must be bound before a refund handler can run?",
        "The permit, applicant and fee go to policy and the office. The supervisor sees "
        "an office preview. The office checks again when paying. Lookup uses the same key.",
    )
    bind = ArgumentBindings(
        resource="permit", subject="applicant", amount="amount", fixed_currency="USD"
    )
    c.paper(28, 68, 300, 76, "Clerk requests a refund", "Permit, applicant and fee")
    c.paper(392, 68, 300, 76, "Registered bindings",
            f"{bind.resource} as resource, {bind.subject} as subject, "
            f"{bind.amount} in {bind.fixed_currency}")
    c.arrow((178, 144), (178, 182), dashed=True)
    c.arrow((542, 144), (542, 182))
    c.guard(28, 184, 664, 72,
            f"Bind the request for {Touches.MONEY.name} at {FLOOR[Touches.MONEY].label} or higher",
            "Check the run subject, amount cap and policy. Ask about this permit and applicant.")
    c.arrow((542, 256), (542, 292))
    c.record(392, 294, 300, 100, "Permit office", "Right owner? Withdrawn? Full fee still owed?")
    c.arrow((392, 344), (330, 344))
    c.guard(28, 294, 300, 100, "Prepare the packet",
            "Check totals. Show the preview and request.")
    c.arrow((178, 394), (178, 428))
    c.person(28, 430, 300, 70, "Supervisor", "Opens the packet and votes")
    c.arrow((178, 500), (178, 542), label="Approved", at=(198, 526), anchor="start")
    c.guard(28, 544, 300, 94, "Before the call",
            "Recheck votes, preview and facts. Get a grant. Commit the start within limits.")
    c.arrow((328, 591), (390, 591))
    c.record(392, 544, 300, 94, "Office pays the applicant",
             "Check again and pay by key. Return a reference.")
    c.arrow((542, 638), (542, 674))
    c.arrow((436, 638), (436, 656), (178, 656), (178, 674))
    c.guard(392, 676, 300, 88, "Verify the payment",
            "Match the key, permit, applicant, fee and reference.")
    c.paper(28, 676, 300, 88, "Lost reply?", "Look up the key. Verify a payment only if found.")
    c.arrow((328, 720), (390, 720))
    c.note(786, "A matching applicant on the request alone cannot prove who owns the permit.")
    return c


def statement_source() -> Chart:
    c = Chart(
        "Who supplies words and values for a reply?",
        "The app registers fixed words or a template. Only the cited action supplies slots. "
        "A quotation uses the reviewed page. Only a configured sender sends a message.",
    )
    words = next(item for item in shop().statements if item.id == "refunded")
    c.paper(28, 68, 314, 90, "Team writes a statement", words.text)
    c.paper(378, 68, 314, 90, "Editor reviews a public page", "Keep the exact citation.")
    c.arrow((185, 158), (185, 192))
    c.guard(28, 194, 314, 86, "Compile at startup",
            "Check slot names and permitted sources. Fixed words have no slots.")
    c.arrow((535, 158), (535, 192))
    c.guard(378, 194, 314, 86, "Register the quotation",
            "The allow rule identifies the domain for say.quote.")
    c.arrow((185, 280), (185, 328), label="run.say", at=(202, 310), anchor="start")
    c.arrow((535, 280), (535, 328), label="run.quote", at=(552, 310), anchor="start")
    c.guard(28, 330, 314, 106, "For this refund",
            f"Require {words.when.name} on {words.about}. Read the amount and currency "
            "from the recorded request.")
    c.guard(378, 330, 314, 106, "For this citation",
            "Check tenant, purpose and review date. Use the whole eligible page.")
    for x in (185, 535):
        c.arrow((x, 436), (x, 474))
    c.guard(28, 476, 664, 82, "Check the words and the channel",
            "Apply policy and any review. Resolve again before the grant. "
            "Require text access. Commit the start.")
    c.arrow((185, 558), (185, 606), label="Reply only", at=(202, 588), anchor="start")
    c.arrow((498, 558), (498, 606), label="Statement with a sender", at=(515, 588), anchor="start")
    c.paper(28, 608, 314, 94, "Return the reply",
            "Give the app the text and a separate view for the agent.")
    c.record(378, 608, 314, 94, "External sender",
             "Send the preview. Return a reference so the app can also get the reply.")
    c.note(724, "The store checks withdrawals, retries and undo actions at start.")
    return c


def record_report() -> Chart:
    c = Chart(
        "Where does each line of a report come from?",
        "A run's events supply order, early refusals and progress. Stored actions and receipts "
        "give outcomes. Later actions can add a retry or undo to the historical account.",
    )
    if set(_WORDS) != set(When):
        raise ValueError("every outcome needs report wording")
    for x, title, body in (
        (28, "Events in this run", "Order, early denials and item checks"),
        (257, "Actions in this run", "Saved summary, status and receipt"),
        (486, "Later actions", "Related requests in the same tenant"),
    ):
        c.store(x, 70, 206, 102, title, body)
        c.arrow((x + 103, 172), (x + 103, 208))
    c.guard(28, 210, 206, 112, "Find missing rows",
            "Keep an early refusal even without an action.")
    c.guard(257, 210, 206, 112, "Read the result",
            "Check verification. Use receipt counts first.")
    c.guard(486, 210, 206, 112, "Check history",
            "Look for another attempt or an undo.")
    for x in (131, 360, 589):
        c.arrow((x, 322), (x, 360))
    c.guard(28, 362, 664, 76, "Build the lines in event order",
            "Use fixed words for each outcome. Keep later changes beside the original result.")
    at = datetime(2026, 1, 1, tzinfo=UTC)
    lines = (
        ReportLine("a", "unknown", "Refused", When.NOT_DONE, at),
        ReportLine("b", "pay", "Pay", When.UNKNOWN, at, settled_by_person=True),
        ReportLine("c", "lend", "Lend", When.DONE, at, undo=Undo.ALL),
    )
    report = RunReport("example", lines, all_done=False)
    titles = ("Early refusal", "Delivery confirmed", "Full return")
    rows = zip(titles, lines, report.text().splitlines(), strict=True)
    for index, (title, line, text) in enumerate(rows):
        x = 28 + 229 * index
        c.arrow((x + 103, 438), (x + 103, 476))
        c.paper(x, 478, 206, 116, title, text.removesuffix(f" ({line.action_id})"))
    c.note(618, "A line can change when you read the same run again.")
    return c


def party_match() -> Chart:
    from causeway.contracts.identity import party_key

    change = ActionIntent(
        action_id="move", run_id="earlier", tenant="desk", capability="change_address",
        capability_version="1", principal_id="first", purpose="service", salt="sample",
        subject="M-2002", arguments={"suppliers": ("S-7000", "S-7001"), "supplier": "S-7002"},
        party_arguments=frozenset({"suppliers", "supplier"}),
    )
    payment = ActionIntent(
        action_id="pay", run_id="later", tenant="desk", capability="refund_deposit",
        capability_version="1", principal_id="second", purpose="service", salt="sample",
        subject="M-1001", arguments={"supplier": "s-07001"},
    )
    indexed = {party_key(value) for value in named_ids(change, change=True)}
    compared = {party_key(value) for value in named_ids(payment)}
    matches = indexed & compared
    if matches != {party_key(change.arguments["suppliers"][1])}:
        raise ValueError("only the second supplier should match")
    c = Chart(
        "Why does this refund need a different reviewer?",
        "The member ids differ. A supplier on an address change matches the supplier on "
        "the refund. A reviewer who approved the change cannot approve the refund.",
    )
    c.paper(28, 68, 312, 92, "Address change", f"Member {change.subject}. "
            f"Supplier list includes {change.arguments['suppliers'][1]}.")
    c.paper(380, 68, 312, 92, "Later refund", f"Member {payment.subject}. "
            f"Supplier is {payment.arguments['supplier']}.")
    c.arrow((184, 160), (184, 204))
    c.arrow((536, 160), (536, 204))
    c.store(28, 206, 312, 98, "Index at the start",
            "The list has names_party=True. Save each supplier for comparison.")
    c.guard(380, 206, 312, 98, "Check the refund",
            "The supplier field omits names_party. Its value still counts here.")
    for x in (184, 536):
        c.arrow((x, 304), (x, 348))
    c.guard(28, 350, 664, 86, f"Both name {next(iter(matches))}",
            "Same tenant and inside the warning window. Put the change in the review packet.")
    c.arrow((184, 436), (184, 480))
    c.arrow((536, 436), (536, 480))
    c.refuse(28, 482, 312, 94, "Vote refused",
             "This reviewer approved the address change.")
    c.person(380, 482, 312, 94, "Independent reviewer",
             "Check the account and vote. The store checks again at start.")
    c.note(602, "A different supplier can avoid this warning. Other approval rules still apply.")
    return c


def address_window() -> Chart:
    hours = _ADDRESS_WINDOW.total_seconds() / 3600
    c = Chart(
        "When does a payment need a fresh decision?",
        f"Within {hours:g} hours a matching change or possible restoration needs an independent "
        "reviewer. A later item start makes an earlier packet stale. The store checks at start.",
    )
    flow = Journey(c, (("person", "Reviewer"), ("guard", "Payment guard"),
                       ("store", "Action store"), ("guard", "List guard")), 68)
    flow.send(3, 2, "Start a list that could restore an address")
    flow.time(f"Under {hours:g} hours")
    flow.send(1, 2, "Find matching parties")
    flow.send(2, 1, "Return the warning and latest item start")
    flow.send(1, 0, "Show the warning. Exclude the requester and approvers of the change.")
    flow.send(0, 1, "Independent reviewer approves this packet")
    flow.time("Before payment")
    flow.send(3, 2, "Start another item. Restart the warning clock.")
    flow.send(1, 2, "Try to start the payment")
    flow.send(2, 1, "The packet missed a start. Refuse this start.")
    flow.do(1, "refuse", "Payment blocked", "Seek a new approval.", wide=1.4)
    c.note(flow.end(), f"At exactly {hours:g} hours this start drops out. Other checks remain.")
    return c


def list_stop() -> Chart:
    c = Chart(
        "What is known about the first unfinished item?",
        "After a verified loan, a stop before the next call leaves a partial list. A lost "
        "reply needs lookup. A failed or missing check leaves the loan unverified.",
    )
    state = ActionStatus
    exits = (
        (state.PART_DONE, "Stopped before call", "This item was never sent."),
        (state.UNKNOWN, "Reply lost", "This item may have landed."),
        (state.UNVERIFIED, "Reply received", "The check failed or did not answer."),
    )
    other = {state.NOT_EXECUTED, state.SUCCEEDED}
    if {s for s, _, _ in exits} | other != TRANSITIONS[state.STARTED]:
        raise ValueError("check the exits from a started list")
    c.store(140, 70, 440, 88, "First loan verified", "Its item event is on file. One loan passed.")
    c.arrow((360, 158), (360, 194))
    c.guard(28, 196, 664, 76, "Next item in the original order",
            "Check switches and a fresh grant. Record the item start. Then call and verify.")
    for x, (status, title, body) in zip((28, 257, 486), exits, strict=True):
        c.arrow((x + 103, 272), (x + 103, 312))
        c.paper(x, 314, 206, 130, title, body, mono=status.value)
        c.arrow((x + 103, 444), (x + 103, 486))
    c.guard(28, 488, 206, 112, "Keep the count",
            "A new request can cover the unsent items.")
    c.guard(257, 488, 206, 112, "Look up this key",
            "Check the recovered reply. Leave doubt open.")
    c.guard(486, 488, 206, 112, "Check the verdict",
            "Retry a missing check. A recorded no stands.")
    c.note(624, "A person can confirm delivery. Only verification adds to the count. "
           "Recovery sends no further items.")
    return c


CHARTS: tuple[tuple[str, Callable[[], Chart]], ...] = (
    ("capability-design", capability_design),
    ("statement-source", statement_source),
    ("record-report", record_report),
    ("party-match", party_match),
    ("address-window", address_window),
    ("list-stop", list_stop),
)
