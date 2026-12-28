# Say something to a customer

For builders. What may a reply say about the record?

![A team supplies the template, a matching refund supplies the amount and a reviewed page supplies an exact quotation. Only a statement with a sender sends a message outside the app.](../charts/statement-source.svg)

“We asked for your refund” and “We refunded you” need different
evidence. Give the agent a choice of statements that your team owns.
A statement is fixed text or a template that draws values from a
record. The agent can still choose an irrelevant one. Check what your interface
displays. Showing a model's draft directly bypasses these controls.

Both examples use local records.

## Fixed words

Start in an empty folder with Causeway installed. Continue in one Python
session. The shop already has a refund confirmation. Add opening hours
and a rule for quotations. Neither requires the model to write prose.

```console run
$ causeway init shop | sed -n 1p
wrote shop/README.md
```

```python run
from dataclasses import replace
from datetime import UTC, datetime

from shop.app import build, staff
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import DataClass, WorkloadIdentity
from causeway.errors import ApprovalRequired, PolicyDenied
from causeway.knowledge import Chunk
from causeway.sdk import Platform, Statement

spec = build()
hours = Statement(
    id="hours", version="1", owner="Head of Customer Care",
    summary="Give opening hours", domain="customer_care",
    text="The returns desk opens at nine on weekdays.",
)
pack, = spec.domain_packs
# Keep the starter's role and purpose restrictions for both new replies.
allow = next(r for r in pack.rules if r.id == "confirm-refunded")
extra = replace(
    allow, id="desk-information", description="Give public desk information.",
    capabilities=frozenset({"say.hours", "say.quote"}),
)
pack = replace(pack, rules=(*pack.rules, extra))
platform = Platform.build(replace(
    spec, statements=(*spec.statements, hours), domain_packs=(pack,)
))
run = platform.begin(
    principal=staff("agent-1", "care_agent"),
    workload=WorkloadIdentity("shop", "1", "laptop"),
    purpose="customer_service", subject="CUS-1001",
    capabilities=frozenset({"refund.issue", "say.refunded", "say.hours", "say.quote"}),
)
print(run.say("hours").text)
```

```text output
The returns desk opens at nine on weekdays.
```

At startup the [statement compiler](../../src/causeway/sdk/speech.py)
creates a message capability called `say.hours`. Allow it in the policy
pack and the run. Fixed words cite no action and have no slots. Leave `about` unset.
The reply still has its own action id.
Assign someone to change the statement when the hours change.

## A value from the record

The [shop](../../src/causeway/templates/general/app.py) declares
`about="refund.issue"` and `text="We refunded {amount} {currency}."`.
A slot is a name in braces that the guard fills from one action.
The default `When.DONE` requires a verified refund.

While this request waits, the same run handle can still read and
return a reply. Use `When.WAITING` without a delivery callback for a
status message. The handle blocks another new external effect. This
[restriction is local to the handle](../../tests/test_speech.py).
Here a second run for the same customer tries to confirm too early.

```python run
args = {"order_id": "ORD-1001", "customer_id": "CUS-1001", "amount": "25"}
try:
    run.act("refund.issue", args, key="return-1")
except ApprovalRequired as pause:
    pending = pause

reply = platform.begin(
    principal=staff("agent-1", "care_agent"),
    workload=WorkloadIdentity("shop", "1", "laptop"),
    purpose="customer_service", subject="CUS-1001",
    capabilities=frozenset({"say.refunded"}),
)
try:
    reply.say("refunded", action=pending.action_id)
except PolicyDenied as refusal:
    print(refusal)
    print(platform.why(
        refusal.action_id, reader=staff("audit-1", "auditor"), reason="check the refusal"
    ))
```

```text output
not_permitted
wrong_outcome: statement: wrong outcome: choose words that match the recorded result
```

A vote alone still would not prove payment. Repeat the original request
after the vote and use the verified receipt.

```python run
person = staff("reviewer-2", "refund_approver")
queue = platform.approvals
item = queue.look(pending.approval_id, reader=person, reason="decide refund")
print(item.packet.subject, item.packet.amount_display, *item.packet.facts)
queue.vote(
    approval_id=item.approval_id, approver=person,
    outcome=DecisionOutcome.APPROVED, packet_digest=item.packet_digest,
    now=datetime.now(UTC),
)
receipt = run.act("refund.issue", args, key="return-1")
print(run.say("refunded", action=receipt.action_id).text)
```

```text output
CUS-1001 25.00 USD order.in_return_window: True (shop order/ORD-1001)
We refunded 25 USD.
```

The [guard](../../src/causeway/gateway/transaction_guard.py) checks
the source capability (including registered former names), tenant,
exact subject and outcome. A disposed
source cannot supply new words. A successful read needs no verifier,
but its receipt goes stale after five minutes. The guard resolves the
words again before requesting the credential. Changed words at this
point invalidate a reviewed preview.

At start the [store](../../src/causeway/stores/_sql.py) checks for later
retries and undo actions. For a live status display, refresh the status
from the source record.

### Choose the slots

The compiler checks that each slot has a source. At run time a missing
value stops the message. For another action use another statement.

| Slot | Where the value comes from |
|---|---|
| `amount`, `currency` | The bound amount and its currency. The run's bounds apply. The confirmation spends no more money |
| `resource` | The bound id. It must have no white space and fit in 128 characters |
| `items` | The length of the proposed list, even while it waits |
| `items_done` | The verified count for a list with `When.DONE` or `When.PART_DONE` |
| A named output | A declared output on a `When.DONE` receipt |

For a named output give a full pattern, for example
`slots={"deadline": r"\d{4}-\d{2}-\d{2}"}`. The value can contain
spaces if the pattern allows them. Allow at most 80 characters. Braces, controls, line breaks and detected
links stop the message. A date can fit the pattern and still be wrong.

### Match the outcome

Use `When.PART_DONE` only for a [list](../how-it-works/lists.md) whose
delivered items passed their checks. A missing or failed check on a
delivered item leaves `When.UNKNOWN`. Never describe an unknown payment
as unpaid.

A [later undo](../how-it-works/states.md#what-an-undo-changes) can make
the old words misleading. Only an undo answer of `none` permits the
citation. Even an open or partial undo can block it. A cancellation
outside the guard can go unnoticed.

Before saying `When.NOT_DONE`, check for another attempt. A later
matching request can block the old denial even while awaiting review.
Use the [run report](../how-it-works/reports.md) to follow retries.
If every retry also came to nothing, the original refusal can be cited
again.

### One delivery

For the same requester, tenant and service audience, the default key for a statement
about an action includes the statement name, action id, channel and
subject. It works across runs on the same store with the same tag key.
The tag key is the secret used to recognise repeats. Changing a
[tool call id](../../src/causeway/adapters/tools.py) cannot resend
the confirmation. The [MCP server](mcp-over-a-pipe.md) uses that
dispatch path too.

Fixed words and quotations also include the run id. A quotation uses
the citation in the key. This lets a later conversation use the same
words again. For an intentional copy, trusted code can supply a new
`key` to `run.say`. Keep it stable on retry.

Two partial refunds of one order can each have a confirmation.
A `LimitScope.RESOURCE` count on the statement counts starts for
the cited action's resource while they [count toward limits](../reference/store.md#limits-and-parties).
A send in doubt can use the allowance. A limit of one in a rolling day on the order
would block another confirmation within that window.

## A quotation

```python run
now = datetime.now(UTC)
page = Chunk(
    "returns", "Bring the receipt to the returns desk.", "handbook", "1",
    "Head of Customer Care", DataClass.PUBLIC, now,
    tenant="example-shop", reviewed_until=now.date(),
)
platform.retrieval.ingest(page)
said = run.quote(page.citation())
print(said.text, said.sources)
```

```text output
Bring the receipt to the returns desk. ('handbook@1#returns',)
```

The [retrieval gateway](../../src/causeway/knowledge/retrieval.py)
returns the whole chunk. The exact citation must identify a page for
this tenant or `SHARED`. It must be public, allowed for the purpose
and reviewed through at least today's UTC date. It must have no label,
subject, resource or required entitlements. Check the wording before
setting `reviewed_until`. A date cannot prove a review happened.

A new version leaves the older citation live. A person with the
`platform-approver` role and a recent multi-factor sign-in can
[withdraw](../../src/causeway/sdk/platform.py) the old citation for
their tenant, including on a shared page. In English, give
[a reason of at least four words](../../src/causeway/policy/pack.py).
The store records who and why. Withdrawal cannot recall an earlier reply. See [knowledge and search](../how-it-works/knowledge.md).

## A letter someone reads

Use a separate capability for prose. In a second terminal in the same
folder, create the visit starter. Continue in the Python session above.

```console run
$ causeway init visits --profile healthcare | sed -n 1p
wrote visits/README.md
```

Open [the visit capabilities](../../src/causeway/templates/healthcare/capabilities.py). The message touches `MESSAGE`. Its body
uses `text=Text.FOR_A_PERSON` with a limit of 600 characters. It binds
a patient and a portal channel. The charge nurse can read the actual
body in the approval packet.

```python run
from visits.app import build as clinic_app, staff as nurse

clinic = clinic_app()
message = clinic.samples[1]
visit = Platform.build(clinic).begin(
    principal=message.principal, workload=WorkloadIdentity("visits", "1", "laptop"),
    purpose=message.purpose, subject=message.arguments["patient_id"],
    capabilities=frozenset({message.capability}),
)
try:
    visit.act(message.capability, message.arguments, key="visit-1")
except ApprovalRequired as pause:
    review = visit.platform.approvals.look(
        pause.approval_id, reader=nurse("reviewer-3", "charge_nurse"),
        reason="check the message before sending",
    )
    print(review.packet.destination, review.packet.arguments["body"])
    print(visit.report().text())
```

```text output
portal Please arrive ten minutes early.
Send a patient a message about their visit. Waiting. (act_01MAKB7FKC4M9FSRCEC696PBNA)
```

Leave the request waiting. Check the patient, channel, wording,
[link hosts and possible links](../how-it-works/data.md#patterns-and-links)
and any marked invisible characters before voting. Send exactly the
approved text to the address on file.

A [waiver](write-a-policy-pack.md#when-a-vote-may-be-waived) can lift
the built-in review. Other rules can still require it. In this example
the healthcare profile also requires review of the R3 message. Where
nothing else requires a vote, prose can go out without one. Even a vote
cannot establish that the advice was right.

### Try the same words with a sender

The [clinic app](../../src/causeway/templates/healthcare/app.py) also
registers those words as a fixed reminder. Try that separate path on a
fresh clinic. Check the local portal record after a repeat.

```python run
from visits.facts import Clinic

portal = Clinic()
reminders = Platform.build(clinic_app(portal)).begin(
    principal=message.principal, workload=WorkloadIdentity("visits", "1", "laptop"),
    purpose=message.purpose, subject=message.arguments["patient_id"],
    capabilities=frozenset({"say.reminder"}),
)
first = reminders.say("reminder", channel="portal")
again = reminders.say("reminder", channel="portal")
print(first.action_id == again.action_id)
print(list(portal.reminders.values()))
```

```text output
True
[('PT-1001', 'Please arrive ten minutes early.')]
```

Without `deliver`, a statement just returns words to your app. With
it, the callback receives the request (intent), the credential (grant)
and the rendered text. After a verified send the app can also receive
the reply. Use
the supplied key. Return a `CapabilityResult` with a nonblank
`external_ref`. The built-in verifier checks the reference. It cannot
tell whether a patient read the reminder.

For a timeout, the sender can provide `reconcile(intent, key)`.
Recover the original reference. A bare yes leaves the send
[unverified](../../tests/test_speech.py). Investigate before sending
anything else.

## What actually went out

```python run
print(reply.report().text())
print(run.report().text())
```

```text output
Refused. Not done. (act_01MAXB2BJVEEM2GTVRCF6B02RV)
Give opening hours. Done. (act_01MAXB2BJJJXT52EF88WJCYM30)
Refund part or all of an order. Done. (act_01MAXB2BJPW153DZXTANQ1QGS7)
Confirm the verified refund. Done. (act_01MAXB2BK0PQBPR0TZYY4NFPYC)
Quote a reviewed public document. Done. (act_01MAXB2BK34F1RX960Q76KP6SR)
```

The first line is the early refusal in the second run. The remaining
lines come from the original run. “Done” for a reply without a sender
means the guard prepared words for display. For the
[full report](../how-it-works/reports.md), check later history too.

Show `Said.text` only to the intended reader. Give `Said.for_agent`
to the model so protected slots stay masked. Choose the clearance of
each channel. Allow `text` in policy and in the credential grant.
A statement can also require its own approval.

A matching repeat can confirm a recorded send across builds without
another delivery. The [run](../../src/causeway/sdk/run.py) may return
`[withheld]` when it cannot release the words, for example after a
change of role. Do not send again.

Keep a copy of the exact message in the sender's records. Use that copy
to check what went out.

[All pages](../index.md) · [Connect your systems](connect-your-systems.md)
