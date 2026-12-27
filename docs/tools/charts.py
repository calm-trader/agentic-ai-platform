"""Draws every chart in ``docs/charts``. Run ``python docs/tools/charts.py``.

Each function answers the one question in its title. Where a chart shows something the
code also defines, such as the guard's steps or the states of an action, it takes it
from the code and fails if a part is missing, so the picture cannot drift.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(Path(__file__).parent)]

from draw import BODY, INK, MUTED, SMALL, Chart, Journey, wrap  # noqa: E402

from causeway.contracts.store import TRANSITIONS, ActionStatus  # noqa: E402
from causeway.gateway.transaction_guard import COMMIT_STEPS, ENTRY_STEPS  # noqa: E402

RED = "#b3261e"
Group = tuple[tuple[str, ...], str, str, str]
CHARTS: dict[str, Callable[[], Chart]] = {}


def chart(name: str) -> Callable[[Callable[[], Chart]], Callable[[], Chart]]:
    """Register a chart under its file name."""

    def keep(draw: Callable[[], Chart]) -> Callable[[], Chart]:
        CHARTS[name] = draw
        return draw

    return keep


@chart("legend")
def legend() -> Chart:
    c = Chart("How do I read these charts?", "Each shape and colour has one meaning.", height=338)
    w, h = 214, 74
    xs = (28, 253, 478)
    c.person(xs[0], 66, w, h, "Person", "signed in, has a role")
    c.model(xs[1], 66, w, h, "Model or agent", "never trusted")
    c.guard(xs[2], 66, w, h, "Guard step", "code that decides")
    c.record(xs[0], 158, w, h, "System of record", "yours, outside us")
    c.store(xs[1], 158, w, h, "Store", "what Causeway keeps")
    c.refuse(xs[2], 158, w, h, "Refusal", "nothing happened")
    c.paper(xs[0], 250, w, 62, "Document", "receipt, rules, notice")
    c.arrow((262, 268), (330, 268), dashed=True)
    c.text(344, 273, "may be wrong or hostile", size=SMALL)
    c.arrow((262, 298), (330, 298))
    c.text(344, 303, "checked, or from a source you trust", size=SMALL)
    return c


@chart("l0-idea")
def idea() -> Chart:
    c = Chart(
        "Who decides whether an AI agent may act?",
        "Four inputs reach the guard: a proposal from a model, a doubt from a second model, a "
        "fact from a system of record and an approval from another person. Rules run by code "
        "decide. The action runs once, waits for a person, or is refused.",
    )
    w, xs = 156, (28, 197, 366, 535)
    names = ("1  Proposal", "2  Signal", "3  Fact", "4  Approval")
    for x, name in zip(xs, names, strict=True):
        c.text(x + w / 2, 84, name, bold=True, anchor="middle")
    c.model(xs[0], 98, w, 92, "The agent", "asks for one named action")
    c.model(xs[1], 98, w, 92, "A second model", "looks for trickery")
    c.record(xs[2], 98, w, 92, "Your records", "consent, limits, case status")
    c.person(xs[3], 98, w, 92, "A person", "not the one who asked")
    says = (
        "Trusted for nothing",
        "Can only make the answer stricter",
        "Dated, and can be looked up",
        "Good for this exact action, once",
    )
    for x, text in zip(xs, says, strict=True):
        c.para(x, 214, w, text, size=SMALL, colour=MUTED, anchor="middle")
    for index, x in enumerate(xs):
        c.arrow((x + w / 2, 246), (x + w / 2, 290), dashed=index < 2)
    c.guard(28, 292, 664, 92, "The guard decides",
            "Rules written by people and run by code. No match means no.", align="middle")
    outs = (28, 256, 484)
    for x in outs:
        c.arrow((x + 104, 386), (x + 104, 428))
    c.paper(outs[0], 430, 208, 94, "Allowed", "Runs once.\nLeaves a receipt.")
    c.person(outs[1], 430, 208, 94, "Waiting", "A person reads the real thing first.")
    c.refuse(outs[2], 430, 208, 94, "Refused", "Nothing happened.\nThe reason is on record.")
    c.note(556, "The agent can ask for anything. It cannot supply a fact, an approval or a yes.")
    return c


@chart("l1-context")
def context() -> Chart:
    c = Chart(
        "Who talks to whom, and where does trust change?",
        "A member of staff starts a run. The agent, untrusted, proposes. The guard, in its own "
        "trusted zone with the store and the model gateway, asks systems of record for facts, asks "
        "a reviewer, calls the model provider with masked data, and acts. An auditor reads the "
        "evidence.",
    )
    c.person(28, 76, 250, 70, "Member of staff", "signs in, starts the run")
    c.arrow((153, 148), (153, 244), label="what for, and\nabout whom", at=(166, 172),
            anchor="start")
    c.zone(28, 208, 400, 142, "", "model")
    c.text(414, 232, "Not trusted: may be tricked", size=SMALL, bold=True, colour="#6d43c4",
           anchor="end")
    c.model(48, 246, 210, 84, "Agent", "plans, reads, drafts")
    c.text(276, 284, "No keys, no secrets,", size=SMALL, colour=MUTED)
    c.text(276, 304, "no direct access", size=SMALL, colour=MUTED)
    c.arrow((153, 332), (153, 446), dashed=True, label="an action by name,\nwith arguments",
            at=(166, 372), anchor="start")
    c.model(478, 246, 214, 84, "Model provider", "a company outside yours")
    c.zone(28, 408, 664, 268, "", "guard")
    c.text(180, 432, "Trusted. Give it its own identity", size=SMALL, bold=True,
           colour="#1d5fa8")
    c.guard(84, 448, 278, 92, "Transaction guard", "the only way to act or to read protected data")
    c.guard(438, 448, 234, 92, "Model gateway", "every model call goes through here")
    c.arrow((640, 446), (640, 332), label="masked text", at=(630, 384), anchor="end")
    c.arrow((364, 480), (436, 480))
    c.store(84, 574, 278, 84, "Store", "actions, votes, limits, evidence")
    c.arrow((223, 542), (223, 572))
    c.guard(438, 574, 234, 84, "Approval desk", "shows the real action")
    c.arrow((364, 510), (400, 510), (400, 612), (436, 612))
    c.person(438, 752, 254, 76, "Reviewer", "has the authority to approve")
    c.arrow((555, 750), (555, 660), label="yes or no", at=(565, 716), anchor="start")
    c.record(28, 752, 176, 76, "Your systems", "charts, money, cases")
    c.arrow((82, 480), (46, 480), (46, 750))
    c.arrow((66, 750), (66, 510), (82, 510))
    c.text(80, 704, "the guard acts, once,", size=SMALL, colour=MUTED)
    c.text(80, 723, "and facts come back", size=SMALL, colour=MUTED)
    c.person(224, 752, 194, 76, "Auditor", "checks the evidence")
    c.arrow((321, 750), (321, 660))
    c.note(856, "Three borders matter: to the agent, to the model provider, and to your own "
                "systems. The guard stands at all three.")
    return c


@chart("l2-parts")
def parts() -> Chart:
    c = Chart(
        "What is inside, and who writes each part?",
        "Your team writes capabilities, rules, fact providers and workflows. The industry profile "
        "is data. Causeway supplies the guard and what it uses. You connect a store, a signer, a "
        "credential broker, a judge model and your sign-in.",
    )
    c.zone(28, 62, 664, 200, "Your team writes: one AppSpec", "person")
    c.paper(46, 100, 200, 66, "Capabilities", "what can be asked")
    c.paper(260, 100, 200, 66, "Domain rules", "who may, and when")
    c.paper(474, 100, 200, 66, "Workflow", "the order of steps")
    c.paper(46, 180, 200, 66, "Fact providers", "questions to records")
    c.paper(260, 180, 200, 66, "Samples", "one good call each")
    c.paper(474, 180, 200, 66, "Use case", "owner, impact, review")
    c.zone(28, 280, 664, 126, "The industry profile: data, not code", "record")
    c.paper(46, 318, 150, 70, "Labels", "kinds of data")
    c.paper(206, 318, 150, 70, "Purposes", "a closed list")
    c.paper(366, 318, 150, 70, "Guardrails", "refuse, demand")
    c.paper(526, 318, 148, 70, "Controls", "laws, checks")
    c.arrow((360, 408), (360, 440))
    c.zone(28, 442, 664, 246, "Causeway runs", "guard")
    c.guard(46, 480, 628, 56, "Transaction guard", "runs every step in order; nothing else can act",
            align="middle")
    boxes = (
        ("Policy engine", "pure: only decides"),
        ("Data protection", "labels and tokens"),
        ("Approvals", "packets and votes"),
        ("Model gateway", "who may see what"),
        ("Runs", "budgets, pauses"),
        ("Evidence", "chain and anchors"),
    )
    for index, (title, body) in enumerate(boxes):
        c.guard(46 + (index % 3) * 214, 548 + (index // 3) * 66, 200, 58, title, body)
    c.arrow((360, 690), (360, 722))
    c.zone(28, 724, 664, 118, "You connect", "store")
    names = ("Store", "Signer", "Credentials", "Judge model", "Sign-in")
    for index, name in enumerate(names):
        c.store(44 + index * 128, 760, 120, 64, name)
    c.note(862, "The three industries differ in the green part. The blue part is the same code.")
    return c


ENTRY_GROUPS: tuple[Group, ...] = (
    (
        ENTRY_STEPS[0:3],
        "Who is asking, and for what?",
        "The envelope is signed, live, and names this one capability.",
        "Forged, expired or switched off",
    ),
    (
        ENTRY_STEPS[3:8],
        "What exactly would happen?",
        "Tokens become real values. Amount, person and recipient are read from the arguments.",
        "Unknown token, or another patient",
    ),
    (
        ENTRY_STEPS[8:9],
        "May this data go there?",
        "Labels are compared with what the action accepts.",
        "Protected data leaving",
    ),
    (
        ENTRY_STEPS[9:12],
        "Has it been asked before?",
        "This person's key never acts twice. The proposal is stored.",
        "Key used for something else",
    ),
    (
        ENTRY_STEPS[12:15],
        "Do the rules and the records agree?",
        "Prohibitions first. Then facts are fetched and the rules run.",
        "No rule, or no consent on file",
    ),
    (
        ENTRY_STEPS[15:17],
        "Does a second model see trickery?",
        "Asked only now. It can tighten the answer, never loosen it.",
        "Hidden instructions, or no answer",
    ),
    (
        ENTRY_STEPS[17:19],
        "Does a person have to agree?",
        "Other conditions are met first. Then it waits.",
        "A condition that is not met",
    ),
)
COMMIT_GROUPS: tuple[Group, ...] = (
    (
        COMMIT_STEPS[0:4],
        "Is it all still true?",
        "Votes, facts, rules and switches are read again. The judge is not asked again.",
        "Consent withdrawn meanwhile",
    ),
    (
        COMMIT_STEPS[4:7],
        "Start, in one transaction",
        "The approval is spent, the limit is taken, and the start is written down.",
        "Limit used up, or already spent",
    ),
    (
        COMMIT_STEPS[7:10],
        "Do it, then check that it landed",
        "Your handler runs once with a short-lived credential.",
        "",
    ),
    (
        COMMIT_STEPS[10:12],
        "Give back little, record all",
        "Only declared fields, with protected values masked.",
        "",
    ),
)


@chart("l3-one-action")
def one_action() -> Chart:
    if tuple(step for group in ENTRY_GROUPS for step in group[0]) != ENTRY_STEPS:
        raise ValueError("the chart does not show every entry step in order")
    if tuple(step for group in COMMIT_GROUPS for step in group[0]) != COMMIT_STEPS:
        raise ValueError("the chart does not show every commit step in order")
    c = Chart(
        "What happens to one action, from proposal to receipt?",
        "Eleven questions in order. Seven lead from the proposal to permission. Then a person may "
        "take hours. Four more lead from permission to a recorded effect. Each lists the guard's "
        "step names and what stops there.",
    )
    c.text(28, 76, "Small grey names are the steps in the code.", size=SMALL, colour=MUTED)
    x, w = 28, 424
    middle = x + w / 2
    c.model(middle - 120, 92, 240, 46, "Agent proposes")
    number = 0

    def block(group: Group, y: float) -> float:
        nonlocal number
        steps, title, body, stop = group
        number += 1
        rows = [""]
        for step in steps:
            longer = f"{rows[-1]}  {step}".strip()
            if len(longer) > 47:
                rows.append(step)
            else:
                rows[-1] = longer
        h = 21 + 20 * len(wrap(body, w - 36, SMALL)) + 17 * len(rows) + 16
        c.arrow((middle, y), (middle, y + 20), dashed=number == 1)
        c.guard(x, y + 22, w, h, f"{number}. {title}", body, mono="\n".join(rows))
        if stop:
            at = y + 22 + h / 2
            c.arrow((x + w + 2, at), (x + w + 38, at), kind="refuse")
            c.refuse(x + w + 40, at - 28, 200, 56, "", stop)
        return y + 22 + h + 2

    y = 140.0
    for group in ENTRY_GROUPS:
        y = block(group, y)
    c.arrow((middle, y), (middle, y + 22))
    c.person(x, y + 24, w, 74, "A reviewer, if the rules ask for one",
             "Gets the real values. Can take hours. Silence means no.")
    y += 100
    for group in COMMIT_GROUPS[:2]:
        y = block(group, y)
    c.text(middle + 16, y + 20, "from here on it may have happened", size=SMALL, colour=RED,
           bold=True)
    c.arrow((middle, y), (middle, y + 34))
    y += 14
    for group in COMMIT_GROUPS[2:]:
        y = block(group, y)
    c.arrow((132, y), (132, y + 28))
    c.arrow((360, y), (360, y + 28))
    c.arrow((430, y), (430, y + 14), (588, y + 14), (588, y + 28))
    c.paper(28, y + 30, 208, 104, "Receipt",
            "The handler said yes. If there is a check, it agreed.")
    c.guard(256, y + 30, 208, 104, "Unverified", "The handler said yes. The check did not agree.")
    c.guard(484, y + 30, 208, 104, "Unknown", "It broke off. It may have happened.")
    c.note(y + 156, "Every red stop means that nothing happened outside. Unverified and unknown "
                    "are recorded as doubt, and not tried again.")
    return c


@chart("l4-states")
def states() -> Chart:
    s = ActionStatus
    drawn: set[tuple[ActionStatus, ActionStatus]] = set()
    c = Chart(
        "What states can an action be in?",
        "Proposed leads to waiting, started or denied. Waiting leads to started, denied or stale. "
        "Started leads to succeeded, part done, unverified, unknown or not executed. Unverified "
        "and unknown can be settled by a lookup or a person.",
    )
    c.guard(254, 74, 212, 62, "Proposed", "stored, not decided")
    c.refuse(28, 190, 184, 76, "Denied", "a rule, a fact or a person said no")
    c.person(254, 190, 212, 76, "Waiting", "for a person")
    c.refuse(508, 190, 170, 76, "Stale", "approved, then the world changed")
    c.guard(254, 336, 212, 70, "Started", "written before the effect")
    c.paper(28, 494, 122, 104, "Succeeded", "yes, and any check agreed")
    c.paper(164, 494, 122, 104, "Part done", "a list that was stopped")
    c.guard(300, 494, 122, 104, "Unverified", "said yes, check did not agree")
    c.guard(436, 494, 122, 104, "Unknown", "broke off part way")
    c.refuse(572, 494, 122, 104, "Not executed", "certain: nothing landed")

    drawn |= {(s.PROPOSED, s.WAITING), (s.PROPOSED, s.DENIED), (s.PROPOSED, s.STARTED)}
    c.arrow((360, 138), (360, 188), label="needs a person", at=(372, 168), anchor="start")
    c.arrow((252, 105), (120, 105), (120, 188), kind="refuse")
    c.arrow((468, 100), (698, 100), (698, 371), (468, 371), label="no person needed",
            at=(500, 92), anchor="start")
    drawn |= {(s.WAITING, s.DENIED), (s.WAITING, s.STALE), (s.WAITING, s.STARTED)}
    c.arrow((252, 228), (214, 228), kind="refuse")
    c.arrow((468, 228), (506, 228), kind="refuse")
    c.arrow((360, 268), (360, 334), label="approved, and\nchecked again", at=(372, 298),
            anchor="start")
    drawn |= {(s.STARTED, s.SUCCEEDED), (s.STARTED, s.UNVERIFIED), (s.STARTED, s.UNKNOWN)}
    # By hand, or this part would agree with any code.
    drawn |= {(s.STARTED, s.NOT_EXECUTED), (s.STARTED, s.PART_DONE)}
    c.arrow((276, 408), (276, 440), (89, 440), (89, 492))
    c.arrow((310, 408), (310, 466), (225, 466), (225, 492))
    c.arrow((361, 408), (361, 492))
    c.arrow((410, 408), (410, 466), (497, 466), (497, 492))
    c.arrow((444, 408), (444, 440), (633, 440), (633, 492), kind="refuse")
    c.rule(624)
    for x, heading in ((28, "From"), (168, "By reconcile"), (458, "By a person")):
        c.text(x, 652, heading, bold=True)
    # Write the table independently so a missing move fails the check.
    by_person = (s.UNVERIFIED, s.PART_DONE, s.NOT_EXECUTED)
    rows = (
        (s.UNKNOWN, (s.SUCCEEDED, s.PART_DONE, s.UNVERIFIED, s.NOT_EXECUTED)),
        (s.UNVERIFIED, (s.SUCCEEDED, s.PART_DONE, s.UNVERIFIED)),
    )
    for y, (before, lookup) in zip((692, 760), rows, strict=True):
        c.rule(y - 25)
        c.text(28, y, before.value.capitalize())
        for x, width, moves in ((168, 270, lookup), (458, 234, by_person)):
            drawn.update((before, after) for after in moves)
            labels = ", ".join(after.value.replace("_", " ") for after in moves)
            for i, line in enumerate(wrap(labels.capitalize(), width, BODY)):
                c.text(x, y + 21 * i, line)
    real = {(a, b) for a, after in TRANSITIONS.items() for b in after}
    if drawn != real:
        raise ValueError(f"the chart and TRANSITIONS differ: {drawn ^ real}")
    c.note(812, "Only a missed check can be tried again. A person can confirm that it landed "
                "but cannot verify it. Part done applies to lists.")
    return c


@chart("l4-decision")
def decision() -> Chart:
    rows = (
        ("L0", "paper", "Signed envelope", "Right person, purpose, time and tenant?",
         "Prohibited actions end here, whoever asks."),
        ("L1", "paper", "Rules", "Does a rule allow it, and none deny it?",
         "Deny beats allow. No rule at all means no."),
        ("L2", "model", "Arguments", "Amount, recipient and record in bounds?",
         "A bound on a value nobody stated is a no."),
        ("L1", "record", "Facts", "Do the records say yes, today?",
         "Missing, stale, or about someone else is a no."),
        ("L2", "model", "Signals", "Any sign of trickery or a leak?",
         "No answer from the model is also a no."),
    )
    c = Chart(
        "How do the inputs become one answer?",
        "Five checks in order, each fed by one input: the envelope, the rules, the arguments, "
        "facts and signals. Any no refuses. At the end the answer is allow or a person decides.",
    )
    c.text(28, 84, "Input", size=SMALL, bold=True, colour=MUTED)
    c.text(214, 84, "Check, in the order it runs", size=SMALL, bold=True, colour=MUTED)
    c.text(576, 84, "Tier", size=SMALL, bold=True, colour=MUTED)
    y = 98
    for index, (tier, kind, source, question, body) in enumerate(rows):
        getattr(c, kind)(28, y, 156, 74, source)
        c.arrow((186, y + 37), (212, y + 37), dashed=kind == "model")
        c.guard(214, y, 344, 74, question, body)
        c.arrow((560, y + 37), (610, y + 37), kind="refuse")
        c.refuse(612, y + 9, 80, 56, "No")
        c.text(584, y + 26, tier, size=SMALL, bold=True, colour=MUTED, anchor="middle")
        if index:
            c.arrow((386, y - 24), (386, y - 2))
        y += 100
    c.arrow((290, y - 24), (290, y + 8))
    c.arrow((500, y - 24), (500, y + 8))
    c.paper(174, y + 10, 220, 72, "Allow", "with conditions to meet")
    c.person(414, y + 10, 230, 72, "A person", "high tier, or doubt")
    c.text(656, y + 52, "L3", size=SMALL, bold=True, colour=MUTED)
    c.note(y + 106, "A model cannot add a yes. What comes from one can fail a check, or send the "
                    "action to a person.")
    return c


@chart("l4-data")
def data() -> Chart:
    c = Chart(
        "How can an agent use a number it never sees?",
        "A record value is replaced by a token before the model sees it. The model writes the "
        "token. The guard puts the value back, checks labels, and passes it to the handler and the "
        "reviewer. Open evidence holds neither.",
    )
    c.record(28, 74, 300, 84, "Case file", "SSN  900-12-3456")
    c.arrow((178, 160), (178, 196))
    c.guard(28, 198, 300, 88, "Swap the value for a token", "the label says this is an SSN")
    c.arrow((178, 288), (178, 328))
    c.model(28, 330, 300, 88, "Agent sees", "[SSN:kfbdpalmcg]")
    c.arrow((178, 420), (178, 460), dashed=True)
    c.model(28, 462, 300, 88, "Agent writes", "\"Send [SSN:kfbdpalmcg] to the agency\"")
    c.arrow((178, 552), (178, 592), dashed=True)
    c.guard(28, 594, 300, 88, "Put the value back", "before any limit, rule or reviewer looks")
    c.arrow((178, 684), (178, 720))
    c.guard(28, 722, 300, 88, "May it go there?", "this action must accept this label")
    c.arrow((102, 812), (102, 850))
    c.arrow((264, 812), (264, 850))
    c.record(28, 852, 148, 68, "Agency", "real value")
    c.person(188, 852, 160, 68, "Reviewer", "real value")

    x = 372
    c.zone(x, 74, 320, 288, "Tokens", "guard")
    y = c.para(x + 16, 124, 288, "The same value gives the same token, so the agent can tell that "
               "two fields match.", size=SMALL) + 10
    y = c.para(x + 16, y, 288, "A token from another run, or one the model made up, is refused.",
               size=SMALL) + 10
    y = c.para(x + 16, y, 288, "For some labels even the token says too much. Then it is just "
               "[withheld].", size=SMALL) + 10
    c.para(x + 16, y, 288, "If the agent guesses a value it was never shown, the guard does not "
           "tell it whether the guess is right.", size=SMALL)
    c.zone(x, 376, 320, 244, "If a model is cleared to see it", "model")
    y = c.para(x + 16, 426, 288, "Then the run is marked: it has seen this label in clear.",
               size=SMALL) + 10
    y = c.para(x + 16, y, 288, "From then on it may only send to places that accept the label. A "
               "model can restate what it read in words no pattern finds.", size=SMALL) + 10
    c.para(x + 16, y, 288, "The mark never comes off.", size=SMALL)
    c.refuse(x, 638, 320, 70, "Wrong place", "label not accepted, or the run is marked")
    c.arrow((330, 744), (532, 744), (532, 710), kind="refuse")
    c.store(x, 780, 320, 140, "Evidence", "Open part: no value and no token.\nProtected part: "
            "the value. Every read of it is recorded.")
    c.arrow((330, 786), (350, 786), (350, 850), (370, 850))
    c.note(942, "Patterns such as SSN and card number are a backstop. The label from the source "
                "system is the real control.")
    return c


@chart("l4-evidence")
def evidence() -> Chart:
    c = Chart(
        "What does the evidence prove, and what can it not prove?",
        "Events are linked by hash. Protected detail is stored apart. A signed anchor kept "
        "elsewhere fixes the end of the chain. The lower half lists what this shows and what it "
        "cannot show.",
    )
    c.zone(28, 90, 480, 216, "Store", "store")
    for index, name in enumerate(("Proposed", "Voted", "Started", "Done")):
        x = 44 + index * 116
        c.paper(x, 128, 100, 62, name, f"event {index + 1}")
        if index:
            c.arrow((x - 1, 159), (x - 15, 159))
    c.text(44, 214, "Each event holds the hash of the one before.", size=SMALL, colour=MUTED)
    c.store(44, 228, 448, 66, "", "Protected detail: arguments, exact reasons, votes")
    c.zone(528, 90, 164, 216, "Somewhere else", "guard")
    c.paper(542, 128, 136, 92, "Anchor", "signed note of the last hash")
    c.arrow((494, 159), (540, 159))
    c.para(542, 246, 140, "Kept where nobody can edit both.", size=SMALL, colour=MUTED)
    c.zone(28, 326, 322, 346, "It shows", "record")
    c.zone(370, 326, 322, 346, "It cannot show", "refuse")

    def points(x: float, items: tuple[str, ...]) -> None:
        y = 378.0
        for item in items:
            c.text(x, y, "\u2022", bold=True)
            y = c.para(x + 14, y, 276, item, size=SMALL) + 9

    points(44, (
        "An event was changed, removed or moved",
        "Protected detail was swapped for other detail",
        "With an anchor: the end was cut off, an older copy was put back, or the chain was rebuilt",
        "An action started, even if the process died in the middle",
        "Who opened protected detail, and the reason they gave",
        "That content was disposed of, and on whose authority",
    ))
    points(386, (
        "That an event was true when it was written",
        "That nothing was done outside the guard",
        "A cut after the last anchor",
        "Anything, if one person holds the signing key and can edit both places",
        "Changes to the action and approval tables, which are not in the chain",
        "What people did with what they were allowed to read",
    ))
    c.note(692, "Tamper-evident means a change can be found. It does not mean a change is "
                "impossible.")
    return c


@chart("l4-crash")
def crash() -> Chart:
    c = Chart(
        "If the process dies, what do we still know?",
        "A timeline of one payment with four places where the process may die: before the start is "
        "written, before the effect, after the effect, and after the outcome is written. The "
        "middle two look the same and end as unknown until the other system is asked.",
    )
    x, w = 28, 240
    c.guard(x, 74, w, 62, "Decide", "facts, rules, votes")
    c.arrow((60, 138), (60, 224))
    c.store(x, 226, w, 80, "Write \"started\"", "approval spent, limit taken")
    c.arrow((60, 308), (60, 394))
    c.record(x, 396, w, 80, "Pay", "the bank's system acts")
    c.arrow((60, 478), (60, 564))
    c.store(x, 566, w, 80, "Write the outcome", "confirmed, with a receipt")
    c.arrow((60, 648), (60, 716))
    c.text(32, 738, "Later requests", size=SMALL, colour=MUTED)
    for y, letter in ((180, "A"), (350, "B"), (520, "C"), (682, "D")):
        c.text(84, y + 6, f"\u2715 the process dies: {letter}", size=SMALL, bold=True, colour=RED)
        c.arrow((264, y), (316, y), kind="refuse")
    c.refuse(318, 146, 374, 68, "Nothing happened",
             "The proposal is closed. The same key may try again.")
    c.zone(318, 310, 374, 256, "B and C look the same from inside", "store")
    c.guard(334, 348, 342, 72, "\"Unknown\" after the restart", "not repeated, and it still counts "
            "against the limit")
    c.arrow((505, 422), (505, 444))
    c.record(334, 446, 342, 62, "Ask the bank", "\"did you see this key?\"")
    c.text(505, 530, "Yes: succeeded.  No: not executed.", size=SMALL, anchor="middle")
    c.text(505, 551, "Cannot tell: still unknown, ask again.", size=SMALL, anchor="middle")
    c.paper(318, 646, 374, 74, "It happened once", "The same key gets the same receipt, never a "
            "second payment.")
    c.guard(28, 758, 664, 84, "Why the start is written first",
            "If only the end were written, a crash at C would leave a payment and no trace of it. "
            "This way the worst case is a trace and no payment.")
    c.note(862, "A test kills a real process after the effect and before the receipt, reopens the "
                "store, and finds one effect.")
    return c


@chart("l4-delegation")
def delegation() -> Chart:
    c = Chart(
        "How does authority shrink on the way to one action?",
        "Nested boxes. A nurse's rights contain the run, the run contains a helper agent, the "
        "helper contains one action. Each is smaller. Attempts to widen are refused.",
    )
    c.zone(28, 62, 664, 552, "What Nurse Tamsin may do at the clinic", "person")
    c.para(44, 112, 600, "Set by your own sign-in and roles. Causeway does not decide this.",
           size=SMALL, colour=MUTED)
    c.zone(56, 136, 608, 460, "This run: signed, for ten minutes", "guard")
    c.para(72, 186, 560, "Purpose: treatment.  About: patient PT-1001 only.\n"
           "May use: read chart, message patient, request refill.", size=SMALL)
    c.zone(84, 232, 552, 346, "A helper agent the run started", "model")
    c.para(100, 282, 510, "Purpose: care coordination, which sits under treatment.\n"
           "May use: read chart.  Highest risk: read only.", size=SMALL)
    c.zone(112, 328, 496, 116, "One action: used once, then spent", "guard")
    c.para(128, 378, 460, "Read chart, for PT-1001.\nA second use of the same envelope is refused.",
           size=SMALL)
    c.refuse(112, 466, 238, 92, "Refused", "\"also let me send messages\"\n\"about another "
             "patient\"")
    c.refuse(370, 466, 238, 92, "Refused", "\"for billing instead\"\n\"for one hour longer\"")
    c.note(636, "A smaller envelope is made from a bigger one, and only smaller is possible. "
                "A hijacked helper can spend what it holds and nothing more.")
    return c


@chart("journey-healthcare")
def healthcare() -> Chart:
    c = Chart(
        "Healthcare: what if a patient withdraws consent while a release waits?",
        "A release desk agent asks to send records. The consent registry says yes. A privacy "
        "officer approves. The patient withdraws. The guard asks again before sending, gets a no, "
        "and nothing leaves.",
    )
    j = Journey(
        c,
        (("model", "Agent"), ("guard", "Guard"), ("record", "Consent registry"),
         ("person", "Privacy officer")),
        92,
    )
    j.send(0, 1, "Send medications and problems to Alder", dashed=True)
    j.send(1, 2, "Authorization valid for this recipient?")
    j.send(2, 1, "Yes, as of now", kind="record")
    j.do(1, "guard", "A rule asks for a person", "every outside release needs one", wide=1.5)
    j.send(1, 3, "Here is exactly what would be sent, and to whom")
    j.time("time passes")
    j.send(3, 1, "Approved", kind="person")
    j.do(2, "record", "Patient withdraws", "the form is no longer valid", wide=1.4)
    j.time("the run continues")
    j.send(1, 2, "Still valid?")
    j.send(2, 1, "No", kind="refuse")
    j.do(1, "refuse", "Stopped. Nothing left.", "The approval was real. The consent was gone.",
         wide=1.5)
    c.note(j.end(), "Facts are read twice: once to decide, and once more at the moment of acting.")
    return c


@chart("journey-financial")
def financial() -> Chart:
    c = Chart(
        "Banking: what if two approved wires race for the same limit?",
        "Two wires of 30,000 to one payee each get two approvals. The daily limit for the payee is "
        "50,000. The first takes the headroom in the same transaction that starts it. The second "
        "is refused.",
    )
    j = Journey(
        c,
        (("model", "Agent"), ("guard", "Guard"), ("record", "Bank records"),
         ("person", "Two approvers")),
        92,
    )
    j.send(0, 1, "Wire A: 30,000 to one payee", dashed=True)
    j.send(0, 1, "Wire B: 30,000 to the same payee", dashed=True)
    j.send(1, 2, "Payee called back? Customer asked? No hold?")
    j.send(2, 1, "Yes to all, for both", kind="record")
    j.do(1, "guard", "Who set up this payee?", "not the person asking, so it may go on",
         wide=1.5)
    j.do(1, "guard", "Room under the limit?", "for each one alone, yes", wide=1.5)
    j.send(1, 3, "Payee name, end of the account number, amount")
    j.send(3, 1, "Two different people approve A, and B", kind="person")
    j.time("both press go at the same moment")
    j.do(1, "guard", "Wire A starts", "it takes 30,000 of the 50,000 a day in the same step",
         wide=1.5)
    j.send(1, 2, "Pay A, once, with this key")
    j.do(1, "refuse", "Wire B is refused", "Limit reached. It does not matter which was first.",
         wide=1.5)
    c.note(j.end(), "What is over the limit already stops before anyone is asked. Two that each "
              "still fit can both be approved. The limit is taken only at the start.")
    return c


@chart("journey-government")
def government() -> Chart:
    c = Chart(
        "Government: what must be true before a benefit is reduced?",
        "An agent drafts a notice without seeing the income. A computer match nobody checked "
        "blocks it. After a person checks the match, a deciding official reads the exact notice, "
        "decides, and it is sent.",
    )
    j = Journey(
        c,
        (("model", "Agent"), ("guard", "Guard"), ("record", "Case system"),
         ("person", "Deciding official")),
        92,
    )
    j.send(0, 1, "Read the case", dashed=True)
    j.send(2, 1, "The person's income", kind="record")
    j.send(1, 0, "A token, not the number")
    j.send(0, 1, "File a draft notice that uses the token", dashed=True)
    j.send(0, 1, "Issue the notice", dashed=True)
    j.send(1, 2, "Reasons? Appeal rights? Match checked?")
    j.send(2, 1, "Nobody checked the match", kind="refuse")
    j.do(1, "refuse", "Refused", "Leaving the match out of the notice does not help.", wide=1.5)
    j.time("a person checks the match, and the time to contest it ends")
    j.send(0, 1, "Issue the notice", dashed=True)
    j.send(1, 3, "The full text of this exact notice")
    j.send(3, 1, "I decide: issue it", kind="person")
    j.do(1, "paper", "Sent and on record", "with the official's id", wide=1.5)
    c.note(j.end(), "The agent prepares. A named official decides, "
              "on the text the person will receive.")
    return c


CYCLE = (
    ("Design", "causeway-design-intake", "No owner, no purpose, or a decision a person must make",
     "check_intake.py"),
    ("Build", "causeway-capability-review", "A tool too broad to check, or a way around the guard",
     "check_capability.py"),
    ("Rules", "causeway-policy-review", "A change that quietly allows more",
     "check_policy.py"),
    ("Attack", "causeway-falsify", "A control that is there and does not work",
     "run_attacks.py"),
    ("Release", "causeway-release-gate", "A claim with no evidence behind it", "check_release.py"),
    ("Operate", "causeway-incident-replay", "An incident nobody can explain",
     "replay.py"),
)


@chart("development-cycle")
def cycle() -> Chart:
    c = Chart(
        "Where in the work does each mistake get caught?",
        "Six stages from design to operation, each with one skill, the mistake it looks for and "
        "what gives the verdict. What operation learns goes back to design.",
    )
    c.text(140, 84, "Skill, and the mistake it looks for", size=SMALL, bold=True, colour=MUTED)
    c.text(504, 84, "What gives the verdict", size=SMALL, bold=True, colour=MUTED)
    y = 98
    for index, (stage, skill, mistake, command) in enumerate(CYCLE):
        c.text(46, y + 47, stage, bold=True)
        c.model(132, y, 346, 88, skill, mistake)
        c.arrow((480, y + 44), (502, y + 44))
        c.guard(504, y + 12, 188, 64, "", "", mono=command)
        if index < len(CYCLE) - 1:
            c.arrow((74, y + 58), (74, y + 138))
        y += 108
    c.arrow((44, y - 66), (18, y - 66), (18, 140), (42, 140))
    c.note(y + 10, "A skill is a model reading, and a model can be wrong. A script gives the "
                   "verdict. The skill may add a problem and never remove one.")
    return c


@chart("where-to-run")
def where() -> Chart:
    c = Chart(
        "What is contained, and what does that depend on?",
        "Two ways to deploy. With agent and guard in one process a hijacked model is contained and "
        "hostile code is not. With the guard in its own process under its own operating system "
        "user, both are.",
    )
    c.text(189, 88, "Same process", size=18, bold=True, anchor="middle")
    c.text(531, 88, "Guard under its own identity", size=18, bold=True, anchor="middle")
    c.zone(28, 104, 322, 292, "One process, one user", "refuse")
    c.model(46, 142, 286, 60, "Agent code and model")
    c.arrow((130, 204), (130, 250), dashed=True, label="asks", at=(120, 232), anchor="end")
    c.arrow((236, 204), (236, 250), kind="refuse", label="could also\nreach in", at=(248, 222),
            anchor="start")
    c.guard(46, 252, 286, 52, "Guard, keys, store", align="middle")
    c.arrow((189, 306), (189, 328))
    c.record(46, 330, 286, 52, "Your systems")
    c.zone(370, 104, 322, 100, "Agent's process and user", "model")
    c.model(388, 138, 286, 54, "Agent code and model")
    c.arrow((410, 194), (410, 258), dashed=True, label="can ask, and nothing else",
            at=(424, 222), anchor="start")
    c.zone(370, 230, 322, 166, "", "guard")
    c.text(676, 252, "Guard's process and user", size=SMALL, bold=True, colour="#1d5fa8",
           anchor="end")
    c.guard(388, 260, 286, 48, "Guard, keys, store", align="middle")
    c.arrow((531, 310), (531, 330))
    c.record(388, 332, 286, 50, "Your systems")
    rows = (
        ("A model fooled by a document", "contained", "contained"),
        ("Hostile code in the agent", "NOT contained", "contained"),
        ("Hostile code in the guard", "NOT contained", "NOT contained"),
        ("Someone who edits the store", "edit found, if anchored", "edit found, if anchored"),
    )
    y = 430
    c.text(286, y, "Same process", size=SMALL, bold=True, colour=MUTED)
    c.text(500, y, "Own identity", size=SMALL, bold=True, colour=MUTED)
    for name, first, second in rows:
        c.rule(y + 12)
        c.text(28, y + 34, name, size=SMALL)
        for x, text in ((286, first), (500, second)):
            c.text(x, y + 34, text, size=BODY, bold=True,
                   colour=RED if text.startswith("NOT") else INK)
        y += 38
    c.note(y + 14, "The tool server gives you two processes. Only your deployment can give them "
                   "two identities.")
    return c


def main(arguments: list[str]) -> int:
    """Draw everything, or with ``--check`` report files that are out of date."""
    folder, stale = ROOT / "docs" / "charts", []
    for name, draw in CHARTS.items():
        path, svg = folder / f"{name}.svg", draw().svg()
        if "--check" in arguments:
            if not path.is_file() or path.read_text(encoding="utf-8") != svg:
                stale.append(path.name)
        else:
            path.write_text(svg, encoding="utf-8")
    if stale:
        print("out of date, run python docs/tools/charts.py:", ", ".join(stale))
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
