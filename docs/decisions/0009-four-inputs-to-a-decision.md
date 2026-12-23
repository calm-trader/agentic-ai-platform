# 0009 Four inputs, and each is trusted for one thing

**Status:** Accepted
**Date:** 2026-12-22 · [All decisions](README.md)

## The problem

0.1 separated the model from the decision, and then let other things in by the side door. A caller could
pass the amount, the purpose, the signal, and even the decision. The question "does this patient
consent?" had no place at all. A team would have asked the model.

## The decision

A decision has four inputs. For each one we say who may supply it and what it can do.

| Input | From | Can do |
|---|---|---|
| Proposal | The agent | Ask |
| Signal | A judge model | Make it stricter |
| Fact | A system of record | Meet a condition that a rule names |
| Approval | A person who did not ask | Release this action, once |

A fact has a date, a source and a record number. The question to the system has no free text, so nothing
that a model wrote can reach it. Missing, stale or false is a no.

## Rejected

- **One score for everything.** Nobody could say later what it was made of, and moving the model would move
  the score.
- **Facts from retrieval.** A document that says "consent was given" is text, and text is what an attacker
  controls.
- **The model reads the consent form.** It would be right most of the time. A reviewer cannot check "most
  of the time".
- **Signals that can also help**, such as "very likely harmless, so skip the approval". Then the attacker's
  goal is to look harmless.

## What it costs

- Somebody has to build an adapter to each system of record. This is the largest part of the work.
- When that system is down, the action is refused. People will ask for an exception.
- A wrong fact is trusted. We moved the trust to where records are kept. We did not remove it.
