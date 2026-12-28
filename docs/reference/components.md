# Component reference

For engineers assessing or extending Causeway. Which package owns each
decision, what does it call and where does the result live?

![The application specification feeds platform assembly and release checks. The run calls the guard, the guard writes to the store and inspectors read evidence. The package list groups the code by responsibility.](../charts/component-map.svg)

The [sample shop](../../src/causeway/templates/general/test_app.py) shows the
division of work. The app defines a refund operation (a capability) and
supplies the order facts. Policy refuses an expired return. For a valid
return the guard waits for a vote, then checks again. The shop posts the
refund. The store keeps the request and its outcome for investigation.

Use the [glossary](../glossary.md) for names in the tables. The command
line interface (CLI) runs checks. The software development kit (SDK)
connects the same declarations to a running service.

The paths below start at [the Python package](../../src/causeway).
A package is a group of modules. These groups do not isolate processes.
Follow the [extension points](extensions.md) for interfaces your team can
supply and the [store reference](store.md) for the rows behind each call.

## Entry and assembly

The [command loader](../../src/causeway/cli/loading.py) accepts either an
application specification ([AppSpec](../../src/causeway/sdk/app.py)) or a
built platform. A factory can return either. The specification supplies the declarations, including owners, tenants, capabilities, packs,
statements and samples. The site supplies services such as the store and
sign-in verifier when it builds a platform. A command that loads a factory
runs Python code. Treat the factory and its imports as trusted.

| Package | Who calls it and what it calls | What it keeps and where it stops |
|---|---|---|
| [sdk](../../src/causeway/sdk/platform.py) | The app calls `Platform.build`. It composes policy, checks providers, compiles statements, freezes registries and wires the guard. `begin` asks the issuer for signed authority (a delegation). [AgentRun](../../src/causeway/sdk/run.py) submits or resumes work. | Sign-in proof belongs to this platform. The site can supply shared services. The store keeps start and delegation events and budget state. Recreate the services on restart. |
| [adapters](../../src/causeway/adapters/tools.py) | A tool client calls `dispatch`. It resolves a held name and calls `act`. [McpServer](../../src/causeway/adapters/mcp.py) reads a pipe and uses a session. [Webhooks](../../src/causeway/adapters/webhook.py) checks raw deliveries. | The server holds the session in memory. Repeats rely on the run and action records. A webhook returns a delivery key. The receiving app must use it. |
| [runtime](../../src/causeway/runtime/workflow.py) | A workflow owner calls `WorkflowRunner`. It gives a step scoped access to the run and checks the returned edge. [BudgetLedger](../../src/causeway/runtime/budgets.py) charges work. | Checkpoints use the store’s run state. The graph and Python callbacks come from the app. A step can run again after interruption. |
| [registry](../../src/causeway/registry/capability.py) | Assembly registers capabilities and checks their arguments, effects, limits and undo links. The guard looks up the capability and uses its argument declarations to normalise inputs. The model gateway consults the [catalogue](../../src/causeway/registry/models.py). | The definitions live in memory. A stored action keeps its version and build. The registry cannot check a declaration against what the handler actually does. |
| [profiles](../../src/causeway/profiles/__init__.py) | The factory calls `load_profile`. It reads the profile files, including labels, purposes, guardrails and retention terms. Assembly checks site requirements and uses the profile to cap budgets. | The files supply configuration. The platform records startup choices. The site must establish that a provider meets its declared terms. |
| [templates](../../src/causeway/templates/__init__.py) | The init command calls `write_template` to copy a starter for a profile, substitute names and set review dates. | It writes a new project directory. The copied app belongs to the team. Later builds use that copy. Replace the example identities and services. |

**Follow the build.** The [code digest](../../src/causeway/registry/code.py)
combines declarations, covered source files, package versions and the
Python version. The [release check](../../src/causeway/sdk/release.py) compares
the proof with the build and policy. The [release guide](../guides/take-it-to-production.md) explains which package differences pass. The [approval check](../how-it-works/approvals.md)
asks whether this particular vote can still be used. Neither comparison can
tell that a remote service changed what a credential allows.

**Choose a way in.** A trusted app can call the SDK directly. A
[workflow](../how-it-works/runtime.md) adds steps and checkpoints.
[Model Context Protocol (MCP)](../guides/mcp-over-a-pipe.md) carries tool calls between processes.
A [signed webhook](../guides/signed-webhook.md) supplies an incoming event.
Look up the relevant record before treating the event as grounds for action.

## Decisions and protected requests

A direct request passes through [AgentRun._act](../../src/causeway/sdk/run.py).
For new work the issuer narrows the run to a single capability. The guard
checks that signed authority, resolves protected values and validates the
arguments. It builds the intent, a typed description of the request. A repeat can find an existing action before any new
action is created.

| Package | Who calls it and what it calls | What it keeps and where it stops |
|---|---|---|
| [contracts](../../src/causeway/contracts) | The SDK, guard and stores use shared types and protocols. [ActionIntent](../../src/causeway/contracts/action.py) calls the canonical digest function. The [store contract](../../src/causeway/contracts/store.py) relates each move to its event. | These values have no database of their own. The store serialises records. A digest identifies the submitted content for a particular comparison. It cannot attest to the truth of a fact. |
| [authority](../../src/causeway/authority/issuer.py) | The issuer signs initial and delegated authority. A helper can keep equal rights or take fewer. The guard calls [DelegationVerifier](../../src/causeway/authority/verifier.py) to check the signature, time, audience and single capability. | For durable storage the site supplies persistent keys. The action store records the envelope and spends its single-use value (nonce) when it [creates the action](../../src/causeway/stores/_sql.py). Signing relies on the site’s account of identity. |
| [policy](../../src/causeway/policy/engine.py) | Assembly composes packs. The guard asks the engine for an initial check, needed facts and a decision. The engine compares [required grounds](../../src/causeway/policy/grounds.py), rules and signals. | The engine works from loaded rules and supplied values. The guard records decisions. The store checks competing starts together. |
| [human](../../src/causeway/human/decisions.py) | The guard requests a packet from `HumanDecisionService`. A reviewer opens it and votes. The service checks identity and eligibility, signs the vote and calls the store. | Packets, votes and settlements live in the store. Opening the right packet cannot establish that a reviewer understood it. |
| [gateway](../../src/causeway/gateway/transaction_guard.py) | The SDK calls `TransactionGuard`. It gathers facts, asks policy, requests any review, checks a broker grant, records the start and calls the handler. [ModelGateway](../../src/causeway/gateway/model_gateway.py) handles governed model calls. | The store keeps actions, events and model reservations. A crash can leave a start on file without a result. The outside call has its own outcome. |
| [protect](../../src/causeway/protect/vault.py) | The guard, knowledge services and model gateway use `TokenVault`. [Outbound checks](../../src/causeway/protect/egress.py) compare labels and class with destination rights. | The vault resolves tokens in this process. A durable store carries read marks across calls and restarts. Marks cannot reconstruct a lost token or recognise every paraphrase. |

**Follow the commit.** The [broker](../../src/causeway/gateway/credentials.py)
issues temporary permission (a grant) before the start transaction. The guard checks the declared scope. The receiving service must enforce it.
[begin_action](../../src/causeway/stores/_sql.py) checks the current record and
start conditions, spends any approval and writes the start event. Then
the guard can pass the intent and grant to the app’s handler.

For a list, the handler gets an item at a time. For a payment, the receiving
system should recognise the key on a repeat. If the result goes missing,
use a lookup (a reconciler) or have an operator check the outside record. The store cannot roll
the outside change back. See [one action](../how-it-works/3-one-action.md)
and [the possible outcomes](../how-it-works/states.md).

## Knowledge and advice

An application can use these services without putting every request
through a workflow. Decide separately what the agent may read and whether
a model’s answer should cause more review.

| Package | Who calls it and what it calls | What it keeps and where it stops |
|---|---|---|
| [knowledge](../../src/causeway/knowledge/retrieval.py) | `AgentRun.retrieve` calls the retrieval gateway. It filters chunks by access before matching. The [memory service](../../src/causeway/knowledge/memory.py) handles task notes. A run needs a guarded write for preferences and case notes. It cannot write enterprise notes. | Chunks and the live note collection are in memory. The store records retrieval, withdrawals and guarded writes. Reopening the store does not reload the note collection. |
| [judgment](../../src/causeway/judgment/questions.py) | The guard asks narrow questions. The gateway uses the configured judge and [validates answers](../../src/causeway/judgment/validation.py). The [offline judge](../../src/causeway/judgment/offline.py) supplies a local fixture. | The gateway records attempts through the store. A call event alone cannot show that an answer arrived. A well-formed distribution can describe a wrong answer. |
| [verify](../../src/causeway/verify/falsify.py) | The run can ask a suite to test a claim or a [board](../../src/causeway/verify/supervisors.py) to combine supervisor findings. These use the run’s judge where needed. | The SDK records verdicts and protected detail. The app selects the reviewers and next step. A board cannot verify that a payment landed. |

**Follow the cost.** The gateway [reserves tokens](../../src/causeway/gateway/model_budget.py)
before sending. An attempt without a usable answer can still cost tokens.
Retrying a completion on a substitute needs another eligible model and room for that
attempt. The [budget](../how-it-works/model-budget.md) has no price schedule.

Compare [knowledge access](../how-it-works/knowledge.md), [judgment](../how-it-works/judgment.md)
and [verification](../how-it-works/verification.md) with the
[sparring workflow](../../apps/sparring_partner/workflow.py). It shows where
application code turns findings into a request for review.

## Persistence and investigation

| Package | Who calls it and what it calls | What it keeps and where it stops |
|---|---|---|
| [stores](../../src/causeway/stores/_sql.py) | The guard, approval service, model budgets and checkpoints call the store. Both supplied stores use SQL transactions, [record encoding](../../src/causeway/stores/codec.py) and [shared rules](../../src/causeway/stores/_rules.py). | [MemoryStore](../../src/causeway/stores/memory.py) loses its database on close. [SqliteStore](../../src/causeway/stores/sqlite.py) keeps a local file. Neither stores a transaction in the outside system. |
| [evidence](../../src/causeway/evidence/events.py) | Services create event drafts. The store links events. Inspectors [reconstruct a run](../../src/causeway/evidence/replay.py), [export history](../../src/causeway/evidence/export.py) or [check an anchor](../../src/causeway/evidence/anchor.py). | The store holds events and protected material separately. Keep the signed anchor elsewhere. Later events and mutable action rows fall outside that anchor. |

The [application view](../../src/causeway/evidence/view.py) offers reads and
selected operations such as holds and switches. It omits direct action
moves. Application events go through `AgentRun.record`. The CLI can open the store separately. The SDK also
builds [reports](../../src/causeway/sdk/report.py) from action rows and events.
An early refusal can appear even when there was no action row.

Before a restart, distinguish the store file, the keys needed to recognise
old requests and the process memory that will disappear. See
[backup](../guides/backup.md), [release overlap](../guides/releases.md)
and [disposal](../guides/disposal.md).

## Inspection and release

| Package | Who calls it and what it calls | What it keeps and where it stops |
|---|---|---|
| [cli](../../src/causeway/cli/check.py) | Operators and build jobs use commands to load an app, run checks, compare policies and inspect evidence. [Operational commands](../../src/causeway/cli/act.py) can change the store. | Reports go to the caller. The gate can write a [proof file](../../src/causeway/cli/proof.py). Check skipped work and open conditions even on a pass. |
| [lint](../../src/causeway/lint/__init__.py) | The CLI calls `lint_paths` on files and `lint_app` on declarations. Findings use the [rule catalogue](lint-rules.md). | The report belongs to the caller. The scan cannot follow every callback or tell whether a verifier checked an independent record. |
| [conformance](../../src/causeway/conformance/runner.py) | The gate calls `run_conformance`. It starts with samples, then varies requests on test platforms. Separate checks exercise [store implementations](../../src/causeway/conformance/stores.py) and [adapters](../../src/causeway/conformance/adapters.py). | App checks use in-memory copies. Adapter tests can call real handlers on a test system. Read the scope of the [report](checks.md). |
| [failures](../../src/causeway/failures/checks.py) | The failures command reads the case catalogue and runs checks against the supplied app. It uses conformance cases where needed. | The catalogue ships with the package. The report compares controls with [reported incidents](../known-failures.md). It cannot establish what would have happened at another site. |

## Shared modules

The [package root](../../src/causeway/__init__.py) declares the version and
leaves imports to submodules. These helpers have no store of their own.

- [canonical.py](../../src/causeway/canonical.py) encodes values for callers
  such as the signer and digest functions. Signing preserves text. Selected
  key comparisons call `one_spelling` separately.
- [errors.py](../../src/causeway/errors.py) defines failures and public codes.
  The adapter maps a refusal to public words. Look for detail in the protected record.
- [ids.py](../../src/causeway/ids.py) makes identifiers and nonces for runs,
  delegations and actions. Use event sequence for order. Identifiers made
  in the same clock tick have random suffixes.
- [required.py](../../src/causeway/required.py) lets constructors recognise an
  omitted choice. `UNSET` refuses a truth test. The caller must handle omission explicitly.

[All pages](../index.md) · [Next, choose an extension point](extensions.md)
