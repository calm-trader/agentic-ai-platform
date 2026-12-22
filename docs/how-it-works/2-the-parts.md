# Level 2: the parts inside

**Level 2 of 4.** The box is open.
Up: [who talks to whom](1-who-talks-to-whom.md) · Down: [one action, step by step](3-one-action.md)

![The parts of Causeway in three groups: what you write for your application, what an industry profile brings, and what the framework does.](../charts/l2-parts.svg)

## You write an application

An application is one value, an `AppSpec`. It holds everything a reviewer needs to see.

| Part | What it is | Who should read it |
|---|---|---|
| `Capability` | One narrow action: its arguments, risk tier, limits, handler, and how to check that it worked | The system's owner |
| Domain policy pack | Who may ask for it, for which purpose, with which facts. A JSON file | The risk owner |
| `FactProvider` | An adapter that answers "is it true?" from one of your systems | The system's owner |
| `Workflow` | A fixed graph of steps, for work that takes more than one action | The process owner |
| `UseCase` | Title, owner, impact, and the date it must be reviewed | Everyone |

## A profile brings your industry

A `Profile` is a folder of JSON: the kinds of data your industry protects, the purposes it
knows, rules that no application may loosen, retention times, and a list of legal sources. There
are four: `general`, `healthcare`, `financial` and `government`. You can write your own. See
[write a policy pack](../guides/write-a-policy-pack.md#make-your-own-profile).

## The framework does the rest

| Part | Job | Code |
|---|---|---|
| Guard | The only way to an effect. Runs every step in order | [`transaction_guard.py`](../../src/causeway/gateway/transaction_guard.py) |
| Policy engine | Turns rules, facts and signals into one answer. Reads nothing and writes nothing | [`engine.py`](../../src/causeway/policy/engine.py) |
| Store | One place for actions, approvals, limits and evidence, so one change is one transaction | [`contracts/store.py`](../../src/causeway/contracts/store.py) |
| Signer | One key service for envelopes, votes and anchors | [`signer.py`](../../src/causeway/authority/signer.py) |
| Approvals | Opens items, takes signed votes, counts them | [`decisions.py`](../../src/causeway/human/decisions.py) |
| Model gateway | Every call to a model. Checks which data that model may see | [`model_gateway.py`](../../src/causeway/gateway/model_gateway.py) |
| Token vault | Swaps protected values for tokens and back | [`protect/`](../../src/causeway/protect) |
| Evidence | Events in a chain, exports, anchors, replay | [`evidence/`](../../src/causeway/evidence) |

`Platform.build` puts them together. It checks what it can at that moment: a rule that
needs a fact nobody can answer, a label the profile does not know, a laptop key in production. It
lists all the problems at once and does not start.

## Tools around it

`causeway lint` reads source code and finds ways around the guard. `causeway conformance` attacks
your application. `causeway gate` runs both and more, and gives one verdict for a release.
[The development cycle](../development-cycle.md) shows where each one fits.

Next: [one action, from proposal to receipt](3-one-action.md).
