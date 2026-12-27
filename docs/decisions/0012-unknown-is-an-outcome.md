# 0012 "Unknown" is an outcome

**Status:** Accepted
**Date:** 2026-12-22 · [All decisions](README.md)

## The problem

A payment request timed out. Did the bank pay? In 0.1 an error counted as "it did not happen", the key was
free again, and the retry paid twice.

## The decision

An action whose outcome nobody knows is `unknown`, and it stays so until someone finds out. While it is
unknown:

- the key stays taken, so the same request cannot run again
- the amount counts against the limit, as if it had gone, for as long as the limit looks back
- a disclosure is on record as "may have been sent"
- the workflow stops at this step.

`reconcile` asks the other system by key. It may answer "I cannot tell", and then nothing changes.

After start, only certainty that nothing happened frees the key. The handler can
raise `NotExecuted`. After a lost reply the reconciler can return `False`.
A person can also [settle the doubt](../how-it-works/states.md#getting-out-of-unknown).

A recovered record or `True` establishes delivery. Success still needs the result
checks and verification. A previous failure stands. A payment known to have
landed can stay unverified. It counts toward totals but no longer blocks a
[different payment](../how-it-works/decision.md#money-over-time) on its own.

## Rejected

- **Retry on a timeout.** Safe only if the other system remembers keys, and for as long as it does. The guard
  cannot know that.
- **Count it as failed.** Pays twice.
- **Count it as done.** Then a customer is told that money is on its way, and it is not.
- **Undo to be safe.** To undo a payment that may not exist is a second unknown action.

## What it costs

- Somebody has to look at unknown actions every day.
- Lists require a `reconciler`. For other writes, leaving it out can leave an
  uncertain action open indefinitely. Test the lookup before the first incident.
- A customer may wait longer for a second try that would have been safe.
