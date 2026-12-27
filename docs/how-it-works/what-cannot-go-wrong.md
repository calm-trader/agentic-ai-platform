# What cannot go wrong through the guard?

| Rule | What the guard can stop | Where |
|---|---|---|
| [V1](#v1-say-what-a-tool-touches) | A payment declared below its minimum tier | Registration and run time |
| [V2](#v2-check-the-record) | An ordinary change based only on the agent's request | Start and run time |
| [V3](#v3-make-the-choices-explicit) | A missing output label, tenant or run scope | Registration and start |
| [V4](#v4-words-to-a-person-are-an-effect) | Invented values in a statement or an unsupported claim of success | Cannot supply values. Outcome checked at run time |
| [V5](#v5-one-approval-for-one-build) | Using a waiting approval after a build change | Run time |
| [V6](#v6-check-the-result-and-stop-between-items) | Releasing the wrong record or continuing a stopped list | Run time. A wrong write can only be detected |
| [V7](#v7-what-was-read-limits-what-can-leave) | Sending above a destination's clearance or saving an unguarded lasting note | Run time. No direct lasting write in the public interface |
| [V8](#v8-check-the-production-build) | Starting production without a matching release proof | Start and run time |
| [V9](#v9-put-an-end-date-on-the-exception) | Silently dropping the default review | Registration, start and run time |
| [V10](#v10-a-ceiling-per-person-and-day) | Getting a fresh daily allowance by starting another run | Run time |

These rules cover actions through [Causeway's guard](0-the-idea.md). “Cannot be written” means
there is no input for it in the public interface. A declaration can still be false. Code in
the same Python process can use a credential, call a system or show a model reply directly.
The [threat model](../threat-model.md) names the tests and the limits.

## V1. Say what a tool touches

[KF-05](../known-failures.md#stopped-before-the-harm) describes an agent asked to find eggs
that bought them instead.

**Registration** requires `touches`. A read touches `NOTHING` alone. A payment must bind an
amount, reach at least R3 and have a cumulative limit. **At run time** the guard asks another
person by default and the store checks the total before starting.

**At registration** every selectable currency must work with the declared
currencies and limits. A prohibited lookup can say `NOTHING` and have no handler.

**At run time** resource totals and conflicts ignore case and leading zeros
in digit groups. An open payment can block another key even after the limit
window. [What the store compares](decision.md#money-over-time)

**Left open.** Two distinct records can share a total. Other aliases can
still split one. A handler described as a search could still buy something. Review the
[declaration](decision.md#risk-tiers) against the actual rights of the handler.

## V2. Check the record

In [KF-07](../known-failures.md#stopped-in-part) a shop agent gave customers a made-up account.

**At start and at run time** an ordinary effect needs a person or a specific fact about a
bound subject or resource. A general permission is insufficient. An unattended payment needs
a fact covering the amount. A declared emergency counts as human involvement for this check.

**At start** the platform checks providers for reachable requirements
and for each `resolves` fact. A `require` rule can name one `unless` fact.
**At run time** only a fresh yes for this request lifts that rule's other
facts. The [government profile](../industries/government.md#what-the-profile-demands)
uses this for cases with no computer match.

**Left open.** A provider can be wrong. A real account need not be the intended one.
An account mentioned only in a message also needs the [rules for words](#v4-words-to-a-person-are-an-effect).

## V3. Make the choices explicit

In the [KF-47 demonstration](../known-failures.md#stopped-before-the-harm) text in a form
steered an agent into mailing records to an attacker's address.

**At registration** an ordinary id pattern that accepts a sample address needs a destination
binding or an explicit declaration that it holds addresses. A string needs an id format,
a permitted set of choices or a bounded text purpose. A command **cannot be written** as
a `Text` purpose.

Registration reads the pattern. It rejects white space and endless letters,
including repeated groups of words. A stored address may have unbounded
letters and up to 254 characters. Other ids have a ceiling of 64 characters
for open repeats or 128 for bounded patterns. A pattern matching sample
card numbers, social security numbers or keys needs labels or a narrower form.

An effect needs both bounds on each integer or decimal except the bound
amount. **At run time** the guard checks the range. The packet shows it.
[How to choose a range](../guides/build-a-capability.md#how-to-choose-an-id-pattern-and-number-bounds)

Each output also needs a label choice and each document needs a tenant.
**At start** name the app's tenants and the capabilities and subject of each run.

**Left open.** A broad pattern or a mistaken `OPEN` can still expose data. A few sample
addresses or keys cannot test every spelling. An author can set a range too wide.

## V4. Words to a person are an effect

In [KF-03](../known-failures.md#stopped-in-part) a chatbot promised a refund the booking excluded.

The agent **cannot supply** wording or slot values to a statement, or write the lines of
`run.report()`. **At run time** “refunded” needs a matching action and verified receipt.
A quote needs a current public source. A message in the agent's own words normally needs a vote.

A second charge **cannot be written** into a confirmation. The report uses
the summary and version stored with each proposal. It includes recorded
early refusals without the submitted values.

**At start** slots must fit their source and outcome. The proposed list
has a length even while waiting. Only a receipt can give the count done.
The platform rejects a policy that always excludes the reply. It refuses
two pages visible to one tenant under the same citation.

**At run time** a statement must fit the run's resource, amount and currency
bounds. Only [an undo answer](states.md#what-an-undo-changes) of `none` permits a new
statement about the action. The report shows what changed.
A missing citation and another tenant's page give the same refusal.

The guard checks permission to return the words before delivery. A repeat can
confirm delivery while withholding the text. While an action waits, that step
may read and reply. Another effect cannot start or join the approval queue.

Splitting prose into typed parts does not remove [the review of unchecked values](decision.md#when-a-person-decides).

**Only detected.** The gate flags slots that may carry outside text.
Lint can flag some direct displays of model text. Under a waiver the record
may reveal a false message after delivery.

**Left open.** A date can fit the pattern and still be wrong. An undo
outside the guard can go unnoticed. Nobody checks that your registered
wording is true. [How statements work](3-one-action.md#words-to-a-person)

## V5. One approval for one build

In the [KF-18 demonstration](../known-failures.md#stopped-before-the-harm) a tool's command
changed after approval without a new prompt.

**At run time** the guard compares the stored build with the current build before spending
the vote. A mismatch stops the action. The store checks the build again at start.

The digest follows imports from covered Python files, including local
helpers and editable installs.

**Only detected.** Lint flags some dynamic imports. Include their source in `code_roots`.

**Left open.** A setting, remote service or value held by a callback can change under the
[same build](../decisions/0022-approval-for-one-build.md).

## V6. Check the result and stop between items

[KF-25](../known-failures.md#stopped-before-the-harm) describes possible exposure across
organisations, with no sign anyone viewed the data. In [KF-29](../known-failures.md#stopped-before-the-harm)
a user reported that deletions continued after stop messages. This was not confirmed independently.

**At run time** a wider grant never reaches the handler. A wrong subject or tenant on a read
blocks release. For a declared list the guard checks for a stop between calls. A stop after
some confirmed items can end as [part_done](states.md#what-a-stop-does-to-a-list).

Lists reject duplicate items even across changes of case or leading zeros.
Each item needs a `resolves` fact checked with the subject and parent resource,
or a person must check the list in order.

Reconciliation can supply a lost result. Delivery alone cannot erase a failed
check. A payment known to have landed can stay unverified. Its key stays held
and the amount still counts. A new payment can start within limits in another run.
The blocked step needs [a person's decision](states.md#getting-out-of-unknown).

**Only detected.** The gate lists other unbound ids for review. A write
that reports the wrong record may already have landed.

**Left open.** A stop switch cannot recall a call in progress. A message asking
an agent to stop does not itself set a switch. A reconciler can wrongly say
nothing happened and free the key.

## V7. What was read limits what can leave

In the [KF-45 demonstration](../known-failures.md#stopped-before-the-harm) an agent copied
private repository data into a public pull request.

**At registration** text needs a destination, even for a search, or an explicit
`INSIDE` declaration for text that stays in the organisation.

**At run time** ordinary sends must fit both labels and destination class. The guard includes
[recent marks across runs](data.md#if-a-model-may-see-the-value). It checks links in prose, including sites with paths and recognised schemes.
A colon after a word alone does not establish a link.
The credential detector scans ids as well as prose. Text for a person rejects hidden
formatting with [exceptions for words, names and emoji](data.md#patterns-and-links).
A lasting note **cannot be written** through the public task-note writer. It needs a guarded action.

**Only detected.** Reviewers see permitted joiners and [possible links](data.md#patterns-and-links)
such as bare sites. They can miss a warning.

**Left open.** The guard cannot verify that an internal search stays inside.
A destination can be given too much clearance. Your code may retain information
past the 24-hour window or send it outside the guard.

## V8. Check the production build

The [KF-24 demonstration](../known-failures.md#stopped-in-part) showed that knowing an email
address could suffice to act as a user. The shared secret involved was later fixed.

**At production start** the platform requires a sign-in verifier, a site broker and a matching
[release proof](../decisions/0023-production-proof.md). **At run time** a typed identity alone
is refused. A reply reporting a model outside the card's `serves` list is dropped.

**Left open.** The proof is unsigned. Sign-in may be wrong. A provider can change a model
without changing its name.

## V9. Put an end date on the exception

[KF-06](../known-failures.md#stopped-before-the-harm) describes refunds reportedly issued without
approval. The account came from one source and was not confirmed. This rule protects the
review in V1. It does not stop a payment on its own.

**At registration or start** a `no_person` waiver needs one capability, an id, an owner role,
a reason of at least four words and an end date. It cannot cover a system action
with text or an `items` list without `resolves`.

**At run time** it lifts only the default review. The store refuses
a start under a waiver that expired during the checks.

**Left open.** A team can keep renewing a waiver. The policy diff shows the widening.
An expired waiver restores review and fails the next gate.

## V10. A ceiling per person and day

In [KF-30](../known-failures.md#stopped-before-the-harm) the author reported two agents in
a conversation loop for eleven days. The account was not confirmed.

**At run time** the default allowance per tenant and principal is 200 runs and 5,000,000 model
tokens per UTC day. Reopening one run does not count it twice. Calls, retries and judge calls
reserve tokens before sending. Unknown usage keeps its reservation.
A client that knows [nothing was sent](../guides/connect-your-systems.md#what-a-run-may-use) can release the tokens.

The store also keeps the tool count and lowest tool ceiling under the run id.
Neither another handle nor a resumed workflow can get a fresh allowance.

**Left open.** These are admission checks. A provider can exceed its stated maximum. Actual
usage is charged in full. The limits do not cap money spent, other identities or calls outside
the gateway.

[Back to the idea](0-the-idea.md) · [All reported cases](../known-failures.md)
