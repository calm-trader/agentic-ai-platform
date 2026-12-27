# Level 4: evidence

![Events form a chain in which each one carries the hash of the one before. A signed anchor is kept elsewhere. Below, what this proves and what it cannot prove.](../charts/l4-evidence.svg)

The chain shows whether the recorded events fit together. To check that a particular history
still exists, keep a signed **anchor** somewhere the database administrator cannot change.

## What to look for

| Event | What it tells you |
|---|---|
| `platform.started` | App, policy, profile, build digests, proof details, active and ended waivers and the count waiting under another build |
| `tool.action_started` | The decision that actually released the action and the waiver id if used. The facts behind it are protected |
| `tool.item_done` | Item index, outcome and time taken. The id is protected. Check the outcome even though the event says “done” |
| `tool.action_part_done` | A list stopped with a known number done |
| `human.settlement` | A person records whether the action or item landed. The reason is protected |
| `tool.action_reconciled` | `landed` records delivery, non-delivery or `part_done`. For a list, `items_done` counts verified items out of `items`, including after a lookup. Check `verified` for the result on the last delivered item |

An action start says the handler could run. It does not say the effect landed. On a list an
item outcome can be `done`, `not_done`, `not_checked` or `unverified`. A crash can leave no event for the
last call. [How to reconcile it](crash-and-recovery.md)

## The chain

Each event carries the hash of its predecessor. `platform.store.verify()` checks consistency.
Someone with write access could trim the tail, restore a backup or rebuild the chain.
A consistent shorter chain can pass.

## The anchor

An anchor records the length and last hash at a particular time. This example uses a separate
test store and signer. It checks a shorter history against the original anchor.

```python run
from causeway.contracts.evidence import EventDomain
from causeway.contracts.store import EventDraft
from causeway.authority import HmacSigner
from causeway.errors import EvidenceChainBroken
from causeway.evidence import anchor, verify_anchor
from causeway.stores import MemoryStore


def add(store: MemoryStore, times: int) -> None:
    for _ in range(times):
        store.append(EventDraft(EventDomain.AGENT, "app.note", "run-1", "clinic", "agent"))


signer = HmacSigner()
store = MemoryStore()
add(store, 5)
held = anchor(store, signer)  # keep this in another place
verify_anchor(store, held, signer)
print("five events, and the anchor fits")

shorter = MemoryStore()  # someone put a shorter history in its place
add(shorter, 3)
shorter.verify()
print("the shorter chain looks fine on its own")
try:
    verify_anchor(shorter, held, signer)
except EvidenceChainBroken as problem:
    print("with the anchor:", problem)
```

```text output
five events, and the anchor fits
the shorter chain looks fine on its own
with the anchor: the chain ends before event 5, which an anchor proves existed
```

If you keep one anchor an hour, the last hour can still disappear without a trace.

## What it cannot prove

A signed record of a fact cannot establish that the provider answered correctly. An action
outside the guard may leave no event. The chain does not cover edits to the working tables
of actions and approvals. Restrict write access to the store.

An anchor only covers history through its own event. Its value depends on who controls the
signing key. With a shared secret, anyone who can verify can also sign.

## Reading it

| Question | Where to look |
|---|---|
| What happened in a run? | `reconstruct` for events and open calls, `run.report()` for recorded actions, outcomes and early refusals |
| What should an investigator receive? | `forensic_package` or the [auditor guide](../guides/hand-evidence-to-an-auditor.md) |
| What did the reviewer see? | `platform.approvals.look` with a reader and reason |
| Who wrote a hidden value? | `hidden_values_written` |
| Who touched this person's data? | `history_for` with the subject reference |
| Why did the guard refuse? | `platform.why` with a reader and reason |

[Evidence functions](../../src/causeway/evidence/__init__.py) distinguish a model that answered
from a call that may have shown data. A run with no subject cannot tell you whose data a later
model call held.

For each release, `history_for` keeps the first possible release time.
Its sequence points to the first record. Follow `protected_ref` for the
latest confirmed details. A lookup may confirm delivery before it names
the fields sent. Until it names them, the wider list stays. A correction
adds a record to the chain and leaves the first one intact. If delivery
is uncertain, the entry says `may_have_been_disclosed`. A confirmed
non-delivery leaves no release.

A fixed list controls [open event fields](../reference/events.md). Arguments, results and precise
reasons belong in protected detail. Application notes go through `run.record` and need a name
under `app.`. The platform's store view cannot append arbitrary events.

Use the approval queue and `look` for reviewer screens. The queue shows the reader's tenant
without the packet values. Opening the packet records the reader and reason. A direct read with
`store.approval` can bypass that record. Control access to the store and enforce reader roles
in your application.

## Keeping and deleting

The profile sets retention times. Once time is up, `store.dispose` can remove protected detail
and the contents of settled actions. The chain links stay. Legal holds and outstanding emergency
reviews can delay disposal. [End abandoned runs](../guides/operate-and-handle-incidents.md#end-an-abandoned-run) before disposal.

[Back to one action](3-one-action.md) · [Threat model](../threat-model.md)
