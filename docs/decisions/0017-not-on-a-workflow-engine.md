# 0017 Not built on a workflow engine

**Status:** Accepted. Written down after the fact, because reviewers asked
**Date:** 2026-12-23 · [All decisions](README.md)

## The problem

Causeway stores runs, waits for people, survives a crash and remembers keys. Engines such as Temporal do
these things, on many machines, and have done so for years. Why not use one?

## The decision

The core does not need one, and it does not compete with one. A workflow engine makes sure that work
**finishes**. The guard decides whether one action **may happen**, and stops when it cannot tell what
happened. Three needs do not fit on top of an engine:

- **One transaction.** The start of an action checks the limits, spends the approval, takes the key and writes
  the evidence together. An engine keeps its own history in its own store. The limits and approvals would then
  live somewhere else, and a crash between the two is the hole that
  [decision 0011](0011-one-store-one-transaction.md) closes.
- **No retry when in doubt.** Engines usually repeat a failed step until it works, and ask you to make the step
  safe to repeat. Here an unclear outcome stays [unknown](0012-unknown-is-an-outcome.md) until the other system
  answers. You can switch the retries off in an engine. Then somebody must do so for every step.
- **What the history holds.** An engine records the inputs and results of each step. Those are the protected
  values, so its history would need the labels, the open and protected parts, and the disposal that
  [the evidence](../how-it-works/evidence.md) has.

## Use one around it

If you already run an engine, keep it. Call `run.act` from an activity, with a key that you store in the
workflow and with automatic retries off for `OutcomeUnknown`. Let the workflow wait for the approval. The guard
still decides, and the engine takes care of timers, many workers and long processes. We have not built or
tested this adapter.

## Rejected

- **Build on an engine.** It would add a server to install before the first example runs, against
  [decision 0006](0006-zero-dependency-core.md).
- **Grow our own workflow runtime into one.** It is a fixed graph that can pause. It has no timers, no
  schedules and no workers, and should not get them.

## What it costs

- We wrote and must maintain code for pausing and restarting that others have tested for longer.
- Work with many steps, timers or machines needs an engine next to this, and you connect the two.
