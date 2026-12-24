# Changelog

## 0.2.0 (not released yet)

A new core. It is not compatible with 0.1. Code written for 0.1 has to be changed.

**Why.** We attacked 0.1 and it failed in eleven ways.
[What went wrong, and what holds now](docs/what-the-first-version-got-wrong.md). Then 0.2 was attacked
before its release, [three times](docs/what-the-second-attack-found.md), and then reviewed by [a security
team](docs/what-the-security-team-found.md).

### Added

- Facts from systems of record as an input to a decision, each with a date and a record number.
- One store for actions, approvals, limits and evidence, in memory or SQLite. An action starts in one
  transaction.
- "Unknown" as a state of its own, with `recover` and `reconcile`.
- Cumulative limits for each person, subject, record and tenant.
- Labels, tokens and a mark on runs that have seen protected data.
- Profiles for general use, healthcare, banking and government, with their sources.
- Three industry applications with invented data.
- `causeway init`, `demo`, `conformance`, `controls`, `gate`, `lint`, `reconcile` and `serve-mcp`.
- `causeway policy simulate` and `causeway policy diff`.
- `causeway evidence anchor`, `export` and `verify`, so an auditor can check the chain alone.
- `run_store_contract`, and `--open-store` on the command line, to test a store of your own.
- Six agent skills, one for each stage of the work.
- Signed anchors, legal holds and disposal on time.
- ECDSA signatures, with the extra `crypto`.

- A yes that ran out after 30 minutes can be renewed by the same person. The file format of `SqliteStore`
  has changed since, so a file made by an earlier build of 0.2 is refused.
- `Platform.build` refuses a capability that an emergency can reach when nobody could answer its review.

### Changed

- The guard has one entrance, `submit`. The calls to propose, decide and execute are gone.
- An application is one value, `AppSpec`, and `Platform.build` starts it.
- The guard reads the amount, recipient, subject and record out of the arguments.
- The guard asks the judge itself. A caller can no longer pass a signal.
- A refusal gives a short public code. The exact reason is in the protected record.
- Rules can `allow`, `deny` or `require`. Guardrail packs cannot allow.
- The hosted judge is never chosen because a key is in the environment.
- The sparring partner moved from `capabilities/` to `apps/sparring_partner`.
- Commands have new names. "policy-simulate" is `causeway policy simulate`, and "verify-evidence" is
  `causeway evidence verify`.

### Removed

- The JSON lines ledger as a place to write. It is an export format now.
- The commands "tiers", "replay" and "falsifiers".
