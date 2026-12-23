# 0003 Try to break a claim, do not ask for agreement

**Status:** Accepted
**Date:** 2026-09-18 · [All decisions](README.md)

## The problem

"Is this correct?" is a bad question for a capable model. It will find a reading in which the thing is
fine, because that is what was asked. This gets worse as models get better. And the answer is a page of
text that a tired person cannot argue with.

## The decision

For each way in which a claim could be wrong, ask one narrow question whose **yes is bad news**. The
result is `survived`, `refuted` or `inconclusive`. There is no "correct".

A claim is refuted only if the answer is over the limit **and** clear. An unclear answer goes to a
person.

## Rejected

- **One model that grades with a rubric.** Many concerns in one number. Nobody can see which one counted.
- **"Now criticise your own answer."** The same model, the same text, the same blind spots.
- **Only fixed rules.** Good where a rule can be written. A weak baseline or a misleading letter cannot
  be caught that way.

## What it costs

- It covers what somebody wrote down. A suite that never grew after an incident is out of date.
- A question aimed at the wrong thing makes noise with great confidence.
- `inconclusive` has to go somewhere. If it is treated as a pass, the honest part is gone.

[How to write them](../guides/write-falsifiers.md).
