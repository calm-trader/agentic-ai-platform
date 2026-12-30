# Store reference

For builders, operators and auditors. What does each store table protect or retain?

![Nonces, former keys, party rows and approvals point to the action. Votes point to approvals. Code links events to actions. Protected detail points to events.](../charts/store-start.svg)

Each arrow points from the table holding a reference to the table it names.
“Key” means primary key. Follow a vote by its approval id, then follow the
approval by its action id. A vote alone cannot show that work started.

Start with the action id. The action row tells the guard what it may do next.
The events tell an investigator what was recorded along the way. The target
system can tell you whether a payment arrived. A missing receipt leaves that
last question open.

The tables below describe the [built-in schema](../../src/causeway/stores/_sql.py).
A different database must keep the [Store contract](../../src/causeway/contracts/store.py).
It can use a different layout.

## Who changes each record

| Record | Where the decision lives |
|---|---|
| Action, delivery, verification, sent statement or quotation | [Action](../../src/causeway/life/action.py) folds reports, settlements and late replies. A correction is another action. |
| Approval, vote and review | [Approval](../../src/causeway/life/approval.py) counts signed votes and checks deadlines and spending. |
| Run and workflow checkpoint | [Run](../../src/causeway/life/run.py) derives the state from events and facts. |
| Model reservation and charge | [Model call](../../src/causeway/life/model.py) accounts for replies and losses. |
| Current build | [Release](../../src/causeway/life/release.py) reads starts in order. |
| Sign-in | [Sign-in](../../src/causeway/life/signin.py) decides which session can close the run. |
| Holds, retention and disposal | [Custody](../../src/causeway/life/custody.py) gives the reason and date for each record. |

The following records each have a single writer and a local check. They
need no separate state table. No second record derives its state from them.
A reader cannot start work by reporting a value. The store checks admission
under its lock.

| Record | Writer and check |
|---|---|
| Stop switch | [Stores](../../src/causeway/stores/_sql.py) use `set_switch` and `_switched_off`. |
| Page | [Retrieval](../../src/causeway/knowledge/retrieval.py) ingests a page and records withdrawal once per request. Reads and quotes check withdrawal again under the store lock. |
| Working note | [Memory](../../src/causeway/knowledge/memory.py) changes one map and checks `is_live` before use. |
| Run token vault | [Transaction guard](../../src/causeway/gateway/transaction_guard.py) creates and drops the vault after checking the run. |
| Backup | [SQLite](../../src/causeway/stores/sqlite.py) marks the stopped copy and removes the mark on verified activation. |
| Signing key | [Signer](../../src/causeway/authority/signer.py) installs keys and selects the active key locally. |
| Schedule and read marks | [Stores](../../src/causeway/stores/_sql.py) use `_set` for settings and `_mark` for labels and classes. Custody reads the promised minimum. `marks_since` checks the time of a read. |

## Choose where the record lives

[MemoryStore](../../src/causeway/stores/memory.py) opens a private SQLite
database. It is useful for a local exercise. Closing it loses approvals, used delegation numbers and past spending.
The limits themselves come from the application. It refuses use in a child after a process fork.

[SqliteStore](../../src/causeway/stores/sqlite.py) supports threads and processes
on one machine. Close it when finished. An active store uses a write-ahead
log and full synchronisation. Keep the file and its side files on a local
filesystem. Do not share them over a network filesystem. A service spanning
machines needs a store that coordinates those writers.

The file contains clear arguments and packets. Owner permissions restrict
access. Provide encryption and control the accounts that can read it.
`platform.store` is a [restricted interface](../../src/causeway/evidence/view.py)
that omits methods such as `begin_action`. It still exposes sensitive rows
and operator controls. Keep it away from untrusted callers.

### Check compatibility before opening

Opening a writable store can create a file. For an investigation use the
[read-only evidence check](../../src/causeway/cli/reading.py) on an existing
file. Inspection, work and backup all require form 11. For an older
store use its original software to settle open work and export evidence. Preserve the file and follow the
[format change procedure](../guides/take-it-to-production.md#when-you-take-a-newer-version).
See the [store fixtures](../../tests/test_store_forms.py).

### Read a stored body

Searchable columns sit beside complete records. The
[codec](../../src/causeway/stores/codec.py) writes tagged JSON for actions,
approvals, votes and run state. It distinguishes a decimal from text with
the same digits. It also carries times, byte strings, sets, tuples and
registered contract types. A user mapping with a key starting with a dollar
sign gets its own wrapper. Decoding cannot mistake it for a type tag.

Event payloads use canonical JSON. The digest used to sign a value need
not preserve the type needed when loading it. Keep the encodings separate.

## Proposal and identity

A **nonce** is the single-use value in a delegation. An **idempotency key**
lets a repeated request find an existing action. A **tag** is a keyed value
the store can compare after the original text is gone.

`create_action` writes the action, any former keys, the nonce and proposal
evidence together. A bad event rolls back the proposal. Spending the nonce
here prevents the same delegation from creating another action while a
reviewer decides. The approval, if required, is spent later.

| Table | SQLite identity and links | Who uses it |
|---|---|---|
| `actions` | Primary key `n` orders insertions. Unique `action_id`. A partial unique index protects live keys. | The guard creates an `ActionRecord`. Review, start, lookup and settlement update it. Reports and limit checks read it. |
| `nonces` | Primary key `nonce`. Foreign key to the action by `action_id`. | Creation refuses a spent nonce. Disposal does not free it. |
| `former_keys` | Primary key combines tag, capability and action id. Foreign key to the action. | Creation reserves earlier names. Repeat lookup joins to the current action to check the holder. The mapping survives disposal. |
| `action_parties` | Foreign key to the action. No declared primary key or unique party constraint. | Start indexes additional parties named by a write. Address checks read these rows. For counted work, disposal clears comparison text and retains tags where available. |

### When a key still belongs to an action

The unique index covers tenant, capability, requester id and non-null key
while the status belongs to `HOLDS_KEY`. That includes success and
doubt. The code checks former names too. A clear non-effect
can release the key while the nonce stays spent. A prior human refusal
can still matter to a new request. See [action states](../how-it-works/states.md)
and the [key tests](../../tests/test_store_contract.py).

The action body can contain a signed delegation, intent, notes, decision id,
approval link and receipt. Code checks the run and approval relationship.
There is no foreign key to a checkpoint. A run can act before saving one.
The indexes on subject, resource and requester serve different questions.
Use the [contract definitions](../how-it-works/contracts.md) for matching
instead of deriving another spelling of an id.

## Approvals and votes

| Table | SQLite identity and links | Who uses it |
|---|---|---|
| `approvals` | Primary key `n`, unique `approval_id`, foreign key to the action. | Moving to `waiting` opens the packet and queue entry with its event. `save_review` records a review after the fact. Only an ordinary approval can authorise a start. |
| `votes` | Primary key `n`, foreign key to the approval. No unique person and approval pair. | `add_vote` records a signed answer and its event. The decision service reads the history. Start counts distinct people with valid votes. |

A digest is a short value computed from a record. A vote must match the
packet and action digests. A second live yes from the same person is refused.
Other eligible people can vote on the same packet.
A yes ends at the question deadline. A reviewer may withdraw a live yes
with a no. The earlier vote remains. The [reviewer](../../src/causeway/human/decisions.py)
must open the packet again before changing the answer. `cast_before` checks whether that person voted since the caller
looked. A no on a waiting request closes the action in the vote transaction.
Check earlier denials and competing requests when opening the next item.

The [vote rules](../../src/causeway/stores/_rules.py) explain why uniqueness
alone is too strict. For a reviewer screen use the
[recorded packet opening](../how-it-works/approvals.md). Direct `approval`
reads return the packet, votes and spent flag without recording a reader.
[Disposal](../guides/disposal.md) can remove packet values and vote reasons
while preserving digests and signatures.

## The start transaction

A credential lets the handler access the outside system. Suppose it
takes time to issue. A reviewer might withdraw a vote
or an operator might stop the capability. A decision made before that wait
can be out of date.

[The guard](../../src/causeway/gateway/transaction_guard.py) supplies
`StartConditions`. Only `begin_action` can move to `started`. The SQL store
takes a write lock and does the following work in one transaction.

1. Match the expected state, proposed digest, event and any unspent
   approval. A worker that lost the race cannot start the same action again.
2. Check the run and switches. Read the clock inside the transaction.
   Recount current votes and check conflicts and the build. Check expiry
   times for waivers, facts, grants and, without approval, the delegation.
   The store does not call the fact provider again.
3. Check [release authority](../guides/releases.md), address warnings and
   open payments. Check a quotation for withdrawal and a cited action for
   later history. Apply the checks relevant to this request.
4. Match each limit to the action and calculate remaining capacity. Spend
   any approval. Record current approvers, checked quantities, start time,
   sequence and applicable party links. Write the start event and its detail.

A failed transaction spends nothing. A separate guard decision can then
close the action. After commit the handler may act. Even now a credential
can expire before use. [Start tests](../../tests/test_begin_action.py)
exercise both sides of that boundary.

### Limits and parties

The store derives usage from starts. It retains the original start time for
the limit window. A start, unknown outcome or failed verification can still
count. Money uses exact values per currency. Counts span currencies. Match
verified returns before applying a window to net amounts or units. Returns
do not subtract from counts. `spend` reports usage without reserving it.

Save the subject and resource and index additional values declared with
`names_party=True`, including list items. Earlier writes can later be
identified as address restorations. The store follows undo links in both directions within a tenant.
An undo may be the only record that names the earlier capability it reverses. Compare the [address warnings](../how-it-works/parties.md)
in the packet with those at start. An intervening change can require another
review. A party match cannot establish ownership in the outside system.
The handler must check that too.

## Events and restricted detail

| Table | SQLite identity and links | Who uses it |
|---|---|---|
| `events` | Primary key `sequence`. Unique `protected_ref` when present. Run, action and subject references have no foreign keys. | Writers append open events under the write lock. Replay, export, release selection and progress checks read them. Disposal adds events. |
| `protected` | Primary key `ref` is a foreign key to the event's protected reference. | Append writes the salt and restricted JSON. Verification checks the digest. A protected read records its reader and reason. Disposal can delete eligible rows. |

SQLite triggers reject updates and deletes on events. Code checks
[open fields](events.md) and reserves store-only events such as starts and
disposal. Events such as a vote or success must accompany their change.
An early denial can stand alone. To page forward pass the last sequence
as `after`. Use a nonnegative integer for `after` and a positive integer
for `limit`. A cursor beyond the largest possible sequence returns an empty
page. A larger limit allows all remaining matches. Check the [whole history](../how-it-works/evidence.md) before
drawing conclusions from one run. The chain cannot authenticate all the
working tables.

### Delivery and settlement

Save the reply with `observe`. The reference belongs on the action.
A lookup records its Boolean delivery answer and an observation event
before verification. A late worker gets a refusal even when the store
kept its answer. Check the current row before taking further action.

Settlement checks the current row and writes the person's decision with
the event. Delivery confirmed by a person still needs verification.

## Runs, stops and retention

![Code matches actions, events and read marks by run id even before a checkpoint exists. A subject hold finds runs through event references.](../charts/store-retention.svg)

These tables have no declared foreign keys. A checkpoint is the saved
state a worker needs to continue a run. A read mark records a label or
sensitivity level the run has seen.

| Table | Primary key | What changes and what stays |
|---|---|---|
| `runs` | `run_id` | A workflow saves a checkpoint and time. Disposal can reduce an ended run to its status. |
| `run_labels` | `run_id`, `label` | `add_run_labels` combines the labels and updates the time for those seen again. |
| `run_classes` | `run_id`, `data_class` | `raise_run_class` records non-public classes and returns the highest class seen. |
| `switches` | `scope` | `set_switch` adds or removes a stop and writes an event. A capability stop covers all its names through [renames](../guides/releases.md#keep-name-history) until lifted. |
| `holds` | `kind`, `target`, `hold_id` | `set_hold` records a hold or its release with an event. Other holds on the run or subject remain. |
| `people` | `run_id`, `form` | Exact keyed references preserve history searches. A shared party key groups spellings for holds. |
| `disposals` | `kind`, `ref` | Each piece has a disposal time and its own pending cleanup flag. |
| `custody_delta` | None | Triggers record additions and removals until the event commits them. |
| `custody_total` | None | One row holds a count and digest covering settings, holds, people, disposal and protected references. An index finds the event that last changed them. Full verification rebuilds the total. |
| `settings` | `name` | Startup checks ownership and sets retention. Starts can extend the longest limit window. Disposal flags pending file cleanup. |

Keep application data in the system that owns it. Supply checkpoint facts
without a status. Include the event that ends a run in the same write.

A workflow calls `swap_run` to compare the previous checkpoint and save
the next one. Admit a step, charge it and record any start or resume event
in that same transaction. A mismatch refuses the runner. Operator cancellation
also compares the recorded action states. Check for an ended run in each
transaction admitting work. An ended run refuses further saves. Before
[repeating a case](../how-it-works/runtime.md#when-a-worker-disappears),
`actions(case=...)` finds earlier actions through their runs. The existing
key lookup decides each repeat, including after disposal of the checkpoint.

Disposal of a checkpoint leaves the read marks in place. To find related
runs, `marks_since` looks for runs whose first event issued a delegation
to the requester in that tenant. For a specific subject it also includes
runs that named no subject. It uses the time on each mark to decide
whether to include it.

Treat checkpoint contents, labels, hold targets and configuration as restricted.
Use [operator controls](../guides/operate-and-handle-incidents.md) to change
state. Editing working rows can leave a valid chain beside a false balance.

## Test a replacement

Run this in a private, empty test directory. Substitute your own opener for
the SQLite example. A fresh name must open empty. The same name must open
another connection to the same data. Use the intended isolation and durability
settings. The drill creates test stores and leaves cleanup to you.

```python run
from causeway.conformance import run_store_contract
from causeway.stores import SqliteStore


def open_test_store(name):
    return SqliteStore(f"{name}.db")  # yours: PostgresStore(TEST_DATABASE, schema=name)


print(run_store_contract(open_test_store).as_text())
```

```text output
Store contract of SqliteStore
========================================
25 promises tested, 0 broken.
Not tested: power loss, rows edited behind the store's back, what stays on the disk
after disposal, more than one machine, and other settings than the ones used here.

ok   CW-STO-01  an action, its events and its envelope are stored together or not at all
ok   CW-STO-02  an idempotency key has one holder until it is certain nothing happened
ok   CW-STO-03  an action moves only from the state the caller saw
ok   CW-STO-04  a vote counts once, for exactly what was shown
ok   CW-STO-05  all connections write one chain of events
ok   CW-STO-06  protected detail is kept apart, and each read of it is an event
ok   CW-STO-07  a switch and a run's labels are seen by every connection
ok   CW-STO-08  everything is still there after a restart
ok   CW-STO-09  a start moves the action, spends its approval and adds its event, or does nothing
ok   CW-STO-10  an approval starts the one action it was given for, once
ok   CW-STO-11  a start needs enough votes that are good now, and nobody who says no
ok   CW-STO-12  a switch or the end of the run stops a start, up to the last moment
ok   CW-STO-13  a start is refused when the envelope, a fact or the credential has run out
ok   CW-STO-14  nobody behind a conflicting step on the same resource starts or approves
ok   CW-STO-15  a limit is counted exactly, at the start, over every connection
ok   CW-STO-16  a run that has ended stays ended
ok   CW-STO-17  an approval is open for as long as its action can use it
ok   CW-STO-18  a platform does not start on rules or keys that contradict the evidence
ok   CW-STO-19  disposal removes what is due, keeps what is not, and leaves its trace
ok   CW-STO-20  lists are complete and oldest first, and an unknown id is an error
ok   CW-STO-21  of two that save from one checkpoint of a run, one is told to load it again
ok   CW-STO-22  a yes can be taken back, or renewed once it lapsed, and nothing else
ok   CW-STO-23  no action changes its state without the one event that says so
ok   CW-STO-24  whoever reads the events page by page sees each one once, in order
ok   CW-STO-25  what is open can be listed, with its age, and who else is there is known
```

For example, a new connection should see the approval saved by the
first. Both may try to spend it. Only one may succeed.

The contract exercises each public Store method. It checks that a refusal
in one conversation still appears in the next review, and that a read
leaves marks for the right person even after the run ends. It checks that
a settlement preserves the reference and any pending verification.

For a durable store, CW-STO-08 asks the opener for a fresh connection
after calling any `close()` the store offers. Returning the same object
or raising on close fails the check. A store without `close()` can show
that a new connection sees the data. The check cannot tell whether a
pool kept a connection open or whether a server process actually stopped.

Pass the opener through `--open-store` to conformance or the gate. Use a
factory returning the built platform. [CW-APP-02](../../src/causeway/conformance/_wiring.py)
checks the replacement class against the [contract run](../../src/causeway/conformance/stores.py).
That comparison does not establish equivalent database settings. Rehearse
power loss, competing machines, backup and physical cleanup separately.

[All pages](../index.md) · [Connect your systems](../guides/connect-your-systems.md)
