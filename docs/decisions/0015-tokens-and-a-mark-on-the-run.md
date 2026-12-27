# 0015 Tokens for values, and a mark on the run

**Status:** Accepted
**Date:** 2026-12-22 · [All decisions](README.md)

## The problem

An agent must often move a value that it does not need to read: a case number from a record into a letter.
And if a model has read a diagnosis, it can say it again in words that no search will find.

## The decision

- A value with a label reaches a model as a token, unless the model is cleared for that label. The guard
  restores the value for a new proposal before any rule, limit or approver looks.
- When a model sees protected data in clear, the store marks the run. An ordinary message
  needs a capability that accepts the labels and a destination cleared for the data class.
  For [compiled statements](0021-words-are-effects.md), the guard checks the slots and channel.
- Rules for the label also apply to what a marked run writes, if it writes a text. The check of a single
  argument does not look at the mark, because that would stop nearly every write of a cleared run.

Declare where text goes, including search words on reads. Use `INSIDE` for
text that stays in your own systems. The guard cannot inspect the handler's
network calls.

## Rejected

- **Search each text for protected data.** We do it for a few patterns, as a second line. It does not find
  a name, or a diagnosis in other words.
- **Follow each value through the model.** Nobody can say which input a sentence of a model came from.
- **Hide everything.** Then the agent cannot see that two fields are the same person.

## What it costs

- A mark lasts for the run. The guard also checks marks from the last 24 hours for the same
  tenant and principal when the subjects match or either run says `NOBODY`. Starting another
  run about the same case keeps that restriction.
- An agent writes worse text around a token than around a real value.
- Tokens live in one process. After a restart, repeat the effect in the same run
  and purpose with the same key and arguments as written, including the tokens.
  The guard can recognise the stored request before restoring values. An approved
  request can proceed. A finished one can return its receipt without repeating the
  effect. A new use of a token the process cannot restore gives
  [`token_expired`](../how-it-works/3-one-action.md#what-the-agent-is-told).
- Each output must name a label or say `OPEN`. Detectors scan open values too, but they
  recognise only some shapes. Choosing the right label still matters.
