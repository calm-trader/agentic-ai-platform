# The development cycle

**For:** teams that build with Causeway, and their leads.
[Up: all pages](index.md) · The skills: [`skills/`](../skills/README.md)

![Six stages: design, build, rules, attack, release, operate. Each has one skill, the mistake it looks for, and a script that gives the verdict. What operation learns goes back to design.](charts/development-cycle.svg)

A mistake costs less the earlier it is found, so there is one check for each stage.

| Stage | Skill | The question | What blocks |
|---|---|---|---|
| Design | [`causeway-design-intake`](../skills/causeway-design-intake/SKILL.md) | Does a named person agree to exactly what this agent may do? | An open question. An outcome that must never happen, with nothing to stop it |
| Build | [`causeway-capability-review`](../skills/causeway-capability-review/SKILL.md) | How much can this one capability do, and will we know? | A value that no rule can see. A verifier that asks nobody |
| Rules | [`causeway-policy-review`](../skills/causeway-policy-review/SKILL.md) | Who can do something tomorrow that they could not do today? | A wider rule that nobody accepted |
| Attack | [`causeway-falsify`](../skills/causeway-falsify/SKILL.md) | Which of our promises can I break? | A promise that broke. A failed check |
| Release | [`causeway-release-gate`](../skills/causeway-release-gate/SKILL.md) | What do we know about this exact version, and who takes the rest? | A control with no evidence |
| Operate | [`causeway-incident-replay`](../skills/causeway-incident-replay/SKILL.md) | What happened, who saw what, and what do we not know? | An outcome that is still unknown. A broken chain |

## Two halves

A **skill** is a text that a coding agent follows, such as Claude Code. Each has a **script**.

The script gives the verdict. The same input gives the same answer, and it runs in a pipeline
without a model. The skill does what a script cannot: it notices that a verifier looks up the wrong
payment, or that "our staff" is not who the outcome lands on. The agent may add a problem to the verdict and
may never take one away, as with signals in the guard.

Exit codes are the same for all: `0` passed, `1` blocked, `2` not checked. Only `0` is good. The
release gate has one more, `3`: go, with conditions that named people must sign.

## Without skills

You can do all of this by hand, with the command line.

| Stage | Command |
|---|---|
| Start | `causeway init` |
| Build | `causeway lint`, `causeway capabilities` |
| Rules | `causeway policy simulate`, `causeway policy diff` |
| Attack | `causeway conformance` |
| Release | `causeway controls --run`, `causeway gate` |
| Operate | `causeway reconcile`, `causeway evidence verify` |

## What people do

An agent may ask, look and point. These stay with a person: the tier of a capability, a wider
rule, a waiver, a signature on a release, a switch, and what to tell the people affected. The
skills stop and say who has to decide.

## Do the skills work?

The scripts are tested with mistakes that we planted, and with a clean twin of each case that they must
leave alone.

We also gave 24 cases to 24 fresh agents that did not know a mistake was planted. With the skills they named
all 18 mistakes and left the 6 clean apps alone. Then we gave the 6 hardest cases to agents **without** the
skills. They found all 6 as well. So this does not show that a skill makes a good model see more. It shows that
the steps do not get in the way, and that what the scripts report is right on these cases. What a skill adds for
certain is the script: the same answer each time, and a release that stops on it.
[The results and their limits](../skills/evals/README.md#results).
