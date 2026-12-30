# How a decision is made
<a name="level-4-how-a-decision-is-made"></a>

For builders and auditors. What can make policy deny, allow or require review?

A matching permission is essential. A missing fact can stop
a refund. Even a valid claim may need a supervisor's vote.

![Prohibitions, missing permission, scope, facts and signals can each stop a request. Even after an allow, an address warning can require a reviewer.](../charts/l4-decision.svg)

A permit clerk can ask for a refund on a withdrawn permit. The office
must confirm that the fee is due back. A visitor gets a refusal even
with that confirmation. A supervisor can approve the clerk's request. The [permit exercise](../guides/write-a-policy-pack.md)
runs locally.

## How the rules combine

The [policy engine](../../src/causeway/policy/engine.py) makes a
decision from values the guard supplies. The guard supplies the time, looks up record facts and asks the model
for scores, called signals. This lets a policy author try the
same rules with assumed answers without paying or reading a customer's
file.

**Check the proposal.** The guard first asks `precheck` whether the
request already fails. The engine checks prohibitions and compares the
[intent](contracts.md) with the capability and signed delegation.
The tenant, requester and purpose have to agree. The tool's domain,
a group of related operations, needs a
[pack of rules](../guides/write-a-policy-pack.md) that owns it.

**Match all rules.** An allow from the owning pack must match.
A `require` rule adds conditions and grants nothing. A matching
`deny` wins wherever it appears. The first matching denial supplies
the reason, so order can affect what a caller learns. An app's
`reason_code` cannot tell a tool to sign in again, resume or ask for
individual review. The guard gives those instructions itself. If an
app uses the same code, `Platform.why` still gives the exact reason
to an authorised reader.

When checking for a missing fact provider or a key on a read, the
builder considers all the matching denials together. For example,
if separate rules deny phone and web staff a field, a duty for those
two roles on that field cannot apply. Let web staff read the field
and the duty matters again, even if someone needs another role to
obtain permission.
[Matching tests](../../tests/test_policy_engine.py)

**Check scope.** The engine combines the delegation and capability
limits. A payment must state an amount. A cap also applies when a
statement cites an amount. A read with no amount can still pass.
A currency restriction applies to a stated amount. A destination
must be on the capability's list and fit the run. A booking without
a channel need not invent one.

**Collect duties.** A duty, called an obligation in code, is something
the guard must enforce. The engine combines duties from the risk tier, data labels, tool
and matching rules. The strongest sign-in requirement wins. Output field
lists intersect, so an allowed read can return no fields. The longest
known retention period wins. If the engine cannot compare required
periods it refuses.

The [guard](../../src/causeway/gateway/transaction_guard.py) then
fetches the facts and asks the engine to evaluate without model signals.
A refusal stops here. Otherwise it obtains any required signals and
evaluates again. It enforces immediate duties before asking a person
and reserves later ones for start, verification or recording. An
unhandled duty stops the action. [Tests for each duty](../../tests/test_guard_obligations.py)

The decision's [tier](../../src/causeway/contracts/policy.py) indicates
what determined the answer. L0 covers basic checks, L1 authority and
facts, L2 transaction bounds and signals, L3 human review. A bound
can fail at L2 before the guard fetches a fact for an L1 check.
A provisional decision can say `REVIEW` at L1 while scores are pending. Use the
[guard steps](../reference/guard-steps.md) for execution order.

## Risk tiers

A capability is a registered operation. It declares what it touches. The [risk scale](../../src/causeway/contracts/risk.py)
sets a minimum for each effect. A notice that ends a benefit touches
both `MESSAGE` and `RIGHT`. Apply the higher minimum and keep the
demands for both. A guardrail pack can add duties at a tier. Higher
tiers inherit them.

| Tier | Meaning | Consequence |
|---|---|---|
| R0 | Public information | Explicit choice for a read touching `NOTHING` |
| R1 | Internal read | Default for `NOTHING`, which must stand alone |
| R2 | Reversible change | Minimum for `RECORD`. Declare the action that can undo it. |
| R3 | Customer impact | Minimum for `MESSAGE`, `MONEY`, `RIGHT`, `CARE`, `SYSTEM` and irreversible writes |
| R4 | High consequence | At least two distinct people must agree. |
| R5 | Prohibited | No handler. An emergency cannot permit it. |

[Registration](../../src/causeway/registry/capability.py) requires
each executable write to have a verifier and either an undo or an
explicit declaration that the write is irreversible. Each executable write needs a key. A message must bind its destination.
Ordinary tools at R3 and R4 must name who can approve. The team still has to describe
the handler's effects accurately.

## When a person decides

Payments, changes to rights, care actions, system changes and irreversible
writes need a person by default. A tool that declares it writes facts used by policy
also needs a person. Without that declaration an agent might create
the evidence it needs for its next request.

A reversible `RECORD` can store prose without anyone reading it. If
staff act on that note, put `require_human_approval` in a matching
rule and name the reviewers.

- Free text in a message normally needs review. Even a flag can
  change the meaning. For an argument other than the subject or
  destination, `resolves` tells the guard which fact must confirm
  each reference. Without that check a separate resource id or
  extra argument triggers review by default.
- [Compiled statements](../guides/say-something-to-a-customer.md)
  and quotations skip the judge and the usual tier demand for a vote.
  An explicit statement approval, label or rule can still require one.

The domain owner can [waive the built-in vote](../guides/write-a-policy-pack.md#when-a-vote-may-be-waived)
for one capability with `no_person`. The exception ends at midnight UTC
after its last day. It cannot cancel another duty. If the
decision relied on the waiver and it expires before start, the store
refuses the start.

An [address warning](parties.md) can trigger independent review of a
payment or a send with labels. The store looks back
<!-- fact:address.hours -->72<!-- /fact --> hours for a matching address change or possible
restoration. This happens outside the policy
engine. Even a waiver and an allow decision can leave the action
[waiting for votes](approvals.md).

## What a record must establish

For an ordinary write without review or a declared emergency, bind a
subject or resource and require a specific fact. The platform checks possible routes at build time. The engine checks
the actual matching rules again before a model score or address warning
can add a reviewer. Missing support gives `ungrounded_effect`. General facts
cannot establish that this applicant requested this refund. For an unattended payment
the provider must list a specific fact in `covers_amount` and actually
compare the sum. [How the check works](../../src/causeway/policy/grounds.py)

A required [fact](../../src/causeway/contracts/facts.py) must answer the exact
question, say yes and be fresh. A `require` rule can accept an
[alternative fact](../guides/write-a-policy-pack.md#when-a-fact-can-replace-other-facts)
through `unless`. A fresh yes skips only that rule's other facts.
Missing or stale evidence leaves those demands in force. A provider
failure stops the call.

## Money over time

A single-payment ceiling cannot stop a series of smaller refunds.
[Declare totals](../guides/build-a-capability.md#which-payments-share-a-total)
for a window of at least 30 days covering every selectable currency.

| Bound value | What shares the total within a tenant |
|---|---|
| Resource, such as a permit | Payments in that currency on the resource across capabilities |
| Subject when no resource is bound | Payments in that currency for the subject under the capability, including former names |

The [comparison](contracts.md#which-spelling-counts) groups case variants
and leading zeros. If your office treats those as different permits,
the guard can group more payments than you intended. The handler
receives the validated spelling.

The store checks available room at start. An uncertain payment counts
in the window. A verified return matched to a counted payment reduces the [net total](../../src/causeway/contracts/store.py).
A pending return reserves its amount against another return and frees
no room for payments. Each refund names one payment in the same
currency, for the same subject and resource. It can draw only on
[that payment’s balance](states.md#what-an-undo-changes). Each refund
also counts toward its own limits. Returning money leaves call counts unchanged.

A separate [open payment check](../../src/causeway/stores/_rules.py)
can give `outcome_open` even after the window ends. It looks for
unresolved payment delivery in the same tenant and currency. Two known,
distinct subjects may still pay the same recipient. Otherwise it compares
resources when both exist, otherwise subject and amount. A new key or
another clerk cannot clear that doubt. Confirming delivery can lift
this block while [verification remains unresolved](states.md#getting-out-of-unknown).

## What a signal can do

For ordinary tools, effects need an injection score and a destination
needs a disclosure score. A missing required score or an invalid value
for a recognised signal can deny. Reaching either deny threshold stops
the call. A proposed tier that rounds above the registered tier or
concern from a [review board](verification.md) can add review. No signal supplies a missing allow. [How the judge answers](judgment.md)

Before starting, the guard gathers facts again and reuses the original
signals. A new prohibition or duty can stop even an approved action.

## Emergencies

A human can declare [BreakGlass](../../src/causeway/authority/issuer.py)
when opening a run. Give a reason and a review deadline within seven
days. The declaration counts as human involvement for the specific
fact requirement above. Only facts explicitly marked waivable can be
skipped. If another rule still demands the same fact, it remains due.
Roles, prohibitions and required approvals still apply.

A lost reply must not hide a skipped check. When the decision lists
waived facts, the guard opens a separate review **before** the start. If the action closes before start, the review drops out of the queue.
While the action waits, nobody can answer the review. Someone who voted on the action
cannot review it afterwards. Once the action starts, an overdue unanswered review blocks another
emergency for that requester id in that tenant.

A fresh emergency request can still reach a reviewer after [earlier refusals](states.md#after-a-person-says-no).
The packet shows them. A no in a review of past work does not count
as a refusal to start. [Review tests](../../tests/test_people.py)

[All pages](../index.md) · [Write a policy pack](../guides/write-a-policy-pack.md) · [Why a person by default](../decisions/0020-a-person-by-default.md) · [Evidence](evidence.md)
