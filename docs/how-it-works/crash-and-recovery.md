# Level 4: crash and recovery

![A timeline with four points where the process can die. Before the start is written, nothing happened. Between start and outcome, the action is unknown and the other system is asked. After the outcome, it happened once.](../charts/l4-crash.svg)

**Check the record before sending anything again.** The guard writes `started` in the same transaction
that spends an approval and takes the limit. It then calls the handler. A payment system cannot take
part in that transaction. The process can lose the answer even if the money moved.

## After a restart

Call `platform.guard.recover()` before accepting work. Run it with exclusive access to the store.
If there is work to recover, the guard refuses while this process is running an action or another
process holds the store open.

| Before recovery | After recovery | What to do |
|---|---|---|
| `proposed` | `denied` | Nothing started. A new proposal can use the key |
| `waiting` | `waiting` | Continue the original request if the approval and build still hold |
| `started` | `unknown` | Keep the key. Ask the other system |
| `unverified` or `unknown` | Unchanged | Check the receipt notes before reconciling by action id |
| Any final state, including `part_done` | Unchanged | Read the receipt if there is one |

`platform.guard.reconcile` asks the registered reconciler what happened to the key. It never calls
the handler. If the answer is uncertain, leave the action open. A false claim that nothing happened
can free the key for a second payment.

Prefer the recovered `CapabilityResult`. After a timeout a verifier may need
a reference that a bare `True` cannot supply. A failed check cannot be reversed
by confirming delivery. A receipt marked `landed` and still `unverified` needs
investigation. A negative lookup cannot erase a reply. Retry a verifier outage with
`reconcile`. A person can [settle a doubt](states.md#getting-out-of-unknown) after checking
the record.

For a list, the guard normally asks about the first item without a recorded success.
After a person confirms delivery, a pending check still concerns that item.
Even for `part_done`, `items_done` excludes it until the check passes.
Check delivery before proposing the rest under a new key. [How the answers change the state](states.md#getting-out-of-unknown)

## Started, and never ended

A full disk can leave an action at `started` while the service keeps running. `platform.guard.stuck()`
lists starts this process is no longer working on. While another process has the store open, it leaves
out recent work. For a list, the 15 minutes run from the last item event.

A long call might still be running. Check with the worker first. Then `platform.guard.mark_unknown`
can move one action to `unknown`. Supply the action id, who checked and the reason. Reconcile it
before considering another request.

## After a new version

A different build makes a waiting approval stale when the guard tries to use it. An action that
already started still needs an answer. Reconciliation goes by capability version.

The guard accepts the original version or one that includes it in `reconciles_versions`. Without
either, the action stays open. `platform.guard.beyond_reconciling()` lists these cases. A new
reconciler that looks in the wrong system can give a false no. Check it before naming an old version.

## Two kinds of factory

The reconcile command takes an application factory with `--app`. Use `--recover` only with exclusive
access. The command can then ask about unknown and unverified actions.

| Factory returns | Where the store and keys come from |
|---|---|
| `AppSpec` | For a local run, give the command `--store` and `--key-file` |
| `Platform` | Your factory supplies the running platform. Leave both flags out |

A durable store needs a stable `tag_key`. Rotating the signing key is separate. Changing the tag key
would make a repeated request look new. Keep the same store and tag key across restarts.

The store keeps the tool count and the lowest tool ceiling seen for each run id.
Reopening a run or resuming a workflow does not replenish it. A lost model reply leaves the token reservation in place.
`reconstruct` lists unfinished calls in `open_model_calls`. Starting another run still draws on
the [same daily limits](what-cannot-go-wrong.md#v10-a-ceiling-per-person-and-day).

A workflow can stay `blocked` until [reconciliation or a person's decision](states.md#getting-out-of-unknown).
A step that resumes
may read or return a compiled reply without a sender while an action waits.
It must still finish that action before another effect. Leaving it behind can fail
the run with `left_waiting`.

## Try it

The [sample clinic](../../apps/patient_access/scenarios.py) uses invented records. Here the pharmacy
saves a refill request and loses the reply. The prescriber has already approved the request.
Each line shows the attempt number, the answer and how many requests reached the pharmacy.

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

Use a target that remembers the key. If it cannot, look for the effect itself. Return `None` when
you cannot tell. MONEY requires a reconciler. Write `reconciler=lambda intent, key: None` if only a person can tell.

[Back to one action](3-one-action.md) · [Operations guide](../guides/operate-and-handle-incidents.md)
