# How this was built

**For:** people who want to know who wrote this, and who checked it.
[Up: all pages](index.md)

AI agents wrote almost all of the code, tests and text of 0.2. One person directed the work and owns the
result. This page says who did what, what each check found, and what nobody has checked.

## What the person decided

- A clean start in Python.
- The sparring partner as the first use case: a program that attacks a proposed model change.
- Questions that try to disprove a claim, a team of model supervisors, and a judgment model that returns typed
  answers. All three come from this person's earlier work.
- Then one framework for three named industries: healthcare, banking and government.
- Agent skills that test each stage of the work, and charts at several levels of detail.
- Two teams of agents from two vendors, and a third model that answers design questions.
- A security team with models from two vendors, after the work was thought to be finished.
- Pushes go to one work branch, which this person allowed. Merging is this person's decision.

In the owner's own words:

> Causeway is a planning document to lead the enterprise AI adoption “the right way”. It provides checks and
> guardrails for successful implementation of agentic systems. This is a work-in-progress document to improve
> the process as we move forward.

## Who built what

| Role | What it did |
|---|---|
| A lead agent (Claude) | Wrote the design, fixed the shared types, gave out the parts and merged them |
| Research agents | Read the sources for healthcare, banking and government, and noted the date and status of each |
| An adviser | Another model, which built nothing. It answered design questions and read the new code for holes |
| Builder agents | Each owned some files in its own copy of the repository: policy, store, data protection, linter, the three industries, the sparring partner, command line, conformance, skills, tests, these pages |
| Reviewer agents | Had not seen the work. One attacked the guard, one attacked data and evidence, one read and built as a newcomer, one compared each legal citation with its source |
| Codex | A second vendor's agent. It reviewed the code and the pages, and built an app from the guides. Later it was half of the security team |
| Security team | Ten Claude Fable agents, nine to attack and check, and four Codex agents. They changed nothing, and others wrote the fixes |

In the git history, version 0.1 is one commit of 18 September 2026. The commits of 0.2 begin on 22 December
2026, and most of them name Claude Opus 5.6 as co-author. Version 0.3 was built in a private repository and
came here in one piece, so its steps are on these pages and not in the history. The history does not show how
long the agents worked or what it cost.

The shared types were written first, and a builder who needed a change to them had to ask. No two builders
wrote the same file at the same time. Each tried to break its own part before reporting it, and said what
it had tried.

## What each check found

| Check | What it found |
|---|---|
| [Attacks on 0.1](what-the-first-version-got-wrong.md), before the work on 0.2 | 18 holes. The design of 0.2 starts from them |
| The adviser, reading the new code | Nine corrections. Among them: a repeated key gave back a chart without asking the rules again, so it could be read after consent was withdrawn. The review after an emergency was opened too late to survive a crash. A credential service that was down used up the approval |
| Tests, a mutation study, the conformance suite, the linter | Mistakes during the build. None of the holes in the next row |
| [Reviewer agents and Codex](what-the-second-attack-found.md), on the finished code | About 30 holes, while every test passed. Also a guide that paid a refund to the wrong person |
| [A third attack](what-the-second-attack-found.md#the-third-attack), by one more agent, after the fixes | 11 findings, none critical. In four of them the guard blocked honest work or gave a wrong answer |
| [A security team](what-the-security-team-found.md) from two vendors, after that | About 75 problems, fourteen of them serious. A second look at the fixes found 41 smaller ones |
| [Round 1 of the self-improvement loop](what-the-self-improvement-loop-found.md) | 28 findings, including a payment that landed but failed verification |
| [The reviews before this version](what-the-security-team-found.md#the-reviews-before-this-version) | Something serious in most rounds. The last look at the whole found nothing serious, and 13 of the 26 change cards have had no look of their own yet. Three clever parts were taken out |
| The newcomer | Guides that left out what a real application needs, and claims on these pages that were not true |
| The comparison of citations | Wrong or outdated entries in the profiles. An agent did this and not a lawyer |

Models write untrue things in a sure voice. The first version of these pages stated counts and program output
that were wrong. Now a script fills in the counts and runs the examples, and a test compares names, commands
and links with the code. It cannot tell whether a sentence is true.

See [the latest checks and limits](how-it-works/checks-and-limits.md) for the separate reviews of patient data, payments, operations and the guides.

## What nobody has checked

No independent person has reviewed or tested this code. Agents reviewed agents, and agents from two vendors
may still share a blind spot. It has not run in production, and the legal sources have not been read by a
lawyer. Read the [threat model](threat-model.md) with that in mind.
