"""Application assembly, workflows and connections."""

from __future__ import annotations

from dataclasses import fields
from inspect import signature

from draw import Chart, Journey

from causeway.adapters.mcp import CALL_KEY, CURRENT, WITH_HANDSHAKE
from causeway.adapters.webhook import Webhooks
from causeway.conformance.adapters import _TITLES
from causeway.life.run import TABLE as RUNS
from causeway.life.run import RunStatus
from causeway.sdk.app import AppSpec
from causeway.sdk.platform import Platform


def parts() -> Chart:
    c = Chart(
        "Who supplies each part at startup?",
        "The team selects a profile, declares its work in AppSpec and supplies services. "
        "Platform.build joins rules and tools before a run can ask for a refund.",
    )
    c.zone(28, 64, 664, 228, "Application team · AppSpec", "person")
    groups = (
        ("Scope and ownership", "profile, use_case, tenants, roles"),
        ("What agents can ask", "capabilities, statements"),
        ("What rules apply", "domain_packs"),
        ("Where to check", "fact_providers"),
        ("How work proceeds", "workflows, daily"),
        ("What to test", "samples"),
    )
    names = {f.name for f in fields(AppSpec)}
    for i, (title, attributes) in enumerate(groups):
        if not names.issuperset(attributes.split(", ")):
            raise ValueError(f"AppSpec fields changed for {title}")
        c.paper(42 + i % 3 * 216, 103 + i // 3 * 92, 204, 80, title, attributes)
    c.paper(28, 326, 202, 116, "Chosen profile", "Purposes, labels, guardrails and retention")
    c.guard(258, 326, 204, 116, "Platform.build",
            "Compile statements, freeze tools and check rules", align="middle")
    c.paper(490, 326, 202, 116, "Site settings",
            "Services, environment and release proof for production")
    c.arrow((360, 292), (360, 324))
    c.arrow((230, 384), (256, 384))
    c.arrow((490, 384), (464, 384))
    c.arrow((360, 442), (360, 474))
    c.guard(98, 476, 524, 76, "Platform", "A run can now ask the guard to check a request.",
            align="middle")
    c.note(574, "Startup checks the declarations. Each refund still needs a decision.")
    return c


def wiring() -> Chart:
    c = Chart(
        "Which service supplies each dependency?",
        "The application connects identity, record, key, grant, model and storage services. "
        "A sandbox can start with local substitutes and invented records.",
    )
    services = signature(Platform.build).parameters
    for name in ("sign_in", "signer", "judge", "credentials", "store"):
        if name not in services:
            raise ValueError(f"Platform.build no longer accepts {name}")
    if "fact_providers" not in signature(AppSpec).parameters:
        raise ValueError("AppSpec no longer accepts fact_providers")
    c.record(28, 68, 252, 86, "Identity service", "Person, tenant and roles")
    c.arrow((282, 111), (330, 111))
    c.guard(332, 68, 360, 86, "Sign in the caller", mono="Platform.build · sign_in")
    c.record(28, 192, 252, 86, "Key service", "Signatures and stable tags")
    c.arrow((282, 235), (330, 235))
    c.guard(332, 192, 360, 86, "Sign the delegation", mono="Platform.build · signer")
    c.record(28, 316, 252, 86, "Order system", "Return window and owner")
    c.arrow((282, 359), (330, 359))
    c.guard(332, 316, 360, 86, "Check the order for a refund",
            mono="AppSpec · fact_providers")
    c.model(28, 440, 252, 86, "Judge", "Answers about risk")
    c.arrow((282, 483), (330, 483), dashed=True)
    c.guard(332, 440, 360, 86, "Check answers and apply policy", mono="Platform.build · judge")
    c.store(28, 564, 252, 96, "Durable store", "Action, packet and votes")
    c.arrow((282, 596), (330, 596))
    c.arrow((330, 630), (282, 630))
    c.guard(332, 564, 360, 96, "Wait for approval", "Recheck votes. Once approved, recheck facts.",
            mono="Platform.build · store")
    c.record(28, 698, 252, 86, "Credential service", "Limited grant for the handler")
    c.arrow((282, 741), (330, 741))
    c.guard(332, 698, 360, 86, "Check grant before recording start",
            mono="Platform.build · credentials")
    for bottom in (154, 278, 402, 526, 660):
        c.arrow((512, bottom + 2), (512, bottom + 36))
    c.note(806, "The handler can ask the shop to pay only after the store records the start. "
           "A sandbox can use local substitutes.")
    return c


def checks() -> Chart:
    c = Chart(
        "Which check exercises my adapter?",
        "Conformance substitutes handlers. The adapters option runs sample handlers. "
        "Provider probes run first. The guard uses substitute facts. The handler receives "
        "the checked request and a local grant.",
    )
    ordinary, facts, owner, outputs = "CW-ADP-01", "CW-ADP-02", "CW-ADP-03", "CW-ADP-04"
    if {ordinary, facts, owner, outputs} != _TITLES.keys():
        raise ValueError("adapter checks differ from the paths")
    c.paper(28, 68, 664, 74, "Application and sample order",
            "Run conformance first. Add --adapters only on a test system.")
    c.arrow((164, 144), (164, 182))
    c.guard(28, 184, 272, 98, "Conformance", "Use substitute facts, grants and handlers.")
    c.arrow((164, 284), (164, 322))
    c.paper(28, 324, 272, 96, "Guard verdicts", "The shop never sees this refund.")
    c.arrow((524, 144), (524, 182))
    c.guard(356, 184, 336, 98, "Probe the fact providers", "Ask about test records directly.",
            mono=facts)
    c.arrow((524, 284), (524, 322))
    c.guard(356, 324, 336, 96, "Call the sample handler",
            "The guard uses substitute facts. The handler gets the request and a local grant.",
            mono=ordinary)
    c.arrow((524, 422), (524, 460))
    c.guard(356, 462, 336, 96, "Scan the raw results",
            "Look for detector hits in OPEN fields.", mono=outputs)
    c.arrow((524, 560), (524, 598))
    c.guard(356, 600, 336, 96, "Change the customer",
            "Does the handler refuse the order for a different customer?", mono=owner)
    c.note(720, "Sample calls can change test records. The checks also run declared verification "
           "and lookup. Check the store separately with "
           "--open-store. Exercise site grants and statement delivery in a drill.")
    return c


def runs() -> Chart:
    live = (RunStatus.RUNNING, RunStatus.WAITING, RunStatus.BLOCKED)
    final = (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED)
    entries = {r.event: set(r.sources.split()) for r in RUNS}
    if (set(live[1:]) != entries["run.resumed"] or set(final) != entries["erase"]
            or set(live + final) != set(RunStatus)):
        raise ValueError("run states differ from the resume and end groups")
    c = Chart(
        "When can the runner re-enter a step?",
        "Close a crashed run and start the case again. Resume waiting or blocked work after "
        "investigation. The runner starts the saved step again. Ended runs cannot resume.",
    )
    running, waiting, blocked = live
    c.paper(
        210, 68, 300, 96, running.value, "After a crash, close this run and start the case again."
    )
    c.paper(28, 254, 286, 88, waiting.value, "Approval needed or temporary refusal")
    c.paper(406, 254, 286, 88, blocked.value, "Uncertain action or expired token")
    c.arrow((210, 116), (84, 116), (84, 252), label="Pause", at=(128, 105))
    c.arrow((510, 116), (636, 116), (636, 252), label="Pause", at=(592, 105))
    c.arrow((265, 254), (265, 166), label="Resume step", at=(177, 202))
    c.arrow((455, 254), (455, 166), label="Resume step", at=(543, 202))
    c.arrow((360, 164), (360, 372), (134, 372), (134, 404))
    c.arrow((360, 372), (360, 404))
    c.arrow((360, 372), (586, 372), (586, 404))
    for i, (status, cause) in enumerate(zip(final, (
        "Terminal step finishes", "Bad edge or step error", "Caller ends the workflow",
    ), strict=True)):
        c.paper(28 + i * 226, 406, 212, 82, status.value, cause)
    c.note(510, "Cancellation can also end a waiting or blocked run. None of these endings "
           "reverses a change already made.")
    return c


def webhook() -> Chart:
    c = Chart(
        "What does the signature establish?",
        "By default check the raw bytes and signed time before decoding JSON. A key uses "
        "the signed id or, for a custom reader, the body. Check the order separately.",
    )
    default = signature(Webhooks).parameters["tolerance"].default
    minutes = default.total_seconds() / 60
    c.paper(28, 66, 358, 72, "Incoming delivery", "Header pairs and original body bytes")
    c.arrow((207, 138), (207, 178), dashed=True)
    c.guard(28, 180, 358, 108, "Webhooks.receive", "Check size and signature. "
            "Check signed time unless disabled. "
            f"The default allows {minutes:g} minutes either way.")
    c.arrow((386, 234), (478, 234), label="Invalid", at=(432, 222))
    c.refuse(480, 192, 212, 84, "Refuse delivery", "Keep the reason private")
    c.arrow((207, 288), (207, 334))
    c.arrow((306, 288), (306, 312), (540, 312), (540, 334))
    c.paper(28, 336, 312, 80, "Standard delivery", "Body plus a key from source and signed id")
    c.paper(380, 336, 312, 80, "Custom delivery", "Body plus a key from source and raw body")
    c.arrow((184, 416), (184, 464), dashed=True)
    c.arrow((536, 416), (536, 464), dashed=True)
    c.guard(88, 466, 544, 68, "Decode with Delivery.json", "Treat the order id as a lookup hint.",
            align="middle")
    c.arrow((360, 534), (360, 572), dashed=True)
    c.record(88, 574, 544, 92, "Order system", "Check the order for this tenant and customer.")
    c.arrow((360, 668), (360, 708))
    c.paper(88, 710, 544, 72, "Current answer", "The return window has closed.")
    c.note(804, "A valid signature ties bytes to a secret. Only the record can say if a return "
           "is still allowed.")
    return c


def pipe() -> Chart:
    c = Chart(
        "What crosses the pipe on a retry?",
        "A client sends a complete refund request. A separate reviewer approves it. "
        "The client repeats the call under the same key. The guard checks again before acting.",
    )
    j = Journey(c, (("model", "Agent client"), ("guard", "MCP server and guard"),
                    ("person", "Reviewer")), 64)
    j.time(f"Use metadata on every request ({CURRENT})")
    j.send(0, 1, "stdin · tools/call, id A\nrefund_issue and key K\nEnd with a newline.",
           dashed=True)
    j.send(1, 0, "stdout · id A\nneeds_approval and action id")
    j.time("Review takes place outside the client pipe")
    j.send(1, 2, "Packet for the refund")
    j.send(2, 1, "Approve that packet")
    j.send(0, 1, "stdin · tools/call, id B\nSame arguments and key K", dashed=True)
    j.do(1, "guard", "Check again", "Finish the saved action if still allowed")
    j.send(1, 0, "stdout · id B\ndone, same action id")
    end = j.end()
    c.text(28, end + 18, f"K is the value of {CALL_KEY}. Diagnostics go to stderr.")
    versions = " and ".join(WITH_HANDSHAKE)
    c.note(end + 40, f"For {versions}, start with initialize. The same retry rule applies.")
    return c


CHARTS = (
    ("l2-parts", parts),
    ("site-wiring", wiring),
    ("extension-checks", checks),
    ("run-states", runs),
    ("signed-webhook", webhook),
    ("mcp-pipe", pipe),
)
