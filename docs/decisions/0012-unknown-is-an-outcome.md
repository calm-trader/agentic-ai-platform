# 0012 "Unknown" is an outcome

**Status:** Accepted
**Date:** 2026-12-22 · [All decisions](README.md)

## The problem

A payment request timed out. Did the bank pay? In 0.1 an error counted as "it did not happen", the key was
free again, and the retry paid twice.

## The decision

An action whose outcome nobody knows is `unknown`, and it stays so until someone finds out. While it is
unknown:

- the key stays taken, so the same request cannot run again;
- the amount counts against the limit, as if it had gone, for as long as the limit looks back;
- a disclosure is on record as "may have been sent";
- the workflow stops at this step.

`reconcile` asks the other system by key. It may answer "I cannot tell", and then nothing changes.

Only `NotExecuted` frees the key. It is a promise by the handler that nothing happened.

## Rejected

- **Retry on a timeout.** Safe only if the other system remembers keys, and for as long as it does. The guard
  cannot know that.
- **Count it as failed.** Pays twice.
- **Count it as done.** Then a customer is told that money is on its way, and it is not.
- **Undo to be safe.** To undo a payment that may not exist is a second unknown action.

## What it costs

- Somebody has to look at unknown actions every day.
- Each handler needs a `reconciler`, and writing one often shows that the other system cannot answer. It is
  better to learn that before the first incident.
- A customer may wait longer for a second try that would have been safe.
