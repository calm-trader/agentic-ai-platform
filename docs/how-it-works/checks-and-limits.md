# What was checked and what stays open

A safe answer to “Can I try again?” depends on the record at the other
end. Causeway can show that a request never started. If it might have
started, ask the service that owns the record before doing anything else.

## What independent readers tried

Independent AI reviewers who had not written the changes worked separately. One tried to
learn about a patient, one ran payments and approvals, one operated a busy
store through failures and one built apps from the public guides. They
found real mistakes. The checks below cover those examples after changes
to the code. The [record owners](records.md) show where each decision lives.

| What they tried | What held in the examples and what changed |
|---|---|
| Look up a patient through search after the chart refused access. Ask which people a message concerned. | The chart refused the read, but search could show the page. Search now asks the same question about the reader. A page about a person needs a source to check. History now follows other named parties as well as the main subject. [Access checks](../../tests/test_properties_privacy.py) |
| Refund one of two payments to the same payee. Lose a reply, retry, then receive conflicting answers. | A payee alone left valid refunds stuck. Each return now names one payment. A lost reply still needs a lookup. Conflicting delivery answers stop further attempts under the key. A receipt of delivery alone cannot prove that the right record changed. [Payment and recovery checks](../../tests/test_properties_sequences.py) |
| Interrupt a write, fill a disk, open the file beside another worker and start a replaced worker. | A healthy file could be reported unreadable. SQLite now reads the version under its locks with its log. A replaced worker refused new work but left no warning. It now logs the refusal. Check the worker log for that warning. [Store checks](../../tests/test_store_open.py) |
| Wait between two votes, let the question expire and install a form with another required field. Follow the tool’s reply literally. | Votes now share the question’s deadline. Expired votes are visible. An incompatible form can get a new key only after the old question closed without starting. An uncertain effect still needs a person. [Advice checks](../../tests/test_properties_advice.py) |

## Limits that matter in use

- **Withdrawal stops the next read.** A run and its helpers can still
  use what they already read in notes and model prompts. End the run to
  stop that use. Handle copies already sent elsewhere with their owners.
- **A search page names one person.** If the text covers two people,
  anyone allowed to read about the first can also read about the second.
  Causeway gives no warning when you load the page. Split it into a
  separate page for each person.
- **A retry may need a new run.** When an outside service proves that
  nothing happened, the agent keeps getting the same advice in that run.
  It still says “Check that you named the right record” even when a retry
  is allowed. A new run can try again with the same key. Nothing tells
  the agent to start one.
- **Refunds still need the payment action.** If you retire the payment
  action and keep only the refund, the app cannot start. `RETURN_OF`
  needs the original action declared. Keep it declared and stop it with
  a switch until you finish the refunds.
- **Conflicting duties never expire.** If doing one job bars someone
  from the other on a record, time alone never clears that bar. Arrange
  for another authorised person to take the second job.
- **A returned letter still counts as sent.** If it comes back unopened,
  you cannot correct that disclosure in the history. Keep the return and
  any later contact in the system that handles correspondence. A recorded
  send does not establish that the recipient read it.
- **Answer times can differ.** The access checks compare what a reader
  sees and in what order. Causeway does not make response times equal.
  A caller measuring delays might infer that something exists.
- **Control each route to the records.** Chart access does not decide
  who may see an approval queue, ask about [custody](../guides/disposal.md)
  or receive a [whole export](../guides/hand-evidence-to-an-auditor.md).
  Set the queue reader policy and custody role separately. Restrict file
  and command access to staff authorised for every tenant in an export.
- **Holds follow recorded links.** A hold can find the customer named in
  a declared field. It cannot find someone mentioned only in the text of
  a letter. Identify those runs separately and hold them too.
- **Deletion covers a class and date.** A class groups records with the
  same retention terms. Two customers’ eligible records can go together.
  You cannot select one customer for deletion. A custody search only tells
  you what is held. Check other copies and backups separately.

## Before starting from a copy

Use only `causeway backup` to make a copy safe to start. A plain copy
can omit recent entries in the log and still open as a working store.
Causeway cannot reliably recognise it or prevent two separate copies from
paying the same bill. Even a checked backup cannot include later work.

Stop the old workers. Keep the restored copy switched off. For **every key
open at the time of the copy** and every request since, ask the outside
service what happened. Match the payment or message, amount, recipient and
reference. Check later approvals, cancellations, limits, holds and stops.
Leave uncertain work stopped. Follow the [restore drill](../guides/backup.md)
before you admit callers to a single live store.

## What remains untested

No independent human has tested this code. It has not run in production.
No lawyer has checked the legal sources. See [how this was built](../how-this-was-built.md).

The examples use invented records and local services. They cannot tell
whether your payment service keeps keys across restarts, your sign-in
service distinguishes similar names or your own backups restore all
later work. Test those with the service owners. The short histories cover
selected orders of events on the two built-in stores. They do not cover
every interruption, filesystem, third-party store or live model response.

Another independent reader tried the five parts that changed. Opening a
store, refunds, the words after a refusal and the deadline a question
shares with its votes all held in those examples. The fifth concerned
access to information about a person. We removed a check on what a run
had already read because it stopped honest work. No independent reader
has reviewed the code since that change.

After the last independent review, we found and fixed a refusal of refunds bound to the payment’s own reference.

For version 0.4.0, the full suite passed on Linux with 10,109 tests
on Python 3.11 and 10,109 on Python 3.13.
