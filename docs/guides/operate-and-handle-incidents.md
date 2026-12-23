# Operate, and handle an incident

**For:** whoever is on duty, and whoever investigates later.
[Up: all pages](../index.md) · How it works: [evidence](../how-it-works/evidence.md), [crash and
recovery](../how-it-works/crash-and-recovery.md)

## Something is wrong right now

1. **Stop it.** Use the narrowest switch that covers the problem.
2. **Do not retry anything.** A failed action may have happened.
3. **Keep the evidence.** Put a hold on the run or the person, so that nothing is deleted.
4. Then find out what happened.

Here are all four on the clinic from the other pages.

```python run
from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.errors import PolicyDenied
from causeway.evidence import reconstruct
from causeway.sdk import Platform

clinic = Platform.build(build())
run = clinic.begin(
    principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment", subject="PT-1001"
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

A switch works at once, also for actions that are already waiting for a person. It is read for the last
time in the transaction that starts an action. An action that has started is not called back: look at
its status. The switch itself is an event, with who and why.

What each switch stops:

| Switch | Actions and governed reads | Model calls | `run.retrieve`, `remember`, `recall` |
|---|---|---|---|
| `all`, `tenant:x` | Yes | Yes | Yes |
| `domain:x`, `capability:x` | Those of the domain, or the one | No | No |
| `model:x` | No | Calls to that model | No |

Each refusal is an event of the run. Your own code runs on: a program that already holds a document or
a note keeps it.

To stop one piece of work and leave the rest running, end its run: `run.end(reason=...)`, or
`WorkflowRunner.cancel`. Its waiting actions are closed, their approvals leave the queue, and it can
start nothing more, from any process.

## Questions, and where the answer is

| Question | How |
|---|---|
| Did the payment go out? | `platform.store.action(action_id).status`. If it is `unknown`, ask with `reconcile` |
| Why was it refused? | `platform.why(action_id, reader=..., reason=...)` |
| What was put before the approver? | `platform.approvals.look(approval_id, reader=..., reason=...)`, by a person of the same tenant. Opening it is on record. Who opened it before is in the events of the run. In an emergency it shows the reason and the checks that were skipped |
| Is somebody guessing at hidden values? | `hidden_values_written(store)`. One or two are often a value that the user typed |
| Who touched this person's data? | `history_for(store, subject_ref)` |
| Is somebody guessing at hidden values? | `hidden_values_written(store)`. One or two are often a value the person typed. A long row is worth a question |
| A record an auditor can check alone | [Hand evidence to an auditor](hand-evidence-to-an-auditor.md) |
| Everything for an investigator | `forensic_package(store, run_id, reader=..., reason=...)` |
| Is the record whole, up to the anchor? | `causeway evidence verify --store FILE --anchor FILE --public-key KEY` |

The skill [`causeway-incident-replay`](../development-cycle.md) does this in order. It says "may
have" where nobody knows, and it does not close the incident while an outcome is unknown.

**An action can be permitted and still be wrong.** Compare three things: what the agent noted, what
the arguments were, and what the approver was shown. Text in a document that gives orders is the
usual sign of an injection.

## Unknown outcomes

```console
$ causeway reconcile --app your_app.app:live
```

This asks the other system about each action that is `unknown` or `unverified`. `live` is a function
that [returns your running platform](../how-it-works/crash-and-recovery.md#two-kinds-of-factory), with
its own store and keys. Add `--recover` once after a crash, when nothing else is running.

If the other system cannot tell, a person has to look there. The key stays taken until then. The
amount [counts against its limit](../how-it-works/states.md#getting-out-of-unknown) until the action is
settled as not executed, or until it leaves the time window of the limit.

Look at the number of unknown and unverified actions every day. If it is not zero, a reconciler or a connection
needs work.

## Every day, week and quarter

| When | What |
|---|---|
| Every hour, or more often | Take an anchor and send it to another place. How often is how much you can lose |
| Every hour | `platform.guard.sweep()`, which closes approvals that nobody answered. Starting a run does it too |
| Every day | Unknown and unverified actions. Emergency reviews that are open, first those past their date: they keep that person from declaring the next emergency. A late answer still counts and is marked `late`. They are in the queue of the capability, or in `platform-review` for the role `platform-approver` if it names none |
| Every week | Hidden values written, by person. Refusals by reason. Approvals per person. Approvals that ran out without an answer |
| Every quarter | Check an old anchor. Use a switch in a drill. Read twenty approvals with the people who gave them |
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

## Deleting on time

`store.dispose(before=..., retention_class=..., authority=...)` deletes what a class no longer
needs. It skips anything on hold, anything not settled, runs that nobody ended, and emergencies
without a review. So end a run when its work is over. The chain
stays whole and shows that something was removed, when, and on whose authority. Causeway does not
run this for you. Your records schedule decides.

A class is kept for at least the `days` in its profile. An earlier cutoff is refused, and so is any
disposal of a class whose `days` are `null`: decide first, write it in the profile and start again.
The store learns the days when a platform starts on it.

Run it when nothing reads the store for long, such as a backup, an export or a check of the chain. The
deleted text leaves the SQLite file only when such a read has ended. If it lasts longer than half a
minute, `dispose` gives a `RuntimeWarning`, and the first write after the read finishes the work, whichever
process writes. A copy of the file made before that still has the text.

## After an incident

Write one test that repeats it and fails before the repair. Then decide where the repair belongs:
the declaration, a rule, a fact or the handler. A new sentence in the prompt is not a repair.
