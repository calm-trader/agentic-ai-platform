# How this was built

**For:** people who wonder what an AI-built framework looks like from the inside.
[Up: all pages](index.md)

Almost all of the code, tests and text of 0.2 was written by AI agents. One person set the goal and
owns the result. This page says how the work was split and what each check found. It is short,
because the product is in the other pages.

## The setup

| Role | What it did |
|---|---|
| A lead agent | Wrote the design, fixed the contracts, gave out the parts, merged them |
| Research agents | Read the sources for healthcare, banking and government, and wrote down each one with its date and status |
| An advisor | A second model that built nothing. It read the design and the code, and looked for holes |
| Builder agents | Each owned some files in its own copy of the repository: policy, store, protection, linter, the three industries, command line, conformance, skills, tests, and these pages |

The contracts were written first and then frozen. A builder that needed a change had to report it.
That is why the parts fitted together: they met in types that nobody could change alone.

TODO-LEAD: number of agents, total time, and which models.

## Rules that helped

- **Attack first, build second.** The work on 0.2 began with
  [eleven working attacks](what-the-first-version-got-wrong.md) on 0.1. The design was an answer to
  them.
- **Own your files.** Two builders did not write the same file at the same time.
- **Try to break your own work before you report it**, and say what you tried.
- **If two answers are possible, take the stricter one** and ask.
- **A reviewer reads the code and not the report.** A report says what someone meant to do.

## What the review found in 0.2, before it was finished

A plan that looks right is not right. These are from the advisor's reading of the new code:

- The review that follows an emergency was opened after the effect. A crash in between would have
  left an emergency that nobody looks at. It now opens before.
- Repeating a key returned the stored output, before any rule was checked. A chart could be read again
  after consent was withdrawn. A repeat no longer hands out a stored read.
- `simulate` read the real systems and left no trace. It would have been a quiet way to ask "is there
  a hold on this customer?". It now asks nobody.
- A credential service that was down used up the approval. The credential is now fetched before the
  approval is spent.

Then two agents who had not seen the work before attacked the finished code, and another vendor's model
read it. They found about 30 more, with every test green. [What the second attack
found](what-the-second-attack-found.md).

## What is hard to trust, and what we did about it

- **Text that sounds sure.** The old pages stated counts and output that were wrong. Now a script
  checks the counts, the examples and the names on these pages.
- **More and more features.** The lead cut a second store format, adapters for each model vendor,
  asynchronous handlers and a seal for decisions.
- **Law from memory.** A model can repeat an old rule with full confidence. Each source has a date
  and a status: in force, final, proposed or guidance.

TODO-LEAD: what the person who owns this changed or rejected.

## What this does not show

That agents checked it is not the same as an independent review by people. Nobody outside has tested
it. Read the [threat model](threat-model.md) with that in mind.
