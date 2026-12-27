# 0020 A person decides by default

**Status:** Accepted
**Date:** 2026-12-23 · [All decisions](README.md)

| Problem | Decision |
|---|---|
| An allowed action can be unwanted | Require a vote for consequential effects |

## The problem

A real order can be eligible for a refund that nobody requested. Checking the order alone cannot tell us whether the agent should pay.

## The decision

Ask someone other than the requester on each call that touches money, a right, care or a system. Also ask
for irreversible work and app messages with prose. The [same rule](../how-it-works/decision.md#when-a-person-decides)
covers unchecked parts of a message, including a separate resource id.
A way to undo the work does not remove the need for a vote.

Only the owning pack may lift this default for one capability. A `no_person` waiver needs an id,
an owner role, a reason of at least four words and a date at most 366 days away.
A system action taking text and a list of calls without a fact for each item cannot
use one. A separate requirement for approval still stands.

An unattended effect needs a specific fact. For a payment, the provider must cover the amount.
The store checks the end of the waiver at start. After expiry, review returns.

## Rejected

- **Require a vote only above a threshold.** A small unwanted payment is still a payment.
- **Offer an app-wide switch.** One exception could silently cover a tool added later.

## What it costs

People have to be available. Work can wait or expire. Unattended services need facts and a
review of each renewal. The [policy](../how-it-works/decision.md#when-a-person-decides) records
an exception. It cannot ensure that a reviewer reads carefully.
