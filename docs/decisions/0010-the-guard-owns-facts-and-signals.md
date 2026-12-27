# 0010 The guard fetches facts and signals itself

**Status:** Accepted
**Date:** 2026-12-22 · [All decisions](README.md)

## The problem

An input that the caller hands over can be wrong or made up. In 0.1 the calling code could say
`injection_probability=0`. It could also write the text that the approver saw.

## The decision

The guard has one entrance, `submit`: a capability, its arguments, an envelope and a key. From those it
works out the rest.

- The guard reads bound values from the arguments. A destination can also be fixed.
  A statement about an action inherits its resource, amount and currency.
- Facts and signals are fetched by the guard, for this action.
- The text for the approver is made from the action and from your systems. An agent's note is allowed and
  is marked as such.

A caller can add *advice* from a review board. It can raise a worry and nothing else.

## Rejected

- **Three public calls: propose, decide, execute.** That was 0.1. It is flexible, and each gap between two
  calls was a hole.
- **A signed decision.** We could have sealed the decision so that nobody can forge it. If nobody can
  hand one in, there is nothing to forge. We cut the seal.
- **Trust the calling code, because it is ours.** Most of it is. The holes came from honest code that
  passed the wrong value.

## What it costs

- The guard is large, and the most important file to review. To help, it is a list of named steps, and a
  test shows what breaks without each one.
- You cannot make a decision without the guard's own calls. For questions there is `simulate`, which asks
  no system.
- The guard is slower, because it reads facts twice when an action waits.
