# Level 4: the states of an action

![A proposal can wait, be denied or start. After start there are five outcomes. A verifier that was unavailable can answer later. A failed check stands even if delivery is confirmed.](../charts/l4-states.svg)

The store checks each move against [one table](../../src/causeway/contracts/store.py). A stored
action can finish with only part of a list done. An uncertain action stays open.

| State | What is known | Wording for a statement or report |
|---|---|---|
| `proposed` | The request is on file | Waiting |
| `waiting` | A person must decide. The handler has not started | Waiting |
| `started` | The start is recorded. The handler may still be running | Outcome unknown |
| `succeeded` | A read succeeded or an effect was confirmed | Done for a successful read or a verified effect |
| `part_done` | Delivery stopped part way through the list | Partly done if every delivered item passed its check. Otherwise outcome unknown |
| `unverified` | A check failed or delivery still needs verification | Outcome unknown |
| `unknown` | The guard lost the answer or recovered an unfinished start | Outcome unknown |
| `denied` | The proposal was refused or closed before start | Not done |
| `stale` | A waiting request expired, the run ended or a check no longer holds | Not done |
| `not_executed` | No effect landed, or a read returned the wrong record and released nothing | Not done |

A [statement](3-one-action.md#words-to-a-person) must match the recorded outcome.
Both `succeeded` and `part_done` need a verified receipt before a statement can
say how many items were done.
After a person confirms delivery without verification, the report says
“Landed, unverified, settled by a person” for a single action. For a list that
stopped before its end it says “Partly done, unverified”.

While one action waits, its workflow step or `run.act` handle can read and return a compiled
reply without a sender. It cannot start or queue another effect. Independent tool calls in
a session may wait for separate approvals. Once the run ends, helpers stop too.
You can still read `run.report()`. Begin a new run to do more work.

## What an undo changes

A later undo can change the report. It leaves the original state and receipt alone.
Only `none` allows a new statement about the original action. For any other answer
the guard records `wrong_outcome` and tells the operator why.

| `ReportLine.undo` | What the report says for a completed action |
|---|---|
| `none` | Done |
| `part` | Done, later undone in part |
| `all` | Done, later undone |
| `open` | Done. An undo is still open |
| `unclear` | Done. A later undo may mean this one |

The guard compares starts in order, even if confirmation came later. It looks for the
undo in the same tenant for the same subject. It uses both the recorded relation
and the one declared today. A cancellation added this week can undo last week's
booking. If the action binds a subject, its undo must bind one too. A waiting undo has no effect. A started undo stays open
while delivery is in doubt. Known delivery counts unless a check said no. In that
case the undo stays open even if a person confirms delivery.

For each id on the undo, the guard looks first for a matching `external_ref`
or a declared output named like the undo's resource or list argument.
A whole number counts as its digits. A Boolean never counts as an id.
Case and leading zeros in digit groups do not matter.

Suppose a visit binds a slot and its cancellation binds “booking_id”.
A different booking id on file rules that visit out. A missing id can leave
the answer `unclear`, even if a lookup confirmed delivery. The slot cannot
stand in for a promised booking id, even if the values happen to match.
The gate names pairs with different bindings and no matching output.

When both actions bind the same resource argument, compare the resources.
With different names, equal resources can match only if the action declared
no output of the required name and has no reference on file.

One return can end two loans of the same tool. If both actions bind only
the subject, a cancellation can match one booking. With two bookings still in effect,
the answer is `unclear`. The gate warns about this. Return an id for each booking.

For a list, count only the items that landed. One undo can cover several items,
and separate undos can cover the whole list. For amounts in the same currency,
add the returns. If several payments match, the report shows a partial return
without assigning it to a payment. When the returns cover the total, each is
`all`. A missing id or an amount missing from an older record can leave the answer `unclear`.

## The key

Every effect needs an idempotency key. The guard ties it to the application and environment,
tenant, principal and capability, including its former names. A colleague using the
same key asks for a different action.
Use a resource limit or fact for “once per invoice, whoever asks”.

A repeat with the same arguments can continue a wait in the original run or return a stored result.
For a [repeat after a restart](../decisions/0015-tokens-and-a-mark-on-the-run.md#what-it-costs)
the guard can recognise the original request even if its tokens are gone.
A different run can learn that the effect happened without receiving the original output.
A token and a guessed value are different requests. A held key used for a different
request or subject gives `idempotency_key_conflict`. Disposal keeps keyed tags for
that comparison. An exact repeat after disposal gets no output.

Only `denied`, `stale` and `not_executed` release a key. A stranded proposal can be closed
after five minutes. A read has no effect key. A waiting read in the same run can resume
with fresh checks.

## After a person says no

A no closes the waiting action in the vote transaction. In the same run, repeating
the same capability and arguments for the same subject and purpose gives `denied`,
even with a fresh key. Reusing that capability's refused key for a changed
request also gives `denied`. Neither opens another approval. A request that expires without
a no becomes `stale` and does not count as a no.

A changed request with a fresh key, or a new run, can reach a reviewer. The packet
shows the number of noes in the last 30 days, when they came, the reasons given
and which fields changed. The tenant, capability, subject and resource must all
match. Two people can ask for the same tool without sharing their histories.
Resource ids compare as they do for [limits](decision.md#money-over-time).
With neither subject nor resource, the requester and arguments must match.

Three noes in 24 hours stop another request for approval with `limit_reached`.
A [declared emergency](decision.md#emergencies) can still reach a reviewer
with the earlier noes in the packet. Only refusals before the action count.
After the first no in that window, each run and each requester can have one
unanswered request in that scope. Another requester can still ask. Waiting
requests never count toward the three.

In a reviewer's reason, line breaks and tabs become a space. Hidden characters
are removed before signing. A reason with nothing readable left must be rewritten.
An old vote keeps its signature. The packet shows `[hidden character]` where
it hides a character from an old reason. After disposal it shows the date of
the no without the reason or the old arguments.

## How a handler reports failure

Raise `NotExecuted` only when certain the call made no change. A timeout is uncertain.
Other handler errors leave the outcome unknown. A verifier that cannot confirm a returned
result leaves it unverified. Neither frees the key.

A personal read must return the actual subject. A read across tenants must also identify
the tenant. A mismatched read stops before release. A write may already have changed the
wrong record when its handler returns. Enforce ownership in the other system too.

## What a stop does to a list

Bind `items` to a required list of ids with a pattern. Set `max_items` and a reconciler.
Use `resolves` on the list to check each item against the subject and parent record.
Without it a person must review the list in order. The guard refuses oversized lists
and duplicate ids, ignoring case and leading zeros in each group of digits. Lists cannot be reads, move money or return output fields.

The approval covers the whole list in order. A count limit counts one action. The guard sends
one id at a time with its index and its own key. It verifies the item and records progress before
calling the next. A stop cannot recall an item already in flight.

If a stop prevents the first call after start, the result is `not_executed`. If two of five
finished and the third was never sent, the result is `part_done` with `items_done` equal to two.
This is final. It holds the key and counts toward limits. Propose the remaining three as a new
action with a new key and any required approval. A repeat cannot finish the list.

## Getting out of unknown

`platform.guard.reconcile` asks the other system about the original key. It runs no handler.
For an unsettled list it asks only about the first item without a recorded success, if one remains.

| Answer | What the guard does |
|---|---|
| A recovered `CapabilityResult` | Check the returned record and verify the effect |
| `True` | Delivery is known. Run the same checks with an empty result |
| `False` | Only without a reply, record `not_executed` or keep the confirmed prefix as `part_done`. After a reply, record that the lookup found nothing |
| `None` | Keep the doubt open unless a previously unavailable verifier now answers |

An unknown action can succeed after both checks pass. A verifier outage leaves the action unverified. Reconcile again to retry the check.
For a list, count a recovered item only if it passes. A confirmed prefix
shorter than the list gives `part_done`. The guard never runs the rest.

A failed check stands. Even when a lookup confirms delivery and the receipt notes
include `landed`, the action stays `unverified` and the guard raises `OutcomeUnknown`.
The step stays blocked until a person settles it. This is separate from the
[block on other payments](decision.md#money-over-time).

A person with approval authority who did not request the action can check independent
records and call
`platform.approvals.settle(action_id=action_id, person=reviewer, happened=False, reason="Checked the full signed ledger", now=platform.clock())`.

- Use `False` only with proof that nothing happened. Once the quorum agrees,
  `not_executed` frees the key and the total. A step repeating a call that was
  in doubt can then make a new proposal, with fresh checks and approval.
- Use `True` to record delivery. One person can do this. A single action stays
  `unverified`. A failed check leaves `verified=False`. If no check said no,
  `verified` stays `None`. Reconciliation can still verify the result before disposal.
- For a list, settle only the item in doubt. Later items were never sent.
  Delivery determines the state. It is `part_done`, `succeeded` if all landed
  or `not_executed` if none did. The receipt and replay count only verified
  items in `items_done`. If a person confirms item two of three, the count
  stays at one until the check passes. A no keeps it at one. The report
  and tool answer distinguish a no from a check that has yet to answer.
  If the person says item two never landed, the verified first item alone
  can be reported as partly done.

The evidence records each person and reason. Before refusing another effect,
the run checks whether someone else has resolved the pending action. After a person
confirms delivery, the step can continue with the recorded receipt. If the single
action is still `unverified`, the receipt returned on repeat has no output.

Both `unknown` and `unverified` count toward limits inside the window.
Payments still in doubt can block a new key even after that window.

[Crash and recovery](crash-and-recovery.md) · [Back to one action](3-one-action.md)
