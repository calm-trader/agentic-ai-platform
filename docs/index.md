# All pages

| Start here | What to look for |
|---|---|
| [Try the clinic](../README.md#try-a-refusal) | A physician asks to change a dose and gets a refusal |
| [Start a project](guides/quickstart.md) | Pick a sector and follow an approval |
| [Check the boundaries](how-it-works/what-cannot-go-wrong.md) | What the interface rules out, what the guard refuses and what can still happen |
| [Read the cases](known-failures.md) | Which failures a guard could have stopped |
| [Review the design](decisions/README.md) | Why the guard owns the facts and why a timeout stays open |
| [Read the attacks](what-the-security-team-found.md) | What reviewers broke and which assumptions remain |

Causeway is a Python framework for teams giving agents access to records,
payments and communication channels. It controls requests that pass through
the guard. It cannot isolate hostile Python code or decide whether a
permitted action is wise.

## By level, from the idea to the detail

| Level | Page | The question its chart answers |
|---|---|---|
| 0 | [The idea](how-it-works/0-the-idea.md) | Who decides whether an AI agent may act? |
| 1 | [Who talks to whom](how-it-works/1-who-talks-to-whom.md) | Where does trust change? |
| 2 | [The parts](how-it-works/2-the-parts.md) | What is inside, and who writes each part? |
| 3 | [One action](how-it-works/3-one-action.md) | What happens, from proposal to receipt? |
| 4 | [States](how-it-works/states.md) | What states can an action be in? |
| 4 | [Decision](how-it-works/decision.md) | How do the inputs become one answer? |
| 4 | [Data](how-it-works/data.md) | How can an agent use a number it never sees? |
| 4 | [Evidence](how-it-works/evidence.md) | What does the evidence prove, and what not? |
| 4 | [Crash and recovery](how-it-works/crash-and-recovery.md) | If the process dies, what do we still know? |
| 4 | [Delegation](how-it-works/delegation.md) | How does authority shrink on the way to one action? |

## By task

| I want to | Page |
|---|---|
| Run it | [Quickstart](guides/quickstart.md) |
| Add an action | [Build your first capability](guides/build-a-capability.md) |
| Reply with fixed words, a receipt, a quotation or reviewed prose | [Say something to a customer](guides/say-something-to-a-customer.md) |
| Set a dated exception, keep a threshold and forbid one action | [A threshold, an undo and a never](guides/a-threshold-an-undo-and-a-never.md) |
| Say who may do what | [Write a policy pack](guides/write-a-policy-pack.md) |
| Connect a database, keys, a model or an agent | [Connect your systems](guides/connect-your-systems.md) |
| Know what the framework does not do | [What stays your job](guides/what-stays-your-job.md) |
| Go live | [Take it to production](guides/take-it-to-production.md) |
| Answer my regulator | [Map to your regulator](guides/map-to-your-regulator.md) |
| Give an auditor evidence they can check alone | [Hand evidence to an auditor](guides/hand-evidence-to-an-auditor.md) |
| Handle an incident | [Operate, and handle an incident](guides/operate-and-handle-incidents.md) |
| Test a claim with a model | [Write falsifiers](guides/write-falsifiers.md) |

## By industry

[Healthcare](industries/healthcare.md): consent is withdrawn after the approval.
[Banking and investments](industries/financial.md): two approved wires race for one limit.
[Government](industries/government.md): what must be true before a benefit is reduced.

A fourth application, the [sparring partner](../apps/sparring_partner/app.py), is not about an
industry. It tries to break a proposed change to a machine learning model before people decide on
it.

## To judge it

[Why the mistakes happened, and the rules that follow](why-the-mistakes-happened.md)

[What the self-improvement loop found in rounds 1 and 2](what-the-self-improvement-loop-found.md)

[Threat model](threat-model.md) · [Reported failures, and where Causeway stops
them](known-failures.md) · [What the first version got
wrong](what-the-first-version-got-wrong.md) · [What the second attack
found](what-the-second-attack-found.md) · [What the security team
found](what-the-security-team-found.md) · [Decisions, and what they
cost](decisions/README.md) · [The development cycle](development-cycle.md) · [How this was
built](how-this-was-built.md)

## To look something up

[Every field of a profile and a policy pack](reference/profiles.md) · [Conformance checks](reference/checks.md) · [Guard steps](reference/guard-steps.md) · [Evidence
events](reference/events.md) · [Lint rules](reference/lint-rules.md) · [Glossary](glossary.md)

## How to read the charts

![The shapes: a person is a yellow pill, a model a purple hexagon, the guard a blue box, a system of record green, the store a grey cylinder, a refusal a red octagon, a document white. A dashed arrow is not trusted.](charts/legend.svg)

The same shape and colour mean the same thing on every chart. Colour is never the only sign. The
charts are drawn by [`docs/tools/charts.py`](tools/charts.py), which stops if a chart and the
code disagree about the steps or the states.

## How these pages stay true

[`docs/tools/facts.py`](tools/facts.py) fills in the counts and runs the examples. [`tests/test_docs.py`](../tests/test_docs.py) fails if a
page is out of date, a link is dead, or a page names something that does not exist.
