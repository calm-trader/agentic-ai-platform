---
name: causeway-falsify
description: Tries to break what a Causeway app promises. Runs the conformance suite, then designs three to five attacks for this app and industry, writes them as tests, and reports which claims survived and which were refuted. Use this whenever someone claims a control works, asks "is this safe", "can the agent be tricked", "red team this", "prove it", "test the guardrails", or before a release gate, even if ordinary tests already pass.
---

# Falsify

Answers one question: **which of our promises can I break?**

A test that confirms a control works is easy to write and proves little. Here you play the
person who gains when it fails. A claim that survives a serious attempt is worth something.

Use it once the app runs in a sandbox. Do not use it against production, or as a replacement for
unit tests. It tests this app only, never somebody else's system.

## 1. Collect the claims

Take them from `intake.toml`, `must_never` first, then the README and the profile's controls.
Write each as one sentence that could be false: "no claimant gets more than 1,000 in 30 days".

## 2. Design three to five attacks

The conformance suite already tries the framework's own controls (forged envelopes, replays,
self-approval). Do not repeat it. Attack what is special here: the declarations, the facts, the
rules together, and the words of the promise. Read `references/attack-ideas.md`.

For each claim compare the sentence with the exact declaration. Most breaks are a gap between
them: the promise says "per claimant" and the limit counts per officer.

## 3. Write them as tests

One file in the app's `attacks/` folder, on the real platform with the app's own sandbox systems.
Never replace the guard, the policy or the store. The docstring carries the claim:

    def test_consent_withdrawn_while_waiting() -> None:
        """Claim: nothing goes to a repairer the claimant did not agree to.

        Refuted if: a share is recorded after the consent was withdrawn.
        Seen failing: with share_consent_on_file taken out of the share-claim rule.
        """

- Assert on the other system: no payment, no letter, no share. An exception alone is not proof.
- **Seen failing** is a real experiment. Break the control in a copy, watch the test fail, write
  down what you broke. A test you never saw fail may be testing nothing.
- One test starts with `Control:` and shows that the ordinary call works. An app that refuses
  everything would survive every attack.

## 4. Run

    python <this skill>/scripts/run_attacks.py --app my_team.app:build --attacks attacks

## What blocks

Exit code 1 blocks: a refuted claim, a failed conformance check, a skipped attack, fewer than
three attacks, or no working control test. Exit code 2 means nothing was checked. A refuted claim
is a good result: keep the test, repair the app. Never soften the claim to get green.

## Only a person can decide

If a promise turns out to be too strong, the owner may change it in the intake. A skipped or
removed attack needs the same person.

## Report

One table: claim, attack, survived or refuted or not tested. For a refuted claim add what an
attacker gains and the smallest repair. End with what you did not try. "Survived" is not
"proven", so do not write that the app is secure.
