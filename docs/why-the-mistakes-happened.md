# Why the mistakes happened

**For:** whoever changes Causeway, and anyone who wants to know what the reviews taught us.
[Up: all pages](index.md) · The rules that follow from this: [`AGENTS.md`](../AGENTS.md)

Reviewers found 137 mistakes in version 0.3, although the tests passed each time. The pages about the
[loop](what-the-self-improvement-loop-found.md) and the [security team](what-the-security-team-found.md)
say what each one was. This page asks why it could be made at all.

## Eight causes

| Mistakes | Cause | An example | Name in the list |
|---|---|---|---|
| 32 | Nobody asked what is true later: after a restart, a new release, a stop half way, a wait, a deletion | A backup job was killed. Its unfinished copy could pay again | later |
| 21 | A rule was wider than its reason and refused honest work | A limit on money also stopped the reading of a record | width |
| 19 | A rule held on one road and not on the next one | An undo of an address change did not count as a change | ways |
| 16 | A setting that could not work, or was missing, was accepted in silence | A deny rule for a misspelt role stopped nobody | setting |
| 15 | No answer, or half of one, was read as an answer | A lookup found nothing, and the refund was paid again | silence |
| 13 | What comes from outside does not look like our own sample | Headers came as bytes, and every honest delivery was refused | outside |
| 12 | A check, a page or a message claimed something that nothing had shown | A control was tested after the balance was gone. Its no proved nothing | proof |
| 9 | One question was answered in two places, in two ways | `cus-1001` and `CUS-1001` were one customer for the limit and two for the address rule | same |

One agent sorted them, and some fit two causes. The [whole list](../changes/history.tsv) is there to disagree with.

## What the old rules missed

- **They asked for the right thing and checked nothing.** "Fix it in sibling places too" was a rule from the first day.
- **A repair was not treated as new code.** 40 of the 137 were in code that had just been written: 33 in repairs, 7 in
  three new features.
- **The author chose the questions.** The tests were good answers to what the author had thought of.
- **A guard against honest work costs as much as a hole.** Every round of repairs brought new refusals of normal work.

## What holds now

Each change to the source starts with a [card](../changes/TEMPLATE.toml). It asks the questions above, always the same ones, and
an answer is a test or a reason. Then a program does two things that nobody has to remember:

```bash
python -m tools.change check    # check the answers, test names and quoted source
python -m tools.change prove    # run the guard tests before and after the change in a copy
```

The first run must pass. After the change each red test must fail in at least one case. Every green case
must still pass. A skip, a missing case or a broken fixture stops the proof. A reviewer still checks why
the red test failed and whether the green test covers the nearest honest use.

A commit that changes the source without adding or updating a card fails [a test](../tests/test_changes.py).
A later commit can supply the card. It must change the card and put `The card for abc1234` on its own
line in the message, using the first seven characters of the earlier commit.

## One trial

An agent that had not seen the findings got the rules, the card and the three newest features as they were before
their review. A reviewer had found 7 mistakes there. The card led the agent to 5 of them, both serious ones
included, and to 15 more. One of those was serious: a backup that is put beside the log of the store it replaces
lost the switch that holds it back.

It missed two. Nothing on the card asked what a fault costs, so that question was added, with one about values that nobody
signed. When the cards were filled in for the repaired code, `prove` also found a rule that no test
watched.

Then rule 10 was used on these repairs. The agent of the trial, which had not written them, looked four times:

| Look at | Mistakes | Serious | What changed |
|---|---|---|---|
| The repairs | 7 | 3 | A backup has no log of its own until a person turns it on, so a log beside it is known to be foreign. `prove` had taken broken code for proof, and now a second test has to stay green |
| The new design | 5 | 1 | The command that checks a store did not know it. One function now opens a store for every reader |
| That function | 2 | 1 | It read without a lock, and a short job could spoil a backup. It now reads under a lock wherever it may take one |
| The lock | 1 | 0 | One sentence in the guide |

The third mistake was foreseen while the code was written, and argued away. That is why rule 1 speaks of doubts.

That is one trial with one agent, so it shows that the questions lead somewhere and not how often.
[The cards](../changes)

## After the rules

The rules did not end the mistakes. They changed when a mistake is found and what happens next.
In the [reviews before this version](what-the-security-team-found.md#the-reviews-before-this-version) each
repair was attacked by somebody who had not written it, and most rounds found something serious. Three times the
answer was to take a clever part out instead of repairing it once more.

## What this cannot do

A program sees that a question has an answer. It cannot see that the answer is good, and a reason can be wrong. The
eight causes come from mistakes that were found, so a ninth one is missing here. That is why rule 10 stays:
somebody else attacks each change, repairs included.
