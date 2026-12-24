# Quickstart

**For:** engineers. **Time:** about ten minutes. **You need:** Python 3.11 or newer. No API
key, no network after the install, no other service.

[Up: all pages](../index.md) · Next: [build your first capability](build-a-capability.md)

A test runs the commands and the code on this page and compares the output, apart from the install. Ids,
tokens and dates will differ on your machine.

## 1. Install

```console
$ git clone https://github.com/calm-trader/agentic-ai-platform
$ cd agentic-ai-platform
$ python -m venv .venv && . .venv/bin/activate
$ pip install -e ".[dev]"
```

Install it only from this repository, or from your own index. The package called `causeway` on PyPI is another
project. A plain install by that name, or a tool that updates packages by name, would put their code where
your guard should be.

## 2. Watch one agent for a minute

`demo` plays a small customer care agent on invented data.

```console run
$ causeway demo
1. The agent reads a record. Protected values arrive as tokens.
   {"status": "done", "action_id": "act_01MAHVKXJV8E4Z7Q2XV1V299ND", "output": {"name": "[PERSONAL:cdfbiimdhl]", "email": "[PERSONAL:pncppfdepk]", "paid": "40"}}
2. It asks for something with consequences. A person has to agree.
   {"status": "needs_approval", "code": "needs_approval", "action_id": "act_01MAHVKXK19NEFWB7V99VDXK7V", "next": "Nothing has happened yet. A person has to approve this first. Do not call the tool again. Say that it is waiting for approval."}
3. A second person approved it, so it runs.
   {"status": "done", "action_id": "act_01MAHVKXK19NEFWB7V99VDXK7V", "output": {"status": "refunded"}}
4. The agent sends the same call again. It does not happen twice.
   {"status": "done", "action_id": "act_01MAHVKXK19NEFWB7V99VDXK7V", "output": {"status": "refunded"}, "code": "duplicate", "next": "This was already done before. It was not done a second time."}
5. It asks for a tool it was never given.
   {"status": "refused", "code": "not_permitted", "next": "Do not try this again, and do not look for another way to do it. Tell the person that you cannot do this."}

The evidence chain is intact: 18 events.
```

The agent got tokens in place of the customer's name. Its refund waited for a second person, and the
repeated call did not pay twice.

## 3. Make your own

Go to an empty folder. `init` writes a small app that works, for you to change.

```console run
$ causeway init refund_helper
wrote refund_helper/README.md
wrote refund_helper/__init__.py
wrote refund_helper/app.py
wrote refund_helper/capabilities.py
wrote refund_helper/facts.py
wrote refund_helper/intake.toml
wrote refund_helper/policy.json
wrote refund_helper/policy_cases.json
wrote refund_helper/session.json
wrote refund_helper/test_app.py

Read refund_helper/README.md, then try:
  pytest refund_helper
  causeway conformance --app refund_helper.app:build
$ causeway capabilities --app refund_helper.app:build
capability    tier  undo  approved by      labels    summary
-----------------------------------------------------------------------------------
order.read    R1    -     -                personal  Read one customer's order
refund.issue  R3    no    refund_approver  -         Refund part or all of an order
```

Read four files in this order. You will write the same four for your own work.

| File | What it says |
|---|---|
| `capabilities.py` | What can happen at all, and how to check that it did |
| `policy.json` | Who may ask for it, for what purpose, and what must be true |
| `facts.py` | How your system answers "is it true?" |
| `app.py` | All of it as one value, with one example call for each capability |

Two more files are for the people around you. `intake.toml` is the page your owner agrees to.
`policy_cases.json` says, one line per case, who gets a yes and who gets a no.

`--profile healthcare`, `financial` or `government` writes a starter for that industry.

## 4. Ask what the rules would do

`policy simulate` answers "would this be allowed, and why?". It changes nothing and asks no real system. So
a fact you do not state counts as missing.

```console run
$ causeway policy simulate --app refund_helper.app:build refund.issue
DENY refund.issue
reason: fact_missing:order.in_return_window: order.in_return_window is absent, says no, is stale, or answers something else
rules: care-refunds-returns
obligations: none
facts assumed: none
guardrail judge: not asked; add --signal injection_probability=0.1 to include one
policy: composed@general-guardrails@2026.12.22+refund-helper@1
$ causeway policy simulate --app refund_helper.app:build refund.issue --all-facts
REVIEW refund.issue
reason: approval_required: refund.issue at R3: deterministic part only; signals still to come
rules: care-refunds-returns
obligations: emit_enhanced_evidence, require_human_approval, require_idempotency_key, verify_after_execute
a person is asked because it cannot be undone and is R3
a person is asked because rule care-refunds-returns asks for it
facts assumed: order.in_return_window=True
guardrail judge: not asked; add --signal injection_probability=0.1 to include one
policy: composed@general-guardrails@2026.12.22+refund-helper@1
```

The first answer is no, because nobody said that the order can still be returned. The second is that a
person must decide, because the rule asks for one and a refund cannot be undone.

## 5. Use it from code

This is what your agent loop does. The agent names a capability and gives arguments. The decision uses
nothing else that it says, except that a sign of trouble can make the answer stricter.

```python run
from datetime import UTC, datetime

from refund_helper.app import build, staff

from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import WorkloadIdentity
from causeway.errors import ApprovalRequired
from causeway.sdk import Platform

platform = Platform.build(build())
run = platform.begin(
    principal=staff("agent-1", "care_agent"),  # the person the agent works for
    workload=WorkloadIdentity("refund-helper", "1", "laptop"),
    purpose="customer_service",
    subject="CUS-1001",  # this run is about one customer, and can reach no other
)

refund = {"order_id": "ORD-1001", "customer_id": "CUS-1001", "amount": "25"}
try:
    run.act("refund.issue", refund, key="refund-ORD-1001")
except ApprovalRequired as pause:
    waiting = pause

approver = staff("approver-1", "refund_approver")
item = platform.approvals.look(
    waiting.approval_id, reader=approver, reason="to decide the refund"
)
print("shown to the approver:", item.packet.amount_display, "for", item.packet.subject)
print("facts:", *item.packet.facts)
```

```text output
shown to the approver: 25.00 USD for CUS-1001
facts: order.in_return_window: True (shop order/ORD-1001)
```

A second person decides. They must hold the role `refund_approver`, must have signed in with two factors,
and must not be the person who asked. `look` opens the packet for somebody of the same tenant, and records
who opened it and why. Your own screen decides which roles get that far. A vote without a look is refused,
and so is a vote with another `packet_digest`.

```python run
platform.approvals.vote(
    approval_id=waiting.approval_id,
    approver=approver,
    outcome=DecisionOutcome.APPROVED,
    packet_digest=item.packet_digest,
    now=datetime.now(UTC),
)
receipt = run.act("refund.issue", refund, key="refund-ORD-1001")
print("result:", receipt.result_class, receipt.external_ref)
```

```text output
result: success refund/1b0df9f3f191ff1d6f4cbf5d77709dedccea36eebd758ec11a46703bd7497ac2
```

The vote is tied to this exact packet. If anything in it changes, the vote no longer counts. It does not
prove that the person read it with care. A yes is good for 30 minutes, and the question stays open for 4
hours. [After that](../how-it-works/delegation.md#the-wait-is-longer-than-the-envelope).

The same call with the same key finishes the action that was waiting, and does not start a second one. Build
the key from the order or the request, never from the clock.

A key covers one person. If a colleague's agent asks for the same refund with the same key, that is a new
action. "Once per order, whoever asks" needs a limit or a fact: [how to do
it](a-threshold-an-undo-and-a-never.md#once-per-invoice-whoever-asks).

## 6. Read what happened

```python run
for event in platform.store.events():
    print(event.sequence, event.event_type)
platform.store.verify()  # raises if the events do not fit together
```

```text output
1 platform.started
2 delegation.minted
3 tool.action_proposed
4 model.called
5 model.answered
6 policy.evaluated
7 human.approval_requested
8 human.packet_opened
9 human.vote_cast
10 tool.action_started
11 tool.action_succeeded
```

`tool.action_started` is written before the refund. If the process dies in the middle, the record says
"started", and somebody can ask the shop what happened.

## 7. Attack it

```console run
$ pytest -q refund_helper
.....                                                                                        [100%]
5 passed in 0.37s
$ causeway lint --app refund_helper.app:build
5 files read, 0 errors, 0 warnings, 0 waivers
$ causeway conformance --app refund_helper.app:build | sed -n 1,4p
Conformance of refund-helper, profile general
========================================
54 controls attacked on 2 capabilities: 54 hold, 0 failed.
7 more were not attacked, because they do not apply here.
```

`conformance` tries to break each control on your own capabilities. The rest had nothing to attack: this app
sends nothing to a destination, for example. The full report gives the reason for each. [What each check
means](../reference/checks.md).

## What you do not have yet

The store is in memory, the signing key was made up at start, and the judge is a stand-in that knows a few
phrases. In production the platform refuses to start like this. [Take it to
production](take-it-to-production.md) lists what to replace.

Next: [build your first capability](build-a-capability.md).
