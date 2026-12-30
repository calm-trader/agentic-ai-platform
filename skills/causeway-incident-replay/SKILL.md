---
name: causeway-incident-replay
description: Rebuilds what an agent did from Causeway's evidence, starting from an action id or run id. Answers what happened, who saw whose data and what nobody knows, helps settle unknown outcomes, and proposes the kill switch and the regression test. Use this whenever something went wrong or looks odd, such as "did the payment go out", "a customer complained", "who saw this record", "the agent timed out", "why was this refused", "wrong recipient" or a disclosure request, and before anyone retries an action that failed.
---

# Incident replay

At the first sign of trouble, ask **what happened, who saw what, and what is unknown?**
Do not use it for routine sandbox debugging or to judge a person. Evidence shows only what an account did.

## If it may still be going on

Stop it first. Give the person on duty the narrowest switch that covers it, printed by the
script under "To stop it". Throwing it is their decision and it is recorded. Do not retry
anything: an action with an unknown outcome may already have happened.

## Read the open evidence

    python <this skill>/scripts/replay.py --store evidence.db --action act_...
    python <this skill>/scripts/replay.py --platform my_team.app:live --run run_...

This changes nothing and shows no protected detail. Exit code 0 means the story is complete, 1
that something is unknown or broken, 2 that nothing was read.

- `CHAIN-BROKEN`: stop and preserve the file. Nothing in it can be relied on, including the parts
  that look normal. Compare with the last anchor, which is kept somewhere else.
- `OUTCOME-UNKNOWN`: the effect may have landed. It counts as "yes" for the person affected until
  somebody shows it did not.
- `may_have_...` lines: say "may have", not "did" and not "did not".
- A disclosure keeps its earliest time. Its `protected_ref` leads to the confirmed fields.

## Read protected detail only with a reason

The open part never shows arguments, the agent's note or the reviewer's reasons. If the question
needs them, ask for a name and a reason, and read only that action:

    ... --action act_... --protected --reader j.doe --tenant acme --reason "Incident 42: wrong recipient"

Each read is written to the same evidence and shows up in the person's own history. Do not invent
a reader or a reason, and do not copy personal data into your report.

Then compare the agent's note, the arguments and what the reviewer was shown. Text that came from
a document and gives orders is the usual sign of an injected instruction. An action can be
permitted and still be the wrong one, so "policy allowed it" does not end the search.

## Settle what is unknown

Only a saved pause can resume. For a crashed workflow, ask the requester to cancel or an
operator to close the run. Check the earlier action ids before starting a new run for the
same case. Keep the tenant, audience, kind, exact number and subject. Plain Python and
reads run again. Keep the original step and part for each effect. If the part is taken,
ask the case owner. Check the earlier vote before asking about a changed request.

Use `--reconcile` with `--platform` only when the person in charge agrees.
It asks the other system whether the call landed. If the answer is uncertain,
leave the action open. Never retry under a fresh key to find out.

Check the receipt notes and the reconciliation event. A person can confirm
delivery. With `verified=None`, reconcile before disposal when the verifier is available.
After disposal, check the original system. The settlement and verification result remain.
With `verified=False`, a failed check stands. Investigate the actual record.
A landed payment counts until it ages out or a verified return reduces the total.
A return never frees a call. Before saying nothing was paid, check for later attempts.

Treat each action separately. Match each receipt to its request and original key.
Never resend a confirmed delivery because a check failed or has yet to answer.

The tool code `denied` means a person said no. Do not ask again under another key.
Check the votes before reporting a refusal. A waiting or lapsed request is not a no.
A stale queue entry needs a new request. Confirm nothing started before asking again.
Compare both subject and resource. A packet can show a no after its reason was disposed of.
Include former capability ids when tracing payments, approvals and returns across releases.
Check both the recorded undo and the current declaration. A key conflict after disposal
means the request or subject changed, even if the old arguments are gone.

## What blocks

Do not close the incident while the script exits with 1: an outcome is unknown, the chain is
broken, or an emergency was used and nobody reviewed it. Exit code 2 means nothing was read. A
clean exit says that the evidence is complete, not that what happened was right.

## Leave a test behind

Write one regression test in the app's `attacks/` folder, in the form of `causeway-falsify`. It
repeats the incident and must fail before the repair. Say where the repair belongs: declaration,
rule, fact or handler. If a prompt is the only thing that would stop it, it is not repaired.

## Only a person can decide

Throwing or lifting a switch, reconciling, telling the people affected or a regulator, and how
long to keep the evidence (`set_hold` stops disposal). Ask early: some reports have a deadline.
A run hold keeps every item in every list. In a drill give store and platform one `clock=`.

## Report

1. What happened, in time order, with event numbers.
2. Who saw or received what, by role.
3. What is not known, and who could find out. Always include: access outside the guard leaves no
   trace here.
4. The switch, the repair and the test you propose.
