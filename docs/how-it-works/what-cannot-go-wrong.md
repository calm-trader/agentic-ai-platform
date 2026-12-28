# What cannot go wrong through the guard?

For evaluators and auditors reviewing a proposed use. At what point can
each mistake still be stopped?

A service can refuse a refund until the last check before it starts.
Once the shop has paid, a failed check can stop a false confirmation.
It cannot bring the money back.

![A refund takes one amount. Low risk, wrong source files or a closed return window can stop it. A mismatch after payment stops confirmation.](../charts/control-points.svg)

Follow the [starter refund](../guides/quickstart.md) down the left.
The right side shows a different mistake at each stage. The startup
example describes the production setting. The starter runs locally.

| Point | Example | What the check can do |
|---|---|---|
| Interface | [V4](#v4-words-to-a-person-are-an-effect). Invent a receipt amount | A statement has no slot value for the agent to supply |
| Registration | [V1](#v1-say-what-a-tool-touches). Understate payment risk | Reject the declaration |
| Startup | [V8](#v8-check-the-production-build). Supply proof for different source files | Refuse production startup |
| Before a call | [V5](#v5-one-approval-for-one-build). Reuse a vote on another build | Stop before the handler runs |
| After a call | [V6](#v6-check-the-result-and-stop-between-items). Report a write to the wrong record | Mark the effect unverified |
| Code review | [V4](#v4-words-to-a-person-are-an-effect). Display a raw reply | Lint can flag some paths |

These controls apply to actions that go through the guard. The examples below
come from [reported cases](../known-failures.md). They are assessments of
where a check could have helped.

## V1. Say what a tool touches

[KF-05](../known-failures.md#stopped-before-the-harm) describes an agent asked to find eggs
that bought them instead.

**At registration.** Declare what the tool touches. A search can read a
catalogue with `NOTHING`. A purchase needs a separate declaration. Any
tool declared to move money has a [minimum tier](../../src/causeway/contracts/risk.py)
of R3, even if someone names it “search”. Bind the amount and supply a
cumulative total over at least 30 days for each selectable currency.

**Before start.** An ordinary payment needs review by default. The store
[checks the total](../../tests/test_limits.py) again at start. A payment
still in doubt can block another key for the same resource and currency
even after the total’s window closes.

**Limit.** [Resource comparisons](decision.md#money-over-time) can group case
variants and leading zeros in ASCII digit groups. That can combine distinct records.
Other aliases can split one. Compare the handler’s actual rights with the
[declared effects](../../tests/test_registry_touches.py).

## V2. Check the record

In [KF-07](../known-failures.md#stopped-in-part) a shop agent gave customers a made-up account.

**At startup and on a call.** An ordinary change needs a person or a
specific fact about a bound subject or resource. A general permission
does not establish a refund balance. An unattended payment needs a
[provider covering the amount](../../tests/test_grounds.py). A declared
emergency counts as human involvement for this check.

At startup the platform checks that providers cover reachable rules
and `resolves` facts. A rule with an alternative can start with
[just one path covered](../guides/write-a-policy-pack.md#when-a-fact-can-replace-other-facts). A `resolves` fact checks a particular reference. A `require` rule can
name an `unless` fact. A current yes
for this request lifts that rule’s other facts. The
[government example](../industries/government.md) uses this when there
is no computer match.

**Limit.** A real account can still be the wrong account. Check that the
provider reads the actual record for this tenant. An account mentioned
only in a message needs the [checks on words](#v4-words-to-a-person-are-an-effect).

## V3. Make the choices explicit

In the [KF-47 demonstration](../known-failures.md#stopped-before-the-harm) text in a form
steered an agent into mailing records to an attacker's address.

**At registration.** Give a string an id pattern, permitted choices or a
bounded text purpose. There is no command purpose. An ordinary id pattern
accepting a sample address needs a destination binding or an explicit
address declaration. The [pattern tests](../../tests/test_registry_strings.py)
also cover white space, unbounded letters and sample secrets.

An effect needs lower and upper bounds for integers and decimals outside
the bound payment amount. [Registration](../../src/causeway/registry/capability.py)
checks the declaration. The guard checks values and the packet shows the
range. A legitimate quantity inside the range can pass.

Choose a label for each output and a tenant for each document. Name the
app’s tenants and each [run’s scope](../../tests/test_begin_required.py).

**Limit.** A broad range, a missed spelling or a field wrongly marked `OPEN` for public use
can expose data. [Test the nearest valid request](../guides/build-a-capability.md)
as well as the refusal.

## V4. Words to a person are an effect

In [KF-03](../known-failures.md#stopped-in-part) a chatbot promised a refund the booking excluded.

**At the interface.** A [statement](../../tests/test_speech.py) has no
argument for the agent to supply its words or fill its blanks (slots). The application
registers the wording. The agent can ask to confirm a refund by citing an
action. Confirmation cannot charge the amount again.

**At startup and on a call.** Slots must fit the source and outcome.
The guard checks the cited record against the run’s limits. A claim that a
payment succeeded needs a verified receipt. The proposed list has a length
even while waiting. Only the result tells how many passed their checks.
A [later undo](states.md#what-an-undo-changes) can prevent a new confirmation.

A quotation needs a current public source. A missing citation and another
tenant’s private page give the same refusal. Original prose normally needs
review. A reply without a sender can still be available while another
effect waits in a step.

**Afterwards.** The [report](reports.md) uses stored summaries and outcomes.
It can include [early refusals](../../tests/test_report.py) without exposing
the submitted values.

**Limit.** A date can fit a pattern and still be wrong. A reviewer can miss
an error. A waiver can let a false message out. Inspect the
[registered wording](../guides/say-something-to-a-customer.md) and the code
that displays it. [Lint](../reference/lint-rules.md) can flag some direct
displays of model text.

## V5. One approval for one build

In the [KF-18 demonstration](../known-failures.md#stopped-before-the-harm) a tool's command
changed after approval without a new prompt.

**Before start.** A reviewer can vote on one packet and the same build
can resume the request. The guard checks the build again before spending
the vote. The store checks it at start. A change to an
[imported helper](../../tests/test_code_digest.py) can end the wait without
calling the handler.

**Limit.** The digest covers selected source and versions. Include extra
source roots for dynamic imports. A setting, callback value or remote
service can change under the [same build](approvals.md).

## V6. Check the result and stop between items

[KF-25](../known-failures.md#stopped-before-the-harm) describes possible exposure across
organisations, with no sign anyone viewed the data. In [KF-29](../known-failures.md#stopped-before-the-harm)
a user reported that deletions continued after stop messages. This was not confirmed independently.

**Before and after a call.** A [grant](contracts.md#what-the-handler-receives) that declares wider
rights than requested stops before the handler. The receiving service must
enforce the credential's actual rights. A read reporting the wrong subject or tenant stops before
release. A [mismatched write](../../tests/test_guard_results.py) can already
have landed. Enforce ownership in the receiving system.

For a declared [list](lists.md), the guard checks for a stop between items. The guard rejects duplicates,
including ids the [party comparison](contracts.md#which-spelling-counts)
groups by case or leading zeros. Check each item with
a `resolves` fact or have a person review the ordered list.

**During recovery.** Confirming delivery cannot erase a failed check.
The key stays held and the amount still counts inside the window.
For a single payment, confirmed delivery can clear the block on another
payment within limits even while the original step needs [settlement](states.md#getting-out-of-unknown).

**Limit.** A chat message does not set a stop switch. A switch cannot
recall an item in flight. A mistaken lookup that reports no effect can
free a key.

## V7. What was read limits what can leave

In the [KF-45 demonstration](../known-failures.md#stopped-before-the-harm) an agent copied
private repository data into a public pull request.

**Before sending.** Declare where text goes, even on a search, or choose
`INSIDE` for internal text. The guard compares data labels with the destination's clearance.
It includes [recent marks from related runs](../../src/causeway/protect/egress.py).
It checks recognised links against allowed destinations and looks for
credentials in ids as well as prose.

An internal task note can use the task writer. A lasting note must use
the [guarded memory path](../../tests/test_memory_plane.py).

**Limit.** Reviewers can miss [possible links or hidden formatting](data.md).
A handler can send an internal search outside. A destination can have
too much clearance. Your code may retain information beyond the window
for comparing runs.

## V8. Check the production build

The [KF-24 demonstration](../known-failures.md#stopped-in-part) showed that knowing an email
address could suffice to act as a user. The shared secret involved was later fixed.

**At production startup.** Supply a sign-in verifier, a site broker and
a [release proof](../../tests/test_platform_start.py) for the required
files, declarations, versions and checks. The proof may list extra
installed packages. Its age alone does not invalidate it. At run time
a typed identity alone is insufficient. The model gateway rejects an
[unexpected provider model name](../../tests/test_model_gateway.py).

**Limit.** The proof is unsigned. Protect the build job and compare its
[report](../guides/take-it-to-production.md) with what ran. A provider
can change a model while keeping its name.

## V9. Put an end date on the exception

[KF-06](../known-failures.md#stopped-before-the-harm) describes refunds reportedly issued without
approval. The account came from one source and was not confirmed.

**In the domain pack.** A [`no_person` waiver](../../src/causeway/policy/pack.py)
names a capability, id, owner role, reason and end date. It cannot cover
a system action with text or an `items` list without `resolves`.

**Before start.** The waiver lifts only default review. Other rules may
still ask for a vote. If the decision relied on the waiver, the store
[refuses a start](../../tests/test_begin_action.py) once the waiver expires.

**Limit.** A team can renew a waiver. Review the [policy diff](../guides/write-a-policy-pack.md).
An expired waiver restores default review and fails the gate.

## V10. A ceiling per person and day

In [KF-30](../known-failures.md#stopped-before-the-harm) the author reported two agents in
a conversation loop. The account was not confirmed.

**Before sending.** The [defaults](../../src/causeway/sdk/app.py) allow
<!-- fact:daily.runs -->200<!-- /fact --> runs and <!-- fact:daily.tokens -->5,000,000<!-- /fact -->
model tokens per tenant and principal per UTC day. Reopening a run does
not count it twice. The store keeps the [tightest tool allowance](../../tests/test_guard_run.py).

Judge calls and fallback attempts also reserve tokens. Unknown usage keeps
the reservation. A client certain that it sent nothing can report `NotSent` to release
the tokens. The attempt still counts as a call.
See [model budgets](model-budget.md) and the [shared daily checks](../../tests/test_true_numbers.py).

**Limit.** A provider can exceed its declared maximum. The gateway charges
reported usage when the count passes its checks. These checks cannot cap prices, other identities or calls
made outside the gateway.

[All pages](../index.md) · [Back to the idea](0-the-idea.md) · [Next, review deployment risks](../threat-model.md)
