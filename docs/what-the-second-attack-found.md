# What the second attack found

**For:** anyone who trusts a green test suite, and anyone who builds with AI agents.
[Up: all pages](index.md) · Before this: [what the first version got
wrong](what-the-first-version-got-wrong.md)

Version 0.2 was thought to be finished. All of its 2,712 tests passed, and all 56 conformance checks held. A
mutation study had taken out each step of the guard and shown that something then breaks. The linter was clean,
and every example in these pages ran. Then three reviewers attacked it and found about 30 holes that **none of
these checks had caught**.

| Reviewer | How | Found |
|---|---|---|
| Two Claude agents who had not seen the work | Wrote attacks against the code, one on the guard and one on data and evidence | TODO-LEAD: count |
| Codex, another vendor's model | Read the code and the pages, and built an app from the guides | TODO-LEAD: count |
| Found by both, without knowing of each other | A "no" that came after the votes were counted did not stop the wire. TODO-LEAD: the others | TODO-LEAD: count |

TODO-LEAD: how many were fixed before the release, how many were accepted as limits, and the "Fixed by"
column below.

## Why every layer missed them

Each layer caught mistakes while we built. But each asks one question, and sees nothing outside it.

| Layer | The question it asks | What it cannot see |
|---|---|---|
| Unit tests | Does the code do what we meant? | What we did not think of. Whoever wrote the code also chose the cases |
| Mutation study | Is each step needed? | A step that is **missing**, and what happens **between** two steps |
| Conformance checks | Does the guard hold on your app? | A **value left out**, a **second spelling**, and whether **your fact asks the right question** |
| Linter | Is there a known bad shape in the code? | Good shapes with the wrong meaning |
| Chain and anchor | Were the events changed? | Whether the **report** made from them is true |
| Running the examples in these pages | Does it print what we say? | Whether the example is a **good idea** |

## The holes, by kind

The examples are from the reviewers' own attacks. Each ran, on the version with the green tests.

### Between two steps

The guard counted the votes, then did a few other things, then started the payment. Our tests did one thing
at a time. The reviewers did something in the gap.

| What happened | Fixed by |
|---|---|
| A reviewer said no after the votes were counted and before the start. The "no" was on record, and the wire went out | TODO-LEAD |
| The switch for "stop everything" was thrown in the same gap. It was on record too, and the wire went out | TODO-LEAD |
| A run was cancelled while an action waited. The approval came later, and the action ran | TODO-LEAD |

*What would have found it:* for each pair of steps, a test that changes the world between them. What must be
true at the start belongs in the transaction that writes the start.

### After a restart, or after years

Our tests started with an empty store and ran for a second.

| What happened | Fixed by |
|---|---|
| The tool server died after a letter was sent. The client asked again with the same key, and a second letter went out | TODO-LEAD |
| Old records were deleted on schedule. With them went the memory of who set up a payee, and that person could now pay it | TODO-LEAD |
| An emergency review that was one second late could never be entered | TODO-LEAD |

*What would have found it:* run each promise across a restart, with the start command from our own guide. And
once with the clock six years ahead.

### Something left out, or written differently

Our attacks changed values. They seldom removed one.

| What happened | Fixed by |
|---|---|
| A release named no fields. The consent system read that as "nothing", and said yes. The handler read it as "everything", and sent the diagnosis | TODO-LEAD |
| A search did not say whom it was about, so a run for one patient returned another one's record, as a token that can be passed on | TODO-LEAD |
| `USD`, `usd` and `Usd` each had a daily limit of their own. A limit of 100 paid 500 | TODO-LEAD |

*What would have found it:* for each argument, leave it out once and write it another way once. If two parts
read "nothing" differently, one of them is wrong.

### Another way in

The conformance suite attacks `run.act`. An agent can reach other functions too.

| What happened | Fixed by |
|---|---|
| A workflow step that may only read started a helper, and the helper could do more | TODO-LEAD |
| A labelled document was found, then saved as a note. The label was lost on the way, and a model that was not cleared read it | TODO-LEAD |

*What would have found it:* a list of every function an agent can reach, and each promise tested on each.

### A refusal that confirms a guess

| What happened | Fixed by |
|---|---|
| An agent guessed a hidden medication. The message was refused only when the guess was right | [Decision 0016](decisions/0016-a-guess-is-not-confirmed.md) |

*What would have found it:* the question "what does the agent learn from this refusal?", asked about every
refusal. We had looked only at the text of the refusal, and not at the fact that there was one.

### True events, false report

The chain was whole and the anchor fitted. The answer built from them was still wrong.

| What happened | Fixed by |
|---|---|
| "Who has seen this patient's data?" left out the model that read it, and the notes | TODO-LEAD |
| Someone who can write to the database changed the table of actions, which is not in the chain. The anchor still fitted, and the report named the wrong person | TODO-LEAD |
| Two people's runs were given the same id. The history put both reads under one name | TODO-LEAD |
| An agent asked for something it was not allowed. It was refused, and nothing was written down | TODO-LEAD |

*What would have found it:* do ten things to one patient, ask for the history, and count to ten.

### Our own instructions

The page that teaches how to build a capability refunded a permit fee to the wrong person. It checked that
the permit was withdrawn, and never asked whose permit it was. It would also have paid twice.

A test ran the page's code, and the output was what the page said. The page also ran the conformance suite, and
all controls held, because the suite puts a stand-in where your fact is. It cannot know what the fact should
have asked. Everyone who follows a tutorial copies its mistakes, so this one may have mattered most.
[The page as it is now](guides/build-a-capability.md) has both cases as tests.

*What would have found it:* a person who reads the first sentence, marks every condition in it, and looks for
each one in the code.

## What we take from it

- **The number of tests does not show what we forgot.** None of the 2,712 said no at the wrong moment.
- **A mutation study shows that each step is needed.** It cannot show that a step is missing.
- **Someone else has to attack.** The reviewers had not read our reasons for the design.
- **Two kinds of reviewer found different things.** Attacking found gaps in time. Reading and building
  found bad instructions.
- **Each result needs a sentence that says what it does not cover.** "All controls hold" sounds like more than
  it is.

We expect that a third attack would find more. If you find a hole, please send a small failing example.
