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

## Version 0.3: three more reviewers

After three rounds of the [improvement loop](what-the-self-improvement-loop-found.md) the owner asked for
a security team once more. Three Fable agents took one part each: money and releases, the
people who decide, and what the agent reads. They reported 16 problems. Seven were serious.

| What could happen | What holds now |
|---|---|
| **Serious.** Somebody changed an account to their own and at once to a third, then undid the last step. The next payment went to them without a warning | A possible restoration warns for 72 hours. The earlier warning still stands |
| **Serious, honest work.** A release could not go back after a new capability had been added | It can, under a new version, as long as nothing was counted under a new name |
| **Serious.** Workers of an old release went on with the old limits | At the [switch](guides/releases.md#switch-versions), the store blocks new effects under old rules. The protected reason is `stale_code`. |
| **Serious.** A sandbox with the real broker acted on real records without the production checks | It does not start |
| **Serious.** A clerk could approve a payment to themselves that a colleague had asked for | The guard checks [who the action names](how-it-works/decision.md). Use `names_party=False` only for data such as a count |
| **Serious.** A direct search passed by the rules and the stop switches | There is one way to search, and it asks both |
| **Serious.** A tool answer carried an instruction in characters that no reviewer saw | They are taken out and counted |
| Whoever approved a change of address could approve the payment that followed it | They cannot |
| An old name moved to `retired` while its successor was still here, and a limit started at zero | The start is refused |
| An answer that came after the session hour of the tool server was lost | Sign in again to finish the same request |
| A deny rule for a misspelled role loaded and matched nobody | The start is refused |
| One name in small and in capital letters was two people, with two votes | One person in any spelling. An id that mixes alphabets is refused |
| One person could approve hundreds of requests in a minute | 60 an hour, or what you set |
| A reference from another system showed a hidden value on the receipt | It is masked |
| **Honest work.** A soft hyphen from a web page stopped a letter | It is dropped |
| A reviewer could not see which page had put an idea in the agent's head | The packet and the note list what was read |

[Tests for people and text](../tests/test_security_team.py) · [Tests for releases](../tests/test_old_and_new_release.py)

Then a fourth reviewer attacked these repairs and found eight mistakes in them, two of them serious.

| What the repair got wrong | What holds now |
|---|---|
| **Serious.** One old worker that restarted took over, brought the old limits back and stopped all new workers | It warns and can settle earlier calls. Going back needs a new version of the app |
| **Serious, honest work.** A manager named in a request could not decide it, and the only switch let the employee decide too | `decider_arguments` lists the argument that names the manager |
| **Honest work.** A verifier that asked again later got the masked reference and said that the action had failed | It gets the real one |
| The undo of an undo put a bad address back without a warning | It counts as a change |
| **Honest work.** A database row in an answer turned a finished action into an unknown one | It is read like any list |
| After 21 more pages, the packet no longer named the first. A recalled note named none | The first ten and the last ten are shown, and the pages behind a note |
| **Honest work.** A mail address with a Cyrillic name and a Latin domain could not sign in | Only a mix within one word is refused |
| **Honest work.** The framework itself cannot go back to an older version on the same store | A change of store format [needs a new file](guides/take-it-to-production.md#when-you-take-a-newer-version). Going back needs the old file and the old Causeway |

These last repairs were attacked later, in the [reviews before this version](#the-reviews-before-this-version).

### Three features for production

A stand-in for a model that fails, signed webhooks and a backup came next. One reviewer attacked them and
found seven mistakes. Two were serious.

| What could happen | What holds now |
|---|---|
| **Serious.** A backup job that was stopped left a copy with nothing switched off. Restored, it could pay again | The copy gets its name only when it is switched off and checked |
| **Serious.** A sender did not sign the event id. With a new id, one captured delivery acted again and again | For such senders the key comes from the signed body |
| **Honest work.** A repeat after an approval did not find the request that waited | The guide opens the run with `run_id_for` |
| **Honest work.** Headers as some web servers give them were refused | They are read in every usual form |
| With every model down, each call paid for each model | It pays for one failure |
| **Honest work.** An account with read rights could not back up a store at rest | It can |
| **Honest work.** A damaged store could not be copied | It is copied, and the command says that it is damaged |

A [trial of the new rules](why-the-mistakes-happened.md#one-trial) on the same three features found more. The
serious one: a backup that was put in place beside the old `-wal` file lost its switch. Now it does not start.

[Tests](../tests/test_webhook.py) · [More tests](../tests/test_backup.py)

### The reviews before this version

The [standing rules](why-the-mistakes-happened.md) ask that somebody else attacks each change, repairs included,
until a look finds nothing serious. This is what that took for the repairs above and the open points after them.

| Look at | Serious | What changed |
|---|---|---|
| The repairs of the security team | 2 | Repaired |
| Those repairs | 4 | No more patches. A reference is saved once, and address changes are read from the history |
| The new design | 3 | The rule that worked out which address is current went out. Any change or undo within 72 hours warns |
| The stricter rule | 17, most of them older | One stored answer says whether two ids are the same party |
| That answer | 13 | Old and new versions of Causeway no longer share a store |
| An upgrade of the store | 1 | It forgot what an erased record still says. It went out, and a new version starts with an empty store |
| The result | 2 | One person with two spellings of their id could approve their own payment. People got their own comparison |
| That repair | 1 | It blocked staff with ids such as `clerk-01`. One function now chooses the comparison for each limit |
| That function | 0 | |
| The open points, the example applications and MCP | 1 | A payee in a text field was compared with nobody |
| That repair | 1 | Two strangers who share `channel=phone` were tied together. The framework no longer guesses: [the declaration says which arguments name a party](guides/build-a-capability.md#which-values-need-protection) |
| The declaration | 0 | |

An agent of one vendor made the looks up to the store upgrade. Its provider's safety filter stopped that last one, and an agent
of the other vendor finished a part of it and made all the later looks. Nobody has looked one by one at 13 of the 26
[cards](../changes): they say "not yet".

The example applications had real holes, and people copy examples. The clinic opened a full record on
partial consent. The bank could send a wire after a hold. The benefits office showed a person somebody else's
case. All three now ask again at the moment of sending.

## What this does not show

These were AI agents, and all of them were given the same threat model to read. No outside firm has tested the
code. The packages it uses were checked only for known problems in the versions that are named. Nothing
was tested against a real identity provider, a real model or a server database. The list of what stays open is in
the [threat model](threat-model.md#what-is-left). If you find a hole, please send a small failing example.
