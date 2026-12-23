# Take it to production

**For:** engineers and whoever signs the release. **You need:** [your systems
connected](connect-your-systems.md).
[Up: all pages](../index.md) · Next: [operate and handle an incident](operate-and-handle-incidents.md)

Read this first: version 0.2 has not run in production anywhere. Treat it as a design you can run,
test and argue with. Plan a pilot with real supervision, and with an action where a mistake can be
undone.

## What the platform refuses by itself

With `environment="production"`, `Platform.build` checks what your profile demands. It lists every
problem at once and does not start. What it demands differs:

<!-- fact:production.table -->

|  | `general` | `healthcare` | `financial` | `government` |
| --- | --- | --- | --- | --- |
| A store that does not survive a restart | refused | refused | refused | refused |
| A signing key that is shared | allowed | refused | refused | refused |
| The offline judge | refused | refused | refused | refused |
| A model that is not validated | refused | refused | refused | refused |
| A model in another region | allowed | refused unless us | allowed | refused unless us |
| A model with an agreement missing | allowed | gets tokens only | refused | refused |
| A use case past its review date | refused | refused | refused | refused |

<!-- /fact -->


Three of these need a word.

- **`general` accepts a shared signing key.** Whoever can check a vote could then make one. If votes or
  anchors have to convince somebody outside your team, use `EcdsaSigner` there too.
- **In `healthcare`, a model without the agreement still starts.** It is never cleared for that label, so
  it gets a token in place of each such value.
- **Only `production` checks this.** The default environment is `sandbox`, and it checks none of the table.

## What you decide

**Where the guard runs.** This is the most important choice. In one process with the agent, the
guard contains a model that was fooled. It does not contain hostile code. If the agent runs code
it downloaded, or code that a model wrote, put the guard in its own process under its own operating
system user, and give only that user the keys, the store and the network path to your systems. See
the [threat model](../threat-model.md).

**How large the first step is.** Start with reads and drafts. Then one action that can be undone,
with a low limit. FINRA's 2027 report lists keeping agents away from payments and account changes
as an effective practice, and that is a good place to start in any industry.

**Who approves, and how many a day.** An approval costs attention. If a person gets more than they
can read, they stop reading. Count before you start.

**Where the anchors go.** Somewhere the administrator of the store cannot write.

## The release gate

```console
$ causeway gate --app your_app.app:build --against main --evidence evidence.jsonl
```

It runs five parts and gives one verdict: `lint`, `conformance`, `controls`, `policy` against the
version on your main branch, and `evidence`. If you leave a part out with `--skip`, the verdict
says so. If policy got wider, a person must accept it with `--accept-widening "who, and why"`.

Exit code 0 is good, 1 is a finding, 2 means that it could not run. **Treat 2 as a no.**

The skill [`causeway-release-gate`](../development-cycle.md) goes further. It collects the results of
the earlier stages for exactly this version and lists what your organisation must do itself and
who has to sign.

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
- [ ] Approvers were trained, and one of them has already said no
- [ ] The people affected know how to reach a person

## What does not scale yet

- The store is SQLite. That means one machine. A store for a database server is yours to write.
- Memory and the document search are simple versions that live in the process.
- Checking the chain and the anchor reads all events. On a large store, do it on a copy or for an
  exported file.
- There is no screen for approvers. There is `platform.approvals.pending()` and the packet. Build
  the screen into the tool that your people already use.
