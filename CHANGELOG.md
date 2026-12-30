# Changelog

## 0.4.0 (early version)

This early version of Causeway is for trials and pilots with invented
data and is not ready for production.
See [Checks and limits](docs/how-it-works/checks-and-limits.md) for
what independent readers found.

### Before upgrading

- **Start with a new store.** This version needs SQLite form 11, even to
  check a database. Use the version that made an older file to settle
  open work and export its history. Keep that version, its keys and the
  original file. Follow the [upgrade guide](docs/guides/take-it-to-production.md#when-you-take-a-newer-version).
- **Ask for one change at a time.** Replace lists and the “part done”
  result with one request, key and receipt per record. Reviewers can
  still see several requests in one queue.
- **One worker runs a workflow.** Workers can serve different runs.
  After a crash an authorised person closes the old run. Start a new
  one for the same [case](docs/how-it-works/runtime.md). Name each
  effect within its step. Finished actions keep their receipts even
  when a colleague takes over. Read current values from the service
  that owns them. Ordinary Python in the new run can execute again.
- **Notes last one run.** To keep information for later, give the system
  that owns the record a capability to save it.
- **Name the payment you are returning.** Declare `RETURN_OF` and pass
  the payment's action id as `return_of`. A return can no longer be
  spread across several payments to the same payee.

### What changes in use

- Settings, arguments, facts and replies are checked where they enter.
  For example, the text “false” cannot stand for a yes-or-no value.
- A question and its votes now share [one deadline](docs/how-it-works/approvals.md).
  The default is four hours. Set `ApprovalRequirement.window` for
  longer reviews. Reviewers can see which votes expired.
- Tool replies say when to wait, repeat the same request, use a new
  key, ask a person or stop. If a changed form needs a new key, the old
  question must have closed without a start. A lost reply still needs
  a lookup. Conflicting answers stop further attempts under that key.
- Search checks permission to read about the person named on a page.
  Declare the source with `read_via`. Disclosure history includes other
  recorded parties. A reader named on a packet is excluded by default.
- A records officer can [check custody](docs/guides/disposal.md) by run,
  action or subject. The answer includes holds and cleanup still due.
  Deletion works by class and date.
- Store checks use SQLite's log. A busy store can wait. Disk errors and
  a replaced worker give more precise warnings. Use [the backup command](docs/guides/backup.md)
  and check open keys before reopening a restored copy.
- See [who owns each record](docs/how-it-works/records.md) and
  [what was tried and what stays open](docs/how-it-works/checks-and-limits.md).

## 0.3.0

Guardrails as part of the framework. It is not compatible with 0.2, and a store made by 0.2 is refused.

**Why.** We read <!-- fact:failures.count -->48<!-- /fact --> failures of AI agents that were reported in public and asked of
each whether it could happen in an application built on 0.2. Too often it could, if a declaration left something out. In
0.3 what matters has to be said, and what was not said is refused.
[What cannot go wrong](docs/how-it-works/what-cannot-go-wrong.md) ·
[The reported failures](docs/known-failures.md)

### Added

- `touches`: every capability says whether it changes a record, a message, money, a right, care or a system. That sets
  its lowest tier, and who has to be asked.
- Statements (`run.say`), quotations (`run.quote`) and a report (`run.report`). They speak from the record, and a model
  cannot put a word into them.
- An approval belongs to one build of the code. After a change it has to be given again.
- A list of items runs one at a time and stops between two of them. The new state is "part done".
- What a person's runs have read counts for 24 hours, over all their runs. Notes are local to one run. Save shared information on the record through its own capability.
- A production start needs a release proof from `causeway gate --proof`, a sign-in check and your own credential broker.
- A ceiling on runs and model tokens for each person and day.
- `causeway failures` tries the reported failures on your application. `causeway gate --adapters` runs your real
  handlers on a test system.
- `no_person`, the only way to go without a person where one is asked by default. It has an owner, a reason and an end.
- `INSIDE`, bounds on numbers and `resolves` say where a text stays, how far a number may go, and which record confirms
  a value. `settle` lets a person record whether an action landed.
- [`AGENTS.md`](AGENTS.md): ten standing rules, each from a cause of [earlier mistakes](docs/why-the-mistakes-happened.md).
  A change to the source comes with a card in `changes/`. `make cards` takes each guard out and sees its tests fail.
- A backup that lies beside the log of the store it replaces does not start.
- `platform.end_run` lets an operator cancel abandoned work before disposal.
- `token_expired` asks for a fresh read. A model client can raise `NotSent` to release reserved tokens.
- The [SDK](docs/guides/connect-your-systems.md#run-a-workflow) exports `Workflow`, `Step`, `StepOutcome`, `WorkflowRunner` and `RunStatus`.
- [An improvement loop](docs/what-the-self-improvement-loop-found.md): two reviewers from two vendors attack each
  version apart from each other, and hidden cases that no builder has seen decide whether a repair stays.
- `formerly=("old.id",)` keeps the history of a renamed capability. `AppSpec.retired` names what is gone. An id that
  vanishes without either stops the start. An old worker gets `stale_code` for a name that a newer release replaced.
- `Limit(..., max_total=40, of="quantity")` adds up whole units. `AppSpec.prompts` makes prompt files part of the build.
- `retrieval.withdraw` takes a page out of use for a tenant, with a name and a reason.
- A write with `holds_address=True` or a possible undo warns for 72 hours.
  It counts the subject, resource and arguments marked `names_party=True`.
  Payments and decisions check all possible ids unless marked `names_party=False`.
  [How to declare parties](docs/guides/build-a-capability.md#which-values-need-protection).
- Only one [release](docs/guides/releases.md) can start work for an app. Remove `AppSpec.overlap`.
  Earlier workers can settle started calls. Going back requires a fresh version and the old names.
- `ApprovalRequirement` has `max_per_hour`, 60 by default, `decider_arguments`, and `named_may_decide`, off by default.
- If a model fails, the next one in `fallbacks` is asked, under the same rules. Three failures in a row rest it for a minute.
- [Signed webhooks](docs/guides/connect-your-systems.md#take-in-a-webhook), with a key that lets a repeated delivery act once.
- `causeway backup` copies a store in use. Everything is switched off in the copy until a person turns it on.
- [What Causeway covers, and what stays your job](docs/guides/what-stays-your-job.md).
- A decision packet shows `read_before`: the pages the runs had read. A kept note has the same list in `sources`.

### Changed

- Money, rights, care, systems, what cannot be undone and free text ask a person by default.
- Money needs a total for each record, over all capabilities that pay on it.
- An effect needs a fact about its own record, or a person. A rule with neither does not start.
- A string is an id with a pattern or a text with a purpose. An output has a label or says `OPEN`. A document names its
  tenant. A run names its subject and its capabilities.
- A handler that returns another person's or another tenant's record is stopped before anything is shown.
- A model counts as validated from its report, sample size and dates. A reply from a model that the card does not list is
  dropped.
- An approval covers the code that a handler imports, and a payment in doubt holds back the next one on that record.
- Every model call is counted, also those made outside a workflow. A limit is taken before the call.
- An application gets a read view of the store and cannot write events of the platform.
- Reconciliation uses the original capability version or one that names it in `reconciles_versions`.
- [Undos](docs/how-it-works/states.md#what-an-undo-changes) must match the subject. Only `none` permits a new
  statement. Reports distinguish `part`, `all`, `open` and `unclear`.
- A new SQLite format [starts on an empty file](docs/guides/take-it-to-production.md#when-you-take-a-newer-version).
  Use the original version to check older stores, including forms 7 and 8.
- A late lookup can correct the fields shown in a subject’s disclosure history.
- A person's no gives `denied` on repeat in the run. Reviewers see earlier noes. Three in 24 hours
  give `limit_reached`. An expired request does not count.
- Settlement keeps the verifier's answer and counts only list items that landed. A failed check
  still blocks the step until a person settles it.
- Waiting costs no active time. A disconnect leaves a live MCP session open. The same request
  can resume after a restart even when the old tokens are gone.
- `Fact.holds` requires `True` or `False`. A message resource that also binds the subject needs no second check.
- Totals are net of verified returns, and a return cannot exceed what is still out. An amount must fit its currency.
- `max_amount` in a delegation limits payments. Reads and bookings go through. Bounds on currency and channel work alike.
- One action, one confirmation on a channel, whatever the id of the tool call. Words about a request that was made again
  are refused.
- The class of a channel has to cover the labels of what is sent there.
- A tool answer with an open outcome has the status `unknown`. It was `refused`. Reports of lists give both numbers.
- A request from another build cannot be voted on. An emergency reaches a reviewer even after three noes.
- One sentence, report or payment no longer reads the other actions of the organisation.
- Whoever an action names cannot decide it. One person is one person in any spelling of the id.
- A rule that denies or requires needs its roles in `AppSpec.roles`. A broker for a real site does not start in a sandbox.
- Hidden characters are taken out of what tools and pages give, and counted. An address that an undo puts back
  counts as a change when it had not been on file for 72 hours.

### Removed

- `platform.retrieval.query`. A search goes through `run.retrieve`, which asks the rules and the stop switches.
- The argument "free_text", the status you could write on a model card, and the scope of a memory note.
- Four lint rules, 203, 208, 209 and 218. Registration refuses the same things now.

## 0.2.0 (not released yet)

A new core. It is not compatible with 0.1. Code written for 0.1 has to be changed.

**Why.** We attacked 0.1 and it failed in eleven ways.
[What went wrong, and what holds now](docs/what-the-first-version-got-wrong.md). Then 0.2 was attacked
before its release, [three times](docs/what-the-second-attack-found.md), and then reviewed by [a security
team](docs/what-the-security-team-found.md).

### Added

- Facts from systems of record as an input to a decision, each with a date and a record number.
- One store for actions, approvals, limits and evidence, in memory or SQLite. An action starts in one
  transaction.
- "Unknown" as a state of its own, with `recover` and `reconcile`.
- Cumulative limits for each person, subject, record and tenant.
- Labels, tokens and a mark on runs that have seen protected data.
- Profiles for general use, healthcare, banking and government, with their sources.
- Three industry applications with invented data.
- `causeway init`, `demo`, `conformance`, `controls`, `gate`, `lint`, `reconcile` and `serve-mcp`.
- `causeway policy simulate` and `causeway policy diff`.
- `causeway evidence anchor`, `export` and `verify`, so an auditor can check the chain alone.
- `run_store_contract`, and `--open-store` on the command line, to test a store of your own.
- Six agent skills, one for each stage of the work.
- Signed anchors, legal holds and disposal on time.
- ECDSA signatures, with the extra `crypto`.

- A yes that ran out after 30 minutes can be renewed by the same person. The file format of `SqliteStore`
  has changed since, so a file made by an earlier build of 0.2 is refused.
- `Platform.build` refuses a capability that an emergency can reach when nobody could answer its review.

### Changed

- The guard has one entrance, `submit`. The calls to propose, decide and execute are gone.
- An application is one value, `AppSpec`, and `Platform.build` starts it.
- The guard reads the amount, recipient, subject and record out of the arguments.
- The guard asks the judge itself. A caller can no longer pass a signal.
- A refusal gives a short public code. The exact reason is in the protected record.
- Rules can `allow`, `deny` or `require`. Guardrail packs cannot allow.
- The hosted judge is never chosen because a key is in the environment.
- The sparring partner moved from `capabilities/` to `apps/sparring_partner`.
- Commands have new names. "policy-simulate" is `causeway policy simulate`, and "verify-evidence" is
  `causeway evidence verify`.

### Removed

- The JSON lines ledger as a place to write. It is an export format now.
- The commands "tiers", "replay" and "falsifiers".
