# Hand evidence to an auditor

| Give the auditor | What it establishes |
|---|---|
| Export of open events | Whether the events fit together |
| Anchor held outside the store | How far the chain had reached |
| Public key sent by a trusted route | Whose key signed the anchor |

**For:** whoever has to give out the record, and the auditor who has to check it.
[Up: all pages](../index.md) · Why it works, and where it stops:
[evidence](../how-it-works/evidence.md)

An auditor can check your record on their own machine, without your platform and without your database. They
need three files: the record, an anchor, and a public key.

## Before: have something to anchor with

Work in a private temporary folder with the development extras installed.
Before changing folders, add the repository root to `PYTHONPATH` so Python
can find the example apps. Use disposable keys for this exercise. Keep
real keys in a key service.

You need an `EcdsaSigner`, so that the public key can check a signature and cannot make one. This file
returns the running platform. The command line loads it.

```python file live.py
"""The clinic, on a store and a key that stay the same between two commands."""

import secrets
from datetime import UTC, datetime
from pathlib import Path

from apps.patient_access.app import build
from causeway.authority.ecdsa import EcdsaSigner
from causeway.sdk import Platform
from causeway.stores import SqliteStore

key, tag_key = Path("private.pem"), Path("tag.key")  # in real life: in your key service
if not key.exists():
    key.write_bytes(EcdsaSigner.generate()[0])
    tag_key.write_bytes(secrets.token_bytes(32))  # secret too: it hides who a record is about


def platform() -> Platform:
    return Platform.build(
        build(),
        store=SqliteStore("clinic.db"),
        signer=EcdsaSigner(
            active_key_id="2026-12", private_key=key.read_bytes(), tag_key=tag_key.read_bytes()
        ),
    )
```

Something has to happen first:

```python run
from apps.patient_access.app import PHYSICIAN, WORKLOAD
from live import platform

run = platform().begin(
    principal=PHYSICIAN, workload=WORKLOAD, purpose="treatment", subject="PT-1001",
    capabilities=frozenset({"chart.read_summary"}),
)
run.act("chart.read_summary", {"patient_id": "PT-1001"})
```

## 1. Take an anchor

This signs where the chain ends now. Do it on a schedule, and send each anchor to a place that the
administrator of the store cannot write.

```console run
$ causeway evidence anchor anchor.json --app live:platform --public-key public.pem
anchored the chain at event 7 in anchor.json
Keep it where nobody who can write the store can reach it. Events after it are not covered until the next anchor.
```

Give the public key to the auditor once, by a way they trust. A key that comes in the same envelope as the
record proves little.

## 2. Export the record

```console run
$ causeway evidence export chain.jsonl --store clinic.db --by records-office --reason "Audit 7"
wrote 8 events to chain.jsonl, ending in sha256:a174203c04fca5f7be6e93c42727d2a0ca9916340ea3aaf9be752be7fb61dd91
check it anywhere with: causeway evidence verify chain.jsonl
Give an anchor and its public key along with it, by another route. Without them the file only shows that it agrees with itself.
```

The file holds the whole chain and only the open part of each event: codes, times, and ids, also those of
staff. No patient names, no arguments, no exact reasons. It is always the whole chain, because a part of a
chain cannot be checked. Taking the copy is an event itself, with who and why.

If the auditor needs the protected part of a case, make a package for that one run with
`forensic_package(store, run_id, reader=..., reason=..., include_protected=True)`. Each protected item it
reads is recorded.

## 3. The auditor checks it

On another machine, with only Causeway installed and the three files:

```console run
$ causeway evidence verify chain.jsonl --anchor anchor.json --public-key public.pem
intact: 8 events, ending in sha256:a174203c04fca5f7be6e93c42727d2a0ca9916340ea3aaf9be752be7fb61dd91
it contains the history anchored at event 7
```

Now somebody removes the end of the file and repairs its first line, so that the chain looks whole.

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
$ causeway evidence verify cut.jsonl --anchor anchor.json --public-key public.pem
BROKEN cut.jsonl: the chain ends before event 7, which an anchor proves existed
```

Without the anchor nobody would notice.

## Say this to the auditor, before they ask

- **Events after the last anchor are not covered.** They could be cut off and leave no trace. How often you
  take an anchor is how much can be lost.
- **Whoever holds the private key can forge an anchor.** Tell them where the key is kept and who can use it.
- **The record is what the platform saw.** If a system gave a wrong answer, the wrong answer is in the
  record. If code went around the guard, there is nothing.
- **It is not a storage format that a regulator approved.** If a rule demands one, export to it.
