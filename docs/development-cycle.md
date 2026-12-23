# The development cycle

**For:** teams that build with Causeway, and their leads.
[Up: all pages](index.md) · The skills: [`skills/`](../skills/README.md)

![Six stages: design, build, rules, attack, release, operate. Each has one skill, the mistake it looks for, and a script that gives the verdict. What operation learns goes back to design.](charts/development-cycle.svg)

A mistake costs least where it is made. A wrong owner is a talk in week one and a crisis in week ten.
So there is one check for each stage.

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
payment, or that "our staff" is not who the outcome lands on. The agent may add a problem to the
verdict. It may never take one away.

That is the same rule as for signals in the guard, and for the same reason.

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
leave alone. The other half, what an agent sees that the script cannot, has a test plan and an answer
key. [`skills/evals`](../skills/evals/README.md) says which of it has been run.
