# 0018 One machine, for now

**Status:** Accepted for 0.2
**Date:** 2026-12-23 · [All decisions](README.md)

## The problem

The store that ships is SQLite. Several processes on one machine can share it. What happens with two machines?

## The decision

0.2 supports one machine, and says so. The parts are cut so that a store on a database server can replace
SQLite without a change to the guard. Nobody has written or tested that store.

## What breaks beyond one machine

| Part | With two machines | What you would need |
|---|---|---|
| The SQLite file | It relies on file locks. On a network drive these are not dependable, and two servers could spend one approval twice | A `Store` on a database with real transactions. [`test_store_contract.py`](../../tests/test_store_contract.py) is its test |
| Two separate files | Each machine has its own keys, limits and chain. A daily limit of 50,000 becomes 100,000 | The same, or a fixed split: one tenant always goes to one machine |
| The chain of events | Each event needs the hash of the one before, so all writes wait for each other | One chain for each tenant, or accept the queue. Not designed yet |
| Tokens | They live in the memory of the process. Another machine cannot read them | Keep a run on one machine, or start a new run |
| Memory and budgets | They live in the process too | Your own memory store. A budget starts again when a run is rejoined |
| `recover()` | It marks every started action as unknown, also one that another machine is running | Stop all workers first, or a lease for each worker. Not built |
| Keys | A different `tag_key` makes every repeat look new | The same `tag_key` on every machine |
| Clocks | Expiry, limits and fresh sign-ins compare times | Clocks that are kept in step |

## Rejected

- **Ship a store for a database server now.** We cannot test it against real load, and an untested one would
  look like a promise.
- **Say nothing until someone asks.** Then they find out with two servers and one approval.

## What it costs

- One machine is a single point of failure. While it is down, nothing is approved and nothing runs.
- We measured no throughput. All writes take turns on one lock, so there is a ceiling, and you should measure
  yours.
