# 0019 Say what a capability touches

**Status:** Accepted
**Date:** 2026-12-23 · [All decisions](README.md)

| Problem | Decision |
|---|---|
| A change looks like a routine edit | Declare every kind of effect |

## The problem

A notice can also end a benefit. A single number chosen by the author could hide the decision about a right. A payment with no total could be split into many small calls.

## The decision

Require `touches`. A read names `NOTHING` alone. A write names one or more of `RECORD`,
`MESSAGE`, `MONEY`, `RIGHT`, `CARE` and `SYSTEM`. Use the highest minimum risk tier and apply
every kind's requirements. The benefit notice needs a destination and the checks for a right.

A payment needs a bound amount and a total over at least 30 days. A resource total includes
other tools paying against the same resource in that currency. Resource
comparisons ignore case and leading zeros in digit groups. A confirmation
cites a payment without adding to its total. Without a resource, use a
subject total for that capability.

## Rejected

- **Let the team choose only a tier.** Two R3 tools may need different checks.
- **Infer the effect from a name.** “Update case” could correct a typo or end a benefit.

## What it costs

Teams must classify tools, bind the relevant arguments and set limits. Two unrelated records
with the same resource id can share a total and cause an early refusal. The guard cannot
discover a false declaration. Review the [risk tiers](../how-it-works/decision.md#risk-tiers)
against what the handler can actually do.
