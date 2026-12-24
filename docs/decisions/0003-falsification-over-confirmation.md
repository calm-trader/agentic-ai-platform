# 0003 Try to break a claim, do not ask for agreement

**Status:** Accepted
**Date:** 2026-09-18 · [All decisions](README.md)

## The problem

Asked "is this correct?", a model tends to find a reading in which it is. The answer is then a page of text
that a reviewer cannot easily check.

## The decision

For each way in which a claim could be wrong, ask one narrow question whose **yes is bad news**. The result
is `survived`, `refuted` or `inconclusive`. There is no "correct".

A claim is refuted only if the answer is over the limit **and** clear. An unclear answer goes to a person.

## Rejected

- **One model that grades with a rubric.** Many concerns in one number. Nobody can see which one counted.
- **"Now criticise your own answer."** The same model, the same text, the same blind spots.
- **Only fixed rules.** Good where a rule can be written. A weak baseline or a misleading letter cannot be
  caught that way.

## What it costs

- It covers what somebody wrote down. A suite that never grew after an incident is out of date.
- A question aimed at the wrong thing raises false alarms.
- Somebody has to look at each `inconclusive`. A team that treats it as a pass has removed the check.

[How to write them](../guides/write-falsifiers.md).
