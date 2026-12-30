# Take it to production

For builders and operators. Which evidence must a team examine before enabling real handlers?

Collect the release checks (the gate report), the file that summarises
them (the proof) and a posting from a test system. A handler is the code
that makes the change. The gate can pass without calling it.

![A passing gate can write an unsigned proof. Open conditions block it. Startup checks the build and required results. The team must review omissions.](../charts/release-proof.svg)

Causeway has never run in production. Rehearse one refund with the
payments team. Check that an approved refund reaches the right order
and an expired return leaves no posting.

## The release gate

Use the [quickstart environment](quickstart.md) and a new empty
folder. This invented shop has no earlier policy or evidence. Keep
the full report beside the proof. Check the exit status of each gate command before reading its files.

```console run
$ causeway init trial | sed -n 1p
wrote trial/README.md
$ causeway gate --app trial.app:build --skip policy --skip evidence --proof release.json > report.txt

$ sed -n 1,2p report.txt
PASS trial: declarations and guard; handlers not run
  profile general; left out: policy, evidence
```

Read the scope above the results. The [gate](../../src/causeway/cli/check.py)
runs several different checks.

| Part | What the reviewer should look for |
|---|---|
| Lint | Unread source, waivers and clients that could bypass the guard. List in-house clients in `AppSpec.extra_outbound` so [lint](../../src/causeway/lint/catalogue.py) can see them. |
| Conformance | Which [checks](../../src/causeway/conformance/catalogue.py) reached a verdict on each sample? The [test bench](../../src/causeway/conformance/bench.py) uses copies with substitutes for handlers, verifiers, previews, reconcilers, facts, judge and broker. Ordinary samples still run your semantic validators. |
| Controls | Which enforced profile claims had no applicable sample or were only partly tested? Check the named tests and the facts actually requested. |
| Policy | For a later release, give `--against` the deployed revision. Review each wider permission before recording who agreed and why with `--accept-widening`. Compare limits in Python separately. |
| Evidence | Supply `--evidence` for an export or `--store` for the database. Check against an independently held [anchor and public key](hand-evidence-to-an-auditor.md). Without that checkpoint an internally consistent chain could be missing its end. |

**Check the omissions.** With `--proof`, leaving out the comparison
revision skips policy automatically. Leaving out both evidence inputs
skips evidence. Without `--proof`, give the inputs or explicitly skip
those parts. The gate refuses a request to skip every standard part.

Exit 1 means a check failed. [Exit 2](../../src/causeway/cli/__init__.py)
means a check could not run or the command could not finish. Even if
every check passes, writing the proof can fail. Stop on either code.

When the gate starts it [moves an existing proof aside](../../src/causeway/cli/proof.py)
before checking the app. It writes a new proof through a temporary
file only on success. Keep the last accepted build and proof elsewhere.

## Run the handlers on a test system

**These calls can change records.** Use only a disposable test system.
The starter uses invented data in memory. The refund handler is the code
that changes the shop. It is one of the adapters under test.

```console run
$ causeway gate --app trial.app:build --skip policy --skip evidence --adapters --proof checked.json > adapters.txt

$ sed -n 1,2p adapters.txt
PASS trial: declarations and guard; handlers run on your test system
  profile general; left out: policy, evidence
```

Inspect the [adapter results](../../src/causeway/conformance/adapters.py)
for each capability. A headline saying handlers ran tells you that
at least one ordinary sample passed.

- For an ordinary call, compare the handler's result with the outside
  record. A verifier checks the result. A reconciler looks up the
  effect by key when a reply goes missing. The test exercises both
  when declared. Review the preview a person will see.
- For facts, check current answers to general questions. For record
  questions, the probe tries invented ids. Check real records separately.
  An amount check needs a payable sample and refusal of an
  excessive amount. The test asks before handlers can consume a balance.
  Restore the test balance and rerun an inconclusive check.
- For ownership, supply different customers with different records in
  the same tenant. The check tries the wrong customer before spending
  the balance. It then checks that the owner can use the same record.
  If that call fails, or only an invented customer was refused,
  ownership remains untested. A lookup by customer alone has no separate
  record to swap. Verify the returned customer and test access by a
  person without permission.
- For fields marked open, inspect the raw output. Detectors run before
  masking and can miss sensitive text.

For the sample call the guard uses substitute facts. The handler gets
the checked request and a local grant, a credential for that request.
Test the site broker, identity service and
downstream permissions separately. Make the shop lose a reply after
it pays. The operator should find the payment by key and confirm the
amount without sending another refund.

## Read the proof

```python run
import json
from pathlib import Path

proof = json.loads(Path("checked.json").read_text())
print(proof["parts"])
print(proof["adapters"], proof["not_here"])
```

```text output
{'adapters': 'pass', 'conformance': 'pass', 'controls': 'not_applicable', 'evidence': 'not_applicable', 'lint': 'pass', 'policy': 'not_applicable'}
pass {}
```

**Read the omissions.** The [government starter test](../../tests/test_cli_gate.py)
records why GOV-PA-01 does not apply. The gate checks this against the app.
You can explain an accepted exception with
`--not-here GOV-PA-01="This starter sends no records to third parties"`.
An open check stops the gate from writing a proof. For example, if an adapter
lacks an ownership test, supply a second customer's sample and run the check again.
An expired `no_person` exception to default review also fails the gate.

Pass the file as `release=` to the
[production factory](connect-your-systems.md#start-the-production-configuration-in-a-test).
The [startup reader](../../src/causeway/sdk/release.py) requires all six entries
in `parts`. Lint and conformance must pass. Controls must agree with the
profile. Policy, evidence and adapters can be `not_applicable` with a recorded
reason. The separate `adapters` field must match its entry in `parts`.
Regenerate older proofs that omit entries or use `skipped`.

Read the sample results in the report to see which handlers the gate exercised.

### Compare the build

Startup compares the app and version, profile, policy digest, Causeway
and Python versions, declarations and files. Installed packages must
match their recorded versions. The proof may list extra packages of any kind.
When it does, startup compares the individual inputs but skips the
combined digest comparison. See the [extra package test](../../tests/test_platform_start.py).

A digest is a value computed from the contents. The [build digest](../../src/causeway/registry/code.py) follows source
imports. Include folders of dynamically loaded code in `code_roots`.
List prompt and template files in `AppSpec.prompts` to include their
bytes. Review text files the gate lists outside the build. Check runtime
settings and the systems behind callbacks separately.

**The proof is unsigned and has no expiry.** Protect it with the
reviewed build. Keep the report for details such as who accepted wider
permissions. Record the release decision separately. Compare the proof
digest and part results in [the startup event](../../src/causeway/sdk/platform.py)
with the approved copy.

## Verify the person

Supply `sign_in=` with a verifier that checks a session at the given
time. For signed tokens check the signature, issuer, audience and time
window. For an opaque session ask the identity service. Test revoked,
expired and inactive accounts, a wrong tenant and an unavailable service.

Return a stable person id, tenant, current roles, sign-in time and
actual authentication strength. Use `platform.sign_in(token)` for
requesters, reviewers and readers. The proof covers the identity your verifier
returned for this platform. Sign in again after restart. Your service
must detect later role changes and revocations. Verify the deployed
workload before asserting its identity.

## What the platform refuses by itself

With any of the supplied profiles, production also needs a durable
store, persistent keys, a site broker with `sandbox = False` and a judge with a current validation
and explicit serving names. These are the profile settings.

<!-- fact:production.table -->

|  | `general` | `healthcare` | `financial` | `government` |
| --- | --- | --- | --- | --- |
| A store that does not survive a restart | refused | refused | refused | refused |
| A signing key that is shared | allowed | refused | refused | refused |
| The offline judge | refused | refused | refused | refused |
| A model that is not validated | refused | refused | refused | refused |
| A model in another region | allowed | refused unless us | allowed | refused unless us |
| A model with an agreement missing | allowed | refused | refused | refused |
| A use case past its review date | refused | refused | refused | refused |

<!-- /fact -->

A model card describes a model and where it can run. An agreement in
the table means one required by that profile. The site must check the
actual agreement behind each declaration.

The [profile requirements](../../src/causeway/profiles/__init__.py)
apply to model cards. Startup checks active cards and the cards named for
the judge and agent. An unused retired card can stay in the catalogue. Supply explicit serving names,
a maximum token count per call and real versions for models, app and
workflows. A workload version is checked at the start of a run.

With a shared signing secret, someone able to verify can also sign.
Choose asymmetric signing if outsiders must verify evidence without
that power. Check the [startup tests](../../tests/test_platform_start.py)
for rejected configurations.

## What you decide

Have the record owner compare declared effects with the handler. Trace
each unbound id, destination, output labelled open and message slot
that carries outside words. Confirm what stays inside your organisation.
Start with reads and drafts. Give the service owner authority to stop.

## Before the first real person is affected

- [ ] Each team has named an owner for every [shared or site duty](what-stays-your-job.md) and each profile obligation.
- [ ] The [deployment boundary](../threat-model.md) keeps agent code away from keys, stores and downstream access. The operator has rehearsed key rotation.
- [ ] Reviewers have refused a request. Customers can reach a person. The identity service keeps the reserved tenant name `platform` out of application runs.
- [ ] The model owner has measured the judge on local cases. The operator has tested each reconciler after a timeout.
- [ ] On-call staff have stopped work, [restored a copy](backup.md), compared later postings and checked an anchor held elsewhere.

## When you take a newer version

For app changes on the same store, plan [the switch between releases](releases.md).
On a passing gate, `--store` gives a count of waiting actions under other builds.
A failed gate can report the count as unknown.
In a shared file the [count](../../src/causeway/stores/_sql.py) can
include other apps. Review the queue before switching.

**A new store format needs a new, empty file.** This version uses
[SQLite form 11](../../src/causeway/stores/_sql.py). The
[evidence reader](../../src/causeway/cli/reading.py) requires the same form.
Use the version that created an older file to inspect it.

1. Stop new work for every app sharing the file. With the old version,
   settle or cancel outstanding work. Confirm uncertain deliveries in
   the outside system. Export evidence, check the anchor and stop workers
   and scheduled jobs. Keep the old version, file, logs and keys under
   your retention rules.
2. Account for history absent from the new file. Spending totals start
   empty. Wait out the longest limit window or reduce limits to allow
   for recent payments. Check prior refusals, [address changes and parties](../how-it-works/parties.md)
   and keep the people behind a change out of the payment decision.
3. Look up prior payments and reversals before reusing any key. A new
   store cannot recognise what the old one sent. To go back, stop the
   new workers and account for their work before trusting the old file.

## What does not scale yet

The [SQLite store](../../src/causeway/stores/sqlite.py) suits one machine.
The live [note collection](../../src/causeway/knowledge/memory.py) and document
index live in the process. Records of guarded writes can survive a restart. Measure delays
with your workload. No production throughput has been established.

Build a review screen. Use `platform.approvals.pending(reader=...)`
to list the queue and `platform.approvals.look(...)` to open a packet.
The [service](../../src/causeway/human/decisions.py) checks tenant
and records reads. Your screen must decide which roles may read.

[Operate the service](operate-and-handle-incidents.md) · [All pages](../index.md)
