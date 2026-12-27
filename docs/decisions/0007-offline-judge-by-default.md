# 0007 The offline judge is the default, and never for production

**Status:** Accepted. Changed in 0.2
**Date:** 2026-09-18 · [All decisions](README.md)

## The problem

If tests need a hosted model, they sometimes fail because the model answered differently. A team then learns to
ignore failures, and nobody can tell a bug in the gate from a change in the model.

## The decision

The default judge is `OfflineSystemOne`. It is a set of fixed cues, not a model. It gives the same answer
every time and sends nothing anywhere. All tests and all examples run on it, without a key or a
network.

## Changed in 0.2

- **A key in the environment changes nothing.** In 0.1 it was enough to switch to the hosted judge. A
  variable that was set for another tool could have sent case data to an outside company. Now you
  construct `HostedSystemOne` yourself and give it a card in the catalogue.
- **Production refuses it.** All three industry profiles stop at the start if the judge is the offline one.

## What production checks in 0.3

All four profiles refuse the offline judge in production. Give each active model a card
with a current `Validation` and the provider names in `serves`. The gateway drops an answer
from a name outside that set. The card records the report details. The team still has to
check the report itself.

## Rejected

- **Recorded answers of a real model.** Every better wording of a question breaks the recording. So nobody
  improves the wording.
- **A small local model.** No network, but still a different answer now and then, and a heavy package.
- **A fake for each test.** Then nobody ever runs the real parts together.

## What it costs

- **A green test run says nothing about your model.** Test the judge
  yourself, on your own texts. We have no tool for that yet.
- The cues can be tuned until a demo looks good. They can only answer questions, though. They cannot
  change what the gate does with an answer.
