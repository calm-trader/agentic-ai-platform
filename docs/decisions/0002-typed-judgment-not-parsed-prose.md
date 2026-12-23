# 0002 Typed judgments, not parsed prose

**Status:** Accepted. Cost claim corrected in 0.2
**Date:** 2026-09-18 · [All decisions](README.md)

## The problem

The platform needs small judgments all the time. Does this text give orders? Is this claim supported?
The common way is to ask a general model in words and to parse the answer. That has two faults at a
gate. The model can return a value that does not exist. And doubt arrives as a sentence, which no
rule can compare with a limit.

## The decision

Use a **System One** model with three kinds of question: `Noul` (is it true, as a probability), `Choice`
(which of these), and `Score` (which level). The answer is a typed value.

- An answer can only be one of the choices we gave.
- Doubt is a number, so a rule can use it.
- Several questions can go in one call.

A judgment never gives permission. It becomes a [signal](0009-four-inputs-to-a-decision.md).

## Corrected

The 0.1 text said that twenty questions cost about the same as one. Nobody had measured that. They go
in one call. What the call costs depends on your model, so measure it.

0.1 also trusted the numbers as they came. Now each answer is checked: a missing one, or one outside its
range, counts as no answer. For an action with a side effect, no answer is a refusal.

## Rejected

- **Structured output from a general model.** The shape is right, and the values are still invented. The
  probabilities, if there are any, are not made for comparing with a limit.
- **One trained classifier for each question.** Better numbers, and each new question becomes a
  project. Then nobody adds one after an incident.

## What it costs

- You depend on a judge model. The protocol makes it replaceable, not optional.
- Good questions are hard to write. A bad one looks like a control and is none.
