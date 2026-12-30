# Who can answer a question about a record?

A clerk asks for a refund. The shop knows whether money moved. Causeway knows
who asked, what the manager approved and what the shop reported. If the reply
gets lost, look up the payment at the shop with its original key. A missing
reply leaves the result unknown.

The **owner** below is the code that decides what a record means. A table
lists the moves it allows. Both built-in stores use the same rules and SQL
tables. Only the file store keeps them after the process stops. A table name
helps you trace a decision. Use the supported calls to read or change it.

## Who may ask and how

| Record | Where the facts live | Who asks and what they get |
|---|---|---|
| Action, including an undo, a statement or a quotation | actions, former_keys, action_parties | The requesting run calls `run.act`, `run.say` or `run.quote`. Its `run.report()` shows outcomes. An operator with access to the refusal can give a reason to `Platform.why`. A statement has the delivery and check of its action. |
| Approval packet, signed vote and emergency review | approvals, votes, actions | A reader admitted to the queue in that tenant uses `platform.approvals.pending`, `look` with a reason, or `tally`. The packet lists the authority needed to vote. A vote is a signed fact. The owner counts the votes still in force. |
| Run, workflow, case and budgets | runs, run_owners, events | The app uses `Platform.begin` with a verified identity. A caller holding the run can ask for its report. The case links attempts across runs. An authorised operator can close a crashed run through `Platform.end_run`. |
| Model call | events and the accounts in runs | The run asks through `run.ask` and reads `run.model_use`. A reservation charges the budget before the provider sees the call. |
| Current release | platform.started events | Deployment staff start a build through `Platform.build`. The store checks which release may start work. A ledger reader can inspect the start events. |
| Sign-in | the run’s account in runs | The identity service supplies the sign-in time. The store checks it when admitting work. A caller whose sign-in has expired must sign in again. |
| Custody of private details | settings, holds, events, protected and the affected rows | A reader with the configured custody role uses `Platform.custody` with one run, action or subject reference. It shows what is kept, why and where copies may remain. |

The [event history](evidence.md) records changes in order. A protected
entry points to private details that can be removed on schedule. A ledger
reader can use `history_for` to trace disclosures for a subject reference.
Restrict access to the store itself. A [whole export](../guides/hand-evidence-to-an-auditor.md)
covers every tenant. The app must authorise its release.

The store also records each one-use request number in nonces when it
creates the action. It refuses a second use of the same number. Former keys, links to
people, run owners and usage marks are lookup aids. They carry no independent
decision about whether a request succeeded.

## Records with a single writer

These need one change or one lookup. For example, a switch is either set
or absent. Decisions that combine several facts, such as whether deletion
is due, belong to the tables below. The [source check](../../tools/action_boundary.py)
names each permitted writer.

<!-- fact:records.writers -->

| Record | Where | One writer | Who uses it and why one writer suffices |
| --- | --- | --- | --- |
| switches | switches | [`stores._sql.set_switch`](../../src/causeway/stores/_sql.py) | Operators stop or enable a scope. A start checks for its row. |
| settings | settings | [`stores._sql._set`](../../src/causeway/stores/_sql.py) | Operators set the schedule. Custody reads the recorded terms. |
| holds | holds | [`stores._sql.set_hold`](../../src/causeway/stores/_sql.py) | A records officer sets or lifts one hold. Custody checks all of them. |
| marks | run_labels, run_classes | [`stores._sql._mark`](../../src/causeway/stores/_sql.py) | The guard records what a run saw and when. A later check uses the latest time. |
| backup | SQLite file header | [`stores.sqlite._mark_backup`](../../src/causeway/stores/sqlite.py) | The backup command marks the copy. An operator must enable it before work starts. |
| pages | search index in memory | [`knowledge.retrieval.ingest`](../../src/causeway/knowledge/retrieval.py) | The publisher supplies the page. Search checks the source and the reader each time. |
| withdrawal | events | [`knowledge.retrieval.withdraw`](../../src/causeway/knowledge/retrieval.py) | An authorised person withdraws a citation. Search leaves it out from then on. |
| notes | run memory | [`knowledge.memory._change`](../../src/causeway/knowledge/memory.py) | A run and its helpers share notes. Recall checks the run, subject, expiry and data class. |
| vaults | run memory | [`gateway.transaction_guard._change_vault`](../../src/causeway/gateway/transaction_guard.py) | The guard keeps the run's private token map. Only that run can resolve a token. |
| keys | signer in memory | [`authority.signer._install`](../../src/causeway/authority/signer.py) | The key custodian chooses the signing key. Earlier keys still check earlier signatures. |

<!-- /fact -->

### Where to ask about the simpler records

- An operator can use `Platform.set_switch` to stop or restore service.
  For a [backup](../guides/backup.md) the global stop is already set.
  Follow the restore procedure before clearing it.
- A records officer can check the effect of the schedule and every hold
  with [a custody request](../guides/disposal.md#look-up-one-record).
  The guard uses the run’s recorded labels and classes when checking a
  later read.
- A caller with permission to search uses `run.retrieve`. A withdrawn
  page cannot supply a new quotation. The run can use `run.remember`
  and `run.recall` for its own notes. A caller passes a token back to
  that run. There is no general request to list the vault’s contents.
- The signing service checks signatures using the recorded key id.
  The key custodian controls [rotation](../guides/releases.md#rotate-signing-keys).
  A reader of an export can use a public verification key without
  access to the signing key.

## How a record can change

Read across from the current state. A space between states means that
any listed state can take that event. “Same” keeps the state, even when
new evidence arrives. “Requires” names the check in the linked code.
See also [action states and retry advice](states.md).

<!-- fact:records.tables -->

### Action, delivery and check

[`causeway.life.action.apply`](../../src/causeway/life/action.py)

| From | Event | To | Requires | What happens |
| --- | --- | --- | --- | --- |
| empty | propose | proposed | live | The request takes its key. |
| proposed | ask | waiting | live | A person must answer the question. |
| proposed waiting | deny | denied | live | A final refusal closes the request. |
| waiting | expire | stale | live | The question no longer applies. |
| proposed waiting | start | started | live | Admission spends the approval once. |
| started | interrupt | unknown | live | The worker stopped without an answer. |
| started unknown | absent | not_executed | absent | There is proof that nothing happened. |
| started unknown unverified | pass | succeeded | pending_yes | The check confirmed the effect. |
| started unknown unverified | read | succeeded | pending_yes | The read needs no further check. |
| unknown unverified | delivered_fail | unverified | positive | Delivery is confirmed and the check failed. |
| unknown unverified | delivered_pending | unverified | pending_yes | Delivery is confirmed and the check has no answer. |
| started unknown unverified | fail | unverified | clear | A failed check cannot be passed later. |
| started unknown unverified | unanswered | unverified | pending | There is a report but no verdict. |
| started unknown unverified | report | Same | clear | Keep the first report while the worker checks it. |
| unknown | yes | unverified | compatible | Delivery alone does not pass a check. |
| unverified succeeded | yes | Same | compatible | Keep the delivery confirmation. |
| unknown unverified not_executed | no | Same | compatible | Keep the negative answer until the lookup closes. |
| unknown unverified succeeded not_executed started | conflict | unverified | live | Incompatible answers need a fresh human decision. |
| unknown unverified not_executed | late_fail | unverified | clear | A failed verdict survives the worker without taking the current claim. |
| unknown unverified succeeded not_executed | opposed | unverified | live | The two checks disagree. Keep the failure and ask a person. |
| unknown unverified | claim | Same | free | One worker takes the lookup. |
| unknown unverified | takeover | Same | claimed | A new worker or a person replaces the lost lookup. |
| unknown unverified | release | Same | claimed | The worker releases its lookup. |
| unknown unverified | abandon | Same | claimed | A stopped lookup may still answer. |
| unknown unverified | vote | Same | unsettled | A first no keeps the key. |
| unknown unverified | settle_yes | unverified | unsettled | A person confirms delivery without passing the check. |
| unknown unverified | settle_no | not_executed | unsettled | Enough people confirmed that nothing happened. |
| denied stale succeeded unverified not_executed | erase | Same | closed | Erase the detail and refuse all later changes. |

### Approval or review

[`causeway.life.approval.apply`](../../src/causeway/life/approval.py)

| From | Event | To | Requires | What happens |
| --- | --- | --- | --- | --- |
| empty | request | pending | packet | Open one question. |
| pending | quorum | approved | people | Enough different people still say yes. |
| pending approved | no | denied | vote | A no defeats every yes. |
| pending approved | close | closed | action | The action was called off. |
| pending approved | expire | expired | ordinary | The response window ended. |
| approved | spend | spent | ordinary | Spend once with the start. |

### Run and workflow

[`causeway.life.run.apply`](../../src/causeway/life/run.py)

| From | Event | To | Requires | What happens |
| --- | --- | --- | --- | --- |
| empty | begin | plain | identity | Issue the first handle. |
| plain | run.started | running | entry | Take the first step. |
| waiting blocked | run.resumed | running | entry | Take the saved step. |
| plain running | save | Same | same | Keep this worker. |
| running | run.paused | waiting | pause | Wait for a reply. |
| running | run.block | blocked | pause | Wait for settlement. |
| plain running | run.failed | failed | end | Record a failure. |
| plain running waiting blocked | run.cancel | cancelled | end | Close outstanding work. |
| plain running | run.finished | completed | settled | Finish after settlement. |
| completed cancelled failed | erase | erased | final | Keep only the end. |

### Model call

[`causeway.life.model.apply`](../../src/causeway/life/model.py)

| From | Event | To | Requires | What happens |
| --- | --- | --- | --- | --- |
| empty | model.called | reserved | reserve | Debit the day of the start. |
| empty | model.refused | refused | local | Refuse before sending. |
| reserved | model.answered | answered | measure | Charge known usage. |
| reserved | model.refused | refused | fault | Only an unsent call is free. |
| reserved | lose | lost | keep | Charge the reservation once. |
| lost | model.answered | answered | late | Keep the late answer. |
| lost | model.refused | refused | late | Keep the late refusal. |

### Release

[`causeway.life.release.apply`](../../src/causeway/life/release.py)

| From | Event | To | Requires | What happens |
| --- | --- | --- | --- | --- |
| empty current | install | current | fresh | Install the new build. |
| current | restart | Same | seen | Keep the active build. |

### Sign-in

[`causeway.life.signin.apply`](../../src/causeway/life/signin.py)

| From | Event | To | Requires | What happens |
| --- | --- | --- | --- | --- |
| empty live closed | open | live | newer | Accept a later sign-in. |
| live | limit | live | same | Keep the earlier deadline. |
| live closed | expire | closed | due | Remember expiry. |

### Retention, hold and disposal

[`causeway.life.custody.apply`](../../src/causeway/life/custody.py)

| From | Event | To | Requires | What happens |
| --- | --- | --- | --- | --- |
| empty | record | kept | record | Keep the original. |
| kept held due | cover | held | hold | A covering hold remains. |
| kept held due | wait | kept | work | Work or review is open. |
| kept held due | retain | kept | term | The retention period has not ended. |
| kept held due | age | due | eligible | No hold, work or term remains. |
| due | erase | cleaning | disposal | Clean the journal and free pages. |
| cleaning | retain | cleaning | linked | Linked text remains. |
| cleaning | clean | clean | folded | The working store is clean. |

<!-- /fact -->
