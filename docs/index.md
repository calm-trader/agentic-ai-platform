# All pages

For evaluators, builders, operators and auditors. Which page helps me make my next decision?

| Reader | Start here | What to decide next |
|---|---|---|
| Evaluator | [Trace a proposal](how-it-works/0-the-idea.md) in an [industry](#by-industry) | Which [controls](how-it-works/what-cannot-go-wrong.md) apply and [which duties stay with us](guides/what-stays-your-job.md)? |
| Builder | [Try a refusal and a vote](guides/quickstart.md) | What must our [handler](guides/build-a-capability.md) check and how do we [test a rule](guides/write-a-policy-pack.md)? |
| Operator | [Contain an incident](guides/operate-and-handle-incidents.md) | Given the [last known state](how-it-works/states.md), can I [recover a missing result](how-it-works/crash-and-recovery.md)? |
| Auditor | [Check an export](guides/hand-evidence-to-an-auditor.md) | Which lines of the [report](how-it-works/reports.md) can I confirm against the [events](how-it-works/evidence.md) and outside records? |

## By level, from the idea to the detail

[Try the clinic refusal](../README.md#try-a-refusal) ·
[Who talks to whom](how-it-works/1-who-talks-to-whom.md) ·
[How the parts fit](how-it-works/2-the-parts.md) ·
[Follow one refill](how-it-works/3-one-action.md)

| Question | Detail |
|---|---|
| Where can I look up a record? | [Records, owners and readers](how-it-works/records.md) |
| What have others tried? | [Checks and limits](how-it-works/checks-and-limits.md) |
| Whose request is this? | [Delegation](how-it-works/delegation.md), [contracts and keys](how-it-works/contracts.md) |
| May it start? | [Decision](how-it-works/decision.md), [approvals and builds](how-it-works/approvals.md), [parties and address changes](how-it-works/parties.md) |
| What can a model see? | [Data](how-it-works/data.md), [knowledge and memory](how-it-works/knowledge.md) |
| How does advice count? | [Judgment](how-it-works/judgment.md), [verification](how-it-works/verification.md), [model budget](how-it-works/model-budget.md) |
| Can work continue? | [Workflow runtime](how-it-works/runtime.md) |

## By task

| Task | Guides |
|---|---|
| Set limits | [A threshold, an undo and a never](guides/a-threshold-an-undo-and-a-never.md) |
| Check a claim | [Write falsifiers](guides/write-falsifiers.md), [say something to a customer](guides/say-something-to-a-customer.md) |
| Connect services | [Site wiring](guides/connect-your-systems.md), [signed webhook](guides/signed-webhook.md), [MCP over a pipe](guides/mcp-over-a-pipe.md) |
| Change a deployment | [Prepare for production](guides/take-it-to-production.md), [switch releases](guides/releases.md) |
| Keep or erase records | [Backup and restore](guides/backup.md), [disposal](guides/disposal.md) |
| Explain controls | [Map to your regulator](guides/map-to-your-regulator.md) |

## By industry

- [Healthcare](industries/healthcare.md) follows a withdrawal after approval.
- [Banking and investments](industries/financial.md) tests competing payments.
- [Government](industries/government.md) follows a wage match that delays an adverse notice.

The [sparring partner](../apps/sparring_partner/workflow.py) reviews claims about a proposed model change.

## To judge it

Compare the [threat model](threat-model.md),
[reported failures](known-failures.md) and [design decisions](decisions/README.md).

[Early mistakes](what-the-first-version-got-wrong.md) · [Further findings](what-the-second-attack-found.md) ·
[Security review](what-the-security-team-found.md) · [What the checks missed](what-the-self-improvement-loop-found.md) ·
[Why mistakes happened](why-the-mistakes-happened.md) · [Development cycle](development-cycle.md) ·
[How this was built](how-this-was-built.md)

## To look something up

[Components](reference/components.md) · [Extension points](reference/extensions.md) ·
[Store tables](reference/store.md) · [Profiles and packs](reference/profiles.md) ·
[Conformance checks](reference/checks.md) · [Guard steps](reference/guard-steps.md) ·
[Evidence events](reference/events.md) · [Lint rules](reference/lint-rules.md) · [Glossary](glossary.md)

## How to read the charts

![Violet marks agents, blue code, grey the store and white documents. Amber arrows come from people and green arrows from outside records. Red marks a stop or refusal. Dashed arrows carry untrusted input.](charts/legend.svg)

Read the labels even when you know the colours. A solid arrow shows a step,
a call or data moving between participants. It cannot establish that an answer is correct.

## How these pages stay true

[The drawing script](tools/charts.py) checks the action moves against the store contract.
[The facts script](tools/facts.py) runs marked examples and fills in counts.
[Documentation tests](../tests/test_docs.py) compare the results and check links and names.

[Back to the architecture](../README.md) · [Next, trace a proposal](how-it-works/0-the-idea.md)
