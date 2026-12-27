# Decisions, and what they cost

| Decision | Cost |
|---|---|
| [0019 Say what a capability touches](0019-say-what-it-touches.md) | Classify each effect and set payment totals |
| [0020 A person decides by default](0020-a-person-by-default.md) | Staff the review queue or justify an exception |
| [0021 Words to a person are an effect](0021-words-are-effects.md) | Maintain statements and review original wording |
| [0022 An approval is for one build](0022-approval-for-one-build.md) | Ask again when the build changes |
| [0023 No production start without a release proof](0023-production-proof.md) | Run the gate for each production build |
| [0024 Read id patterns and bound numbers](0024-read-id-patterns-and-bound-numbers.md) | Describe the real format and range of each value |

[All pages](../index.md) · [The ten rules](../how-it-works/what-cannot-go-wrong.md)

## Decision register

Each record gives the problem, the decision, the alternatives considered and the cost.

<!-- fact:decisions.table -->

|  | Decision | Status |
| --- | --- | --- |
| [0001](0001-separate-reasoning-from-authority.md) | Separate the freedom to reason from the authority to act | Accepted. Still the base of 0.3 |
| [0002](0002-typed-judgment-not-parsed-prose.md) | Typed judgments, not parsed prose | Accepted. Cost claim corrected in 0.2 |
| [0003](0003-falsification-over-confirmation.md) | Try to break a claim, do not ask for agreement | Accepted |
| [0004](0004-a-board-aggregated-by-code.md) | A board of model supervisors, added up by code | Accepted |
| [0005](0005-explicit-graphs-not-open-planning.md) | A fixed graph for work with consequences | Accepted. Resume changed in 0.2 |
| [0006](0006-zero-dependency-core.md) | No required packages in the core | Accepted. Extras changed in 0.2 |
| [0007](0007-offline-judge-by-default.md) | The offline judge is the default, and never for production | Accepted. Changed in 0.2 |
| [0008](0008-policy-as-a-signed-artifact.md) | Policy is data, with a version | Accepted. Semantics changed in 0.2 |
| [0009](0009-four-inputs-to-a-decision.md) | Four inputs, and each is trusted for one thing | Accepted |
| [0010](0010-the-guard-owns-facts-and-signals.md) | The guard fetches facts and signals itself | Accepted |
| [0011](0011-one-store-one-transaction.md) | One store, and one transaction to start | Accepted |
| [0012](0012-unknown-is-an-outcome.md) | "Unknown" is an outcome | Accepted |
| [0013](0013-profiles-are-data.md) | An industry is data, not code | Accepted |
| [0014](0014-exact-reasons-stay-private.md) | The exact reason for a refusal stays private | Accepted |
| [0015](0015-tokens-and-a-mark-on-the-run.md) | Tokens for values, and a mark on the run | Accepted |
| [0016](0016-a-guess-is-not-confirmed.md) | A right guess is not confirmed | Accepted |
| [0017](0017-not-on-a-workflow-engine.md) | Not built on a workflow engine | Accepted. Written down after the fact, because reviewers asked |
| [0018](0018-one-machine.md) | One machine, for now | Accepted for 0.3 |
| [0019](0019-say-what-it-touches.md) | Say what a capability touches | Accepted |
| [0020](0020-a-person-by-default.md) | A person decides by default | Accepted |
| [0021](0021-words-are-effects.md) | Words to a person are an effect | Accepted |
| [0022](0022-approval-for-one-build.md) | An approval is for one build | Accepted |
| [0023](0023-production-proof.md) | No production start without a release proof | Accepted |
| [0024](0024-read-id-patterns-and-bound-numbers.md) | Read id patterns and bound numbers | Accepted |

<!-- /fact -->
