# Level 4: how a decision is made

**Level 4 of 4.** One part of [one action](3-one-action.md), in full.
[Up: all pages](../index.md)

![Envelope, rules, arguments, facts and signals are checked in this order. Each check can end in no. What is left is allowed, or goes to a person.](../charts/l4-decision.svg)

## The rules about rules

- **No match means no.**
- **A deny wins**, however many rules allow it and in whatever order they are written. There are no priorities.
- **All matching rules count.** If two rules match, their conditions add up. A rule can `allow`,
  `deny` or `require`. A `require` rule grants nothing. It adds a condition to whoever is allowed.
- **A bound on a value nobody stated is a no.** If a rule limits the amount and the action has no
  amount, the answer is no.

## Four tiers

The tier in the record says how far the decision had to go.

| Tier | What it looks at | What can go wrong here |
|---|---|---|
| L0 | The signed envelope, prohibitions | Wrong person, purpose, tenant or time. A tier R5 action |
| L1 | Rules, roles, sign-in strength, facts | No rule. A role is missing. A fact is missing, old or says no |
| L2 | Amount, recipient, record, signals | Out of bounds. Signs of an injection or a leak |
| L3 | A person | High risk, or doubt |

The order on the chart is the order in the code, and it is not simply L0 to L3. Bounds are checked
before facts, because they cost nothing. Facts come before signals, so no data goes to a model
when the answer is no already.

## Risk tiers

Each capability declares one. A profile says what each tier demands, and a tier always includes
the demands of the tiers below it.

| Tier | Meaning | What the framework insists on, whatever the profile says |
|---|---|---|
| R0 | Public information | A registered capability and a rule |
| R1 | Reads internal or protected data | The same |
| R2 | Changes something that can be undone | A key, a check that it landed, a way to undo it or an open statement that there is none |
| R3 | Touches a customer, money or a right | A named approver role must be declared. If it cannot be undone, a person decides |
| R4 | Large or hard to reverse | Two people |
| R5 | Never by an agent | Always refused. No role, approval or emergency opens it |

Profiles add to this. The federal profile, for example, wants a fresh sign-in from R3. The
healthcare profile wants a person for every R3 action.

Register the actions an agent must never take, as R5. They need no handler, and registering one
with a handler is refused. Then the attempt is on record, and nobody can later
register the same name with a lower tier by accident.
[An example](../guides/a-threshold-an-undo-and-a-never.md#the-never).

## What a signal can do

The guard asks the judge model itself, on the arguments that will run. A caller cannot pass a
signal in, and can only add *advice* from a review board, which can raise concern and nothing else.

A missing signal is a no for anything with a side effect, so a judge that is down stops those actions.

The thresholds are in the profile's `guardrails.json`, because moving one is a risk decision. A
domain pack cannot change them.

## Emergencies

Some facts can be skipped in a declared emergency: a clinician needs a record, and the consent
form is not there. A rule must name each fact that can be skipped, `platform.begin` must be
called with `emergency=BreakGlass(...)`, and a review by another person opens before the effect.
Roles and prohibitions are never skipped.

The review goes to the people in the `approval` of the capability, also when the capability is a read that
never waits for one. Without an `approval` it goes to the queue `platform-review` and the role
`platform-approver`. The platform does not start when an emergency can reach a capability and nobody could do
the review: it has no `approval` and `AppSpec.roles` does not list `platform-approver`, or none of the roles
it names is in your `AppSpec.roles`.

If the action also needs an approval, the packet gives the declared reason and names each fact that was
skipped. Whoever voted on the action cannot do the review.

The review has to be due within seven days. The action has already run, so a review that comes late is
still taken, and its event says `late`. From its date until somebody answers it, the same person cannot
declare another emergency. The refusal names the review, so that it can be answered at once. A colleague can
still declare one. If the action was refused in the last moment and never started, its review closes with it.

## Why was this allowed in March?

The engine reads no clock, file or network. The same action, facts, signals, rules and time give
the same answer. The record holds the pack version, the matched rules, the facts with their record
numbers, and the signals. So you can put the question again, and see.
