# Level 4: how a decision is made

![Envelope, rules, arguments, facts and signals are checked in this order. Each check can end in no. What is left is allowed, or goes to a person.](../charts/l4-decision.svg)

**An allow rule is necessary. It may still leave work to do.** Suppose a clerk can refund an order
and a second rule needs proof that the order was paid. The guard needs both rules. A matching
deny ends the request, regardless of order.

## How the rules combine

A domain pack can allow work in a domain it owns. A `require` rule adds conditions and grants
nothing. All matching requirements apply, including those from the profile, labels and risk tier.
A delegation's `max_amount` caps each amount, including one cited by a statement.
A payment must supply its amount. A read, booking or message without an amount can still proceed.
Bounds on currencies and destinations work the same way. They check what is paid or sent.

A rule can use `touches` to restrict or add requirements. For instance, the government profile
can require due process for a decision about a right without applying the same rule to every
request for evidence.

A `require` rule can name one `unless` fact. A fresh yes for this request
lifts only that rule's other facts. Without it the usual checks apply.
A provider error stops the call. [How to supply both paths](../guides/write-a-policy-pack.md#when-a-fact-can-replace-other-facts)

The decision record uses L0 for basic checks such as prohibitions, L1 for authority and facts,
L2 for transaction checks and signals, and L3 for human review. These describe the decision.
The [guard](3-one-action.md) checks bounds before fetching facts and facts before asking a model.

## Risk tiers

A capability declares what it touches. When several kinds apply, take the highest minimum
and keep every requirement. A notice that ends a benefit touches both `MESSAGE` and `RIGHT`.

| Tier | Meaning | What follows |
|---|---|---|
| R0 | Public information | Explicit choice for a read touching `NOTHING` |
| R1 | Internal read | Default for `NOTHING`, which must stand alone |
| R2 | Reversible change | Minimum for `RECORD`. Declare a separate action to undo it |
| R3 | Customer impact or an irreversible effect | Minimum for `MESSAGE`, `MONEY`, `RIGHT`, `CARE` and `SYSTEM`. Ordinary tools must name who can approve |
| R4 | High consequence | Two people must agree |
| R5 | Prohibited | No handler. A prohibited lookup can declare `NOTHING`. Even an emergency cannot allow it |

Every executable write needs a key and a verifier. Declare an undo or say it is irreversible.
Declaring it irreversible raises the minimum to R3. A message must bind its destination.

## When a person decides

By default a person must approve each payment, change to a right, care action and system change,
even with an undo. Irreversible actions and writes to facts used by policy also need approval.

Prose alone in a reversible `RECORD` can go unread. If staff will act on a note,
add `require_human_approval` to a matching rule so someone checks it before it is saved.

An app message with prose asks for review. A typed part needs a
`resolves` fact or a vote by default unless it binds the subject or
destination. A separate resource id needs that check too. Even a yes
or no flag can change a message.

Without a `resolves` fact on `items`, a person must check the
ordered list. This review cannot be waived.

By default, a person named in the action cannot vote or settle it.
The guard checks the subject, the resource and each whole argument or list item
that can hold an id. It skips arguments marked `names_party=False`.
A fixed destination also counts for a vote. The proposal keeps these
choices across releases. Capitals and width make no difference to who a person is. If an argument names who should decide, such as the manager on an expense claim, list it in
`decider_arguments` of the `ApprovalRequirement`. If staff and customers can have the same
id by accident, set `named_may_decide=True`. One person can decide 60 requests
an hour. Change that with `max_per_hour`. The packet lists in `read_before` the pages
that led to the request, so a reviewer can see where an idea came from.

A compiled statement or quotation skips the usual person requirement for the effect and tier.
It also skips the judge. An explicit statement approval, rule or label can still require review.
Sign-in and workload requirements remain. An [address write or possible restoration](../guides/build-a-capability.md#which-values-need-protection)
requires an independent reviewer for payments and labelled messages for 72 hours.
This includes statements with labelled slots. The change counts its
subject, resource and arguments marked `names_party=True`. Even a harmless undo still warns.
A waiver cannot lift that check.

The owning domain pack can waive the default for one capability with `no_person`. It must record
an id, an owner role, a reason of at least four words and an end date at most 366 days away. A system action with text
cannot take this waiver. Separate requirements, including two votes at R4, still apply.

The waiver lasts through its end date in UTC. The start transaction checks its expiry. After
expiry the default returns. The platform can start with an expired waiver, but the next release
gate fails. Extending a waiver counts as widening policy.

## What a record must establish

Outside a declared emergency, an ordinary effect without a person must bind a subject or resource
and require a specific fact. The build checks possible paths through the rules. The engine checks
the actual combination again. A missing ground gives `ungrounded_effect`.

General facts named by a profile or provider cannot do this job. For money, the provider must
list the specific fact in `covers_amount`. The fact request includes amount and currency.
A yes for 25 does not answer for 2,500. The provider must actually check the amount.

A real account can still be the wrong account. An existence check alone does not show that
anyone requested the action.

## Money over time

Bind the amount and specify a total over at least 30 days. When a resource is bound, the total
uses that resource and currency across capabilities in the tenant. Two refund tools on one order
therefore draw on the same history. Without a resource use a subject total, per capability.
Cover every selectable currency. A statement inherits the cited resource,
amount and currency for checks. It adds nothing to payment totals.

Subject and resource totals use the same comparison as address warnings.
They ignore Unicode case and leading zeros in each run of digits.
ORD-7 and ord-007 share a total even if the shop treats them as different
orders. Conflicts and list duplicates use the same comparison. The handler
still receives the spelling supplied.

The store checks the limit as it records the start. An uncertain payment
counts until it is shown not to have happened or falls outside the window.

The total is net. A verified return of 15 against a payment of 40
leaves 25 in the total. A return cannot exceed the amount still out.
A pending return reserves that amount against another return. It frees
no room for payments. Neither does an unclear return or one with no amount.
If each capability names the other as its undo, the first payment on the
record sets the direction. A count limit still counts every call in its scope.

The same rule works for a [quantity](../guides/build-a-capability.md#which-payments-share-a-total).
The store keeps the units it counted even after it disposes of the arguments.

A separate check can refuse a payment with `outcome_open` even after the
window ends. It looks for a payment still in progress, unknown or unverified
in the same tenant and currency on the same resource. If either payment
lacks a resource, it compares subject and amount instead. Changing the key
or requester cannot clear the doubt.

Once a lookup or a person confirms delivery, this block lifts.
A failed check can still [block the step](states.md#getting-out-of-unknown). The amount still counts inside the window.
The packet warns reviewers about unresolved outcomes for this subject.

## What a signal can do

The guard asks the judge about the proposed arguments. A warning can trigger review or denial.
A required signal that never arrives can stop an effect. Neither a favourable answer nor advice
from a board can grant permission. The profile sets the thresholds.

## Emergencies

A declared emergency counts as human involvement for the check above. Only a fact explicitly
named for emergency use may be skipped. Roles and prohibitions remain. An emergency does not
supply a required approval.

An emergency can reach a reviewer even after [three refusals](states.md#after-a-person-says-no).
The packet still shows those refusals. A no in a review after the fact judges an action
that already ran and does not count toward the three.

Declare it with `BreakGlass` when opening the run. The guard opens a separate review before
the effect. A packet for approval names the emergency and any skipped facts. Whoever approves
cannot also review it.

The capability's approval names the reviewers. Without one the fallback queue is `platform-review`
and the role is `platform-approver`. The platform checks that a reachable review has a role to
answer it.

The review must be due within seven days. A late answer is recorded as late. While an overdue
review remains open, the same person cannot declare another emergency. If the action never
starts, its review closes with it.

[One action](3-one-action.md) · [Why a person by default](../decisions/0020-a-person-by-default.md) ·
[Evidence](evidence.md)
