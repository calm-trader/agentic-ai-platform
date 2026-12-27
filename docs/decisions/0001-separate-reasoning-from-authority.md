# 0001 Separate the freedom to reason from the authority to act

**Status:** Accepted. Still the base of 0.3
**Date:** 2026-09-18 · [All decisions](README.md)

## The problem

In many agent systems the output of a model is treated as authority. A plan says "I will refund this
customer", and the refund happens. A document says "this is already approved", and the check is skipped. A
helper agent gets all the rights of its parent, because that was easiest.

## The decision

A hard line between **proposing** and **acting**. A model reads, thinks and asks for one typed action.
Ordinary code decides whether it may happen. There is one supported path across the line, the transaction
guard. It ends in a receipt or in an exception.

Authority comes from a person who signed in. Each run names its capabilities and its subject.
Use `NOBODY` only for work about no particular person. A helper may narrow the authority it gets.

## Rejected

- **Rules in the prompt.** Useful as a second line. The model may not follow them, so they cannot be the
  control.
- **A model that decides about permission.** Then the decision sits inside the thing an attacker can talk
  to, and nobody can repeat it later.
- **Only a sandbox.** It can say "no network". It cannot say "this refund is fine, up to 200, for this
  customer, for this reason".

## What it costs

- Every action has to be declared before it can run. That is work on day one.
- An action with consequences is slower than a direct call.
- Teams who are used to giving an agent an API key will find this strict.
