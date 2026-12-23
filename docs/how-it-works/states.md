# Level 4: the states of an action

**Level 4 of 4.** One part of [one action](3-one-action.md), in full.
[Up: all pages](../index.md)

![An action starts as proposed. It can be denied, wait for a person, or start. After the start it ends as succeeded, unverified, unknown or not executed. Reconciling settles unverified and unknown.](../charts/l4-states.svg)

The chart shows every legal move. The store refuses any other. A test makes each move really
happen, and [the script that draws the chart](../tools/charts.py) fails if the chart and the code
disagree.

| State | What is true | Can it still change? |
|---|---|---|
| `proposed` | Written down, not decided | Yes |
| `waiting` | A person has to decide. Nothing has happened | Yes |
| `started` | The handler may be running | Yes |
| `succeeded` | It happened, and a check confirmed it if the action has one | No |
| `unverified` | The handler said yes. The check afterwards did not | Only by reconciling |
| `unknown` | It broke off part way. It may have happened | Only by reconciling |
| `denied` | A rule, a fact, a limit or a person said no. Or the process died before the start | No |
| `stale` | It was waiting. Then the world changed, no answer came in time, or the run ended | No |
| `not_executed` | It is certain that nothing happened | No |

## The key

Every side effect carries an idempotency key. It answers one question: is this the same request
again, or a new one?

- While an action holds its key, a repeat returns what happened to the first one. No second effect.
- The key is free again only after `denied`, `stale` or `not_executed`. Then it is certain that
  nothing landed, and trying again is safe.
- A proposal that nobody is working on lets go of its key after five minutes. If its process was only
  slow, that process finds the action closed and cannot start it.
- `unknown` holds its key. In 0.1 a timeout freed it, and the retry paid twice.
- A key belongs to one person and one capability, so nobody can block a colleague's payment by
  using the key first.

## How a handler reports failure

A handler has two ways to fail, and the difference matters more than any other line you write.

- `raise NotExecuted(...)` is a **promise that nothing happened**. The order did not exist. The
  bank said "insufficient funds".
- **Anything else** means "I do not know". A timeout, a broken connection, a bug. The guard
  records `unknown`.

If you are not sure, let the error through. A wrong `NotExecuted` is how something gets paid twice.

## Getting out of unknown

`platform.guard.reconcile(action_id)` asks your `reconciler`: did you see this key? It answers
`True`, `False` or `None`. `None` means it cannot tell yet, and the action stays unknown. Money in
an unknown action still counts against its limit, because it may have moved.

If the answer is `False`, the action becomes `not_executed` and the same step of a run may ask once
more. That is a new action. It gets every check again, and a new approval if a person is needed.

`causeway reconcile --app your_app.app:build --store FILE --key-file FILE` does this
for all of them. See [operate and handle an incident](../guides/operate-and-handle-incidents.md).
