# The idea
<a name="level-0-the-idea"></a>

For engineering leads evaluating an agent. Where does a suggestion become
an authorised request to act?

![An agent supplies a name and arguments. The guard derives a typed request and checks permission. Only after a recorded start does the handler get that request and a grant.](../charts/proposal-boundary.svg)

The **guard** is the code that decides whether the work can start.
A vote alone moves no money. A [**grant**](../../src/causeway/gateway/credentials.py)
is short-lived permission for this one action. After recording the start,
the guard passes the request and grant to the **handler**, your code
that asks the shop to issue the refund.

In the [sample shop](../../src/causeway/templates/general/test_app.py), the desk
refunds 25 dollars on an order worth 40. A second approved refund of 25
fails. Only the [shop](../../src/causeway/templates/general/facts.py) can check
the remaining balance and change it in one operation.

## One request, four kinds of input

![The agent proposes. Records, judge and reviewer supply different inputs when needed. The guard can refuse, wait or record a start. A start leaves the result open.](../charts/l0-idea.svg)

- **Proposal.** The [tool adapter](../../src/causeway/adapters/tools.py) takes a name
  and arguments. The application declares which argument is the amount.
  The [review packet](../../src/causeway/human/decisions.py) shows that amount. Treat any amount in the agent’s note as a claim.
- **Fact.** The guard asks a [provider](../../src/causeway/gateway/facts.py)
  about the record. Here it checks the return window. Without a required yes, the request cannot start.
- **Signal.** A [judge](judgment.md) can raise a concern. A favourable score
  cannot replace a missing fact. A plain read without a destination can skip the judge.
- **Approval.** A reviewer sees this request and its supporting facts together.
  The guard [checks again](approvals.md) after the wait. Even an approved
  payment can exceed the remaining limit by then.

The [start transaction](../../src/causeway/stores/_sql.py) checks the configured
spending limits, spends any required approval and records the start
together. The shop’s own balance check still has to follow.

## What can the agent tell the customer?

If the reply is lost, the payment might have landed. Keep the request key and
[look up the result](crash-and-recovery.md). Tie the [confirmation](../guides/say-something-to-a-customer.md) to that
refund and its successful outcome. Then [Causeway checks verification](../../src/causeway/sdk/speech.py)
before returning the words. It cannot tell if a fixed sentence makes a
false promise.
A [run report](reports.md) can also show a later undo.

## Where the promise ends

Causeway has never run in production. Someone must compare the declaration
with the handler. If a tool described as a search sends money, the guard
applies the wrong rules. Review
[what each check can stop](what-cannot-go-wrong.md) before giving the
application access to records.

[All pages](../index.md) · [Next, who talks to whom](1-who-talks-to-whom.md)
