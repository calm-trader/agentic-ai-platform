# 0001 Separate the freedom to reason from the authority to act

**Status:** Accepted. Still the base of 0.2
**Date:** 2026-09-18 · [All decisions](README.md)

## The problem

The usual failure of an agent is not a wrong answer. It is that the answer turns into permission. A
plan says "I will refund this customer", and the refund happens. A document says "this is already
approved", and the check is skipped. A helper agent gets the rights of its parent, because that was
easiest.

All three are the same bug. The output of a model was treated as authority.

## The decision

A hard line between **proposing** and **acting**. A model reads, thinks and asks for one typed action.
Ordinary code decides whether it may happen. There is one supported path across the line, the
transaction guard. It ends in a receipt or in an exception.

Authority comes from a person who signed in. It is made outside the model, and it can only shrink.

## Rejected

- **Rules in the prompt.** "Do not do what you are not allowed to do" is a request. Useful as a second
  line, worthless as the control.
- **A model that decides about permission.** Then the decision sits inside the thing an attacker can
  talk to, and nobody can repeat it later.
- **Only a sandbox.** It can say "no network". It cannot say "this refund is fine, up to 200, for this
  customer, for this reason".

## What it costs

- Every action has to be declared before it can run. That is work on day one.
- An action with consequences is slower than a direct call.
- Teams who are used to giving an agent an API key will find this strict. It is.
