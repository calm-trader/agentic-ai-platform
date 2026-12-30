# Crash and recovery
<a name="level-4-crash-and-recovery"></a>

For builders and operators. What does a lost reply leave on file?

![A crash just before or just after a loan leaves the same start on file. Recovery records doubt and a lookup checks delivery.](../charts/l4-crash.svg)

**Keep the original request key. Check the worker and the outside record before sending
anything again.** The key lets the system recognise a repeat.
The guard is the part of Causeway that decides whether a request can
proceed. It records the start and spends any approval before calling
the handler, the function that does the work. The outside system cannot
join that transaction. A process can die with permission to act, with
or without having used it.

## After a restart

Action recovery leaves workflow ownership alone. A workflow still marked
`running` must [close before a new run starts for the case](runtime.md#when-a-worker-disappears).

Stop other workers and pause incoming work. With exclusive access to the original
store, call `platform.guard.recover()`. If starts or proposals need recovery, the
guard checks for local work on those actions and for other open connections.
It can refuse even when the other connection is only reading. Keep the service
quiet until the check and recovery finish.

| On file | What recovery does | Next step |
|---|---|---|
| `proposed` | Closes it as `denied` | No start. A fresh proposal may use the key. |
| `waiting` | Sweeps expired waits. A live wait can survive. | Use the original request and check the build and votes. |
| `started` | Writes `unknown` and returns the changed record | Look up the effect. The approval stays spent. |
| `unknown` or `unverified` | Leaves it in place | Inspect delivery and verification separately. |
| A final state | Leaves it in place | Read the receipt if present. |

Recovery changes one action at a time. If it stops halfway through,
inspect the whole store again. The returned records cover only newly
recovered starts. Inspect older doubts too.
The [process tests](../../tests/test_guard_crash.py) kill a worker on either
side of a loan. Both leave `started`. Only the lending desk can tell them apart.

### Ask without repeating

`platform.guard.reconcile(action_id)` can call the registered lookup and verifier.
It never calls the action handler. For a single effect, read the answer as follows.

- **Cannot tell.** Leave the key in place. Check later or ask an authorised person
  to [settle from independent records](states.md#getting-out-of-unknown).
- **Nothing landed.** A conclusive negative lookup can move an unknown action to
  `not_executed` and free the key. A previous reply or failed check can contradict
  that answer. Investigate the conflict.
- **Delivered.** Return a `CapabilityResult` with the original reference where possible. A bare `True` lacks
  fields the verifier may need. Retry a pending check after an outage. A confirmed
  delivery cannot turn a failed verification into a pass.


[Recovery and lookup code](../../src/causeway/gateway/transaction_guard.py) ·
[Store transactions](../reference/store.md)

## Started, and never ended

A full disk can leave a start without an outcome while the service runs on.
`platform.guard.stuck()` lists candidates, oldest progress first. It omits work
active in this process. With another connection open, progress must be more than
15 minutes old.

A slow worker may still act. Only after checking that it stopped, use
`platform.guard.mark_unknown` with the action id, operator id and reason.
Then reconcile that action. A premature lookup might
free the key just before the original call lands.
[Worker checks](../../tests/test_guard_stuck.py)

## A lookup that never answered

A worker can die while it asks the other system. Under its lock, the store
lets a new lookup or a person take over if nobody else can be running the
lookup, or if the claim is more than 15 minutes old by the store clock.
Otherwise the answer is `lookup in progress`. Before settling, check the
source system. A slow worker can still answer.

The guard keeps late answers, including a verifier’s verdict. After disposal
it records only that a reply arrived. Opposite answers hold the key again
until a person settles the conflict. When a lookup was abandoned, settlement
warns the reviewer to check the source system now. A mistaken no can let
a payment go out twice.
If a retry has taken the key, a late yes makes the earlier action unverified.
Both answers stay in the log. The newer action keeps the key and any receipt.
A waiting retry stays waiting. Nothing else can start under that key until a
person settles the earlier dispute.
[Slow and killed workers](../../tests/test_late_answer.py)

## After a new version

A vote belongs to a build. Lookup depends on the capability version.
Use the original version or a successor whose `reconciles_versions` includes it.
First prove the successor looks in the same system with the same keys.
`platform.guard.beyond_reconciling()` looks at starts, unknowns and
unverified actions. It flags missing capabilities and incompatible effect
versions. It warns
when the lookup needed to finish a check has been removed.

If only the old build can answer, use the [single action recovery procedure](../guides/releases.md#recover-one-old-action).
It does not sweep the store. Resume the [workflow](runtime.md) separately after
settling the action. A missing model answer can leave a [token reservation](model-budget.md)
in place.

## Two kinds of factory

The [reconcile command](../guides/operate-and-handle-incidents.md#unknown-outcomes)
loads a factory through `--app`. Its [loader](../../src/causeway/cli/loading.py)
uses what that function returns.

| Return value | Store and keys |
|---|---|
| `AppSpec` | For a local drill give `--store` and `--key-file`. |
| `Platform` | The factory supplies both. Omit both flags. |

Keep the same durable store and stable `tag_key`, the secret used to
recognise the same request or subject. Changing it would split repeat
requests and subject history. Rotating a signing key is a separate operation.

## Try it

The [sample clinic](../../apps/patient_access/scenarios.py) uses invented records. Here the pharmacy
saves a refill request and loses the reply. The prescriber has already approved the request.
The attempt lines show the answer and how many requests reached the pharmacy.

```python run
from apps.patient_access.app import COORDINATOR, PHYSICIAN, REFILL
from apps.patient_access.records import synthetic_records
from apps.patient_access.scenarios import Clinic
from causeway.errors import OutcomeUnknown


class LostReply(dict):
    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        raise TimeoutError("The request arrived but the reply was lost")


records = synthetic_records()
records.refills = LostReply()
clinic = Clinic(records)
run = clinic.run(COORDINATOR, "treatment", "PT-1001")
ask = {"patient_id": "PT-1001", "prescription_id": "RX-3001", "pharmacy": "pharmacy-harbor"}
pause = clinic.waits(run, REFILL, ask, "refill-1")
clinic.decide(pause.approval_id, PHYSICIAN)

for attempt in (1, 2):
    try:
        run.act(REFILL, ask, key="refill-1")
    except OutcomeUnknown as error:
        print(attempt, error, len(records.refills))

receipt = clinic.platform.guard.reconcile(pause.action_id)
print(receipt.result_class, receipt.verified)
```

```text output
1 outcome_unknown 1
2 outcome_unknown 1
success True
```

The repeat left one request on file. The final line means both the lookup and verification succeeded.
This example simulates a timeout in one process. The [crash tests](../../tests/test_guard_crash.py)
and [store tests](../../tests/test_store_processes.py) exercise process failure.

## What you must bring

Choose a target that remembers the key, or implement a lookup for the effect itself.
A [money capability](../../src/causeway/registry/capability.py) needs a reconciler.
Return `None` if only a person can tell. Plan who will do that work.

[All pages](../index.md) · [Handle an incident](../guides/operate-and-handle-incidents.md)
