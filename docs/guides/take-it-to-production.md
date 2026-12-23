# Take it to production

**For:** engineers and whoever signs the release. **You need:** [your systems
connected](connect-your-systems.md).
[Up: all pages](../index.md) · Next: [operate and handle an incident](operate-and-handle-incidents.md)

Version 0.2 has not run in production anywhere. Plan a pilot with real supervision, and with an action where
a mistake can be undone.

## What the platform refuses by itself

With `environment="production"`, `Platform.build` checks what your profile demands. It lists every problem
at once and does not start. What it demands differs:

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
- **Every model in the catalogue is checked,** not only the judge and the agent's model, and once more at each
  call. Only a card that says `RETIRED` may fall short. No call can use that one.
- **`healthcare` names its agreements by label.** A model needs all of them to start. In the sandbox a model
  without one gets a token in place of each value with that label.
- **Only `production` checks this.** The default environment is `sandbox`, and it checks none of the table.

## What you decide

**Where the guard runs.** Decide this first. In one process with the agent, the guard contains a model that
was fooled and does not contain hostile code. If the agent runs code it downloaded, or code that a model
wrote, put the guard in its own process under its own operating system user. Give only that user the keys,
the store and the network path to your systems. See the [threat model](../threat-model.md).

**How large the first step is.** Start with reads and drafts. Then one action that can be undone, with a low
limit. FINRA's 2027 report lists keeping agents away from payments and account changes as an effective
practice.

**Who approves, and how many a day.** Count the approvals before you start. A person who gets more than they
can read stops reading.

**Where the anchors go.** Somewhere the administrator of the store cannot write.

## The release gate

```console
$ causeway gate --app your_app.app:build --against main --evidence evidence.jsonl
```

It runs five parts and gives one verdict: `lint`, `conformance`, `controls`, `policy` against another
commit, and `evidence`. If you leave a part out with `--skip`, the verdict says so.

**The first run.** The `policy` part needs `--against` with a git commit, and `evidence` needs a file or a
store. Without them the gate stops with exit code 2. If you have no earlier commit yet, use `--skip policy
--skip evidence`. If the commit is there and your pack is new in this one, every allow rule counts as wider.
A person accepts a wider policy with `--accept-widening "who, and why"`.

**It compares the JSON packs only.** A higher `max_amount`, a removed `Limit` or a lower tier is Python code
in the capability. The gate does not report such a change. Find it in the code review, and keep a test for
each bound that matters.

Exit code 0 is good, 1 is a finding, 2 means that it could not run. **Treat 2 as a no.**

The skill [`causeway-release-gate`](../development-cycle.md) goes further. It collects the results of the
earlier stages for exactly this version and lists what your organisation must do itself and who has to sign.

A pipeline needs little:

```yaml
- run: pip install -e ".[dev]"
- run: pytest -q
- run: causeway gate --app your_app.app:build --against origin/main --skip evidence
```

## Before the first real person is affected

- [ ] The [threat model](../threat-model.md) was read by someone who can say no
- [ ] The guard has its own operating system user, or somebody accepted in writing that it does not
- [ ] The network lets only the guard reach the systems it acts on
- [ ] The signing key is in a key service, and there is a date for the next rotation
- [ ] The judge was tested on **your** texts. Our tests say nothing about its quality
- [ ] Each `you_must` line of your profile has a name next to it: `causeway controls --app ...`
- [ ] Each reconciler was tried against the real system, with a timeout
- [ ] Somebody turned a switch off and on again, at night, without help
- [ ] An anchor is taken on a schedule, and one was checked
- [ ] No customer can get the tenant name `platform`. It is for your operators, who read the reason for a
      switch with it
- [ ] Approvers were trained, and one of them has already said no
- [ ] The people affected know how to reach a person

## When you take a newer version

Nothing migrates between versions yet, so start each version with a new store. `SqliteStore` refuses a file
with another layout, so keep the old file together with its version of Causeway to read it. If you carry the
records over into a store of your own, approvals that wait are lost, and a run that was paused may never
continue: start it again. The history of a person whose id or tenant has a `|` in it begins anew, and a
model call from before says "may have been shown", because the old record does not say what was sent.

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
