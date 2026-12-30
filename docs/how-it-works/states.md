# The states of an action
<a name="level-4-the-states-of-an-action"></a>

For builders, operators and auditors investigating a request. What can happen
next to this action, and when is it safe to try again?

A yes leaves the request waiting until someone resumes it. If a call
may have started, check the original record before asking for another
change.

![One request can wait, start or close. A person can confirm delivery while the result remains unverified.](../charts/l4-states.svg)

Find the action id before asking the agent to repeat anything. A
[workflow](runtime.md) can stop at a step while its action is still running.
Check the [action record](../reference/store.md) and the
[action owner](../../src/causeway/life/action.py). Its `apply` function reads one
event at a time. The store checks rights, time, limits and the key under its lock.
The state shown to callers follows from the facts left by those events.
The advice column describes what to do if work stops at that point.
Give up means stop asking for that effect, including after success.
A [change of form](../guides/releases.md) can require a new key.
Only the worker that closes the incompatible question can give that
instruction, after checking that the earlier action never started and
no other attempt holds the key.

<!-- fact:action.table -->

| From | Event | To | Requires | What happens | Advice |
| --- | --- | --- | --- | --- | --- |
| `empty` | `propose` | `proposed` | live | The request takes its key. | ask a person |
| `proposed` | `ask` | `waiting` | live | A person must answer the question. | wait |
| `proposed`, `waiting` | `deny` | `denied` | live | A final refusal closes the request. | give up |
| `waiting` | `expire` | `stale` | live | The question no longer applies. | ask again with the same key |
| `proposed`, `waiting` | `start` | `started` | live | Admission spends the approval once. | ask a person |
| `started` | `interrupt` | `unknown` | live | The worker stopped without an answer. | ask a person |
| `started`, `unknown` | `absent` | `not_executed` | absent | There is proof that nothing happened. | ask a person |
| `started`, `unknown`, `unverified` | `pass` | `succeeded` | pending_yes | The check confirmed the effect. | give up |
| `started`, `unknown`, `unverified` | `read` | `succeeded` | pending_yes | The read needs no further check. | give up |
| `unknown`, `unverified` | `delivered_fail` | `unverified` | positive | Delivery is confirmed and the check failed. | ask a person |
| `unknown`, `unverified` | `delivered_pending` | `unverified` | pending_yes | Delivery is confirmed and the check has no answer. | ask a person |
| `started`, `unknown`, `unverified` | `fail` | `unverified` | clear | A failed check cannot be passed later. | ask a person |
| `started`, `unknown`, `unverified` | `unanswered` | `unverified` | pending | There is a report but no verdict. | ask a person |
| `started`, `unknown`, `unverified` | `report` | Same | clear | Keep the first report while the worker checks it. | ask a person |
| `unknown` | `yes` | `unverified` | compatible | Delivery alone does not pass a check. | ask a person |
| `unverified`, `succeeded` | `yes` | Same | compatible | Keep the delivery confirmation. | ask a person |
| `unknown`, `unverified`, `not_executed` | `no` | Same | compatible | Keep the negative answer until the lookup closes. | ask a person |
| `unknown`, `unverified`, `succeeded`, `not_executed`, `started` | `conflict` | `unverified` | live | Incompatible answers need a fresh human decision. | ask a person |
| `unknown`, `unverified`, `not_executed` | `late_fail` | `unverified` | clear | A failed verdict survives the worker without taking the current claim. | ask a person |
| `unknown`, `unverified`, `succeeded`, `not_executed` | `opposed` | `unverified` | live | The two checks disagree. Keep the failure and ask a person. | ask a person |
| `unknown`, `unverified` | `claim` | Same | free | One worker takes the lookup. | ask a person |
| `unknown`, `unverified` | `takeover` | Same | claimed | A new worker or a person replaces the lost lookup. | ask a person |
| `unknown`, `unverified` | `release` | Same | claimed | The worker releases its lookup. | ask a person |
| `unknown`, `unverified` | `abandon` | Same | claimed | A stopped lookup may still answer. | ask a person |
| `unknown`, `unverified` | `vote` | Same | unsettled | A first no keeps the key. | ask a person |
| `unknown`, `unverified` | `settle_yes` | `unverified` | unsettled | A person confirms delivery without passing the check. | ask a person |
| `unknown`, `unverified` | `settle_no` | `not_executed` | unsettled | Enough people confirmed that nothing happened. | ask a person |
| `denied`, `stale`, `succeeded`, `unverified`, `not_executed` | `erase` | Same | closed | Erase the detail and refuse all later changes. | give up |

<!-- /fact -->

A live action still has its detail. A clear answer has no dispute. A pending check
has no verdict. A compatible answer agrees with every definite answer since the
last settlement. A free lookup has no worker. A claim belongs to one worker.
Settlement needs an unresolved action without a live lookup. A closed action can
lose its detail once retention permits it. Nothing changes after erasure.

A [statement](../guides/say-something-to-a-customer.md) must match the recorded outcome.
After a person confirms delivery without verification, the [report](reports.md) says
“Landed, unverified, settled by a person”.

While one action waits, its workflow step or `run.act` handle can read and return a compiled
reply without a sender. It cannot start or queue another change to an outside record. Independent tool calls in
a session may wait for separate approvals. Once the run ends, helpers stop too.
You can still read `run.report()`. Begin a new run to do more work.

## What an undo changes

A separately checked undo can change the report. It leaves the original state and receipt alone.
A new statement about the original action requires `none`. A later request
can also block a statement that the original never ran. For example, if a
refund expires and a replacement now holds its key, check the replacement
before saying no money went out. [Both checks](../../src/causeway/contracts/store.py)
can give the protected reason `wrong_outcome`.

| `ReportLine.undo` | What the report says for a completed action |
|---|---|
| `none` | Done |
| `part` | Done, later undone in part |
| `all` | Done, later undone |
| `open` | Done. An undo is still open |
| `unclear` | Done. A later undo may mean this one |

The [undo calculation](../../src/causeway/contracts/store.py) follows starts
in order within the tenant and subject. It uses both the link stored then
and the one declared today. A cancellation added this week can undo last
week’s booking. A waiting undo has no effect. Doubt about delivery or
a failed check can leave an undo open.

**Which booking?** A cancellation can identify a booking by its
`external_ref` or a matching named output. If the booking promised an id
and never returned it, a slot number cannot take its place. The answer
can be `unclear`. Compare the [ambiguous cases](../../tests/test_undo.py).

When both actions bind the same resource argument, compare the resources.
With different names, equal resources can match only when no output of
the required name was promised and no reference is on file. The [comparison](contracts.md#which-spelling-counts) can group case
variants and leading zeros in ASCII digit groups.

**Which payment?** A refund names the original receipt’s `action_id` in
`return_of`. The payee, amount and bank reference alone cannot identify
a payment. Two payments of 50 to one payee each have their own balance.
Return 5 against the second and only that line shows `part`. Return its
remaining 45 and it shows `all`. A further cent against it is refused
even when the first 50 is still out. These balances survive disposal.

[Declare the refund](../guides/build-a-capability.md#return-part-of-a-payment)
and use the same rule for a loan measured in units.

## The key

For a direct `run.act` call, keep a stable [idempotency key](contracts.md#which-request-holds-the-key) for each intended
effect, even across runs. The guard ties it to the application and environment,
tenant, principal, subject and capability, including its former names. A colleague using the
same key asks for a different action.
For “once per invoice, whoever asks”, use a count limit on the
invoice or check a record fact. Enforce the rule at payment too.

The [tool adapter](../../src/causeway/adapters/tools.py) keeps ordinary
call numbers local to the run. Reusing the call id in another run can
therefore start new work. Compiled statements derive their own keys.
See [what each comparison includes](contracts.md).

A matching repeat with the explicit key can finish a wait after a new
sign-in or return a stored result.
For a [repeat after a restart](../decisions/0015-tokens-and-a-mark-on-the-run.md#what-it-costs)
send the original words even if the tokens are gone. A different token
can only be compared while the run still knows what it means.
Only the proposing run can resume by action id alone. A different run
using the same transaction key can learn the status and action id.
It gets no private output or external reference, even if it finishes
the approved request. The same restriction applies after the run ends
or uses up its allowance. An extra role or entitlement need not block a
repeat. The caller still needs the rights for the approved work to run.
A token and a guessed value are different requests. When a different request reaches the held key, the guard catches
`KeyConflict`. A direct caller gets `PolicyDenied` with the public code
`invalid_request` and a message that the request differs. A subject outside the run can fail earlier with
`not_permitted`. [Try a changed fee](contracts.md#try-a-repeat-and-a-conflict). Disposal keeps keyed tags for
that comparison. A matching repeat after disposal gets no old output.

A certain non-effect can free the key for the same request. A human
refusal still stands. Never change keys to bypass an open or unknown request.
The [guard](../../src/causeway/gateway/transaction_guard.py) can close a
stranded proposal older than <!-- fact:proposal.minutes -->5<!-- /fact --> minutes.
A read has no effect key. A waiting read can resume in the same run with
fresh checks.

## After a person says no

A [no](../../tests/test_people.py) closes the waiting action in the vote
transaction. In that run, repeating the refused request with a fresh key
gives `denied`. The same key keeps the no across sign-ins.
Changing the arguments under that key gives a conflict. Neither opens another approval. A repeat of an already
paid request under its own key still finds the payment.

Expiry alone does not move the row. On a sweep or when the caller
resumes an expired request, the guard can close it as `stale`. This
does not count as a no.

With a fresh key, a changed request or a new run can reach a reviewer. The [packet](approvals.md)
shows each no’s date and age, the reason given and which fields changed.
It includes the last 30 days and older noes on this part of the same case. The tenant, capability (including declared former names), subject and
resource must match. Subjects use the [party comparison](contracts.md#which-spelling-counts). Different requesters can therefore share a history for the same record.
Resource ids compare as they do for [limits](decision.md#money-over-time).
With neither subject nor resource, the requester and arguments must match.

Three noes in 24 hours in that scope stop another ordinary request for approval with `limit_reached`.
A [declared emergency](decision.md#emergencies) can still reach a reviewer
with the earlier noes in the packet. Only refusals before the action count.
After the first no in that window the store refuses to open a request
if the same run or requester already has a live one short of votes
in that scope. Even a previously approved request can lose a vote to expiry. Another requester can still ask. Waiting
requests never count toward the three.

Reasons are cleaned before signing. Old signatures stay intact when
a packet hides a character for display. [Disposal](../guides/disposal.md)
can leave the date of the refusal without its reason or arguments.

## How a handler reports failure

Raise `NotExecuted` only when certain the call made no change. A timeout is uncertain.
Other handler errors leave the outcome unknown. A verifier that cannot confirm a returned
result leaves it unverified. Neither frees the key.

A [read that binds a subject](../../tests/test_guard_results.py) must return
the actual subject. Unless the app declares just one tenant, a read must
identify the tenant too. A mismatched read stops before release. A write may already have changed the
wrong record when its handler returns. Enforce ownership in the other system too.

## Getting out of unknown

[Reconciliation](../../src/causeway/gateway/transaction_guard.py) can ask the
other system about the original key. It runs no handler. Use the capability
version that ran or one that declares it can reconcile that version.

| Answer | What the guard does |
|---|---|
| A recovered `CapabilityResult` | Check the returned record and verify the effect |
| `True` | Check delivery using any saved fields. The lookup supplied no new fields |
| `False` | For an unknown call with no contrary evidence, record `not_executed`. After a reply, absence alone cannot undo it |
| `None` | Keep the doubt open unless a pending check can now be resolved with saved fields |

The first valid reply owns the report of what was sent. It is saved before the
verifier runs. If none was kept, one complete lookup can be the first. A later
reply is kept beside it as `tool.reply_observed`. It never fills in a detail
the first one left out.

Only one worker can look up an action at a time. Until it answers, another
lookup, a settlement and a repeat all wait. If that worker died,
[say so](crash-and-recovery.md#a-lookup-that-never-answered).

The store saves each definite lookup answer before the verifier runs, even
when the handler already supplied a report. A timeout leaves the last answer
in place. A yes and a no about the same request conflict in either order.
A different reference, field report or value for the same returned field
can also expose a conflict after a failed check.

If two answers contradict each other, the guard keeps both and holds the key.
The action becomes `unverified` with the protected reason `conflicting_reply`.
Further lookups are refused. A person has to
[settle it](#when-a-person-has-checked-the-record), also if a person settled it before.
The last settlement counts, and the record shows them all.

If an earlier attempt receives a late yes after a retry, the earlier attempt becomes
`unverified`. The retry keeps its receipt and key. No further attempt may start
under that key until a person settles the dispute. A yes followed by an interrupted
check also means `unverified`. Delivery alone cannot pass the check.

A verifier outage can leave a check pending. Reconcile again to retry it.
If saving a verdict fails twice, the guard tries to save that verdict with
the pending reply. Recovery uses the saved verdict. If the store accepts
no write, recovery may still have to ask again.
A [missing reference](../../tests/test_limit_key.py) can also leave a check
pending. A recorded failure stands even when a lookup confirms delivery.
While that failure is unresolved, reconciliation raises
`OutcomeUnknown`. A workflow step can stay blocked until settlement. The [block on other payments](decision.md#money-over-time)
depends on whether delivery is still in doubt.

### When a person has checked the record

Use the original [approval terms](approvals.md#who-counts) and exclusions.
An eligible reviewer other than the requester can check independent
records and use [`platform.approvals.settle`](../../src/causeway/human/decisions.py).
Record the reason and the evidence consulted. A timeout proves neither answer.

- For a single call use `False` only with proof that nothing happened.
  Once the [quorum](approvals.md#who-counts) agrees, `not_executed` frees the key and the total.
  Any new proposal needs fresh checks and any required approval.
- Use `True` to record delivery. One person can do this. A single call stays
  `unverified`. A failed check leaves `verified=False`. If no check said no,
  `verified` stays `None`. Only a pending check can still pass before disposal.

After a person confirms delivery, the step can continue with the recorded
receipt. For an unverified single action, a repeat returns no output.

Both `unknown` and `unverified` can count toward limits inside the window.
Payments still in doubt can block a new key even after that window.

[All pages](../index.md) · [Crash and recovery](crash-and-recovery.md) · [Back to one action](3-one-action.md)
