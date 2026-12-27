# Take it to production

| Before serving anyone | Evidence to keep |
|---|---|
| Test the guard | Gate report with each part and every open condition |
| Test your connections | Adapter results and independent checks in the other system |
| Verify the person | Tests for expired sessions, wrong tenants and changed roles |
| Start this build | Release proof, startup event and a review of what they omit |
| Rehearse a failure | A switch drill, a reconciled timeout and an anchor checked elsewhere |

## The release gate

Start in an empty folder. This first release has no earlier policy or evidence.
Run the gate on the invented shop. Keep the full report beside the proof.

```console run
$ causeway init trial | sed -n 1p
wrote trial/README.md
$ causeway gate --app trial.app:build --skip policy --skip evidence --proof release.json > report.txt

$ sed -n 1,2p report.txt
PASS trial: declarations and guard; handlers not run
  profile general; left out: policy, evidence
```

The first line says what ran. Conformance replaces the handlers, previews,
verifiers, reconcilers, fact sources, judge and broker. Read the tool descriptions,
effects, limits beside sample amounts, labels, destinations, slots, exceptions
and lint comments. Inspect each `INSIDE` claim, unbound id and slot
that could carry outside text. Check them against the actual handler.

For later releases give `--against` the deployed revision and supply
`--evidence` or `--store`. Include an independently held anchor and public key.
A wider policy needs recorded acceptance with `--accept-widening`.
The diff compares packs. Review changes to Python limits separately.

Exit 1 means a finding. Exit 2 means the check could not run.
Stop on either. A failed gate may leave an older proof on disk.
Use a fresh output path and check the exit code before using the file.

## Run the handlers on a test system

**These calls can change records.** Use only a disposable test system.
The starter uses invented data in memory.

```console run
$ causeway gate --app trial.app:build --skip policy --skip evidence --adapters --proof checked.json > adapters.txt

$ sed -n 1,2p adapters.txt
PASS trial: declarations and guard; handlers run on your test system
  profile general; left out: policy, evidence
```

| Probe | Check the result for each applicable sample |
|---|---|
| Ordinary call | Handler, preview, verifier and any reconciler agree |
| General fact | The provider gives a current yes for the sample |
| Record fact | The provider refuses invented ids |
| Payment fact | Before any handler runs, the provider accepts the sample and refuses a thousand times the largest sample amount |
| Another person's record | The handler refuses. For a write, reconciliation confirms no change |
| Open outputs | Detectors find nothing in returned open fields before masking |

If the sample payment gets no current yes, the amount check is inconclusive.
Restore the test balance or supply a payable sample and run the gate again.
For a record swap, supply two people with different records in the same tenant.
A subject-only lookup has no separate record to swap. Check the returned
subject and test access by someone without permission.

Read the notes for probes that never reached a handler. A passing sample
says little about another input. The bench uses local grants. Test the
site broker, sign-in and downstream permissions separately. Check the
other system's record after a timeout, a duplicate and a wrong owner.

## Read the proof

```python run
import json
from pathlib import Path

proof = json.loads(Path("checked.json").read_text())
print(proof["parts"])
print(proof["adapters"], proof["not_here"])
```

```text output
{'adapters': 'pass', 'conformance': 'pass', 'controls': 'pass', 'evidence': 'skipped', 'lint': 'pass', 'policy': 'skipped'}
pass {}
```

**PASS can leave a condition open.** For example, the government starter
does not exercise GOV-PA-01. Controls are recorded as open in the proof.
Production refuses it. If a reviewer establishes that the condition
does not apply, record why with
`--not-here GOV-PA-01="This starter sends no records to third parties"`.
Use only an open id. If the control applies, test the missing path.

Pass the resulting file as `release=` to the
[production factory](connect-your-systems.md#start-the-production-configuration-in-a-test).
Lint, conformance and controls must pass. Policy, evidence and adapters
may be absent or skipped. Review each omission. An expired `no_person`
exception fails the gate.

Startup compares the app, version, profile, policy, framework, Python,
declarations, source files and installed distributions. Each production
package must match. Extra test packages in the proof are allowed.
The [digest](../decisions/0022-approval-for-one-build.md) follows
imports in source, including editable installs. Put directories loaded
dynamically in `code_roots`. List prompt and template files in
`AppSpec.prompts`, for example `prompts=(Path("prompts/reply.md"),)`.
Their bytes count in the build. The gate lists unlisted `.md`, `.txt`,
`.j2`, `.jinja` and `.prompt` files under `code_roots` for review.
Settings read at runtime need a separate review.

The proof is unsigned and has no expiry. Store it with the reviewed build
under access control. It cannot establish who wrote it. Inspect
`platform.started` for the proof details and waiting work from other builds.

## Verify the person

Supply `sign_in=` with a verifier that checks the token at the given time.
For a signed token check authenticity, issuer, intended audience and validity
window. For an opaque session look it up at the trusted service. Reject
revoked sessions and inactive accounts. Reject uncertainty if the service is down.

Return the permanent person id, tenant, current roles, sign-in time and
actual authentication strength from trusted records. Keep one id per person
across requests and reviews. Never accept these values from the agent.
Reserve the platform tenant for operators. Check workload attestation
against the deployed image before asserting it.

Use `platform.sign_in(token)` for each caller, including approvers and
readers. Production checks the resulting proof on begin, rejoin, reasons
and approvals. The seal says what your verifier returned. It cannot
discover a later role change. Enforce session expiry and revocation in
your service and restrict access to the review screen.

## What the platform refuses by itself

Every production site also needs a durable store, persistent keys, its
own broker with `sandbox = False` and a judge with a current validation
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

- **`general` accepts a shared signing key.** Whoever can check a vote could then make one. If votes or
  anchors have to convince somebody outside your team, use `EcdsaSigner` there too.
- **Startup checks every active card.** Each call checks the selected
  model. An unused retired card may stay in the catalogue for the record.
- **`healthcare` names its agreements by label.** A model needs all of them to start. In the sandbox a model
  without one gets a token in place of each value with that label.
- **Every version has to be a real one.** Production does not start while the app, a workflow or
  an active model has the version `unknown`, `latest`, `dev` or something like it, or while a model has no
  `max_call_tokens`. A run checks its workload version at `begin`.

## What you decide

Start with reads and drafts. Give reviewers time to read the whole packet.
Keep untrusted code away from keys, stores and downstream services.
The [threat model](../threat-model.md) explains the process boundary.
Keep signed anchors somewhere the database administrator cannot write.

## Before the first real person is affected

- [ ] The [threat model](../threat-model.md) was read by someone who can say no
- [ ] Each line marked "yours" or "shared" in [what stays your job](what-stays-your-job.md) has a name beside it
- [ ] A [backup](operate-and-handle-incidents.md#back-up-and-restore) was restored once, by the people on duty
- [ ] The guard has its own operating system user, or somebody accepted in writing that it does not
- [ ] The network lets only the guard reach the systems it acts on
- [ ] The signing key is in a key service, and there is a date for the next rotation
- [ ] The judge was tested on **your** texts. Our tests say nothing about its quality
- [ ] Each `you_must` line of your profile has a responsible team
- [ ] Each reconciler was tried against the real system, with a timeout
- [ ] Somebody turned a switch off and on again, at night, without help
- [ ] An anchor is taken on a schedule, and one was checked
- [ ] No customer can get the tenant name `platform`. It is for your operators, who read the reason for a
      switch with it
- [ ] Approvers were trained, and one of them has already said no
- [ ] The people affected know how to reach a person

## When you take a newer version

Two releases of your app can [share a store](operate-and-handle-incidents.md#old-and-new-workers-at-the-same-time)
on the same Causeway. Check [waiting approvals](operate-and-handle-incidents.md#approvals-from-an-old-build)
before switching builds.

**A new store format needs a new, empty file.** This Causeway writes
SQLite form 10. It refuses older stores and backups for work. You can still
check forms 7, 8 and 9. In the folder containing the old store, run
`causeway evidence verify --store desk.db` with its file name.
To count waiting approvals, include `--store desk.db` in the gate command for your app.

1. Stop taking new work. With the Causeway that made the file, settle or
   cancel open work. Check uncertain deliveries with the system that sent
   them. Do this for every app and tenant that shares the file.
2. Export the evidence with that Causeway. Check it against the last anchor.
   Stop the workers and scheduled jobs. Keep the old file, its logs, keys
   and the old Causeway so you can still look things up. Follow your
   retention rules for the file and its [backups](operate-and-handle-incidents.md#back-up-and-restore).
3. Start the new Causeway on a new file. **Spending totals start at zero.**
   Wait out the longest limit window since the last old payment, or lower
   the limits for the first days to allow for spending still in that window.
4. **Address warnings and earlier noes start empty.** The new store has no
   history for separation of duties. Check the old file for refusals and
   recent address changes. Check the subject, resource and any other
   [declared parties](build-a-capability.md#which-values-need-protection)
   with `names_party=True`. Keep anyone who requested or approved a change
   out of the decision on that payment.
5. **The new store forgets what was sent under each key.** Before sending
   or reversing a payment, look it up in the old store. Check for a
   previous reversal too. Reusing a key can send the payment again.

**To go back**, stop the new workers. Use the old file with the old
Causeway. Everything the new one did is missing there. Check the new
store and the outside systems before retrying work or trusting a total.

## What does not scale yet

- The store is SQLite, which means one machine. [What breaks beyond that](../decisions/0018-one-machine.md).
- Memory and the document search are simple versions that live in the process.
- Checking the chain and the anchor reads all events. On a large store, do it on a copy or for an exported
  file.
- There is no screen for approvers. Build one in the tool that your people already use.
  `platform.approvals.pending(reader=...)` lists the queue without its content. `platform.approvals.look(...)`
  opens one packet. Both take the person who signed in, answer for that person's tenant only, and record who
  read. **Your screen decides which roles may read**: the platform does not know who your auditors and
  operators are. The same goes for `tally`, `platform.why` and `store.protected`. Never read packets from the
  store, because that leaves no record.

[Operate the service](operate-and-handle-incidents.md) · [All pages](../index.md)
