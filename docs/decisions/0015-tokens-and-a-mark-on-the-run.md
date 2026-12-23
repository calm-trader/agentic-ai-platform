# 0015 Tokens for values, and a mark on the run

**Status:** Accepted
**Date:** 2026-12-22 · [All decisions](README.md)

## The problem

An agent must often move a value that it does not need to read: a case number from a record into a letter.
And if a model has read a diagnosis, it can say it again in words that no search will find.

## The decision

- A value with a label reaches a model as a token, unless the model is cleared for that label. The guard
  puts the value back before any rule, limit or approver looks.
- If a model does see a label in clear, the **run** is marked. From then on it can only send to places that
  accept that label. The mark never comes off.
- Rules for the label also apply to what a marked run writes, if it writes a text. The check of a single
  argument does not look at the mark, because that would stop nearly every write of a cleared run.

So the control is on where text may go, and not on what is in it.

## Rejected

- **Search each text for protected data.** We do it for a few patterns, as a second line. It does not find
  a name, or a diagnosis in other words.
- **Follow each value through the model.** Nobody can say which input a sentence of a model came from.
- **Hide everything.** Then the agent cannot see that two fields are the same person.

## What it costs

- A cleared run is limited for the rest of its life. Sometimes you must start a new one.
- An agent writes worse text around a token than around a real value.
- Tokens live in the memory of the process. After a restart, old ones no longer work. Waiting actions are
  not affected.
- A field without a label is not protected. Everything depends on the label.
