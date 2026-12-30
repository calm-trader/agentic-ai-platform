# Dispose of records on schedule

For operators and auditors. What can be deleted now and what still remains?

![An old enough settled action can lose detail after holds and reviews clear. Events and matching tags stay. Readers can delay file cleanup.](../charts/disposal.svg)

Clear only records whose retention period has passed. A hold suspends
disposal for the records it covers. Open outcomes and unanswered emergency reviews can also keep
an action on file.

A retention class groups records with the same minimum period. The
cutoff is the date and time before which records may qualify.
A records officer chooses the class, cutoff and authority. An operator runs the
job. An auditor checks the disposal events and follows up on copies.
Causeway provides no background disposal job.

**You cannot delete just one customer's records.** If two customers have
eligible records in the chosen class before the cutoff, the job can
remove details for both. Looking up one customer below does not narrow
the job. Check the class and cutoff before you run it.

## Look up one record

A hospital records officer can start with a patient's keyed subject
reference to find every covered run. At a bank, look up one disputed
transfer by action id. At an agency, use the run id for a case review.
Set `custody_role="records"` on `AppSpec` to give the records role access.
Choose a sign-in role allowed to read the ledger for that tenant. If you
list roles, include it there too. Omit the setting to disable questions.
An empty or unknown role stops the app at startup. The command line uses
the same authority. Each question records the reader, scope, a keyed
reference and the number of answers. A refusal returns no records.

Call `platform.custody(reader=officer, subject_ref=ref)`. Use `action_id`
or `run_id` instead for the other two searches. A run report includes the
same answers with `run.report(reader=officer)`. Each line gives a reference,
state, reason, time, any retention deadline and possible copies. It omits
the content. The command reads a sign-in token from standard input through
the app's verifier.

`causeway evidence custody --app records:build --run RUN_ID`

Use `--action` or `--subject-ref` for the other searches. A held record
waits for every covering hold to end. A due record still needs a disposal
job. A question can find new text about
an action that was already cleared. Its answer lists the references
until the text goes. During cleanup the journal or free pages may hold
text from the affected records. Clean covers
the working store alone. Restoring an earlier backup can bring old text
back. Check later holds and disposals before allowing work on the copy.
Other systems, model provider logs and copies made by people are outside
Causeway's control.

## Decide what is due

Start through `Platform.build` with the intended profile, signer and original
tag key. The tag key lets the store match past requests without their original
values. Check the [retention schedule](../reference/profiles.md) for each
class. Startup writes the default and updates the minimum days in the store.
A record written without a known period stays on file. Shortening the
schedule preserves the minimum already promised. A longer current
period applies while it is in force. A missing or changed promise that
disagrees with the ledger stops verification and disposal.

Use a cutoff no later than the store's current time minus the class minimum.
With a schedule installed, an unknown class or `days` set to `null`
stops disposal. Agree a period, update the profile and start again.
The [age check](../../src/causeway/life/custody.py) uses the store clock.

| Record | When the store can clear it |
|---|---|
| Action, approval packet and vote reasons | The selected class matches and settlement was strictly before the cutoff. The action must be free of holds and any required outstanding emergency review. |
| Protected event detail | The event itself predates the cutoff. Each piece has its own date and term. A packet waits for its action. Text added after disposal starts a new period under its own class. |
| Saved run state | The run ended and its save predates the cutoff. Every action has been cleared. The longest applicable term runs from the save. The selected class belongs to an action in the run, or is the default if there were none. |

Holds apply to every row in this table. A pending vote, an abandoned start or an unknown outcome can keep an action.
An action and its original packet go together. A late vote can therefore
delay disposal until the vote's own period ends.
Time runs from settlement, even if the proposal is much older. A person
confirming delivery can start retention while the result remains unverified.
A later verdict can update the settlement time. Before disposal, check
for pending verification and preserve any record still needed for a
lookup. Once cleared, even a person-confirmed delivery with a pending
check can no longer be [verified by the guard](../../src/causeway/gateway/transaction_guard.py).
[Settlement tests](../../tests/test_store_disposal.py) exercise both single
actions.

A required emergency review can still hold up disposal after settlement.
Keep the verifiers for past votes available to the worker that runs disposal.
If it cannot verify a late answer, the record stays on file. Restore the
verifier and retry through the app. An action denied or made stale before
starting needs no such review.
[End abandoned runs](operate-and-handle-incidents.md#end-an-abandoned-run)
only after investigating their work.

## Check the scope of holds

To place a hold, call `store.set_hold` with `active=True`, a hold id,
authority and either a run id or a keyed
subject reference from the events. The return value counts distinct forms
already on file. A hold covers later runs too. It groups the same spellings
as a limit, including case and leading zeros in numbers. For example,
`M-01` and `m-1` share a hold. Disclosure history follows the same recorded links.

A hold covers whole matching runs, including parties named in a declared
argument, notes, retrieval queries and votes without a subject reference.
The link comes from the run or the recorded party. The store does not
recognise a person from words in free text. For platform events the hold
covers the matching event itself.

A [run hold](operate-and-handle-incidents.md#deleting-on-time) covers every
action. Record each independent hold. Lift only the
specified one with `active=False` when authorised. The others still apply.
A hold cannot bring back deleted data or stop new actions.

## Try keeping and clearing the same action

Use the invented clinic in the checkout. This in-memory drill advances a shared
clock past the profile minimum. Never move the clock on a working store.

```python run
from datetime import UTC, datetime, timedelta

from apps.patient_access.app import PHYSICIAN, WORKLOAD, build
from causeway.sdk import Platform
from causeway.stores import MemoryStore

now = datetime.now(UTC)

def clock():
    return now

spec = build()
with Platform.build(spec, store=MemoryStore(clock=clock), clock=clock) as clinic:
    run = clinic.begin(
        principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment", subject="PT-1001",
        capabilities=frozenset({"chart.read_summary"}),
    )
    receipt = run.act("chart.read_summary", {"patient_id": "PT-1001"})
    run.end()
    store = clinic.store
    kind = store.action(receipt.action_id).retention_class
    days = spec.profile.retention_days[kind]
    cutoff = now + timedelta(days=1)
    now = cutoff + timedelta(days=days)
    for active in (True, False):
        store.set_hold(run_id=run.run_id, hold_id="case", active=active, authority="records")
        store.dispose(before=cutoff, retention_class=kind, authority="records")
        action = store.action(receipt.action_id)
        print("held", active, "cleared", action.redacted, "status", action.status)
        assert bool(action.intent.arguments) == active
        store.verify()
```

```text output
held True cleared False status succeeded
held False cleared True status succeeded
```

The status survives both passes. The second removes the arguments. Check
`protected.disposed` in the platform history for the authority, class, time,
references, action ids and run ids. The return value from `dispose` counts
cleared actions, removed protected values and reduced run states together.
It cannot tell you how many people or bytes that represents.

## What stays in the store

[Redaction](../../src/causeway/stores/_redact.py) clears arguments, outputs,
external delivery references, packet arguments and vote reasons. It leaves ids, including
the requester, times, decisions, vote signatures and digests, delivery and
verification information. The receipt still identifies the action and
evidence. The delegation loses its signature. The chain stays intact. An ended checkpoint can shrink to its status. Read marks remain.

Counted payments and quantities can still affect limits and returns.
Keyed tags let the store recognise a repeat or match a party without keeping
the original comparison text. A declared `names_party` value on a write can
matter to a later undo.

The [store](../../src/causeway/stores/_sql.py) can refuse disposal if it cannot
keep tags still needed inside a limit window or for the
[72-hour address warning](../how-it-works/parties.md). Open through the
platform with the correct key. Before extending a window, check whether
older actions still have the required information.

## Check the file and every copy

A successful transaction can leave old SQLite pages on disk. Schedule disposal
away from long exports, backups and checks. [SQLite cleanup](../../src/causeway/stores/sqlite.py)
tries to fold the write-ahead log back into the file and truncate the log.
A reader can delay that step. Investigate a `RuntimeWarning`. End the long read
and ensure a later write completes cleanup. Writers in other processes retry too.

Track backups, extracts and case packages separately. Apply their own holds
and schedules. Clearing the live file cannot remove text from an earlier copy.

[All pages](../index.md) · [Check the history that remains](../how-it-works/evidence.md)
