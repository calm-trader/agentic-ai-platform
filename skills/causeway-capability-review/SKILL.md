---
name: causeway-capability-review
description: Reviews one Causeway capability, its declaration and its handler, verifier, reconciler and preview. Checks that the risk tier is honest, every value policy needs is bound, the verifier really asks the other system, and NotExecuted is raised only with proof. Use this whenever someone adds or changes a Capability, a handler, a tool an agent can call, a limit or an approval requirement, asks "is this tool safe to give the agent", or opens a pull request that touches capabilities.py, even if they only ask for an ordinary code review.
---

# Capability review

**If the agent is wrong or hijacked, how much can this capability do, and will we know?**

Use it for one capability at a time, on every new or changed one. Do not use it for policy packs
(`causeway-policy-review`) or to decide whether the use case is a good idea
(`causeway-design-intake`).

## Run the check first

    python <this skill>/scripts/check_capability.py --app my_team.app:build \
        --capability claim.pay --probe

The script compares `touches` with `intake.toml` beside the app or in the working directory.
Pass `--intake PATH` for another location. Check the handler against both.

Registration refuses irreversible work below R3, id patterns with white space or unbounded letters
and money without a bound amount, running total and reconciler. Check what the declaration can miss.

- Does the handler have another effect? Include every effect in `touches`.
- Could an `OPEN` output reveal personal data? Check real values against the profile labels.
- Does the total cover the right resource, or the subject if no resource is bound?
  Check each selectable currency and the window of at least 30 days.
  Try ids that differ in case or leading zeros. Check the currency's decimal places.
- Test numeric bounds and versions. Check `minimum` on a price, discount or rate.
  Try split orders against `max_total=40, of="quantity"`.
- For `items` check each id with the subject and parent resource or inspect the
  ordered list in the approval packet. Review each unbound id in the gate report.
- Bind a digits-only id or check it with `resolves=`. Test Unicode white space too.
- For a message resource other than the subject, check for `resolves=` or a reviewer.
- After a rename, check `formerly=` and try an old key, a limit and an undo across builds.
- If the action binds a subject, its undo must bind one too. Check the resource or items.
  Return the id as `external_ref` or an output named like the undo argument, also on lookup.
  A subject alone cannot tell two actions apart. Try a lost id and a partial return.
  Check that both block a confirmation. Test whole number ids and exclude Booleans.
  A request for a reversal needs its own capability until the reversal is verified.

It imports the team's code. `--probe` also calls the verifier and the reconciler about an action
that never ran, so use it only where the app talks to test systems. Without `--probe` they are
only read. Say which one you did.

## Statements and lasting notes

Use the registered name, such as `--capability say.refunded` or `--capability memory.keep`.
Use a run on invented records for these built-ins. The standalone probe needs an app callback.

- Compare the statement with the intake. Check the owner, source action, outcome, slot
  patterns and channel classes. A verified request proves only the request. Try a waiting
  action and another subject. Retry a confirmation under another tool call id. Expect one delivery.
- Try two refunds on one order. A statement's `RESOURCE` limit counts both confirmations.
- Check `deliver` sends the preview to the run's subject and returns proof of delivery.
  Check public review dates and withdraw superseded pages.
- Check `run.remember` scope. A case or preference needs `memory.keep` in the run and
  any workflow step. The owner is the resource. Try another case and a missing record.
  Treat a recalled note as untrusted. After a record read, try recalling it under
  another subject, even for an unlabelled record. Check the next run may see its labels.

## Then read, with these questions

Follow each callback into the system it calls.

1. **Tier.** What is the worst result for the person it lands on? Compare with the tier, not
   with the summary. Splitting one R3 action into two R2 ones is still R3.
2. **Bindings.** Check each value the handler uses. Does it need a binding for a limit
   or destination check, a `resolves` fact or a person's review? Test each channel with a token.
3. **Narrow.** Could an argument make this do another job? Check `max_length` for text.
   Check where text goes, including searches. Verify each `INSIDE` declaration.
   `Text.SEARCH_WORDS` belongs on reads. A handler must never obey `Text.FOR_A_PERSON`.
   If staff rely on prose in a reversible record, check for `require_human_approval`.
4. **Verifier.** Does it look up *this* action, by its key or reference, and compare the amount
   and the receiver? "There is a payment for this customer" is also true because of last week's.
5. **Reconciler.** Try a timeout. Prefer the recovered `CapabilityResult` so the verifier
   can check its reference. `True` confirms delivery alone. `False` requires certain
   non-delivery. Return `None` for doubt. A failed verification must stand.
6. **NotExecuted.** Before the call, or when the other system said it did nothing. A timeout is
   never proof. This error frees the key, so a wrong one means doing it twice.
7. **Preview.** Would you sign on what it shows? It has to come from the system of record. The
   agent's own words, or an id, are not what is being approved.
8. **Facts.** Check the word CWL206 matched. Declare actual changes in `writes_facts`.

## What blocks

Exit code 1 blocks: a lint error, an app that cannot start, an unbound value, a callback that
asks nobody or always says yes. Exit code 2 means nothing was checked. A "no" to any of the
eight questions blocks too, on your word, with the line and a story of how it goes wrong. `LOOK
AT` items need a sentence from you each.

## Only a person can decide

The owner decides the tier, waivers and reversibility. Do not add a waiver yourself.

## Report

Verdict, then each problem as: line, what goes wrong and for whom, the smallest repair. If
nothing is wrong, say that and stop. Do not list small remarks to look thorough.
