# When a list stops part way

For builders and operators. What work remains when a list stops part way?

![After one verified loan, a stop leaves a known remainder. A lost reply needs lookup. A failed check leaves the next loan unverified. Recovery sends no more items.](../charts/list-stop.svg)

A tool desk receives a loan request in the order `T-003`, `T-001`, `T-002`.
The first loan passed its check. The next call timed out. The desk never
asked the library to lend the last tool.

**A count of one means only the first loan passed its check.** Do not
lend the second tool again until you know whether it went out.

This is the [test desk](../../tests/test_guard_items.py). Your operator
needs access to the loan record and a way to check whether a worker is still running.

## Know what the count means

The action has a single id and one start in the action history.
A receipt's `items` is the size of the request. `items_done` counts
consecutive items from the beginning that passed verification.
Until there is a receipt, the [progress reader](../../src/causeway/evidence/events.py)
counts consecutive `done` events from the first index. The first gap
or other result ends that count.

Compare these ways the same list could stop.

| What happened after the first loan | Action state | What to do |
|---|---|---|
| A stop switch prevented the next call | `part_done` | Keep the first loan. Both remaining tools are unsent. |
| The second call timed out | `unknown` | Look up the second loan by its own key. Leave the third alone. |
| The second call returned but the verifier failed or gave no answer | `unverified` | Check delivery and the verdict separately. A missing verdict can still arrive. |
| The second passed and a person confirmed the last delivery while its check was pending | `succeeded` | Only two count. Tell the customer the last loan still needs verification. |

A stop before any item goes out can close a started list as
`not_executed` and free the key. A verified partial list keeps its key.
A matching repeat that reaches the [stored result](../../src/causeway/gateway/transaction_guard.py)
returns the partial receipt. It sends no items. While the stop switch is
still on, the guard can refuse even the repeat.

## Find the first gap

1. Keep the action id and the order from the original request.
   If the action still says `started`, follow
   [crash and recovery](crash-and-recovery.md) before investigating it
   as an abandoned call. A slow worker may still send the next item.
2. For an unknown result or a pending check, call
   `platform.guard.reconcile` with the action id. This asks what happened
   without lending another tool. The guard reads the stored
   list binding, even if a newer build uses a different name. Use the
   original capability version or a compatible lookup declared in
   `reconciles_versions`.
3. Compare the loan record with the key for the first item outside
   the verified count. If all item events already confirm success, the
   guard can finish recording the result without another call to the
   library.

A **reconciler** asks the outside system what happened. Return
`None` for doubt. A conclusive `False` after a lost reply, with no
contrary evidence, leaves just the verified loans. A lookup that
finds nothing after a handler reply cannot erase that reply.
Return a `CapabilityResult` with the original reference when verification
needs it. A bare `True` cannot supply a missing id.

A **verifier** checks the result against the request. A verifier timeout leaves
a pending check. Recovery can supply missing fields and try the check
again. A recorded failure stands, even if a slower check later says
yes. A bare yes on lookup can lead to a permanent failed verdict if
the verifier needs a reference and returns `False`. Use `None` when
the verifier lacks the evidence to decide. See [late answers](../../tests/test_receipt_progress.py) and
[interrupted delivery](../../tests/test_delivery.py).

## When a person settles delivery

For an unknown or unverified action, an authorised person can [settle](../../src/causeway/human/decisions.py)
whether the item in doubt landed. Record the reason and check the
external record first. A yes can settle delivery immediately. A no
needs the required number of distinct votes.

Suppose a person confirms the last loan. The [settlement rule](../../src/causeway/stores/_rules.py)
can now record `succeeded`. It leaves `items_done` at two. If the
verifier later passes the last loan, the [store](../../src/causeway/stores/_sql.py)
adds it to the count. If the check failed, the count stays at two.
The [report](reports.md) distinguishes the extra delivery from the
checked loans. A statement cannot say all were done.

If the person confirms the middle loan instead, the state is
`part_done`. The last tool was never sent. Until the delivered item
passes, even a [partial confirmation](../../tests/test_speech.py)
would claim too much.

## Ask only for the work left

Compare delivery with the original order before choosing the remaining
ids. Exclude anything delivered, including a loan confirmed by a person.
Leave disputed items out pending investigation. Once the remainder
is clear and work is allowed again, propose a **new list with a new key**.
It faces the usual checks. Recovery never resumes the loop. To reverse
loans, request a separate undo covering the loans actually made.

## Build for a stop between calls

Bind `items` to a required `STRING_LIST` with an id pattern. Set a
positive `max_items` and supply a reconciler. The
[registry](../../src/causeway/registry/capability.py) rejects reads,
money transfers and declared outputs on this path. It rejects empty,
overlong and duplicate lists. It compares [resource keys](parties.md#match-for-caution-check-ownership-exactly), so changing case or adding leading zeros can still give a duplicate.
Changing the order changes what the reviewer approved.

Give the list argument a fact through `resolves`. For each item,
check the subject and `request.resource` against the parent record
in `request.parent_resource`, which is `None` without a parent binding.
One unresolved item stops the whole proposal. Without that fact a person
must review the list. A waiver cannot replace these checks.

The [guard](../../src/causeway/gateway/transaction_guard.py) checks the
references before the list starts. Time can pass between items. Have the
handler check ownership and availability as it lends each tool.

The store checks the [release](../guides/releases.md) when the list
starts. Later items get fresh credentials and stop checks. They do
not repeat the full start transaction.

Each call gets its own credential grant and a single-item tuple in
place of the list. The request (intent) carries `item` and a zero-based `item_index`. The guard
appends the index to the parent key and to the salt used for the digest. Even a single item has a
different digest from the parent action. The verifier sees the same
item as the handler. The guard records progress before continuing.
The open event carries the index and outcome. The tool id is protected.

[All pages](../index.md) · [Check which action states can follow](states.md)
