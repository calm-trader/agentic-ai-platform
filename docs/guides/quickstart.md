# Quickstart

| Step | What you should see |
|---|---|
| Make a starter | Two operations on invented records and a statement for the customer |
| Ask for the second operation | A waiting action with an id. No change yet |
| Open the packet and vote | A different person decides on that one request |
| Repeat the request | One verified result, even if you ask again |
| Check the record | The start comes before the result |

Use Python 3.11 or newer and a shell with the sed command. Install this checkout with its development extras
(`pip install -e ".[dev]"` from the repository root) in a virtual environment.
The package called `causeway` on PyPI is another project.
The exercises run offline without API keys.

## 1. Choose one starter

In an empty folder, run the commands below. For another sector replace `general`
in the first command. Keep the package name `first_app`. Start in **another empty
folder** for each new app. Run the remaining commands from the parent of the package.

| Profile | Read | Ask to change something | Who decides |
|---|---|---|---|
| `general` | Order | Refund 25 dollars | Refund approver |
| `healthcare` | Next visit | Send a portal message | Charge nurse |
| `financial` | Fee | Refund 25 dollars | Fee refund approver |
| `government` | Case | Ask for documents by letter | Casework supervisor |

```console run
$ causeway init first_app --profile general
wrote first_app/README.md
wrote first_app/__init__.py
wrote first_app/app.py
wrote first_app/capabilities.py
wrote first_app/facts.py
wrote first_app/intake.toml
wrote first_app/policy.json
wrote first_app/policy_cases.json
wrote first_app/production.py
wrote first_app/session.json
wrote first_app/test_app.py

Read first_app/README.md, then try:
  pytest first_app
  causeway conformance --app first_app.app:build
$ causeway capabilities --app first_app.app:build
capability    tier  undo  approved by      labels    summary
-----------------------------------------------------------------------------------
order.read    R1    -     -                personal  Read one customer's order
refund.issue  R3    no    refund_approver  -         Refund part or all of an order
```

The output here and below is for the shop. The command lists the two operations
declared in `capabilities.py`. Look in `app.py` for the statement that the platform
turns into another capability at startup.

Read `policy.json` beside `facts.py`. One names a question and the other asks
the records. For the shop, a refund needs an order still in its return window.
The examples in `policy_cases.json` show who should get a refusal.

## 2. Ask and wait

Start `python` in the same folder. Paste the blocks into **one** session. Keep the blank lines.
Each starter supplies a sample read and a sample change. Use the second sample
and give this run only that capability. The subject comes from the starter's
test session. A real app gets the person and workload from trusted services.

Pick one stable key per request. For the same capability the key belongs to
the requester across runs. Keep it for retries and use a fresh key for a new
request. If a vote is pending, finish the request in its original run.

**Government exercise only.** The sample session makes no attestation,
so a letter is refused. To try the vote with an invented deployment,
import `replace` from `dataclasses` and use
`workload=replace(session.workload, attested=True),` below.
Leave the session file unchanged. In production the deployment must
supply that assurance.

```python run
from datetime import UTC, datetime

from first_app.app import build, staff
from causeway.adapters.session import load_session
from causeway.contracts.human import DecisionOutcome
from causeway.errors import ApprovalRequired
from causeway.sdk import Platform

spec = build()
session = load_session("first_app/session.json")
sample = spec.samples[1]
platform = Platform.build(spec)
run = platform.begin(
    principal=sample.principal,
    workload=session.workload,
    purpose=sample.purpose,
    subject=session.subject,
    capabilities=frozenset({sample.capability}),
)
try:
    run.act(sample.capability, sample.arguments, key="request-1")
except ApprovalRequired as pause:
    waiting = pause

print(run.report().text())
```

```text output
Refund part or all of an order. Waiting. (act_01MAKAQ3FBB9D3TC2TKPA2NQFZ)
```

The model can ask for an action. It cannot vote. This exercise plays both
people using invented identities. In production each signs in separately.

If the session loader reports that others can replace the file, use a
private folder and check the write permissions on the package and file.
If the request expires while you read, restart the exercise in a fresh
Python session. These records live in memory.

## 3. Read before voting

```python run
cap = platform.registry.get(sample.capability)
(role,) = cap.approval.authority
reviewer = staff("reviewer-2", role)
item = platform.approvals.look(
    waiting.approval_id, reader=reviewer, reason="decide this request"
)
print(role, item.packet.title, item.packet.subject)
print(item.packet.amount_display, *item.packet.facts)
print(dict(item.packet.arguments))
```

```text output
refund_approver Refund part or all of an order CUS-1001
25.00 USD order.in_return_window: True (shop order/ORD-1001)
{'amount': Decimal('25'), 'customer_id': 'CUS-1001', 'order_id': 'ORD-1001'}
```

Check the person, the facts and the proposed change. For a letter, read
the body in the arguments. The starter has no separate preview. The platform records who opened the packet. It cannot
tell whether they read it carefully.

```python run
vote = platform.approvals.vote(
    approval_id=waiting.approval_id,
    approver=reviewer,
    outcome=DecisionOutcome.APPROVED,
    packet_digest=item.packet_digest,
    now=datetime.now(UTC),
)
receipt = run.act(sample.capability, sample.arguments, key="request-1")
again = run.act(sample.capability, sample.arguments, key="request-1")
assert receipt.action_id == again.action_id == waiting.action_id
print(receipt.result_class, receipt.verified)
print(run.report().text())
```

```text output
success True
Refund part or all of an order. Done. (act_01MAKAQ3FBB9D3TC2TKPA2NQFZ)
```

The vote covers the packet and build. If you supply `rationale=`, the reviewer signs
the [cleaned reason](../how-it-works/states.md#after-a-person-says-no).
The call after the vote finishes the
waiting action. The next call returns the same action's receipt.
A different requester gets a different action, even with the
same key. [See how to bound both](a-threshold-an-undo-and-a-never.md#once-per-invoice-whoever-asks).

## 4. Read the evidence

```python run
for event in platform.store.events():
    print(event.sequence, event.event_type)

platform.store.verify()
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
12 tool.action_duplicate
```

If the process dies after `tool.action_started`, the effect may have happened.
[Check before retrying](operate-and-handle-incidents.md#unknown-outcomes).

## 5. Try the refusals

Leave Python. Run these in the same folder. The tests use the starter's own
handlers. Conformance substitutes test doubles to check the guard around them.

```console run
$ pytest -p no:cacheprovider -q first_app
........                                                                                     [100%]
8 passed in 1.29s
$ causeway lint --app first_app.app:build
6 files read, 0 errors, 0 warnings, 0 waivers
$ causeway conformance --app first_app.app:build | sed -n 1,4p
Conformance of first-app, profile general
========================================
59 controls attacked on 2 capabilities: 59 hold, 0 failed.
10 more were not attacked, because they do not apply here.
```

The clinic and agency each report a lint waiver about who may read the message.
It leaves the vote in place. Read the full report for checks with nothing to try. The store here lives in
memory. The judge and sign-in are examples. [Build a capability](build-a-capability.md),
[write a reply](say-something-to-a-customer.md) or
[prepare a release](take-it-to-production.md).

[All pages](../index.md)
