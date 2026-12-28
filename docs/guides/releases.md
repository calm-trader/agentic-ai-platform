# Changing releases on a shared store

For operators. When can old and new workers act side by side?

![The incoming release can allow old rules until a cutoff. An old restart cannot extend it, but a committed call can finish later.](../charts/release-overlap.svg)

By default, a new set of rules blocks old workers from starting new
effects. An overlap gives both releases a limited time to start work.
An effect is an action that can change a record or send something.

For an urgent restriction, stop the affected work first. Let active calls
finish or account for them. Leave the incoming release's overlap at zero.
An old worker can still be alive after it loses permission to start effects.

This guide assumes the same application, environment and store format.
For a different format follow the [new file procedure](take-it-to-production.md#when-you-take-a-newer-version).
Rehearse the change on an isolated store.

## Check what changed

Keep the previous build available for investigation. Record each worker's
app version, policy label, build and capability versions. Compare them with
the [start events](../../src/causeway/sdk/platform.py) on the shared store.

| Decision | What the code compares |
|---|---|
| May this worker start an effect? | The rules digest in `release` combines the registry digest, policy artifact digest, profile id and version, and the daily settings. |
| Can it spend a waiting vote? | The [build digest](../../src/causeway/registry/code.py) combines declarations, source files, package versions and Python version. |
| Can it look up a lost result? | The [capability](../../src/causeway/registry/capability.py) needs a suitable reconciler for the recorded version. |

A digest summarises the inputs to a comparison. Equal rules can accompany
different builds. A change inside a handler can invalidate
a vote without cutting off an old worker. Review service endpoints and
configuration separately. A digest cannot show that both workers consult the
same outside record.

The [registry digest](../../src/causeway/registry/capability.py) counts
a callback by name. Change the capability version when the meaning of
the handler changes.

Give a changed policy pack a new version. Reusing a label for different
content can stop startup. Keep the same secret `tag_key` so repeats and
history still match. Check the [release gate](take-it-to-production.md)
before opening traffic.

## Choose the cutoff

When a worker starts normally, the store records `platform.started`.
[Release selection](../../src/causeway/stores/_rules.py) reads these events
in order for each app. The incoming rules take over if they differ from the current
rules and the store has never seen that combination of rules and app version. Starting
again with unchanged rules records the pair but leaves the cutoff in place.

Set `AppSpec.overlap` on the **incoming** release. The [allowed interval](../../src/causeway/sdk/app.py)
runs from zero to seven days. The deadline uses the store clock at startup.
Check the clocks used by both sets of workers. The guard supplies its clock
for the check inside the start transaction.

During overlap any older rules may authorise a new effect before the
deadline. This includes workers several releases behind. Inventory them all. Each can apply its own limits. Do not use this
window to test a stricter limit while relying on it to protect every start.

In the [rolling release test](../../tests/test_old_and_new_release.py) an old
worker restarts during the window. Both old workers can lend before the
deadline. At the deadline the new worker can still lend. For a new loan
on either old worker, the caller sees `not_permitted`. The
[protected reason](../../src/causeway/gateway/transaction_guard.py) is
`stale_code`. A previously committed start can still reach the outside system.

For a [list](../how-it-works/lists.md), the release check runs at the
parent start. Later items can still go out after the cutoff. Stop the
capability too if they must not proceed. Check for calls already in flight.

The [guard](../../src/causeway/gateway/transaction_guard.py) supplies the rules
digest for capabilities that can have an effect. An unchanged read can continue.
The name check below also applies to reads.

## Keep name history

Put every former id on its successor in `formerly`. Call the current id.
List removals without successors in `AppSpec.retired` and carry those ids
forward. Do not split a family of former names across active capabilities.

The durable store checks earlier capability lists for the same app. An
unexplained omission can stop startup. Earlier events without a list
cannot establish what disappeared. Preserve the mapping separately too.

Prior names connect repeat keys, limits, conflicts, denials, undo history
and stop switches. On a store serving this app alone, an old worker cannot
start under a renamed or retired id, even during overlap. On a shared
store the [name check](../../src/causeway/stores/_sql.py) first looks for
the id among active names across apps. Review shared names explicitly.

## Deal with outstanding votes

Read `waiting_under_other_build` on `platform.started` for the count
of requests waiting under other builds. It covers the tenants this app
serves. Inspect individual requests.
The [queue](../../src/causeway/human/decisions.py) flags a waiting item from
another build as stale. An identical build can still use a valid vote if
all other checks pass. Reviews after the fact remain due. For a changed
build follow the [approval procedure](../how-it-works/approvals.md).

## Recover one old action

If the new capability can answer for the old version, use
[ordinary reconciliation](../how-it-works/crash-and-recovery.md#after-a-new-version).
Otherwise have an authorised operator use `Platform.recover` with the old
app specification, action id, open store, signer and original environment.
Supply the original build settings and required dependencies. Keep this
operation out of the agent's tools. Close the store afterwards.

[Recovery](../../src/causeway/sdk/platform.py) checks the build, audience and
an earlier start for this app with the same tag key. The tag key is
the secret used to compare requests across workers. Recovery refuses a
cleared record. It reconciles one action without registering a release.
It can record an outcome or leave doubt. It does not
turn an abandoned start into `unknown`. Handle that [first](operate-and-handle-incidents.md#unknown-outcomes).

## Roll back deliberately

Restarting a known old pair cannot put its rules back in charge. After cutoff,
a successful old restart warns that its effects will be refused.

To restore earlier rules, use a fresh `AppSpec.version`. Preserve name history.
A return to the old registry can fail if the successor already has counted
actions. In that case keep the successor and prepare a release that can
account for those actions. Never erase rows to force a rollback.

[All pages](../index.md) · [Check outstanding work](operate-and-handle-incidents.md)
