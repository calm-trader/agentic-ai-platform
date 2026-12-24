# What the security team found

**For:** security reviewers, and anyone who wants to know how much a review by AI agents is worth.
[Up: all pages](index.md) · Before this: [what the second attack found, and the
third](what-the-second-attack-found.md)

After three attacks, version 0.2 looked ready to hand over: 3,303 tests passed. The owner then asked for a
security team with models from two vendors. It found about 75 different problems. Fourteen were serious. None was
critical by the team's own scale. But one let a fooled agent walk around a limit, and several needed only a
restart, an unlucky moment or an ordinary mistake in the setup.

| Who | How they worked | Reported |
|---|---|---|
| Six Claude Fable agents | Each played one attacker: a fooled agent, an insider, a data thief, a forger of records, someone outside, and an architect who must accept the product | 52 reports, 45 different |
| Three more Fable agents | Had not written the reports, and tried to disprove each one | 45 hold, 7 hold in part |
| Four Codex agents | Each read one area of the code. Another agent then checked every report, 35 of 39 by running it | 39, and all hold |

Eleven problems were found by both vendors' models. Each side missed most of what the other found.

## The serious ones

| What could happen | What stops it now |
|---|---|
| After a restart, a repeated request returned a stored answer in clear, also to a model that is not cleared for it | A stored answer is masked for the model that asks now. [Tests](../tests/test_guard_last_moment.py) |
| An application started in production with an unapproved model in its catalogue, and could send data to it | Every model is checked at the start, and again at each call. [Tests](../tests/test_review_people.py) |
| The tool server ran an action and then said "Unknown tool". The honest second try did it again | The name is checked before anything runs. [Tests](../tests/test_adapters_mcp.py) |
| A helper that may spend 5 finished an approved payment of 40, by repeating its parent's request | A helper's own limits hold for repeats too. [Tests](../tests/test_guard_last_moment.py) |
| A letter could change between the last check and the sending | The sender gets the text that was approved, and compares. [Tests](../tests/test_guard_last_moment.py) |
| A stricter approval rule did not reach actions that were already waiting | The rule of today decides. [Tests](../tests/test_guard_last_moment.py) |
| The record said that data was disclosed when it was not | It lists what was allowed and given out. [Tests](../tests/test_guard_last_moment.py) |
| The record could name the wrong approver | The names come from the transaction that starts the action. [Tests](../tests/test_guard_last_moment.py) |
| A workflow finished while the outcome of its helper's action was unknown | It waits for helpers too. [Tests](../tests/test_review_people.py) |
| Two workers on one run overwrote each other, and the budget forgot what was spent | A save fails if somebody else saved first. [Tests](../tests/test_review_people.py) |
| `M-1001` written with digits of another script was a new customer, with a new limit | One id has one spelling. [Tests](../tests/test_one_spelling.py) |
| A token turned back into the hidden value when a handler repeated its argument | What came in as a token goes out as that token. [Tests](../tests/test_masking_attacks.py) |
| A document of one case was given to every run that named no case | It is given only to a run that names the case. [Tests](../tests/test_masking_attacks.py) |
| A legal control was reported as "pass" when nothing had tested it on the application | It says "not tested". [Tests](../tests/test_cli_commands.py) |

## The second look

The same two teams then checked the fixes. Every serious problem was closed. In several smaller ones the fix had
covered the example and not the cause: the disposal of old text worked in the process that started it, and
not in a second one. The new code also had mistakes of its own. The team listed 41 more problems, none of
them serious.

Those are fixed too, nearly all with a test that failed first. Four are not repaired but written down, because they
only touch files made by an earlier build, and [nothing migrates between
versions](guides/take-it-to-production.md). Fable's scripts were run once more on the result, and the holes
they showed are closed. No reviewer has read this last round of fixes.

| Still true after the fixes | Where it is written down |
|---|---|
| Two people in one team can both read an approval packet, whatever their role. Your screen has to decide who may | [Take it to production](guides/take-it-to-production.md) |
| A model that may read a value in clear can say it in other words, in a field that no rule forbids | [Threat model](threat-model.md#guessing-a-hidden-value) |
| Someone who can write to the database can start a waiting action, and an anchor does not show it | [Threat model](threat-model.md) |

## What we take from it

- **A short list does not mean that little is left.** The third attack was one agent, and it found 11 small
  things. Ten reviewers with one attacker or one area each then found about 75, on the same code.
- **A second vendor is worth it.** Of about 75 problems, only 11 were found by both.
- **A fix is new code.** It needs the same review as the code it repairs.
- **"Pass" has to mean "tested".** The most awkward problem was in our own checks, which reported a legal
  control as proven without looking.
- **Refusals are part of the result.** The Codex reviewer of the data area declined to look for new weaknesses.
  So that part was attacked by one vendor's models only.

## What this does not show

These were AI agents, and all of them were given the same threat model to read. No outside firm has tested the
code. The packages it uses were checked only for known problems in the versions that are named. Nothing
was tested against a real identity provider, a real model or a server database. The list of what stays open is in
the [threat model](threat-model.md#what-is-left). If you find a hole, please send a small failing example.
