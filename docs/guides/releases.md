# Changing releases on a shared store

Several workers can serve one app version with the same rules. When the
store accepts a different version or different rules, the old workers
can only record and settle work they already started.

![The store switches versions in one write. An old restart cannot open a run, but a call already started can finish.](../charts/release-overlap.svg)

Stop new requests and let active calls finish. Check the approval queue.
Finish waiting work before switching if you can. Otherwise plan for
fresh decisions. Remove `AppSpec.overlap`. Any nonzero interval stops setup.

This guide assumes the same application, environment and store format.
For a different format follow the [new file procedure](take-it-to-production.md#when-you-take-a-newer-version).
Rehearse the change on an isolated store.

## Check what changed

Keep the previous build available for investigation. Record each worker's
app version, policy label, build and capability versions. Compare them with
the [start events](../../src/causeway/sdk/platform.py) on the shared store.

| Decision | What the code compares |
|---|---|
| May this worker start an effect? | The rules digest in `release` combines the app version, purposes, registry digest, policy artifact digest, profile id and version, storage times, tenant scope, model choices, catalogue, retired names and daily settings. |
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

Changing rules while keeping the same app version can still start a
new release. Compare the recorded rules digest before sending traffic.
The store checks policy packs separately. Give a changed pack a new
version or the store can refuse it. Keep the same secret `tag_key` so repeats and
history still match. Check the [release gate](take-it-to-production.md)
before opening traffic.

## Rotate signing keys

For a new store, give the signer a separate, stable `tag_key`. Back it up
with the other secrets. Change the signing key and keep the earlier
verification keys. Losing the tag key breaks the link to earlier requests.

If you started `HmacSigner` with one key and omitted `tag_key`, it derives
that secret from the first signing key. On **each restart**, construct the
signer with that original key alone, add the later keys with `add_key`,
then select the active key with `rotate_to`. Keep the original secret.
Starting with the new key alone changes the tags. Passing several keys
at construction requires the original tag secret. See the
[rotation test](../../tests/test_signer.py).

## Switch versions

1. Choose a fresh `AppSpec.version`. Keep the same app name and store.
2. Start one worker of the new version. The store records `platform.started`
   and the storage schedule together. A record keeps its original minimum.
   If apps share a class, disposal observes the longest applicable period.
3. Check the start event and the [waiting actions](#deal-with-outstanding-votes).
   If startup was interrupted, start the same version again. The store keeps
   the previous release until the switch commits.
4. Start the other workers of this version and reopen traffic.

The [store](../../src/causeway/stores/_sql.py) checks the release when
it admits each run, action, read,
workflow step and model call. An old run cannot start another one.
A call whose start already committed can still reach the outside system.

The [process tests](../../tests/test_release_switch.py) switch both before
and after a loan starts. The earlier worker can record the result of a
started loan. A displaced worker gets `stale_code` as the protected
reason for a refused start.

## Keep name history

Put every former id on its successor in `formerly`. Call the current id.
For example, after renaming "lend" to "lend.out" and then to "loan", a
return to `lend` should declare `formerly=("lend.out", "loan")`.
A loan made under the middle name still counts. A return to an earlier
name can omit an unused successor. A stop under that id counts as use.
A stop set later from an older console still stops the whole family.
Lift each stop under the name used
to set it. The current console accepts names declared in `formerly`.
If a used name is missing, add it to `formerly` on the active successor.

List removals without successors in `AppSpec.retired` and carry them
forward. If a family is active, keep its names together on one capability.
Retiring some of its names can hide earlier limits, refusals, switches
and repeat keys. The store checks the old links even after a rollback.

## Deal with outstanding votes

Read `waiting_under_other_build` on the start event. This count covers the
tenants the app serves and may include other apps. For this app, the startup
log names each incompatible waiting action, capability, old version and
run. Check the [queue](../how-it-works/approvals.md) before acting.

- On a matching release and build, the asking run can still resume with
  a valid approval and live authority.
- For a waiting request still needed and offered, use the current form
  with the original key. If the form still fits, repeat with that key
  when the old question closes. If a required field changed, follow a
  new-key instruction only when Causeway confirms the old question
  closed without a start. This includes a question that ran out of time.
  Choose one replacement key, record it before submitting and keep it
  for repeats. A repeated instruction refers to the same replacement.
  If the outcome is unclear, ask the operator to check the original
  action. A workflow keeps its named part.
- For obsolete work, stop the caller, check for unresolved actions and
  [end the old run](operate-and-handle-incidents.md#end-an-abandoned-run).
  This closes all its waits, including those before the first checkpoint.
- Reviews after the fact remain due. Investigate a started action before
  requesting another one.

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

Restarting a displaced version leaves the current workers in charge.
The old worker warns that it can only help settle earlier work. Changing
the old version's rules cannot bring that version back.

To restore earlier rules, give them a fresh `AppSpec.version`. Preserve
all used names and repeat the switch procedure. Never erase records
to force a rollback.

[All pages](../index.md) · [Check outstanding work](operate-and-handle-incidents.md)
