# 0011 One store, and one transaction to start

**Status:** Accepted
**Date:** 2026-12-22 · [All decisions](README.md)

## The problem

Starting an action changes five things: its state, the envelope, the approval, the key and the limits. 0.1
kept them in separate places. A crash in between left them in disagreement, and two servers could spend
one approval twice.

## The decision

One `Store` protocol for all of it. `begin_action` reads again all that can change after the decision: the
votes, the kill switches, the end of the run, conflicting steps, the limits and the time. It also
checks payments still in doubt, later undo of a cited action, recent address changes
and withdrawal of a quoted page.
The build must match and any waiver must still hold. The store spends the
approval, moves the action to "started" and adds the event. All of that is one transaction, and it happens
**before** the effect.

The evidence is in the same store, for the same reason. An event that is written later can be missing.

## Rejected

- **A store for each concern.** A crash between two of them is the problem above.
- **A message queue or event stream as the truth.** Good for many readers. It cannot say "only if the
  limit still has room".
- **Evidence in a separate service.** It protects the log from the application. It also means a payment
  can happen while the log is down. We chose the anchor for that protection instead.
- **Write the record after the effect.** Then the worst case is a payment without a trace. Now it is a
  trace without a payment.

## What it costs

- The store is a bottleneck. All starts go through one place.
- Your database must offer real transactions.
- Whoever administers the store can reach evidence and state together. The
  [anchor](../how-it-works/evidence.md) must be kept elsewhere.
- We ship SQLite, which means [one machine](0018-one-machine.md).
