# What the second attack found, and the third

**For:** anyone who trusts a green test suite, and anyone who builds with AI agents.
[Up: all pages](index.md) · Before this: [what the first version got
wrong](what-the-first-version-got-wrong.md)

Version 0.2 was thought to be finished. All of its 2,712 tests passed, and all 56 conformance checks held. A
mutation study had taken out each step of the guard and shown that something then breaks. The linter was clean,
and every example in these pages ran. Then three reviewers attacked it. They reported 57 findings,
among them about 30 holes, and **none of these checks had caught one**.

| Reviewer | How | Found |
|---|---|---|
| Two Claude agents who had not seen the work | Wrote attacks against the code, one on the guard and one on data and evidence | 21 scripts, each showing at least one hole |
| Codex, another vendor's model | Read the code and the pages, and built an app from the guides | 36 findings, two of them twice. We checked each: 35 hold, one is a matter of taste |
| Found by both, without knowing of each other | The late "no", the late switch, the cancelled run, the helper that could do more, the repeat after a restart | 5 |

All holes in the guard, the data and the evidence were fixed before 0.2 was handed over, and each has a test
now. Then every attack was run again. Where a finding was about a sentence that promised too much, the sentence was
changed. What was accepted as a limit is in the [threat model](threat-model.md#what-is-left).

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
| A reviewer said no after the votes were counted and before the start. The "no" was on record, and the wire went out | The transaction that starts the action reads it again. [Tests](../tests/test_begin_action.py) |
| The switch for "stop everything" was thrown in the same gap. It was on record too, and the wire went out | The transaction that starts the action reads it again. [Tests](../tests/test_begin_action.py) |
| A run was cancelled while an action waited. The approval came later, and the action ran | The action and its approval close with the run. [Tests](../tests/test_begin_action.py) |

*What would have found it:* for each pair of steps, a test that changes the world between them. What must be
true at the start belongs in the transaction that writes the start.

### After a restart, or after years

Our tests started with an empty store and ran for a second.

| What happened | Fixed by |
|---|---|
| The tool server died after a letter was sent. The client asked again with the same key, and a second letter went out | A store that outlives the process needs a key that does too, and a session needs an id. [Tests](../tests/test_adapters_mcp.py) |
| Old records were deleted on schedule. With them went the memory of who set up a payee, and that person could now pay it | A keyed stand-in for the payee survives the deletion. [Test](../tests/test_app_client_service.py) |
| An emergency review that was one second late could never be entered | A late answer counts and is marked late. The promised date is at most seven days away. [Tests](../tests/test_guard_steps.py) |

*What would have found it:* run each promise across a restart, with the start command from our own guide. And
once with the clock six years ahead.

### Something left out, or written differently

Our attacks changed values. They seldom removed one.

| What happened | Fixed by |
|---|---|
| A release named no fields. The consent system read that as "nothing", and said yes. The handler read it as "everything", and sent the diagnosis | Naming no fields means all of them, to everyone. [Tests](../tests/test_released_fields.py) |
| A search did not say whom it was about, so a run for one patient returned another one's record, as a token that can be passed on | In a run about one person, only a plain read without labels may name nobody. [Tests](../tests/test_policy_engine.py) |
| `USD`, `usd` and `Usd` each had a daily limit of their own. A limit of 100 paid 500 | A currency comes from a closed list, each spelled once. [Tests](../tests/test_limits.py) |

*What would have found it:* for each argument, leave it out once and write it another way once. If two parts
read "nothing" differently, one of them is wrong.

### Another way in

The conformance suite attacks `run.act`. An agent can reach other functions too.

| What happened | Fixed by |
|---|---|
| A workflow step that may only read started a helper, and the helper could do more | A helper gets no more than the step has. [Tests](../tests/test_guard_run.py) |
| A labelled document was found, then saved as a note. The label was lost on the way, and a model that was not cleared read it | The label marks the run and all it writes down. [Tests](../tests/test_data_promises.py) |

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
| "Who has seen this patient's data?" left out the model that read it, and the notes | The history lists models, the judge, notes and packets. [Tests](../tests/test_data_promises.py) |
| Someone who can write to the database changed the table of actions, which is not in the chain. The anchor still fitted, and the report named the wrong person | The report reads who acted from the chain, not from the tables. [Tests](../tests/test_data_promises.py) |
| Two people's runs were given the same id. The history put both reads under one name | An id in use is refused to anyone else. [Tests](../tests/test_data_promises.py) |
| An agent asked for something it was not allowed. It was refused, and nothing was written down | Such a refusal is an event now, `delegation.rejected`. [Tests](../tests/test_guard_run.py) |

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

## The third attack

We expected a third attack to find more, so we ran one: one Claude agent that had not seen the work, on the
version with all the fixes above. It found 11 things. None was critical, and all are fixed.

| What it found | Fixed by |
|---|---|
| Using a key a second time with a typed guess told a right guess from a wrong one | Repeats are compared by what the agent wrote, not by the hidden values. [Tests](../tests/test_repeats.py) |
| The linter saw retries around `guard.submit` and not around `run.act`, which is what people write | It sees both. [Tests](../tests/test_lint_source.py) |
| Over MCP, 40 and 40.00 were two payments if another argument was a token | One spelling for each argument. [Tests](../tests/test_repeats.py) |
| A read that needs approval asked again at each repeat and never finished | The repeat continues the one that waits. [Tests](../tests/test_repeats.py) |
| A reviewer whose yes had run out after 30 minutes could not say yes again | They open the packet again and renew it. [Tests](../tests/test_people.py) |
| In an emergency the approver was not told which check was skipped | It is in the packet they approve. Someone else does the review. [Tests](../tests/test_people.py) |
| The switch for "stop everything" did not stop documents and notes | It does. [Tests](../tests/test_people.py) |
| Callbacks that always say the same, and a limit of one second, passed the release gate | Two new lint rules. [Tests](../tests/test_lint_declarations.py) |
| A new version of a capability made an honest repeat look like an error | The version does not count in the comparison. [Tests](../tests/test_repeats.py) |
| After a run had ended, a write answered "may have happened". Nothing had | It answers with a plain refusal. [Tests](../tests/test_repeats.py) |
| Two servers with one session each had the whole budget | They share it, in the store. [Tests](../tests/test_repeats.py) |

Four of these are not ways in: the read that never finished, the yes that could not be renewed, the new version
and the ended run. There the guard blocked honest work or gave a wrong answer. People switch off a guard that
stops good work, so we count them as holes too.

We took this short list as a sign that little was left. It was not:
[what the security team found](what-the-security-team-found.md).
