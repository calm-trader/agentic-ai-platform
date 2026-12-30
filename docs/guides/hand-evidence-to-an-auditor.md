# Hand evidence to an auditor

For records officers and auditors. How can someone else verify an export?

![The auditor obtains a trusted key and an independently kept anchor. A shorter export can pass alone and fail against the anchor.](../charts/audit-export.svg)

Ask for the open event file and a separately held anchor. An anchor is a signed
record of the chain's end at a particular time. Get the public key through a
trusted route before accepting files.
A replacement key supplied with a replacement history could make both look genuine.

## Before: have something to anchor with

This drill uses the sample clinic and disposable keys.
Use a private, empty temporary folder with the development extras
installed. Include the checkout root on `PYTHONPATH` so Python can find the apps.
Save the following as `live.py`.

A factory is a function that constructs the application. The command
loads this factory to open the same store with the same keys.
[EcdsaSigner](../../src/causeway/authority/ecdsa.py) lets the auditor check a
signature with a public key. Keep the private key and the separate secret for
matching requests out of the audit bundle. In a deployment give their custody
to the team responsible for keys.

```python file live.py
"""The clinic, on a store and a key that stay the same between two commands."""

import secrets
from pathlib import Path

from apps.patient_access.app import build
from causeway.authority.ecdsa import EcdsaSigner
from causeway.sdk import Platform
from causeway.stores import SqliteStore

key, tag_key = Path("private.pem"), Path("tag.key")
if not key.exists():
    key.write_bytes(EcdsaSigner.generate()[0])
    tag_key.write_bytes(secrets.token_bytes(32))


def platform() -> Platform:
    return Platform.build(
        build(),
        store=SqliteStore("clinic.db"),
        signer=EcdsaSigner(
            active_key_id="2026-12", private_key=key.read_bytes(), tag_key=tag_key.read_bytes()
        ),
    )
```

Read an invented patient record. Use the same folder for every step.

```python run
from apps.patient_access.app import PHYSICIAN, WORKLOAD
from live import platform

service = platform()
run = service.begin(
    principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment", subject="PT-1001",
    capabilities=frozenset({"chart.read_summary"}),
)
run.act("chart.read_summary", {"patient_id": "PT-1001"})
service.close()
```

## 1. Take an anchor

The records officer signs the current end of the chain. Record which store,
environment and key this anchor belongs to. The signature covers the position,
event hash and time. It does not name your database.

```console run
$ causeway evidence anchor held --app live:platform --bundle
anchored the chain at event 14 in held
Keep it where nobody who can write the store can reach it. Events after it are not covered until the next anchor.
```

The new folder contains the anchor and public key. When upgrading
a signing job that used `--public-key`, give a new directory and use
`--bundle` as above. Verification still takes `--public-key`. Confirm the key through a trusted route.
Starting this factory adds a platform event. The anchor can therefore be later
than the clinic read. Send each anchor to a custodian outside the store
administrator's control. Choose a schedule based on how much recent history
could go missing before a check would expose it.

## 2. Export the record

For a database use `causeway evidence verify --store clinic.db`. A file
name without `--store` means an exported event file, as in
`causeway evidence verify chain.jsonl`. A wrong argument says nothing
about whether the database is intact.

The [export command](../../src/causeway/cli/check.py) checks the store, records
the name supplied with `--by` and keeps the reason in protected
detail. The command accepts that name as text. Your site must check
who actually ran it. The export includes that
request event. It cannot establish that the auditor received the file.

```console run
$ causeway evidence export chain.jsonl --store clinic.db --by records-office --reason "Audit 7"
wrote 15 events to chain.jsonl, ending in sha256:f682fb29304f1f5cdc6adba0db9baff76021fd89bb0e2c6ca3b814c13cfca8ea
check it anywhere with: causeway evidence verify chain.jsonl
Give an anchor and its public key along with it, by another route. Without them the file only shows that it agrees with itself.
```

On a drive without hard links, a stopped writer can leave an incomplete
anchor or export. Wait for the command to finish and verify the files
before using them. A retry needs a fresh name.

The file starts with a format, count and final hash. Each following line holds
an open event and its hash. Events from other runs can lie between the links
of this one. **The file covers the whole store, including other tenants.**
Review authority to share it first. Even open events can identify staff and
link activity across runs. Use opaque ids and restrict the file.

Protected arguments and reasons stay behind. For an authorised case review,
`forensic_package` takes a run id, a reader in the same tenant and a reason.
By default the package omits protected detail. With
`include_protected=True` it records individual protected reads.
Pass a Boolean. Text such as `"false"` stops the export.
It skips the reasons on earlier protected reads and exports. Packet
opening reasons can still appear. Check `chain_intact` and
`integrity_error` on the package. Look for `protected_unavailable`
on individual events. A [case package](../../src/causeway/evidence/replay.py)
can report a broken chain. It cannot replace the complete file in this check.

On a broken chain the package withholds protected details and marks
unreadable events. At least one readable event must establish the tenant.
If the last hash cannot be read, the package keeps the sequence number
and shows `null` for the hash. The store records the export with an
unknown predecessor. This leaves the break visible to verification.

## 3. The auditor checks it

On a separate machine the auditor needs Causeway with the crypto extra and
only the export, anchor and public key. Reproduce the check here with those
files. No running app or store is needed.

```console run
$ causeway evidence verify chain.jsonl --anchor held/anchor.json --public-key held/key.pem
intact: 15 events, ending in sha256:f682fb29304f1f5cdc6adba0db9baff76021fd89bb0e2c6ca3b814c13cfca8ea
it contains the history anchored at event 14
```

The hashes vary with each run. Read both positions. The [file verifier](../../src/causeway/evidence/export.py)
checks the exact line format, links and final count and hash. It then verifies
the signature and compares the hash at the signed position. A later end is fine.

### Try a shorter file

In the drill only, keep the beginning and adjust the header to match it.
Leave the original file and anchor alone.

```python run
import json
from pathlib import Path

from causeway.canonical import canonical_json

header, *events = Path("chain.jsonl").read_text().splitlines()
kept = events[:3]
first = json.loads(header) | {"events": 3, "head": json.loads(kept[-1])["event_hash"]}
Path("cut.jsonl").write_text("\n".join([canonical_json(first), *kept]) + "\n")
```

```console run
$ causeway evidence verify cut.jsonl
intact: 3 events, ending in sha256:ef07b23fa22541dd05745ec30eabaf119d085df20ee6556e312f84bf86299e9f
No anchor was given. This shows the events agree with each other, not that none were cut off or that the whole chain was not rebuilt.
$ causeway evidence verify cut.jsonl --anchor held/anchor.json --public-key held/key.pem
BROKEN cut.jsonl: the chain ends before event 14, which an anchor proves existed
```

The file alone passes. The anchor proves this file lacks history. Preserve
both results and ask the custodian for the original export. If the signature
fails, check key identity and custody before drawing conclusions about the data.

## Say this to the auditor, before they ask

Report the last position independently confirmed. Events beyond it could be
removed. A compromised signing key undermines the comparison. The chain cannot
establish that a provider answered correctly, that an unrecorded action never
happened or that working rows stayed unchanged. Check the outside record too.

[All pages](../index.md) · [Reconstruct a run](../how-it-works/evidence.md) ·
[Independent CLI tests](../../tests/test_cli_commands.py)
