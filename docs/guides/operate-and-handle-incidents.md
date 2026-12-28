# Operate, and handle an incident

For the operator on duty. What should I stop and inspect before another request?

![Stop harmful starts and hold disputed history. Check whether a worker is still active before treating its missing reply as an abandoned start.](../charts/incident.svg)

## Something is wrong right now

A switch stops new work in its scope. A hold prevents disposal.
Use both if a bad request may have reached the outside system.

1. **Contain the harm.** Stop matching starts. If scope is uncertain, stop all
   governed work. Pause incoming traffic and contact the outside service about
   anything already in flight.
2. **Keep the original request key.** A caller's timeout can follow a successful payment. Block
   automatic retries and requests under new keys while you check.
3. **Preserve the record.** Place a hold on the run or subject. Secure separate
   copies of anchors, logs and outside records. Record who owns the incident.
4. **Trace the action.** Match tenant, run, action, build and target. Compare
   the request, what the reviewer saw and what actually reached the target.

### Try the stop and hold

Use the sample clinic from the checkout. Its read succeeds before the stop.
The next attempt should fail. The switch belongs to the platform history,
so look for the refusal and the hold in this run.

```python run
from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.errors import PolicyDenied
from causeway.evidence import reconstruct
from causeway.sdk import Platform

clinic = Platform.build(build())
run = clinic.begin(
    principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment", subject="PT-1001",
    capabilities=frozenset({"chart.read_summary"}),
)
run.act("chart.read_summary", {"patient_id": "PT-1001"})

# Stop new reads.
clinic.set_switch(
    "capability:chart.read_summary", off=True, by="on-call-3", reason="Incident 42"
)
try:
    run.act("chart.read_summary", {"patient_id": "PT-1001"})
except PolicyDenied as refusal:
    print("now:", refusal)

# Keep this run.
clinic.store.set_hold(
    hold_id="incident-42", active=True, authority="General Counsel", run_id=run.run_id
)

# Read the timeline.
story = reconstruct(clinic.store, run.run_id)
print("changes made, or possibly made:", len(story.possible_side_effects))
for event in story.timeline:
    print(" ", event.event_type)
```

```text output
now: not_permitted
changes made, or possibly made: 0
  delegation.minted
  tool.action_proposed
  policy.evaluated
  tool.action_started
  tool.action_succeeded
  policy.denied
  hold.set
```

### Choose the scope

Use [Platform.set_switch](../../src/causeway/sdk/platform.py). With `off=True`
it checks capability, domain and model names. An unseen tenant raises a warning
after the change. Check the spelling. The store alone checks the scope's form but cannot
tell if a capability exists.

| Scope | What it stops |
|---|---|
| `all` or `tenant:x` | Matching action starts, governed reads, model calls and the run's search and note operations |
| `domain:x` or `capability:x` | Matching actions, including governed reads and applicable lasting memory writes |
| `model:x` | Selection of that model. An eligible [stand-in](../how-it-works/model-budget.md) may still answer a completion. |

The [start transaction](../reference/store.md) checks switches again, even after
a vote. Lists check between items. A switch cannot recall a call or take back
a document already read. It does not stop arbitrary code, the evidence tools or
a direct connection to the other service.
[Run checks](../../src/causeway/sdk/run.py) · [Model selection](../../src/causeway/gateway/model_gateway.py)

For a single run, its owner can call `run.end`. A workflow can be cancelled
through `WorkflowRunner.cancel`. Check existing starts separately. If the owner
is gone, use the operator procedure below.

### Reopen deliberately

Name who may lift each stop. Test the repair on invented data. Keep the hold
while the investigation continues. In this drill, lift just the capability
stop and repeat a read.

```python run
clinic.set_switch(
    "capability:chart.read_summary", off=False, by="on-call-3", reason="42 drill complete"
)
probe = run.act("chart.read_summary", {"patient_id": "PT-1001"})
print(probe.result_class)
```

```text output
success
```

## End an abandoned run

First confirm the caller stopped. `platform.end_run` takes the run id, a person
and a reason. Use a different person in the same tenant with a recent multi-factor
sign-in. They need authority for every proposed or waiting action. With none pending,
the last action's terms apply. With no actions, use the `platform-approver` role.

Write a specific reason, such as “The member withdrew this request”. In English
use at least four words containing letters. The [reason check](../../src/causeway/policy/pack.py)
also recognises scripts commonly written without spaces.

An active start or unresolved outcome blocks cancellation. [Investigate it](#unknown-outcomes).
A person can settle delivery even if verification failed. Cancellation of an active
run records `run.failed` with status `cancelled` and a protected reason. The guard
closes outstanding proposals and requests waiting for approval. Check the queue again if interrupted. The ended run
cannot start another action. [Operator checks](../../src/causeway/sdk/platform.py)
and [run states](../how-it-works/runtime.md) explain the boundary.

## Renaming or retiring a capability

Check the old ids recorded on `platform.started`. Keep former names on the
successor and list removals without a successor in `AppSpec.retired`.
An old stop can still apply. [Plan the change](releases.md#keep-name-history).

## Old and new workers at the same time

An old worker can stay up after it loses permission to start new effects.
The caller sees `not_permitted`. If the [protected reason](../../src/causeway/stores/_sql.py)
is `stale_code`, check the incoming release's overlap and any changed names.
[Compare releases](releases.md) before restarting an old worker.

## Approvals from an old build

Read `waiting_under_other_build` on the start event. Inspect the
[approval queue](../how-it-works/approvals.md) and compare the stored build
with `platform.code_digest.all`. Do not transfer votes. For obsolete work,
check that nothing started, close the wait and seek a fresh decision.
An emergency review of work already done still needs an answer.

## A list stopped part way

Read the item events and receipt in order. Compare `items_done` with `items`
on a reconciliation event if there is one. A stop between calls
can leave just a partial receipt and a `tool.action_part_done` event. A person can confirm delivery while verification
is pending. Never infer the unsent items by subtracting the verified count alone.
Once the remaining items are known, propose only those under a new key and
obtain any required votes. [Resolve a partial list](../how-it-works/lists.md)

## Questions, and where the answer is

| Question | First record to read |
|---|---|
| Did it run? | `platform.store.action(action_id)`, its receipt and the target's record |
| Why was it refused? | `platform.why` with the reader and reason |
| What did the reviewer see? | Check earlier packet opening events and vote digests first. Calling `platform.approvals.look` with reader and reason adds a new opening. |
| Who might have seen this person's data? | `history_for` with the keyed subject reference |
| Could someone be guessing hidden values? | `hidden_values_written` grouped by person and subject. A match alone does not prove guessing. |
| What can an investigator retain? | A restricted `forensic_package` for a run or an independently [verified export](hand-evidence-to-an-auditor.md#3-the-auditor-checks-it) |

A permitted request can still be wrong. Check the agent's notes against
the arguments and packet. Look for instructions inside a document the
agent treated as a request. Keep precise reasons in the protected record.

## Unknown outcomes

Use an application [factory](../how-it-works/crash-and-recovery.md#two-kinds-of-factory)
that opens the original store with its keys. Loading it can register a
[release](releases.md).

```console run
$ causeway reconcile --help | sed -n 1,4p
usage: causeway reconcile [-h] [--json] --app MODULE:FACTORY [--store FILE] [--key-file FILE]
                          [--recover] [--mark-unknown] [--by ID] [--reason TEXT]
                          [action ...]
```

- After a crash, use `--recover` only with exclusive access. It processes
  abandoned proposals and starts across the store and sweeps expired waits
  before it checks any action ids you supplied.
- If other workers must stay up, check `platform.guard.stuck()` and the last
  item event. Confirm the worker really stopped. Use `--mark-unknown` with
  one id, `--by` and `--reason`. The command records doubt and then attempts lookup.
- Ordinary lookup selects `unknown` and `unverified`. A list with a pending
  check in a final state needs `platform.guard.reconcile` by id. If the target
  cannot tell, keep the incident open. Ask an independent authorised reviewer
  to [settle](../how-it-works/states.md#getting-out-of-unknown) only with evidence.

With no ids, the command attempts every selected action in the store.
Exit code 1 means at least one lookup is unresolved or a start looks stuck. Inspect the results even on success. The
[command](../../src/causeway/cli/act.py) can report possibly running starts
without failing. Alert separately if the command cannot run.

### Payment still open

A payment in doubt can block another on the same resource in that tenant and
currency, even across keys and requesters. If either resource is missing the
[store compares](../../src/causeway/stores/_rules.py) the subject and amount.
That block can outlast the limit window.

If an unverified receipt says `landed`, keep the key. Check the recipient,
amount and verification result. Resolve any pending check. Delivery alone
cannot overturn a failed check. The separate block on another payment lifts,
so keep the affected work stopped. The payment still counts within the limit window.

### When the store cannot write

Route `causeway.store` to the duty team. The [guard's logger](../../src/causeway/gateway/store_watch.py)
covers writes through the guard. It reports failed writes at `ERROR` and slow writes over a second at `WARNING`.
Some refusals also produce warnings. A refused denial or stale event can be
`INFO`. Routine policy answers can pass without a log line. Look for action
and event identifiers where available, and the error class or elapsed time.
The logger deliberately omits arguments and error messages.

## Every day, week and quarter

Use these suggested duties as a starting point for your local schedule.

| When | Owner and task |
|---|---|
| Throughout the day | Operations checks stuck starts and doubts. Records staff send anchors to independent custody and take backups. |
| During quiet periods | Schedule `platform.guard.sweep()` to close expired proposals and waits. Starting a run can also trigger a sweep. |
| Daily | Reviewers check overdue emergency reviews first. They can block another emergency by that requester. |
| Weekly | Service owners compare refusals, unanswered approvals and hidden value matches. Investigate repeated outages or a queue that always says yes. |
| Quarterly | Operators restore a copy, check an old anchor and practise stopping and reopening a capability. |
| By `review_by` | The owner reassesses the use case. The production check refuses a new platform startup after this date. It does not shut down an existing worker. |

## Keys

Keep the tag key stable. For signing key changes retain verification keys
for outstanding votes and anchors. If a key may have leaked, isolate it and
review evidence since the last trusted use. [Connect your systems](connect-your-systems.md)

## Back up and restore

Use the backup command on a live store. Keep a restored copy switched off
until the service owners reconcile later effects and limits. Follow the
[restore drill](backup.md) before enabling work.

## Deleting on time

A run hold keeps the whole run, including every item in a list. To estimate its
scope, use the earlier clinic session. With live work, preserve first if deletion
is imminent. Repeat the count if more actions can arrive.

```python run
store, run_id = clinic.store, run.run_id

# Count before placing a hold
# In this drill the existing hold stays in place while we count.
actions = [
    store.action(event.action_id)
    for event in store.events(run_id=run_id)
    if event.event_type == "tool.action_proposed" and event.action_id
]
print(len(actions), "actions")
for action in actions:
    intent = action.intent
    if intent.items_argument:
        items = intent.arguments.get(intent.items_argument)
        print(intent.action_id, len(items) if items is not None else "unknown", "items")
```

```text output
2 actions
```

This counts proposals. After disposal, check the receipt, any counts
on the closing event and the individual item events. A normal success
event alone does not give a total. [Check retention and holds](disposal.md) before lifting anything.

## After an incident

Compare the independent evidence with the [timeline](../how-it-works/evidence.md).
Document unresolved doubts and who will pursue them. Reproduce the failure
with invented data and see the test fail before repairing its cause.

[All pages](../index.md) · [Crash and recovery](../how-it-works/crash-and-recovery.md)
