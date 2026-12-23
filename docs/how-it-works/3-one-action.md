# Level 3: one action, from proposal to receipt

**Level 3 of 4.** Every step the guard takes, in order.
Up: [the parts inside](2-the-parts.md) · Down: [states](states.md), [decision](decision.md),
[data](data.md), [evidence](evidence.md), [crash and recovery](crash-and-recovery.md),
[delegation](delegation.md)

![One action goes down through the entry steps, may wait for a person, and then goes through the commit steps to a receipt. Each step can stop it.](../charts/l3-one-action.svg)

The names on the chart are the names in the code. There are
<!-- fact:steps.entry.count -->18<!-- /fact --> steps on the way in and
<!-- fact:steps.commit.count -->11<!-- /fact --> around the effect. [Each step in one
line](../reference/guard-steps.md).

## Five things to notice

**The values are read from what will run.** The amount, the recipient and the person concerned are taken out
of the arguments by the guard, after the arguments have been cleaned up. Nobody can pass them on the side.
In 0.1 they could, and a limit checked one number while the payment used another.

**The cheap and certain checks come first.** Prohibited actions stop before any system is asked. If the
rules and facts already say no, no data goes to a model.

**A person is asked last.** Nobody has to look at a request that a rule would refuse anyway. And the person
is given values, not tokens.

**Everything is checked again after the wait.** An approval may take an hour. In that hour consent can be
withdrawn, a rule can change, a new version can be deployed, someone can pull the switch. So the guard looks
again. If anything got stricter, the action ends.

| Looked at again after the wait | |
|---|---|
| Switches, for this action, its domain and the tenant | At the start and once more just before the effect |
| The envelope | Is the signature good, and was it live when the action was proposed? |
| The capability | Is it still the same version? |
| The votes | Are there enough that have not run out, from the right roles, and is no approver in conflict? |
| The packet | Would it read the same today? |
| The facts | Fetched again from your systems |
| The rules | Decided again, on the rules of now |
| The limits | Taken in the transaction that starts the action |

**One thing is not asked again: the judge.** The guard uses the answers that the model gave when the action
was proposed. The arguments have not changed since, so the question would be the same. A better judge that
you connect in the meantime does not look at actions that already wait.

**The start is written before the effect.** One transaction checks the limits, spends the approval and
writes "started". Only then does the handler run. That order is why a crash [leaves a
trace](crash-and-recovery.md).

## What the agent is told

A refusal reaches the agent as one short code.

| Code | Meaning |
|---|---|
| `not_permitted` | No. Do not try another way |
| `invalid_request` | The arguments do not fit. Fix them and ask again |
| `needs_approval` | A person has to decide. Nothing has happened yet |
| `limit_reached` | Too much or too often in this period |
| `unavailable` | A system could not answer. Later may work |
| `duplicate` | This was already asked under this key |
| `outcome_unknown` | It may have happened. A person has to find out |

A longer answer could leak: "denied: information barrier" tells the asker that there is a deal. The exact
reason is in the protected part of the record. `platform.why(action_id, reader=..., reason=...)` gets it,
and that look is itself recorded. See [decision 0014](../decisions/0014-exact-reasons-stay-private.md).

## Does each step matter?

[A test](../../tests/test_guard_steps.py) takes each step out of the guard, one at a time, and shows what
then goes wrong.

## What the key does

The key stops a repeat by the same person's agent. The guard ties it to the tenant, the person and the
capability. If two colleagues use the same key, they ask for two actions. For "once per invoice, whoever
asks", use [a limit of one per record, or a
fact](../guides/a-threshold-an-undo-and-a-never.md#once-per-invoice-whoever-asks).
