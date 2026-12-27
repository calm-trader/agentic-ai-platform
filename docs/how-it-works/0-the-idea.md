# Level 0: the idea

![Four inputs go into the guard: a proposal from the agent, a signal from a second model, a fact from your records, and an approval from a person. The guard allows, waits or refuses.](../charts/l0-idea.svg)

An agent can ask for a refund. It cannot supply the decision that lets the refund go through.
Causeway puts a piece of ordinary Python code, the **guard**, between the request and the system
that moves the money.

## One request, four kinds of input

| Input | Where it comes from | What it can establish |
|---|---|---|
| Proposal | The agent | Which order, how much and in which currency |
| Fact | Your records | Whether this order exists and what can still be refunded |
| Signal | A judge model | A warning that can stop the request or send it for review |
| Approval | Another person | Agreement to this action under this build, once |

The application declares what each tool touches. A refund touches money. That sets a minimum
risk tier, requires a total over time and normally puts a person between the request and the payment.
Calling the tool “update order” changes none of those rules.

A policy must allow the request. The guard gets the facts itself. If the required answer is missing,
a confident model cannot fill the gap. A written [exception to review](decision.md#when-a-person-decides)
still needs a fact that covers the amount for an unattended payment.

## What can the agent tell the customer?

“Your refund is waiting for approval” and “Your refund went through” describe different records.
The application can register both statements. The agent chooses one and cites an action. The guard
checks the outcome and fills in the amount. A completed payment needs a verified receipt.

If the payment system lost the reply, the honest answer is **unknown**. The guard holds the key
so a repeat cannot pay again. A reconciler asks the system what happened. If a list stopped
part way, the receipt says how far it got.

## Where the promise ends

The guard knows what the application declares. It cannot tell that a tool described as a read
actually sends money. Python code can call a payment system or display a model's words directly.
[The ten rules](what-cannot-go-wrong.md) separate what the guard refuses from what a review might find.

[All pages](../index.md) · [Next, who talks to whom](1-who-talks-to-whom.md)
