# 0022 An approval is for one build

**Status:** Accepted
**Date:** 2026-12-23 · [All decisions](README.md)

| Problem | Decision |
|---|---|
| Code changes while a vote waits | Bind the vote to the build digest |

## The problem

A reviewer can approve one command and have another run after a deployment. Keeping the same tool name and version does not show what code will execute.

## The decision

Include the build digest in the action digest. Compare it again before spending a vote and
in the transaction that records the start. An identical build can continue a wait.

The digest covers declarations and callback names, Python source files under callback package
roots and `code_roots`, files named in `AppSpec.prompts`, installed distribution versions
and the Python version. Production needs
readable callback source. A sandbox callback without a source file is bound to the process.

The digest follows import statements in those files. It reads each local
module's imports in turn, including relative imports and editable installs.
This does not depend on which modules happen to be loaded. The scan
skips the standard library and normally installed package files.

A module chosen dynamically can escape the scan. Put its source directory
in `AppSpec.code_roots`. Lint warns about some dynamic imports with `CWL109`.

[Reconciliation](../how-it-works/crash-and-recovery.md#after-a-new-version) uses the capability
version. It asks what already happened. It has no permission to run the handler again.

## Rejected

- **Trust a version bump.** Forgetting to change a string would preserve an old vote.
- **Hash file times or absolute paths.** Moving identical code would cancel approvals.

## What it costs

Even an unrelated source edit in a covered folder can force a new proposal and vote.
Check the count waiting under other builds before deploying. Settings read at run time,
values held by callbacks and changes behind a remote service can escape the digest.
