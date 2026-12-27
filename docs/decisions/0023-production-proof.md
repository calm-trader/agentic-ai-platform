# 0023 No production start without a release proof

**Status:** Accepted
**Date:** 2026-12-23 · [All decisions](README.md)

| Problem | Decision |
|---|---|
| A tested app and its deployment can differ | Check the proof against this build |

## The problem

A successful test run on a laptop says little about the code now starting. A passing gate can also leave a control condition open.

## The decision

Require a release proof at production start. Compare the app, version, profile, policy,
framework, declarations, files, Python version and production package versions. Extra packages
in the gate environment are allowed.

Lint, conformance and controls must pass. A control left open blocks production. When a control
does not apply, record its id and reason with `--not-here`. Policy comparison, evidence checks
and adapter tests can be skipped. The proof records the scope.

Also require a sign-in verifier, a site credential broker and the profile's production safeguards.
The store records its app and environment. The gate's first line says whether real handlers
ran on a test system.

## Rejected

- **Trust an environment flag.** It says nothing about what passed.
- **Demand identical installed packages.** Test tools in the gate environment would have to
  ship with the application.
- **Treat every passing gate as permission to deploy.** An open condition still needs an answer.

## What it costs

A changed build needs another gate run. Teams need a test system to check their own adapters.
The proof has no signature or time limit. Protect the release process and verify the reasons
for exclusions. See the [threat model](../threat-model.md#what-is-left).
