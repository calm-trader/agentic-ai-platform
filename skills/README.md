# Skills

Six agent skills, one per stage. Each checks that a team is really following the framework at the
moment when a mistake is cheapest to repair.

| Stage | Skill | Question it answers | What blocks |
|---|---|---|---|
| Design | [`causeway-design-intake`](causeway-design-intake/SKILL.md) | Does a named person agree to exactly what this agent may do? | an open question, a forbidden outcome nothing stops, a difference between page and code |
| Build | [`causeway-capability-review`](causeway-capability-review/SKILL.md) | How much can this one capability do, and will we know? | a lint error, a value policy cannot see, a verifier that asks nobody |
| Policy | [`causeway-policy-review`](causeway-policy-review/SKILL.md) | Who can do something tomorrow that they could not do today? | a widening nobody accepted, a rule that never matches, a failed or missing case |
| Test | [`causeway-falsify`](causeway-falsify/SKILL.md) | Which of our promises can I break? | a refuted claim, a failed conformance check, a skipped attack |
| Release | [`causeway-release-gate`](causeway-release-gate/SKILL.md) | What do we know about this exact version, and who takes the rest? | a stage or enforced control without evidence, a signature for another version |
| Operate | [`causeway-incident-replay`](causeway-incident-replay/SKILL.md) | What happened, who saw what, and what do we not know? | an unknown outcome, a broken evidence chain, an emergency nobody reviewed |

## How they work

Each skill has two halves. A **script** gives the verdict: the same input gives the same answer,
and it runs in a pipeline without any model. The **skill text** is for the part a script cannot
do, such as noticing that a verifier looks up the wrong payment. The agent may add a problem to
the script's verdict. It may never remove one.

Exit codes are the same everywhere: `0` passed, `1` blocked, `2` not checked. The release gate
adds `3`, go with conditions. In a pipeline, treat everything but `0` as a stop.

The scripts import the team's app, so they run the team's code. Run them where that is safe.

`causeway gate` on the command line is the machine half of a release: lint, conformance, controls,
policy and evidence, on every commit. The release gate skill comes once per release. It adds the
results of the earlier stages, the signatures, and what is still open. One does not replace the
other.

## Examples to copy

The four apps in `apps/` and every starter from `causeway init` come with an `intake.toml`, a
`policy_cases.json` and attacks. Two of them have a write that nobody can undo and that is below
tier 3 on purpose. In `benefits_casework` the owner acknowledges it as an exception.
`client_service` does not pass the design check: its write carries free text, and such a write gets
no exception. No example has sign-offs, so the best
the release gate can say about one is "go with conditions".

## Install

Causeway must be importable by the Python that runs the scripts. Then copy the skills into the
app's repository, all or some of them. Each folder works on its own.

    mkdir -p .claude/skills
    cp -r path/to/causeway/skills/causeway-* .claude/skills/

For all your projects, copy them to `~/.claude/skills/`. Other agents that read `SKILL.md` folders
can use them the same way. Without an agent, call the scripts directly.

## What a pass does not mean

A pass means that these checks found nothing. It does not show that the app is safe, that a law
is met, or that a person who signed was right. The agent half can miss things, which is why
[`evals/`](evals/README.md) measures it with faults we planted ourselves.

Results and sign-offs are plain JSON files that anyone with access to the folder can edit. They are
tied to one release, so an old one does not count for new code, but they are not signed yet: the
gate cannot tell who wrote them. Keep them where changes are reviewed, such as the repository.
Signing them is planned for later.

`scripts/_support.py` is the same file in every skill, so that each can be installed alone.
Change one, copy it to the others. A test compares them.
