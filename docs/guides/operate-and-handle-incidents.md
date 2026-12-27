# Operate, and handle an incident

| What you see | First move |
|---|---|
| A harmful request | Switch off the smallest scope that covers it |
| An approval from another build | Check the build and propose again |
| A list that stopped part way | Check how many landed before proposing the rest |
| A start with no result | Check the worker and reconcile |
| A dispute about what happened | Hold the record and reconstruct the run |

**For:** whoever is on duty, and whoever investigates later.
[Up: all pages](../index.md) · How it works: [evidence](../how-it-works/evidence.md), [crash and
recovery](../how-it-works/crash-and-recovery.md)

## Something is wrong right now

1. **Stop it.** Use the narrowest switch that covers the problem.
2. **Do not retry anything.** A failed action may have happened.
3. **Keep the evidence.** Put a hold on the run or the person, so that nothing is deleted.
4. Then find out what happened.

Run this drill with the example clinic from the repository root.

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

# 1. Stop. Scopes: all, tenant:x, domain:x, capability:x, model:x
clinic.set_switch(
    "capability:chart.read_summary", off=True, by="on-call-3", reason="Incident 42"
)
try:
    run.act("chart.read_summary", {"patient_id": "PT-1001"})
except PolicyDenied as refusal:
    print("now:", refusal)

# 3. Keep. Nothing about this run is deleted until the hold is lifted.
clinic.store.set_hold(
    hold_id="incident-42", active=True, authority="General Counsel", run_id=run.run_id
)

# 4. Find out.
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

`Platform.set_switch` refuses a capability, domain or model that this application does not have, and
warns about a tenant it has never seen. `store.set_switch` takes any name, for a tool without the
application, and a misspelt name there stops nothing.

A switch blocks matching starts, including work waiting for a vote. The store checks it
inside the start transaction. Lists also check between items. An action that has started is not called back: look at
its status. The switch itself is an event, with who and why.

What each switch stops:

| Switch | Actions and governed reads | Model calls | `run.retrieve`, `remember`, `recall` |
|---|---|---|---|
| `all`, `tenant:x` | Yes | Yes | Yes |
| `domain:x`, `capability:x` | Those of the domain, or the one | No | Lasting writes use the memory domain and its capabilities |
| `model:x` | No | Calls to that model | No |

Each refusal is an event of the run. Your own code runs on: a program that already holds a document or
a note keeps it.

To stop one piece of work and leave the rest running, end its run: `run.end(reason=...)`, or
`WorkflowRunner.cancel`. Its waiting actions are closed, their approvals leave the queue, and it can
start nothing more, from any process.

After containment, test the fix on invented data. Name who may restore
service. Keep the reason and the result of a small probe.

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

If the caller is gone, an operator can cancel the run by id. Check that work
has stopped. Use a person in the same tenant who did not start the run.
The person needs a recent multi-factor sign-in and authority to settle every
proposed or waiting action. If none remains, use the last action's terms.
If there are no actions, the person needs the `platform-approver` role.

Give a reason of at least four words. If the requester withdraws,
call `platform.end_run(run_id, person=reviewer, reason="The member withdrew this request")`.
This closes proposals and waiting approvals. The `run.failed` event records
the operator and the status `cancelled`. The reason is protected.

The call refuses while an action is `started`, `unknown` or still awaits a person after a failed check.
[Investigate it first](#unknown-outcomes). Once a person has settled the action,
the call goes through.
An ended run takes no more work, including app events and new helpers.
You can still read `run.report()`. Ending a run lets [disposal](#deleting-on-time) apply the usual retention rules.

## Renaming or retiring a capability

Keep every former id on its successor, for example `formerly=("visit.cancel",)`.
Call only the current id. Old actions still count for limits, conflicts, noes,
repeated keys and undos. A stop switch on an old name still stops the capability.
For a removal without a successor, set `retired=("visit.cancel",)` on `AppSpec`.
Keep retired ids in later builds. Review both lists in the gate.

A durable store compares the capability ids on earlier `platform.started` events
for the same app. A missing id stops the start until you account for it.
Earlier events without a list cannot tell you what disappeared.

## Old and new workers at the same time

These rules cover releases of your app on the same Causeway. For a change
of store format, [start on a new file](take-it-to-production.md#when-you-take-a-newer-version).

A start with other rules replaces the release before. Rules are the
declarations, the policy and the limits, not the build. From then on a worker
of the old release gets `stale_code` for every effect. Reads go on. A restart of
that worker warns and changes nothing: a crash or a nightly job must not bring old limits
back. A rename can prevent a normal restart once the new name has been used.

Only an operator with access rights to the store and the keys may call
`Platform.recover`. Never expose it to an agent. If only the original build
can answer, run it with
`Platform.recover(spec, action_id, store=store, signer=signer, ...)`.
Use the original environment, tag key and build settings. Close the store afterwards.
This checks one outcome just like `guard.reconcile`. It returns a receipt or reports
why the outcome is still open or the action did not run. It starts no worker and
leaves the current release and its limits in place.

For a rolling release, set `AppSpec(overlap=timedelta(minutes=30))` in the **new**
release. The old workers may finish for that long. Until then two sets of rules
decide side by side, so leave it at zero when the new release closes a hole.
The most is seven days. A canary with other rules lasts as long as the overlap.

To go back, start the earlier declarations under a **new** `AppSpec.version`. That
tells a decision from an accident. If a new capability has counted actions
under a former name, the start is refused, because the old release cannot count them.

## Approvals from an old build

Read `waiting_under_other_build` on `platform.started`. The gate also
reports a count with `--store`. Compare the action's build with
`platform.code_digest.all`. Declarations, tool summaries, Python files,
installed package versions and Python itself can change the build.
An identical redeploy can keep a waiting action.

The queue marks a request from another build or policy with `stale=True`.
The reviewer cannot vote on it. Reviews after the fact still need answers.
A new build cannot spend an old approval. On `stale_code`, check the
stored state first. End obsolete work, confirm nothing started, then
propose under the new build with a fresh key and get a fresh decision.
Do not transfer votes. If something already started, reconcile it by
capability version. A changed environment setting may leave the digest
unchanged. Review settings separately.

## A list stopped part way

Each required vote covers the whole ordered list. The handler gets one item at a time,
with the index appended to the key. A switch lets the current call
finish. Inspect `tool.item_done` in order and check the final receipt.
A lookup can confirm an item after the last item event. Read `items_done`
and `items` on `tool.action_reconciled`. The run report also gives the count.

| Record | What to do |
|---|---|
| `not_executed` before the first effect | Check why. Nothing holds the key |
| `part_done` | Keep the old key. Check `verified` before using `items_done` to plan the remaining work |
| `unknown` or `unverified` | Ask about the first item without a confirmed result. If marked `landed` and unverified, investigate it. Reconciliation runs no items |
| `succeeded` | All items landed. Check `verified` before claiming a verified result |

After [settlement by a person](../how-it-works/states.md#getting-out-of-unknown),
`items_done` counts the verified items. A person may have confirmed delivery
of one more. If `verified` is `None`, call `platform.guard.reconcile` when
the check is available. It asks for a missing id on that item alone.
If `verified` is `False`, the no stands. Investigate it. Do not resend that item.

For example, if two of five letters went out, a repeat of the original
key returns the partial receipt. Propose letters three to five as a new
action with a new key. Apply the rules and approvals again. To undo work,
use the compensation capability for the completed items only.

## Questions, and where the answer is

| Question | How |
|---|---|
| Did the payment go out? | `platform.store.action(action_id).status`. For `unknown` or `unverified`, check the receipt notes and reconcile if delivery is uncertain. If it is still `started` long after, [nobody wrote its end](#unknown-outcomes) |
| Why was it refused? | `platform.why(action_id, reader=..., reason=...)` |
| What was put before the approver? | `platform.approvals.look(approval_id, reader=..., reason=...)`, by a person of the same tenant. Opening it is on record. Who opened it before is in the events of the run. In an emergency it shows the reason and the checks that were skipped |
| Who touched this person's data? | `history_for(store, subject_ref)` |
| Is somebody guessing at hidden values? | `hidden_values_written(store)`. One or two are often a value the person typed. A long row is worth a question |
| A record an auditor can check alone | [Hand evidence to an auditor](hand-evidence-to-an-auditor.md) |
| Everything for an investigator | `forensic_package(store, run_id, reader=..., reason=...)` |
| Is the record whole, up to the anchor? | [Verify the export](hand-evidence-to-an-auditor.md#3-the-auditor-checks-it) |

The skill [`causeway-incident-replay`](../development-cycle.md) does this in order. It says "may
have" where nobody knows, and it does not close the incident while an outcome is unknown.

**An action can be permitted and still be wrong.** Compare three things: what the agent noted, what
the arguments were, and what the approver was shown. Text in a document that gives orders is the
usual sign of an injection.

## Unknown outcomes

Use the [live factory](../how-it-works/crash-and-recovery.md#two-kinds-of-factory)
that opens your durable store and keys. The reconcile command asks about
unknown and unverified outcomes. Run the help command to see the arguments.

```console run
$ causeway reconcile --help | sed -n 1,4p
usage: causeway reconcile [-h] [--json] --app MODULE:FACTORY [--store FILE] [--key-file FILE]
                          [--recover] [--mark-unknown] [--by ID] [--reason TEXT]
                          [action ...]
```

After a crash use `--recover` only when every worker has stopped.
If other workers must stay up, identify the stuck action and its worker.
For one abandoned start use its action id with `--mark-unknown`, `--by`
and `--reason`. This records uncertainty. It does not reverse an effect.

Check that the original worker really stopped before marking an action
unknown. For a list, check the last item event as well as the start time.
A long list that still makes progress may have a live worker.

An automatic lookup of an older action needs a version that
[can answer for it](../how-it-works/crash-and-recovery.md#after-a-new-version).
If the system cannot tell, an authorised reviewer can
[settle the doubt](../how-it-works/states.md#getting-out-of-unknown) from independent
records. The requester cannot settle it. Keep the reason in the evidence.

An uncertain payment holds its key. It also blocks a new payment
on the same resource in that tenant and currency, even under a
different key or principal. With a missing resource the store compares
subject and amount instead. This block outlasts the limit window.

If the receipt notes say `landed` but the state is `unverified`,
investigate the recipient, amount and failed check. Do not retry the
payment. Reconciliation cannot clear that failure. The key stays held.
The pending step still needs a person's decision. The separate block
on payments lifts, so another run may pay or undo within limits. The payment still [counts toward totals](../how-it-works/decision.md#money-over-time)
inside the window.

Run this every day, or more often, and let code 1 raise an alarm. Do not count only `unknown` and
`unverified`: an action that is stuck at `started` is neither. A case that stays open can also mean the
system delivered a result that failed a check.

**When the store itself fails**, it cannot write that down. So the logger `causeway.store` gets one line for
each write of the guard that failed (`ERROR`), was refused, or took longer than a second (`WARNING`; `INFO` if it only lost a race and nothing ran). The line
holds the action, the type of the event and the class of the error, and no content. Send that logger to
whoever is on duty.

## Every day, week and quarter

| When | What |
|---|---|
| Every hour, or more often | Take an anchor and send it to another place. How often is how much you can lose |
| Every hour | `platform.guard.sweep()`, which closes approvals that nobody answered. Starting a run does it too |
| Every day | Reconcile unknown, unverified and stuck actions. Emergency reviews that are open, first those past their date: they keep that person from declaring the next emergency. A late answer still counts and is marked `late`. They are in the queue of the capability, or in `platform-review` for the role `platform-approver` if it names none |
| Every week | Hidden values written, by person. Refusals by reason. Approvals per person. Approvals that ran out without an answer |
| Every night, or more often | [Back up](#back-up-and-restore) the store to another machine |
| Every quarter | Restore a backup in a drill. Check an old anchor. Use a switch in a drill. Read twenty approvals with the people who gave them |
| At `review_by` | Decide if the use case should go on. In production the platform does not start after that date |

**Numbers worth a second look**

- *Nobody ever says no.* People may be approving without reading. Send fewer, with more on the screen.
- *The same reason for refusal, all day.* A rule is wrong, a fact source is down, or somebody is
  trying doors.
- *Many `unavailable`.* The guard refuses while a system is down, and your users will look for a way around it.
  Fix the system.

## Keys

Add the new key, start to sign with it, and keep the old public key until every approval and every
anchor that it signed is no longer needed. If a private key may have leaked, treat every vote and
anchor since the last safe moment as unproven.

## Back up and restore

Do not copy the file of a store in use: the newest changes are in a second file beside it. Use the command.
It works while the service runs, checks the copy and never writes over a file. Code 1 means that the copy is
there and the original is damaged: keep both. A job that was stopped leaves a file ending in `.part`. That is no
backup, so delete it. The copy keeps the original store format.
Make and restore backups with the Causeway that made the store. You can
still check the evidence in copies of forms 7, 8 and 9. A different store
format [needs a fresh file](take-it-to-production.md#when-you-take-a-newer-version).

```bash
causeway backup desk.db desk-0300.db --by "night job"
```

Keep the copy encrypted, on another machine. Keep the signing keys and `tag_key` apart from it. Without
`tag_key` the copy does not start. A copy holds text that [disposal](#deleting-on-time) later removes from the
original, so delete old copies by the same dates.

**A restored store has forgotten what happened since.** Its limits start lower, and a payment that was made
would look new. So in every copy the switch `all` is off, and nothing acts until you turn it on:

1. Stop all workers. Move the damaged store aside with its `-wal`, `-shm` and `-journal` files, and keep it with its anchors.
2. Restore with `causeway backup desk-0300.db desk.db --by "on-call-3"`. It checks both `desk.db`
   and `desk.db.part` for those three side files. If one remains, keep it with the old store and
   choose a clean name. The command records the switch in the new copy. Start one worker.
   Until step 5, a worker refuses a stray `-wal` or `-shm` file. A `-journal` file may belong
   to the worker after a crash. Only the restore command can check for it safely.
   Copying the file into place by hand skips that check.
3. Check against the newest [anchor](hand-evidence-to-an-auditor.md#1-take-an-anchor).
   A later anchor may show a short chain or a different event at the same position.
   Use the event count from the original backup job. Each copy adds its own switch event.
4. Ask each system you act on what it did since the backup. Correct your own records, and pause
   whoever has reached a limit.
5. Take a new anchor. Turn the switch on, with the reason. `causeway reconcile --recover` works after that.
   Let a check that is still reading end first:

```python
platform.set_switch("all", off=False, by="on-call-3", reason="Compared with the bank since 03:00")
```

Practise this before you need it. How often you copy is how much you may have to look up by hand.

## Deleting on time

A hold on a run keeps all its actions. A list counts as one action.
Even if only one item is in dispute, the hold keeps the whole list.
Before placing a hold, count the actions and check each list size.
Use the platform's store and the run id under review.

```python
# Count before placing a hold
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

Use `store.set_hold` as in the [incident drill](#something-is-wrong-right-now).
Check again if the run can still take new actions. A hold cannot restore
content already deleted.

`store.dispose(before=..., retention_class=..., authority=...)` deletes what a class no longer
needs. It skips holds, unsettled actions and emergencies still under review.
A person who confirms delivery starts the action's retention period, even when
the result stays unverified. Disposal removes the arguments, outputs, packet
contents, reasons and protected details. It keeps the decision, the verifier's
answer, keyed tags for the request and subject, and the references, amounts and
units needed for limits and returns. After
disposal, check the original system for details. A reopened store can
reuse the party, resource and requester tags saved at proposal. A write
also keeps tags for arguments marked `names_party=True`, including each
item of a declared list. A later release may use that write as an undo.
Disposal clears the comparison keys. The requester id stays on the audit
record. A store used without a signer must read that id for each erased
start that has no tag in the window. If a required tag
is missing during a limit window or the 72 hour address warning, disposal
stops. Open the store through `Platform.build` so it can make the tag.
It can clear a run's saved state only after the run ends and all its actions have
been cleared. [End abandoned runs](#end-an-abandoned-run) when their work is over. The chain
stays whole and shows that something was removed, when, and on whose authority. Causeway does not
run this for you. Your records schedule decides.

A class is kept for at least the `days` in its profile. An earlier cutoff is refused, and so is any
disposal of a class whose `days` are `null`: decide first, write it in the profile and start again.
The store learns the days when a platform starts on it.

For a deletion drill, pass the same clock to both. Moving only the
platform clock leaves the store's timestamps and minimum age check
on its own time. Use a test file and your test signer.

```python
store = SqliteStore("drill.db", clock=clock)
platform = Platform.build(spec, store=store, signer=signer, clock=clock)
```

Run it when nothing reads the store for long, such as a backup, an export or a check of the chain. The
deleted text leaves the SQLite file only when such a read has ended. If it lasts longer than half a
minute, `dispose` gives a `RuntimeWarning`, and the first write after the read finishes the work, whichever
process writes. A copy of the file made before that still has the text.

## After an incident

Write one test that repeats it and fails before the repair. Then decide where the repair belongs:
the declaration, a rule, a fact or the handler. A new sentence in the prompt is not a repair.
