---
name: causeway-design-intake
description: Interviews a team about a new AI agent use case and writes a one-page intake (owner, impact class, people affected, capabilities with risk tier, facts, approvers, what must never happen, how to undo it), then checks that the page is complete and that the code still matches it. Use this at the start of any Causeway app, whenever someone says "we want an agent that...", "new use case", "design review", "intake", "scope this agent" or "what tier is this", and again whenever a capability, owner or approver changes, even if nobody asks for an intake by name.
---

# Design intake

Answers one question: **does a named person agree to exactly what this agent may do?**

Use it before code exists, and again when the declaration changes. Do not use it to review
how a handler is written (`causeway-capability-review`) or a policy change
(`causeway-policy-review`).

## Interview

Ask about one capability at a time, in the team's own words. Start from the work, not from the
framework: "Walk me through one case. What does the agent do, and what does a person do?"
Read `references/questions.md` for the questions and for how to choose a tier.

Write down what the team said. If they do not know, write `TBD`: the check stops on it, and an
open question on the page is worth more than your guess. Do not fill in an owner, an approver,
an impact class or a tier for them. You may propose one and say why.

Ask what people will be told, through which channel and who checks each claim. Record that in
`words` and list every effect of each capability in `touches`.

Include each `say.<id>` and each allowed `memory.keep` or `memory.forget` in the capability
list. Ask which action proves each statement and which notes survive a run. Record the
exact words, outcome and channels as shown in `references/intake-template.toml`.

Challenge three answers in particular, because these are the ones people get wrong:

- **People affected** means the people the outcome lands on. "Our staff" is nearly never all.
- **Undo** means undone for the person, not in the database. A letter that was read is not undone.
- **Must never happen** needs a control, not a hope. "The model is told not to" is not a control.

## Write and check

Copy `references/intake-template.toml` to `intake.toml` beside the code, and keep it to one page.

    python <this skill>/scripts/check_intake.py intake.toml
    python <this skill>/scripts/check_intake.py intake.toml --app my_team.app:build

The first form checks the page alone. Once there is an `AppSpec`, always use the second: it
imports the team's code and compares every answer with it.

## What blocks

The script gives the verdict. Exit code 1 blocks, 2 means nothing was checked, which is not a
pass. It blocks on an open question, a tier that does not fit the undo or the approver, an
outcome that must never happen with nothing to stop it, and any difference between page and code.

The script cannot tell whether an answer is true. Compare the page with what the code does and
say where you doubt it, also when the script passes.

## Only a person can decide

The owner agrees to the page: the impact class, the tiers, who approves, any outcome that only
people prevent, and any `no_person` waiver (`references/questions.md`). When page and code differ, the owner says which one is right. Never edit
the intake to match the code on your own.

## Report

Verdict, then each open question with who can answer it, then what you doubt and why.
