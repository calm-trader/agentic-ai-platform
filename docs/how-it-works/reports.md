# Read a run report

For builders and auditors. What can a run report say after delivery, an undo or a refusal?

![Events supply early refusals, actions supply results and later history can add an undo. The original result stays on the line.](../charts/record-report.svg)

A tool desk lends a drill. A colleague takes it back in a later run.
A report combines the original outcome with later history. The loan
report can now say “Done, later undone”. Read the whole
line before telling the borrower they still have the drill.

## Start with the right run

A run groups requests under one run id. A [helper](../../src/causeway/contracts/delegation.py)
can make requests for a narrower purpose in the same run.
Call `run.report()` for the structured result and `report.text()` on that
result for display. Neither takes a draft from the agent. The
[report tests](../../tests/test_report.py) show that an agent's note
stays out and that changing the registered summary on a later build
does not rewrite an earlier line.

For each stored action in this run and tenant, read the action id,
capability, saved summary, version, status and outcome. The capability
name stands in for a missing summary. The time on an action line is
its last update. The [report builder](../../src/causeway/sdk/report.py)
orders lines by the first matching event, so the times can appear out
of order.

The [run](../../src/causeway/sdk/run.py) reads events before actions.
A proposal that arrived in between can appear at the end. If work is
still changing, read again before drawing conclusions.

## Separate delivery from the check

The [same function](../../src/causeway/sdk/speech.py) chooses the outcome
for reports and for statements about an action.

| Record | Usual wording |
|---|---|
| Proposed or awaiting approval | Waiting |
| Denied, stale or known to have had no effect | Not done |
| Successful read with a receipt, or successful effect with a verified receipt | Done |
| List closed as `part_done` with a verified receipt | Partly done |
| Started, unknown or missing the required verification | Outcome unknown |

A verified first loan followed by a timeout is still “Outcome unknown”.
A stop before the second call can instead leave “Partly done”.
[Compare the two lists](../../tests/test_guard_items.py).

A vote cannot make a payment “Done”. A person can settle whether it
landed. If a check is still missing or failed, the report can say
“Landed, unverified, settled by a person”.

On a [list](lists.md), the report uses the receipt count where available.
For an open outcome without a receipt it counts the
[verified item events](../../src/causeway/evidence/events.py).
The count may be short even when the action says `succeeded`.
If a person confirms the last loan, the line distinguishes that loan
from those that passed. If a person confirms an earlier item
and the list ends there with its check outstanding or failed, the
report says “Partly done, unverified, settled by a person”.
Its `ReportLine.part` is true and its outcome is `When.UNKNOWN`.

## Follow an undo

An undo is a separate action. The [store](../../src/causeway/stores/_sql.py)
looks for related actions in the tenant, including other runs.
Read `ReportLine.undo` before using the original outcome.

- `none` means no matching undo is reported. A return made outside
  Causeway may be invisible.
- `part` and `all` distinguish a partial return from a full reversal.
  Only `all` makes `ReportLine.undone` true.
- `open` means an undo is in doubt. With `unclear`, the record cannot
  establish which action the undo affected.

If a return covers matching payments and `shared_return` is true, check
the payment ledger before attributing it to a particular payment.
See [what an undo changes](states.md#what-an-undo-changes).

## Follow a refusal

For example, a [request with a private tool name](../../tests/test_report.py)
can fail before a proposal. A later permitted read in the same run
gets its own “Done” line.

A policy denial or delegation rejection can leave an event without
an action row. The report gives it “Refused. Not done.” and an action
or event reference. It leaves out even the submitted tool name,
which might contain private text.

For a stored request that came to nothing, look for “Asked again later”.
The [retry check](../../src/causeway/contracts/store.py) looks within the
same tenant for a later proposal in a state that [holds a key](states.md).
The stored capability names must match, directly or through a former
name. The proposals can share a key. They can also match on party,
resource and arguments as submitted, even for reads with no key. A request still
waiting for a vote can set `retried`.
If all retries also came to nothing, the warning clears. A
[customer statement](../guides/say-something-to-a-customer.md) cannot
cite the old refusal while that warning stands.

## Before sharing

`all_done` requires every line to be done with no recorded undo.
An empty report also passes that test. Check for the expected action id
and decide who may see the summaries and ids.
Compare important results with the outside system.

[All pages](../index.md) · [Reconstruct the evidence](evidence.md)
