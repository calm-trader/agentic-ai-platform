# Say something to a customer

| What the customer needs | Choose | Who supplies the words |
|---|---|---|
| Opening hours | `run.say("hours")` | Your team |
| How much was refunded | A statement about one action | Your team writes the sentence. The record fills the slots |
| The exact returns policy | `run.quote(citation)` | The reviewer of a public document |
| A personal explanation | A message with `Text.FOR_A_PERSON` | A writer proposes it. A person normally checks it before it goes |
| An account of this run | `run.report()` | The platform reads stored actions, outcomes and early refusals |

Start with the narrowest choice that says what you mean. "We requested
a refill" and "the pharmacy filled it" need different evidence. A model
can choose the wrong sentence, even when every word is true.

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

The platform compiles each statement into a message capability.
Name it in the pack and the run. A fixed statement has no `about`
and takes no action id. It stays true only if someone maintains it.

## A value from the record

Look in `shop/app.py`. The starter declares `about="refund.issue"` and
`text="We refunded {amount} {currency}."`. The default is `When.DONE`.
While an action waits for approval the run may read and reply.
Use a statement with `When.WAITING` and no delivery callback to
explain the wait. Another effect cannot start or wait for approval.
Here a second run about the same customer tries to confirm too early.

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

The guard checks the source capability, tenant, subject and outcome.
An effect needs a verified success for `DONE`. A read older than five
minutes is stale. The guard checks again after a wait.

The platform checks slots against the source and the chosen outcome
at build time. Only a list can use `When.PART_DONE`. A missing value at run time still stops the message.

| Slot | Where the value comes from |
|---|---|
| `amount`, `currency` | The bound amount and its currency. The run's bounds apply. A confirmation spends nothing |
| `resource` | The bound id. It must have no white space and fit in 128 characters |
| `items` | The length of the proposed list, even while it waits |
| `items_done` | The verified count for a list with `When.DONE` or `When.PART_DONE` |
| A named output | A declared output on a `When.DONE` receipt |

For a named output give a full pattern, for example
`slots={"deadline": r"\d{4}-\d{2}-\d{2}"}`. A name can contain spaces.
Allow at most 80 characters. Braces, controls, line breaks and detected
links stop the message. A date can fit the pattern and still be wrong.

Only an [undo answer](../how-it-works/states.md#what-an-undo-changes) of `none` lets you cite the action.
Even a partial return or a cancellation still in doubt can stop the statement.
A cancellation outside the guard can go unnoticed.

One statement cites one action. For two sources use two statements.
For other outcomes choose `When.WAITING`, `When.NOT_DONE`,
`When.PART_DONE` or `When.UNKNOWN`. Never describe an unknown payment as unpaid.

Before saying `When.NOT_DONE`, check for a later request. The guard
refuses the statement if the same key was used again, or the same
capability was asked again for the same subject, resource and written
arguments. This includes a request still waiting for review. If every
retry also came to nothing, the statement is allowed. Otherwise cite
the later action. The first line reads “Not done. Asked again later.”
and `ReportLine.retried` is true.

### One delivery

For the same principal, `run.say`, `dispatch` and the MCP server use the
statement, cited action, channel and subject as the key across runs.
Changing a tool call id cannot resend a confirmation. Words that cite no
action go out once in each run, so a later conversation can use them again.
For an intentional copy, trusted code can give `run.say` a new `key`.
Keep it stable on retry.

Two partial refunds of one order can each have a confirmation.
A `LimitScope.RESOURCE` count on the statement counts deliveries for
the cited action's resource. A limit of one per day on the order
would block the second confirmation that day.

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

The reply is the whole chunk. Its citation must resolve to exactly one
public page for this tenant or `SHARED`. The purpose must fit. It may
have no label, subject, resource or required entitlements. Review must
still be current on the UTC date. Check the wording yourself before
setting `reviewed_until`. The date cannot prove a review happened.

Two pages visible to one tenant cannot share a citation. Give each
a distinct id or source version before loading them. Another tenant's
private citation and a missing citation both give `no_such_source`
in the evidence. The agent cannot tell them apart.

Loading a revision leaves the older page live. To retire one, have a
`platform-approver` sign in and call
`platform.retrieval.withdraw(page.citation(), person=editor, reason="The return period changed")`.
The store records who and why. Retrieval and quotation exclude that
citation for the editor's tenant, even on a shared page. Give the
replacement a new version. Withdrawal cannot recall an earlier answer.

## A letter someone reads

Use a separate capability for prose. In a second terminal in the same
folder, create the visit starter. Continue in the Python session above.

```console run
$ causeway init visits --profile healthcare | sed -n 1p
wrote visits/README.md
```

Open `visits/capabilities.py`. The message touches `MESSAGE`. Its body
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

Check [which typed parts need review](../how-it-works/decision.md#when-a-person-decides).
For fixed alternatives register separate statements.

Leave this request waiting. A reviewer should check the recipient,
the text, link hosts and [possible links](../how-it-works/data.md#patterns-and-links)
before voting. Check any marked joiners in the text too. Send exactly the approved words
to the address held on file. A person can miss an error. A
[waiver](write-a-policy-pack.md#when-a-vote-may-be-waived) can remove
the built-in review. Here the healthcare profile also requires a vote
at R3, so the message still waits. Where no other rule requires review,
the message can go out without a vote. Even a vote proves only that
the packet was opened and approved.

## What actually went out

```python run
print("Actions for the early refusal:", len(reply.report().lines))
print(run.report().text())
```

```text output
Actions for the early refusal: 1
Give opening hours. Done. (act_01MAKB7FB7EHPC3W2KE7ZZPE9Z)
Refund part or all of an order. Done. (act_01MAKB7FBBEYF957017YJP2SCN)
Confirm the verified refund. Done. (act_01MAKB7FBKDS7CC25QDTSHM4GB)
Quote a reviewed public document. Done. (act_01MAKB7FBN16EFDV7ME3KCZRWX)
```

The report takes no text. It uses the summary and version stored
when each action was proposed. A recorded refusal before proposal
gets a line saying “Refused. Not done.” without the submitted values.
Read `ReportLine.undo` for [what happened later](../how-it-works/states.md#what-an-undo-changes).
`ReportLine.undone` is true only for `all`. For a list settled by a person,
the count excludes an item until the verifier confirms it. A missing check
or a no on a delivered item gives `When.UNKNOWN` even for a partial list.
Check who may see the summaries and ids before displaying them.

For a reply, show `Said.text` only to the intended reader. Return
`Said.for_agent` to the model so protected slots stay tokenised. A
statement without `deliver` produces a reply here. It does not prove
delivery to a customer's device. For an external send, the callback gets
the intent, grant and rendered text. Return an external reference.
Without one the guard cannot verify delivery.

Allow `text` in both policy and the credential grant. If every path
excludes it, the app cannot start. The guard checks permission before
sending. A repeat about the same action can return the confirmation across
builds without another delivery. The guard checks the source and current
permissions again. A repeat can confirm a recorded delivery but return
`[withheld]` if it cannot release the words. Do not send again.

Compiled statements can speak even after a sensitive read because
their words come from the template and checked slots. Set the right
class on each channel. An explicit approval on the statement asks
for review. Rules and labels can require it too.

If your interface displays raw model output, it bypasses these checks.
[Connect your systems](connect-your-systems.md) · [All pages](../index.md)
