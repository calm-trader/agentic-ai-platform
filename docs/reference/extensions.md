# Extension points

For engineers implementing an integration. What must my implementation supply at each extension point?

![Adapter checks probe fact providers first. The guard uses substitute facts. The sample handler gets the checked request and a local grant.](../charts/extension-checks.svg)

Declare the operation and its rules on the application. Pass services to
the platform. A shop, for example, supplies a fact provider to check
the return window and a handler to pay the refund. Test them together
as well as separately.

## Choose where to register it

| Kind | Where it belongs | Who calls it |
|---|---|---|
| Configuration | [AppSpec](../../src/causeway/sdk/app.py), usually returned by an application factory | [Platform.build](../../src/causeway/sdk/platform.py) checks it and assembles services. |
| Service protocol | Pass an implementation to `Platform.build`, or register a fact provider on the app. | The platform asks the service for a specific answer. Your implementation must establish that answer. |
| Callback | Attach a function to a capability, statement or workflow step. | The guard or runner calls trusted application code. Keep external writes inside the handler or delivery callback. |
| Per-call input | Pass a completion client, review board members or a question suite to the run. | The run uses the model gateway where a model is needed. |
| Transport | Place a tool adapter, pipe server or webhook receiver at the application boundary. | The host establishes identity. Treat incoming content as untrusted. |

The registry, policy engine, guard and approval service are internal
[components](components.md). `Platform.build` has no argument to replace
their decisions. Adding a tool means declaring a capability and the rules
under which it can run.

## Application configuration

| Supply | Contract | Check the boundary |
|---|---|---|
| `profile` | [load_profile](../../src/causeway/profiles/__init__.py) accepts a packaged id or a `Path` to your profile directory. Supply labels, purposes, retention, guardrails and deployment requirements. | Load a valid directory. Remove a required setting and check startup fails. A string is a packaged id. |
| `domain_packs` and `roles` | Use [policy packs](../../src/causeway/policy/pack.py) to grant work in owned domains and impose conditions. List roles from the identity service. | Allow a care agent to read an order. Misspell a role in a deny rule and expect startup to stop. |
| `tenants` and `daily` | Supply a nonempty frozen set of customer organisations (tenants) or `MANY`. The name `platform` is reserved. `Daily` limits new runs and model tokens by person and tenant per UTC day. | Start for a listed tenant. Try an unlisted one against the same restricted app. |
| `samples` | Supply the operation (capability), arguments, requester (principal) and purpose. The app can infer the subject from a bound argument. | Include working orders for different customers in the same tenant. Swap their ids to test ownership. |
| `code_roots` and `prompts` | Include additional source directories and prompt files in the [build digest](../../src/causeway/registry/code.py). | Prove the reviewed build. Change a tracked prompt and try the old [proof](../../src/causeway/sdk/release.py). |

See [policy authoring](../guides/write-a-policy-pack.md) and the
[startup tests](../../tests/test_platform_start.py).

## Records and facts

Register a [FactProvider](../../src/causeway/contracts/facts.py) in
`fact_providers`. Give it a frozen set of `names` and a `fetch(request)`
method. The [directory](../../src/causeway/gateway/facts.py) routes a
`FactRequest` to one provider. Duplicate ownership fails startup.

Answer for the named tenant, subject, resource, purpose and other
relevant fields. Return a dated `Fact` with a Boolean answer, source,
record reference and the request digest. Return `None` for no record.
Raise on outage. Test a current answer, a stale one and an answer about
a different order.

The optional frozen sets `general` and `covers_amount` must be subsets of
`names`. A general answer cannot establish that a particular order
exists. For an ordinary payment without human review, the
[policy check](../../src/causeway/policy/grounds.py) needs a record-specific
fact that covers the amount. Test a permitted amount and an excessive
one. The provider must compare the amount and currency with the record.
Declaring coverage cannot perform that comparison.

## Capabilities and callbacks

Register [Capability](../../src/causeway/registry/capability.py) objects
in `capabilities`. The [refund example](../../src/causeway/templates/general/capabilities.py)
shows the functions together. An `ActionIntent` holds the checked request. A `CredentialGrant` limits what the handler
may do. A successful return from a handler alone cannot establish what changed.

| Field | Inputs and result | Try this |
|---|---|---|
| `arguments` and `bindings` | Bind named arguments to subject, resource, destination, fields, amount and currency as needed. Declare what the operation touches and label outputs. | Bind a decimal amount and fixed currency. Remove the currency and expect registration to fail. |
| `semantic_validators` | Each takes the normalised argument mapping. Return normally or raise `ValidationFailed`. | Accept a valid date range. Refuse an end before its start. |
| `preview` | Given an `ActionIntent`, return a mapping of names to text for the reviewer. Change nothing. | Keep the approved preview stable. Change the preview text before resuming and check for `stale_preview`. |
| `handler` | Given the intent and a `CredentialGrant`, perform the operation and return `CapabilityResult`. Use the downstream key from the intent. | Repeat a write under the same key. Return the actual record's subject on a bound read. Try another customer's order. |
| `verifier` | Given the intent and result, check the recorded effect. Return `True` for a match, `False` for a failed check or `None` when unable to tell. | Check the right order and amount. Simulate a missing answer and leave verification pending. |
| `reconciler` | Given the intent and key, look up the effect. Return the recovered result, confirmed delivery, certain non-delivery or uncertainty. A money transfer needs this callback. | Lose the reply. Recover the record by key. Return `None` while the system cannot tell. |
| `compensation_capability` | Name a registered write that can undo the change. Bind the affected record and preserve subject binding. Declare `irreversible=True` if there is no undo. | For a payment or measured loan, add [`RETURN_OF`](../guides/build-a-capability.md#return-part-of-a-payment) to the return arguments. Naming a read as the undo fails when the registry freezes. |

Raise `NotExecuted` only when certain that nothing happened. On a timeout
keep the key for [reconciliation](../guides/connect-your-systems.md#reconcilers).
Declare `reconciles_versions` only after testing lookup of older records.
A compensation is a separate guarded action. See the
[guard](../../src/causeway/gateway/transaction_guard.py) and
[result tests](../../tests/test_guard_results.py).

## Words, documents and steps

- **Statements.** Register [Statement](../../src/causeway/sdk/speech.py)
  objects in `statements`. Supply a template, channels and, for a claim
  about an action, its capability and required outcome. Without a sender
  the application receives a reply to present. For external delivery,
  `deliver(intent, grant, text)` sends the preview and returns a
  `CapabilityResult` with a usable reference. The compiler uses the sender's
  `reconcile` method if present. The platform chooses the words the agent sees. Test [delivery with and without a reference](../../tests/test_speech.py).
- **Knowledge.** Supply trusted `Chunk` values in `knowledge` or call
  [ingest](../../src/causeway/knowledge/retrieval.py). Include tenant,
  source version, owner, classification and update time. Labelled material
  needs purposes and a subject or resource. Try an unlabelled shared
  handbook. Ingestion refuses a shared page marked with a customer id as its subject. See
  [knowledge](../how-it-works/knowledge.md).
- **Steps.** Declare a versioned `Workflow` in `workflows`. Its
  [Step](../../src/causeway/runtime/workflow.py) handler takes the run
  and saved data. Return `StepOutcome.go` for a declared edge or
  `StepOutcome.finish` at a terminal step. Let waits reach the runner.
  Test [re-entry after a vote](../how-it-works/runtime.md) and failure on
  an undeclared edge. The host starts the runner.

## Services passed to the platform

| Argument | What your implementation supplies | Test before relying on it |
|---|---|---|
| `sign_in` | [SignInVerifier](../../src/causeway/contracts/identity.py) checks a token at the requested time and returns a principal or raises. The platform adds the local sign-in proof. | Sign in a reviewer. Reject an expired token and a modified role. |
| `signer` | [Signer](../../src/causeway/authority/signer.py) exposes algorithm, active key id and whether the secret is shared. Sign a context and body, returning signature and key id. Verify by context and key. Tag values deterministically. | [Rotate signing keys](../../tests/test_signer.py) while keeping `tag_key` stable. A vote must fail verification as a delegation. |
| `credentials` | [CredentialBroker](../../src/causeway/gateway/credentials.py) declares `sandbox` and mints a grant for the requested intent, capability, fields, audience and time. Return a `CredentialGrant` with a secret reference. Test that the handler can use it. | Allow a narrow grant. Add an extra field and check that no handler ran. |
| `store` | Implement the full [Store](../../src/causeway/contracts/store.py) protocol, including atomic action starts, approval, history, retention and conditional checkpoint replacement. Declare durability accurately. | Reopen the same data. Race writers from one checkpoint and make sure only one replacement wins. |
| `clock` | Supply a callable returning a timezone-aware time for platform decisions. Coordinate it with the store clock. | Try a current vote, then advance beyond expiry. Active time uses its own clock. |

Use [Connect](../guides/connect-your-systems.md) for a runnable setup and
[the store reference](store.md) for the transaction boundaries.

## Models and advice

| Supply | Who uses it | Check |
|---|---|---|
| `catalog` and `judge_model_id` | [ModelCatalog](../../src/causeway/registry/models.py) holds cards. Declare acceptable serving names, call ceiling and validation. `AppSpec.agent_model` identifies the reader of tool output. | Try the expected serving name and an undeclared replacement. |
| `judge` | [SystemOne](../../src/causeway/contracts/judgment.py) exposes `model_id`. Its `ask(state, questions)` returns `JudgmentResult` with typed answers, serving model and usage. | Use [`Usage()`](../how-it-works/judgment.md#what-comes-back) when counts are missing. Drop an answer and expect [validation](../../src/causeway/judgment/validation.py) to fail. |
| `run.complete` client | The [gateway](../../src/causeway/gateway/model_gateway.py) calls `complete(model_id, messages, max_tokens=...)`. Honour the reservation and return `ModelReply` with `served_by` and usage where known. | Try the primary and a declared stand-in. An otherwise valid reply with an unlisted serving name must stop the call. |
| `run.falsify` suite | Supply a [FalsificationSuite](../../src/causeway/verify/falsify.py) and state. Inspect the returned report. | Use distinct question ids. An empty suite is invalid. |
| `run.deliberate` supervisors | Give each [Supervisor](../../src/causeway/verify/supervisors.py) a distinct id. Set its charter, weight and optional veto tier. Its `review(case, judge)` returns a `SupervisorVerdict`. | Compare a [clear board](../how-it-works/verification.md#read-the-board-outcome) with a [veto at the relevant tier](../../tests/test_supervisors.py). An empty board raises. |

The application chooses what to do with a report or board decision.
When supplied to [run.act](../../src/causeway/sdk/run.py), a board
contributes signals. It cannot grant permission.

## Transport and test coverage

[Tool dispatch](../../src/causeway/adapters/tools.py) accepts a run,
exported name, arguments and call key. It returns a public result
dictionary. Test a held tool and an unknown one. Keep `resume` in trusted
code. The [MCP server](../guides/mcp-over-a-pipe.md) handles repeats over
a pipe.

For a [signed webhook](../guides/signed-webhook.md), a custom `read`
callback gets normalised headers and raw bytes. Return `Signed` with
the message, signature bytes, an id (possibly empty) and signed time or `None`.
The time check must be disabled to accept a missing time.
Try a valid request and a changed body.

The [gate](../../src/causeway/cli/check.py) normally uses a
[test bench](../../src/causeway/conformance/bench.py) with substitute
handlers. With `--adapters` the [adapter checks](../../src/causeway/conformance/adapters.py)
can change records. Use a test system. The checks probe your fact providers
first. They then swap customers on existing records before any ordinary
refund can use the balance. A broken handler can pay during this probe.
Use disposable records and restore their balances before a rerun.
For the sample call, the guard uses substitute facts. The handler
receives the checked request and a local grant.

| Check | What to look for |
|---|---|
| Fact providers | The provider rejects invented ids for record facts. Test excessive amounts when a sample supplies one and the provider declares coverage. |
| Sample handler | The sample handler works. Its verifier and lookup confirm the effect when declared. |
| Raw results | Detectors scan raw `OPEN` fields from the handler and recovered records. A clean scan can miss sensitive data. |
| Change of customer | The handler refuses a different customer's order. A single customer sample can leave [ownership untested](../../tests/test_conformance_adapters.py). |

Run a separate drill with your own facts, sign-in, credentials and
statement delivery. Lose a reply after payment and check that your
lookup finds the original refund.

Give `--open-store` a factory taking a test name. Open an empty database
on first use and independent connections to the same data on later uses.
Run the full [store contract](../../src/causeway/conformance/stores.py).
A passing report for a [different class](../../tests/test_conformance_stores.py)
cannot establish that yours works.

[All pages](../index.md) · [Next, run the release checks](../guides/take-it-to-production.md)
