---
name: causeway-release-gate
description: Decides whether a Causeway app may go live. Collects the results of lint, conformance and the earlier skills for exactly this version, builds the control table for the industry profile, lists what the organisation must do itself and who has to sign, and answers go, no-go, or go with named conditions. Use this whenever someone says "ship it", "are we ready", "go live", "release", "deploy the agent", "production readiness", "audit pack" or "sign-off" for an agent, even if they only ask for a quick yes.
---

# Release gate

Answers one question: **what do we know about this exact version, and who takes responsibility
for the rest?**

Use it once per release, after the other stages. Do not use it to repair findings, or for an
incident (`causeway-incident-replay`).

## Collect

The gate believes only results made for this code and policy. Keep the `--json` output of each
earlier check in one folder, each in its own file:

    python <skills>/causeway-design-intake/scripts/check_intake.py intake.toml \
        --app my_team.app:build --json > release/results/intake.json

It needs `check_intake.py` (with `--app`), `check_policy.py`, `run_attacks.py`, and
`check_capability.py` once for each capability that can run.

## What blocks

    python <this skill>/scripts/check_release.py --app my_team.app:build \
        --results release/results --signoffs release/signoffs.json \
        --proof release.json --production my_team.app:production --framework-tests ../causeway

`--production` names a function that builds the real platform. That is what checks the store,
the keys and the models against the profile. The attacks compare it with the shipped parts too, so another
guard in it is a no (`CW-APP-02`). If it has a store of your own class, add `--open-store`, a function that
opens a test store of that class. Without `--production` the `deployment` item stays open, and nobody
can sign it away: run the gate where the real platform can start. `--framework-tests` is a checkout of Causeway of the
same version: some controls are proven by its own tests.

| Exit | Verdict | Means |
|---|---|---|
| 0 | GO | everything ran and passed, and every condition is signed |
| 1 | NO-GO | something failed, or an enforced control has no evidence |
| 2 | NOT CHECKED or GO WITH CONDITIONS | Checks or signatures are missing. Keep production stopped. |

The framework identifies unreachable conditions in enforced controls. A signature cannot replace
a missing test or sample. Ask the named people to settle the remaining organisational conditions.

Compare the gate's `formerly` and `retired` entries with earlier `platform.started`
events for this app. Check every old id, including statements. Only retire an id
if nothing continues its work.

## Read the signatures

The script checks the release and date. It rejects placeholders such as “To be determined”
in the name, role or evidence. It cannot verify who signed. Open each record. Could a colleague find the
evidence and see that `you_must` was done? "We discussed it" is not evidence. If one is hollow,
say so and treat its item as open. An `exception:` item records a `no_person` waiver and its end date.
Check that the named owner still accepts the reason. Write "acknowledged by a named owner", because no key signs it.

## Only a person can decide

People sign, never you. Put the open conditions into a list with the role that has to sign, and
hand it over. `release/signoffs.json` looks like this, with the id from `--print-release`:

    {"release": "sha256:...", "signoffs": [
      {"item": "control:ASI01", "by": "Reviewer 2", "role": "Director of Claims",
       "on": "2026-12-21", "evidence": "Record 105"}]}

Changes to covered source, policy, bounds, profile or Causeway version require
a new release id and new signatures. The digest follows local source imports.
Check that `code_roots` covers modules chosen at run time. Review each text file the gate lists.
List prompts and templates in `AppSpec.prompts` so a byte change requires new signatures.
The id does not cover settings or the state of the systems behind the handlers. Say so when one of them changed.

## Report

Read the gate proof for the exact build. Report "handlers not run" unless the proof records
a passing adapter run on the test system. Conformance alone substitutes handlers.
Check for different store and platform clocks before a deletion drill.
An inconclusive amount check needs a payable sample. For a subject-only lookup,
check the returned subject and access rules. There is no separate record to swap.

Verdict and scope in the first line. Then what stops it, then the conditions with who signs, then the
control table. Keep `yours to do` rows visible: software does not do them. Write "supports" or
"enforces". Whether the organisation meets a law is a separate judgement.
