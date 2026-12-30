# Back up and restore a store

For operators. How do I put a copy back without repeating later work?

![The backup tool gives the copy a global stop. Operators compare later work with outside records before explicitly enabling the restored store.](../charts/backup-restore.svg)

**Use only `causeway backup` to make a copy safe to start.** A plain
copy can start with work missing. No check can reliably recognise such
a copy. Keep one live store and stop the old workers before switching.

**Keep traffic away until the comparison is complete.** Suppose a loan went
out after the copy. The restored store has neither that key nor that use of
the limit. It can accept the same loan again. In the [restore test](../../tests/test_backup.py),
the `all` switch blocks a request for that later loan. After the operator
lifts the stop, a new run repeats the earlier loan, already in the copy.
It gets a [duplicate receipt](../../src/causeway/gateway/transaction_guard.py)
with the original action id and no output. It does not lend again.

This drill uses SQLite on one machine.
The team must choose how often to copy, where to keep copies and how much
work it can afford to reconstruct.

## Make a checked copy

Use a new private directory. Keep one Python session open for these blocks
and run the shell commands in the same directory. The bundled shop uses
invented records and disposable keys in memory. For a real restore, keep the
original tag key, the secret used to recognise repeats. Arrange access to signing and verification
keys separately from the copy.

```python run
import secrets

from causeway.authority.signer import HmacSigner
from causeway.evidence import anchor, verify_anchor
from causeway.sdk import Platform
from causeway.stores import SqliteStore
from causeway.templates.general.app import build

signer = HmacSigner({"drill": secrets.token_bytes(32)}, "drill",
                    tag_key=secrets.token_bytes(32))
spec = build()
with Platform.build(spec, store=SqliteStore("shop.db"), signer=signer) as shop:
    held = anchor(shop.store, signer)
```

```console run
$ causeway backup shop.db night.db --by records-job
copied shop.db to night.db: intact, 1 events
Everything is switched off in the copy, so nothing acts on it before a person has settled what happened since.
Close all waiting workers before activating the restored copy.
```

The command also works with live workers. A plain file copy can miss
commits in the write-ahead log. [SqliteStore.back_up](../../src/causeway/stores/sqlite.py)
uses SQLite's backup operation. It captures the source head (last event
position and hash) from the snapshot, adds the stop in the copy and checks
the chain there. Save the job result,
time and source position. The `--json` result also carries the source hash.

Use a unique destination in a directory controlled by the job. Never reuse
a name while another job can create it. On drives without hard links, a
stopped copy can leave an empty or incomplete file under the requested
name. Never open it as a live store. An empty file can start a fresh
store. Keep the interrupted files apart and run the job with a new name.

| What you find | What to do |
|---|---|
| A file ending in `.part` | It may still be in use or incomplete. Never restore it. Confirm the job stopped before cleanup. |
| A named copy with a broken chain report | The [command](../../src/causeway/cli/act.py) can keep the copy and return code 1. Isolate both files for investigation. |
| A successful copy | Protect it like the original. Keep it encrypted on another machine. Test that it opens with the matching software. |

Backup preserves the store format. [Older formats](../../tests/test_store_forms.py)
may allow evidence checks while refusing work and backup. Use the version that
made the file. [Changing formats](take-it-to-production.md#when-you-take-a-newer-version)
needs a separate plan.

## Restore to a clean name

Stop all workers. Preserve the original with its `-wal`, `-shm` and `-journal`
files and keep the anchors apart. Restore through the command to a new name.
It checks for old side files beside both the destination and its temporary
name. If it finds one, preserve it with its original store and choose a clean name.

```console run
$ causeway backup night.db restored.db --by duty-operator
copied night.db to restored.db: intact, 2 events
Everything is switched off in the copy, so nothing acts on it before a person has settled what happened since.
Close all waiting workers before activating the restored copy.
```

A waiting copy refuses a stray write-ahead log or shared memory file. A rollback
journal can belong to that copy after a crash. Opening the file later cannot
replace the command's initial journal check.

Before lifting the global stop, the store checks the copy again in the
same write. It compares holds, stops, ended platform runs, action keys,
approval packets and votes with the history and the records that remain.
A waiting copy also runs this check before disposal. If the check fails,
keep the damaged file for investigation and restore a complete copy.
A coordinated change to both records and evidence can escape the check.

## Account for the gap

The global stop blocks new guarded actions. It still permits changes
such as holds, platform startup and recovery. Restrict access to the
copy during the investigation.

1. Compare against the newest independently held [anchor](hand-evidence-to-an-auditor.md#1-take-an-anchor).
   Each copy adds its own switch event. Use the **first job's source head**
   to locate the split. A later anchor may expose a short chain or a different
   hash at the same position. Preserve that evidence. An older match cannot
   rule out later work.
2. Have each service owner compare original keys, target references, amounts,
   recipients and actions since the snapshot, including calls open at that
   time. Look up every open key at the service that handled it. A missing
   local entry cannot tell you that a payment failed. Check later votes, holds, cancellations and switches too.
3. Record differences outside the restored file. Block affected requests and
   callers whose limits may be understated. Restore missing holds. Resolve
   uncertainties with the owners of the outside records. There is no automatic
   merge of later actions. Keep the service stopped if safe limits and repeat
   checks cannot be established.

## Enable work explicitly

Close all waiting workers before activating the restored copy. Include idle
readers and workers in other processes. SQLite can miss an idle connection
until it reads again, so `alone()` cannot confirm that they have all closed.

In this drill the original closed immediately after anchoring. No outside
actions were submitted. The designated operator starts a single isolated process. Check the
stop and verify the earlier anchor. Keep a fresh anchor independently
before lifting the stop. In this exercise both signed records live only
in the Python session.

```python run
with Platform.build(spec, store=SqliteStore("restored.db"), signer=signer) as restored:
    assert restored.store.switched_off(["all"]) == "all"
    verify_anchor(restored.store, held, signer)
    fresh = anchor(restored.store, signer)
    restored.set_switch("all", off=False, by="duty-operator",
                        reason="Drill complete, no intervening work")
    print("global stop lifted", restored.store.switched_off(["all"]) is None)
```

```text output
global stop lifted True
```

A shared secret is suitable only for this local check. Use independent key
and anchor custody for an audit. Finish long reads before enabling. The store
cannot confirm exclusive access while marked as a waiting copy. After enabling,
keep traffic paused for [exclusive recovery](../how-it-works/crash-and-recovery.md#after-a-restart).
Resolve remaining starts and test a safe read before admitting work.

[All pages](../index.md) · [Apply retention to separate copies](disposal.md)
