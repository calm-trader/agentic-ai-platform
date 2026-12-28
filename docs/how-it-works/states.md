# The states of an action
<a name="level-4-the-states-of-an-action"></a>

For builders, operators and auditors investigating a request. What can happen
next to this action, and when is it safe to try again?

A yes leaves the request waiting until someone resumes it. If a call
may have started, check the original record before asking for another
change.

![A proposal may wait, close or start. A lookup can recover a lost result. A person can confirm delivery of the last item without verifying it.](../charts/l4-states.svg)

Find the action id before asking the agent to repeat anything. A
[workflow](runtime.md) can stop at a step while its action is still running.
Check the [action record](../reference/store.md) and the
[event for each move](../../src/causeway/contracts/store.py).

| State | What is known | Outcome for a statement |
|---|---|---|
| `proposed` | The request is on file | Waiting |
| `waiting` | The action needs votes or a resume after approval. The handler has not started | Waiting |
| `started` | The start is recorded. The handler may still be running | Outcome unknown |
| `succeeded` | A read succeeded or delivery is recorded, including a whole list | Done for a successful read or a verified effect. Otherwise outcome unknown |
| `part_done` | Delivery stopped part way through the list | Partly done if every delivered item passed its check. Otherwise outcome unknown |
| `unverified` | A check failed or delivery still needs verification | Outcome unknown |
| `unknown` | The answer was lost or a start was left unfinished | Outcome unknown |
| `denied` | The proposal was refused or closed before start | Not done |
| `stale` | A waiting request expired, the run ended or a check no longer holds | Not done |
| `not_executed` | No effect landed, or a read returned the wrong record and released nothing | Not done |

A [statement](../guides/say-something-to-a-customer.md) must match the recorded outcome.
Both `succeeded` and `part_done` need a verified receipt before a statement can
say how many items were done.
After a person confirms delivery without verification, the [report](reports.md) says
“Landed, unverified, settled by a person” for a single action. For a list that
stopped before its end the same case reads “Partly done, unverified,
settled by a person”.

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

**How much came back?** For a list, match delivered items. Separate undos
can cover the whole list. For payments in the same currency, add the
returns. If several payments match, a partial return can be shared without
assigning it to a particular payment. When returns cover the total, each
shows `all`.

## The key

For a direct `run.act` call, keep a stable [idempotency key](contracts.md#which-request-holds-the-key) for each intended
effect, even across runs. The guard ties it to the application and environment,
tenant, principal and capability, including its former names. A colleague using the
same key asks for a different action.
For “once per invoice, whoever asks”, use a count limit on the
invoice or check a record fact. Enforce the rule at payment too.

The [tool adapter](../../src/causeway/adapters/tools.py) prefixes an ordinary
effect’s call id with the run id. Reusing the call id in another run can
therefore start new work. Compiled statements derive their own keys.
See [what each comparison includes](contracts.md).

A matching repeat can resume a wait in the original run or return a stored
result.
For a [repeat after a restart](../decisions/0015-tokens-and-a-mark-on-the-run.md#what-it-costs)
the guard can recognise the saved form in the original run even if
its tokens are gone.
A different run can learn that the effect happened without receiving the original output.
A token and a guessed value are different requests. When a different request reaches the held key, the guard catches
`KeyConflict`. A direct caller usually gets `PolicyDenied` with
`invalid_request`. A subject outside the run can fail earlier with
`not_permitted`. [Try a changed fee](contracts.md#try-a-repeat-and-a-conflict). Disposal keeps keyed tags for
that comparison. A matching repeat after disposal gets no old output.

Only `denied`, `stale` and `not_executed` release a key.
The [guard](../../src/causeway/gateway/transaction_guard.py) can close a
stranded proposal older than <!-- fact:proposal.minutes -->5<!-- /fact --> minutes.
A read has no effect key. A waiting read can resume in the same run with
fresh checks.

## After a person says no

A [no](../../tests/test_people.py) closes the waiting action in the vote
transaction. In that run, repeating the refused request with a fresh key
gives `denied`. Changing the arguments but reusing its refused key also
gives `denied`. Neither opens another approval. A repeat of an already
paid request under its own key still finds the payment.

Expiry alone does not move the row. On a sweep or when the caller
resumes an expired request, the guard can close it as `stale`. This
does not count as a no.

A changed request with a fresh key, or a new run, can reach a reviewer. The [packet](approvals.md)
shows the number of noes in the last 30 days, when they came, the reasons given
and which fields changed. The tenant, capability (including declared former names), subject and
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

## What a stop does to a list

A [declared list](lists.md) has a maximum size and a reconciler. Check each
id against the record or have a person review the ordered list.

Any approval covers the whole list in order. A count limit counts one action. The guard sends
one id at a time with its index and its own key. It verifies the item and records progress before
calling the next. A stop cannot recall an item already in flight.

If a stop prevents the first call after start, the result is `not_executed`.
If a [switch stops a list](../../tests/test_guard_items.py) after a verified
prefix, the result is `part_done`. It holds the key and counts toward limits.
Propose the unsent items as a new action with a new key and any required
approval. A repeat cannot finish the list.

## Getting out of unknown

[Reconciliation](../../src/causeway/gateway/transaction_guard.py) can ask the
other system about the original key. It runs no handler. Use the capability
version that ran or one that declares it can reconcile that version.
For an unsettled list it asks only about the first item without a recorded success, if one remains.

| Answer | What the guard does |
|---|---|
| A recovered `CapabilityResult` | Check the returned record and verify the effect |
| `True` | Check delivery using any saved fields. The lookup supplied no new fields |
| `False` | For an unknown call with no contrary evidence, record `not_executed` or keep the confirmed prefix as `part_done`. After a reply, absence alone cannot undo it |
| `None` | Keep the doubt open unless a pending check can now be resolved with saved fields |

A verifier outage can leave a check pending. Reconcile again to retry it.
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
- For a list, settle only the item in doubt. Later items were never sent.
  Delivery determines the state. It is `part_done`, `succeeded` if all landed
  or `not_executed` if none did. The receipt and replay count only verified
  items in `items_done`.

In the [loan example](../../tests/test_guard_items.py) a person confirms
the second item of three. The count stays at one until its check passes.
If the person instead establishes that the second item never landed, only
the verified first item remains. The list is partly done.

After a person confirms delivery, the step can continue with the recorded
receipt. For an unverified single action, a repeat returns no output.

Both `unknown` and `unverified` can count toward limits inside the window.
Payments still in doubt can block a new key even after that window.

[All pages](../index.md) · [Crash and recovery](crash-and-recovery.md) · [Back to one action](3-one-action.md)
