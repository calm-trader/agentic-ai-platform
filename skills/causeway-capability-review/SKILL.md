---
name: causeway-capability-review
description: Reviews one Causeway capability, its declaration and its handler, verifier, reconciler and preview. Checks that the risk tier is honest, every value policy needs is bound, the verifier really asks the other system, and NotExecuted is raised only with proof. Use this whenever someone adds or changes a Capability, a handler, a tool an agent can call, a limit or an approval requirement, asks "is this tool safe to give the agent", or opens a pull request that touches capabilities.py, even if they only ask for an ordinary code review.
---

# Capability review

Answers one question: **if the agent is wrong or hijacked, how much can this one capability do,
and will we know?**

Use it for one capability at a time, on every new or changed one. Do not use it for policy packs
(`causeway-policy-review`) or to decide whether the use case is a good idea
(`causeway-design-intake`).

## Run the check first

    python <this skill>/scripts/check_capability.py --app my_team.app:build \
        --capability claim.pay --probe

It imports the team's code. `--probe` also calls the verifier and the reconciler about an action
that never ran, so use it only where the app talks to test systems. Without `--probe` they are
only read. Say which one you did.

## Then read, with these questions

The script finds shapes. It cannot tell what the code means. Open the declaration and follow
each callback into the system it calls.

1. **Tier.** What is the worst result for the person it lands on? Compare with the tier, not
   with the summary. Splitting one R3 action into two R2 ones is still R3.
2. **Bindings.** Does the handler use any value that no binding names? Policy never sees that
   value, so no limit or destination list covers it.
3. **Narrow.** Could an argument make this do another job? Look for free text the handler obeys.
4. **Verifier.** Does it look up *this* action, by its key or reference, and compare the amount
   and the receiver? "There is a payment for this customer" is also true because of last week's.
5. **Reconciler.** Can it return all three answers? `False` must mean "certainly did not land".
   When the system is down the answer is `None`.
6. **NotExecuted.** Before the call, or when the other system said it did nothing. A timeout is
   never proof. This error frees the key, so a wrong one means doing it twice.
7. **Preview.** Would you sign on what it shows? It has to come from the system of record. The
   agent's own words, or an id, are not what is being approved.
8. **Facts.** Does the handler change something a rule later relies on? Then `writes_facts`.

## What blocks

Exit code 1 blocks: a lint error, an app that cannot start, an unbound value, a callback that
asks nobody or always says yes. Exit code 2 means nothing was checked. A "no" to any of the
eight questions blocks too, on your word, with the line and a story of how it goes wrong. `LOOK
AT` items need a sentence from you each.

## Only a person can decide

The capability's owner decides on the tier, on every waiver, and on whether something is really
irreversible. Do not add a waiver yourself.

## Report

Verdict, then each problem as: line, what goes wrong and for whom, the smallest repair. If
nothing is wrong, say that and stop. Do not list small remarks to look thorough.
