# Level 2: the parts inside

![The parts of Causeway in three groups: what you write for your application, what an industry profile brings, and what the framework does.](../charts/l2-parts.svg)

`AppSpec` describes the work. A profile sets common rules for the industry. `Platform.build`
puts them together and checks whether the application may start.

## What the team writes

| Part | What to specify |
|---|---|
| `UseCase` | The work, who owns it, its impact and when to review it |
| `Capability` | What the tool touches, its arguments and outputs, limits, handler and checks |
| `Statement` | Words for a person, the outcome they describe and the channels that can carry them |
| Domain policy pack | Who may act, for which purpose, with which facts and approvals |
| `FactProvider` | How to answer a question from your records. Say which facts are general and which cover an amount |
| `Workflow` | The steps in a longer job and what each step may ask for |
| `tenants` and `daily` | Which tenants may use the app and how much a principal may use per UTC day |

The general, healthcare, financial and government profiles supply labels, purposes, retention
rules and safeguards. A domain pack cannot relax them. A profile also names general facts.
For example, permission to use AI says nothing about whether a particular case exists.

## How a tool describes its arguments

| What the argument holds | Declaration |
|---|---|
| One identifier | A `STRING` with a pattern that excludes white space and bounds repeats of letters |
| One of a fixed set | `ENUM` with choices. A plain `STRING` cannot take choices |
| Several identifiers | `STRING_LIST` with a pattern or choices |
| Words for a person | `Text.FOR_A_PERSON` with `max_length` |
| A search query | `Text.SEARCH_WORDS` with `max_length`, on a read only |
| A number on an effect | `INTEGER` or `DECIMAL` with `minimum` and `maximum`, unless bound as the amount |

Use `names_party=True` for a supplier id and `names_party=False`
for a shared branch or count. A payee id needs a pattern.
On an [address write or undo](../guides/build-a-capability.md#which-values-need-protection),
the subject and resource count automatically. Other arguments count
only with `True`. On a payment or decision, possible ids count unless
you say `False`.

For a list of calls, bind `items` to a required list with a pattern.
Check each item with `resolves` or require a person.

An id can have up to 64 characters with an open repeat such as
`r"PT-\d+"`, or 128 with a bounded pattern. Patterns that admit sample
card numbers, social security numbers or keys need labels or a narrower
form. For an address use a destination binding or declare stored data
with `holds_address=True`. A pattern cannot establish who controls it.

Text needs a destination even on a read. Use `destinations=INSIDE`
only if it stays in your own systems.
[How to choose patterns and bounds](../guides/build-a-capability.md#how-to-choose-an-id-pattern-and-number-bounds)

Each output needs a label or `OPEN`. Each document needs a tenant or `SHARED`.
[How these choices affect what can leave](data.md)

## What the platform connects

| Part | Job |
|---|---|
| [Registry](../../src/causeway/registry/capability.py) | Checks declarations and freezes the set of capabilities |
| [Guard](../../src/causeway/gateway/transaction_guard.py) | Binds a proposal to its actual arguments and controls the call |
| [Policy engine](../../src/causeway/policy/engine.py) | Combines all matching rules, facts and signals into a decision |
| [Approvals](../../src/causeway/human/decisions.py) | Opens packets and takes votes |
| [Signer](../../src/causeway/authority/signer.py) | Signs delegations, votes and anchors |
| [Store](../../src/causeway/contracts/store.py) | Starts an action, spends approval and reserves limits in one transaction |
| [Model gateway](../../src/causeway/gateway/model_gateway.py) | Checks clearance, budgets and the provider's reported model name |
| [Token vault](../../src/causeway/protect/) | Swaps protected values for tokens and restores them for the guard |
| [Evidence](../../src/causeway/evidence/) | Records events, reconstructs runs and checks the chain |

## What has to be true at start

The platform compiles statements into message capabilities. It checks the policy against the
registry and fact providers. An ordinary write that could run on the agent's word alone can stop
the build. The [decision](decision.md) is checked again for the actual request.

A store records its first app and environment. Another app must explicitly name the owner in
`shares_store_with`. A different environment needs a separate store.

Production also needs a sign-in verifier, a site credential broker, the safeguards required by
the profile and a matching [release proof](../decisions/0023-production-proof.md). The release
gate normally substitutes test implementations. Its first line says whether handlers ran on
your test system. The proof is unsigned.

Use the gate's `--proof` option to save the release record. With `--adapters` the gate calls
real handlers on your test system. It checks general facts for a current answer
and asks record providers about invented ids. It scans open outputs for protected
values. Keep live systems out of that test.

## What a model card proves

An active production card names the provider responses it accepts in `serves` and sets a
maximum per call. The gateway sends the token ceiling to the client. It checks `served_by`
on a reply and `model` on a judgment. A different name gives `model_changed`. A change under
the same name can go unnoticed.

`Validation` records a report digest, sample size, reviewer and start and end dates.
`status_on` gives `VALIDATED` only during that interval for a model that has not retired.
Nobody checks that the report exists.

The run has its own budget. [Daily limits](what-cannot-go-wrong.md#v10-a-ceiling-per-person-and-day)
also apply across runs. They count new runs and model tokens. They do not count payments.
Use [action limits](decision.md#money-over-time) for those.

[Who talks to whom](1-who-talks-to-whom.md) · [Next, one action](3-one-action.md) ·
[Development cycle](../development-cycle.md)
