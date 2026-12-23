# Level 4: evidence

**Level 4 of 4.** One part of [one action](3-one-action.md), in full.
[Up: all pages](../index.md)

![Events form a chain in which each one carries the hash of the one before. A signed anchor is kept elsewhere. Below, what this proves and what it cannot prove.](../charts/l4-evidence.svg)

The evidence is **tamper-evident**. That means a change can be seen. It does not mean a change
cannot be made.

## The chain

Every event carries the hash of the one before it. Change one event and its hash no longer fits
the next. Remove one from the middle and there is a gap. `platform.store.verify()` recomputes it.
It is a check of **consistency**: do these events fit together?

The chain alone is not enough. Whoever can write to the database can cut the last hundred events off, put last
week's backup in its place, or rebuild the whole chain with new hashes. All three results are consistent, and
`verify()` accepts them. An anchor catches all three.

## The anchor

An **anchor** is a signed note: "at this time, the chain had this many events and ended with this
hash". You keep it somewhere the database administrator cannot write.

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

If you take one every hour, up to an hour at the end can disappear without a trace.

## What it cannot prove

- That a system **told the truth**. If the consent registry says yes by mistake, the record says yes.
- That something was **never written**. A handler that goes around the guard leaves no event.
- Anything **after the last anchor**.
- Anything against someone who **holds the signing key**. With a shared-secret signer that is
  everyone who can check. Use `EcdsaSigner`, and keep the private half in a key service.
- That the tables of actions and approvals were not edited. Only events are in the
  chain, so `history_for` takes who acted from the events and not from those tables.

It is also not a storage format that a regulator has accepted. SEC Rule 17a-4(f), for example, has
its own demands, and the chain on its own meets neither of its two options.

## Reading it

| You want to know | Use |
|---|---|
| What happened in one run | `reconstruct(store, run_id)` |
| A package for an investigator or auditor | `forensic_package(store, run_id, reader=..., reason=...)` |
| What an approver was shown, with a record that you looked | `platform.approvals.look(approval_id, reader=..., reason=...)` |
| Whose agents wrote protected values that nobody had shown them | `hidden_values_written(store)` |
| Who touched this person's data | `history_for(store, subject_ref)` |
| What an approver was shown, with a record that you looked | `platform.approvals.look(approval_id, reader=..., reason=...)` |
| Whose agents wrote protected values that nobody had shown them | `hidden_values_written(store)` |
| Why an action was refused | `platform.why(action_id, reader=..., reason=...)` |
| Whether the record is whole, without the platform | [Three files and one command](../guides/hand-evidence-to-an-auditor.md) |

The functions are in [`causeway.evidence`](../../src/causeway/evidence/__init__.py). Those that read a run or a
person check the whole chain first. For each call to a model `history_for` names the model, its version and
its provider, and says `shown_to_model` only if the model answered. If a run was not about one person, `history_for` cannot know whose data a
later model call held, and says `may_have_been_shown_to_model`.

A look at protected detail is an event too, if it goes through these calls. Code that holds the store can call
`store.approval()` and leave no event, so do not build a screen on it.

## Keeping and deleting

Each event has a retention class from the profile. `store.dispose(...)` removes the protected
detail and the content of settled actions when their time is over. The links of the chain stay, so
the chain still holds and the disposal itself can be seen. A legal hold on a run or a person stops
it. So does an emergency that nobody has reviewed yet.
