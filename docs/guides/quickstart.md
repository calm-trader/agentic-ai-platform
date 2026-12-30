# Quickstart

For builders. Can I take a starter through a vote and a repeat?

Ask for a refund. Have another person approve it. Repeat the call to
pay, then repeat once more to check that the shop paid only once.

![The vote leaves the shop's refund list empty. Repeating the request runs and verifies the refund. Repeating again returns the same action id.](../charts/first-vote.svg)

Play the care agent and the reviewer at an invented shop. Check the action history against the shop's own list of refunds.

Use Python 3.11 or newer and a shell with the sed command. Install this checkout with its development extras
(`pip install -e ".[dev]"` from the repository root) in a virtual environment.
The package called `causeway` on PyPI is another project.
After installation the exercises run offline without API keys.

## 1. Choose one starter

Use the general starter for this session. Run the commands in an empty
private folder. Stay in that folder, one level above the new package.
The [other starters](../../src/causeway/templates) have their own
instructions and records. Give each a separate folder.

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

A capability is an operation the app lets the agent request. Look at
[the declaration](../../src/causeway/templates/general/app.py).
The list shows a read and a refund. The shop holds the original payment.
If your app records it through Causeway too, [name it on the refund](build-a-capability.md#return-part-of-a-payment).
The app also supplies the words
to confirm a verified refund. The platform turns that statement into
another capability at startup. We will give this run only the refund.

Read the [policy](../../src/causeway/templates/general/policy.json)
beside the [shop records](../../src/causeway/templates/general/facts.py).
A care agent may ask for money back while the order is returnable.
The shop answers that question. A different person must then agree.

## 2. Ask and wait

Start `python` in the same folder. Paste the blocks into **one** session.
Keep the blank lines. The sample supplies a requester and purpose. The
session file names the workload and the customer this run is about.
On POSIX systems the [loader](../../src/causeway/adapters/session.py)
can refuse the session file if others can replace it. Check ownership and
write permissions on the file and its parent folder.

**Choose a key before asking for a change.** Within this app, environment
and tenant, the key belongs to the requester for this capability and
customer (the subject of the run). It holds across runs
when the store and its [tag key](../how-it-works/contracts.md#which-request-holds-the-key)
stay the same. The starter loses both when you leave Python.
Keep it and the same arguments for retries. Finish a waiting request in
its original run. Use a fresh key for new work. A colleague using the
same key can create a separate request. Set [limits on the order](a-threshold-an-undo-and-a-never.md#once-per-invoice-whoever-asks)
if the total matters across staff.

```python run
from datetime import UTC, datetime

from first_app.app import build, staff
from first_app.facts import Shop
from causeway.adapters.session import load_session
from causeway.contracts.human import DecisionOutcome
from causeway.errors import ApprovalRequired, PolicyDenied
from causeway.sdk import Platform

shop = Shop()
spec = build(shop)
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

assert not shop.refunds
print(run.report().text())
```

```text output
Refund part or all of an order. Waiting. (act_01MAXDBYEMYDDM6PFRPRH6N8GW)
```

Keep the action id. Yours will differ. Waiting means there is a request
to decide. The assertion checks the shop still has no refund. The review
packet collects the details the reviewer needs to check. If the
request expires, restart the exercise in a fresh Python session. The
starter keeps its records in memory.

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

Check the customer, order, amount and return window. The platform
records that the reviewer opened the packet. It cannot tell whether
they read it. In a service, each person [signs in separately](take-it-to-production.md#verify-the-person).
The [vote](../how-it-works/approvals.md) identifies the packet the reviewer
saw. The [guard](../../src/causeway/gateway/transaction_guard.py) checks
that the recorded build still matches before acting.

```python run
vote = platform.approvals.vote(
    approval_id=waiting.approval_id,
    approver=reviewer,
    outcome=DecisionOutcome.APPROVED,
    packet_digest=item.packet_digest,
    now=datetime.now(UTC),
)
assert not shop.refunds
receipt = run.act(sample.capability, sample.arguments, key="request-1")
again = run.act(sample.capability, sample.arguments, key="request-1")
assert receipt.action_id == again.action_id == waiting.action_id
print(receipt.result_class, receipt.verified, again.result_class)
assert len(shop.refunds) == 1
print(list(shop.refunds.values()))
print(run.report().text())
```

```text output
success True duplicate
[Refund(order_id='ORD-1001', amount=Decimal('25'))]
Refund part or all of an order. Done. (act_01MAXDBYEMYDDM6PFRPRH6N8GW)
```

The vote alone left the shop unchanged. The next call resumed the
waiting action. The [handler](../../src/causeway/templates/general/capabilities.py)
asked the shop to pay. The verifier looked up the payment by key and
compared the order and amount. The final call returned `duplicate` for
the same action. The list contains just one refund.

## 4. Read the evidence

```python run
for event in platform.store.events(run_id=run.run_id):
    print(event.event_type)

platform.store.verify()
```

```text output
delegation.minted
tool.action_proposed
model.called
model.answered
policy.evaluated
human.approval_requested
human.packet_opened
human.vote_cast
tool.action_started
tool.action_observed
tool.action_succeeded
tool.action_duplicate
```

The `model.called` and `model.answered` events here record the
[offline judge](../../src/causeway/judgment/offline.py). It uses local
rules and calls no model.

Follow the request, vote, start, success and duplicate in order.
The last command checks the event chain. Only the shop can confirm
what it paid. If the process dies after `tool.action_started`, the
payment may have happened. [Look it up before retrying](operate-and-handle-incidents.md#unknown-outcomes).

## 5. Try the refusals

Now close the return window in the invented shop. Ask for a small
**new** refund on the same order. The original payment leaves enough
money for it. Policy should refuse before asking the reviewer.

```python run
shop.orders["ORD-1001"].returnable = False
try:
    run.act(sample.capability, dict(sample.arguments, amount="1"), key="request-2")
except PolicyDenied as refusal:
    print(refusal)
else:
    raise AssertionError("expected a refusal")

assert len(shop.refunds) == 1
assert not platform.approvals.pending(reader=reviewer)
platform.close()
```

```text output
not_permitted
```

When an approved refund resumes, the
[guard](../../src/causeway/gateway/transaction_guard.py) checks the return
window again. In your payment system, check ownership, eligibility and
balance in the same transaction that records the payment.

Leave Python. Run these commands in the same folder. The
[starter tests](../../src/causeway/templates/general/test_app.py)
use its handlers. Lint checks the declarations and source.
Conformance substitutes test doubles to check the guard.

```console run
$ pytest -p no:cacheprovider -q first_app
........                                                                                     [100%]
8 passed in 1.29s
$ causeway lint --app first_app.app:build
6 files read, 0 errors, 0 warnings, 0 waivers
$ causeway conformance --app first_app.app:build | sed -n 1,4p
Conformance of first-app, profile general
========================================
59 controls attacked on 3 capabilities: 59 hold, 0 failed.
9 more were not attacked, because they do not apply here.
```

Remove the pipe to read which checks had nothing to try. A passing
guard check tells you little about a connection to your own shop.
[Build a capability](build-a-capability.md), [write a reply](say-something-to-a-customer.md)
or [prepare a release](take-it-to-production.md).

[All pages](../index.md)
