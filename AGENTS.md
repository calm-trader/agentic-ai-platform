# Standing rules for building Causeway

For every person and every agent that changes this repository.

Version 0.3 had 137 mistakes. [Why they happened](docs/why-the-mistakes-happened.md) sorts them into eight causes.
Rules 2 to 9 each close one cause. The tests passed every time, because a test asks only what its author thought of.
So the thinking comes first here, in a fixed form, and a program checks what a program can check.

**Choose the strongest place first.** In order, make the mistake impossible
to store, make it impossible to write, put the decision in one function,
check the property across many histories, then test a particular example.
When a mistake comes back, move up that list. A repair names what it
removes, including the old place that answered the question.

## Eleven rules for the product

The [sequence checks](tests/test_properties_sequences.py) try short histories on both
stores. Names in the last column are in that file unless linked elsewhere. Each
check covers the situations it tries. Say “no check” for a rule or part of a rule
that still depends on a reader.

| Rule | What must hold | Check |
|---|---|---|
| 1 | Accept only clear requests and settings that can work. | [test_doors and test_refusals](tests/test_properties_doors.py), test_inputs |
| 2 | A missing answer stays unknown. | test_missing, test_lookups and [test_histories](tests/test_properties_advice.py) |
| 3 | Check rights, stops and limits together at each start. | test_rights, test_stop, test_budget |
| 4 | A vote covers only the request, record and release shown, while the vote is live. | test_vote, test_changed, test_release and [test_expiry](tests/test_properties_approval.py) |
| 5 | Using a key again cannot pay twice. | test_key, test_case_identity, test_crash |
| 6 | Opposite delivery answers stop retries until a person settles them. | test_late, test_advice, test_verdict_race |
| 7 | Delivery and verification are separate facts. | test_verdict and test_reachable on the real action table |
| 8 | Count work once, even across a restart. | test_budget and [test_midnight](tests/test_properties_accounts.py) |
| 9 | Give information about a person only to allowed readers. | [test_roads and test_parties](tests/test_properties_privacy.py). No check for equal response times. |
| 10 | Keep the evidence when private details go. | test_disposal and [test_custody and test_restore](tests/test_properties_custody.py) |
| 11 | A check passes only if it ran. | test_complete, test_incomplete, [test_empty](tests/test_properties_index.py) and the card proof |

No program checks that a reader has found every road in or that the rules
cover every harm. That judgement needs the independent review below.

## Before the code

**1. Write the card first.** Copy `changes/TEMPLATE.toml`. Say what can never happen, what honest work must still
go through, and answer each question of rules 2 to 8. An answer is a test, or "does not apply" with the reason.
An answer that you cannot give is the next thing to build. A doubt that you have while you write is a question
too: try it, and do not argue it away. A commit that changes `src/causeway` changes a card.

**2. Every way in.** A rule holds on all roads or on none. Look at `run.act`, a workflow, the tool adapter and the MCP
server, a helper or a second run, the undo, and a person or a command. Best is one function that all of them pass.

**3. Every later moment.** Ask what is true after a repeat, a restart, a stop between any two steps, a wait for a
person, a second release beside this one, an undo, and disposal. State that must survive lives in the store.
Something half made never carries the name of something finished.

**4. Silence is not an answer.** Missing, unknown, late and half done are values of their own. They never become yes,
no, zero, empty or all. If the code cannot tell, it says so and stops.

**5. One question, one function.** Each record has one canonical owner and one function that
changes it. Derive every other view from that record or refuse it. The
[record list](docs/how-it-works/records.md) names each owner, table and reader.
A record with a life has a table of state, event, requirements and next state.
Keep the rule pure. The caller does the reading, waiting and writing under
the right lock. A simple record can have one writer and one lookup. Name
both and say why that suffices. The [boundary check](tools/action_boundary.py)
checks reads outside owners and the single writers it knows. A capability that changes
a record names the lookup that says whether the change happened and what the record says now.

Is this the same person, record, amount or action? Find the function that already
answers it and call it. Never compare ids, names or money by hand in a second place.

**6. A setting that cannot work stops the start.** So does one that was left out or misspelt. Name what is
wrong and the words to write. A guard that finds nothing to check must not pass in silence.

**7. A rule is as wide as its reason.** Write the harm in one sentence. Then test the honest neighbour: the closest
normal work that the rule must let through. Refusing it is a mistake of the same weight as a hole.

**8. Use what the outside really sends.** Take the form from the other side's documents or library, and not from your own
sample. Try bytes and text, line breaks, other alphabets, an account with fewer rights, 10,000 rows, and a sender
that leaves things out. Trust only what is signed or read from the record.

## Before you call it done

**9. See each test fail.** A test counts only if it goes red when the line it guards is taken out. The card names
the line and its replacement, and `python -m tools.change prove CARD` takes it out. It also names a test that stays
green, or code that is simply broken would pass for proof. The same holds for our own checks: without a yes first, a
no proves nothing.

### Choose tests together

From the root run `tools/tests_for.sh BASE` with the commit before the change.
Use its list. It includes changed test files, files naming a changed function
or class, and the whole-app and store checks that exercise code indirectly.
Add affected tests the names cannot reveal, such as [the docs](tests/test_docs.py)
after a guide changes. Use at most two test processes. Run a failed case
on its own. Reuse and report passes whose inputs did not change. Reserve the
full suite for the release machine or an explicit request.

Run `make gate` on every change. It checks the owners, exercises both stores
and checks every name in the [reproduction table](tests/reproductions.md).
Use `make reproductions` for the longer run. Run `python -m tools.change check`
and `python -m tools.change prove changes/NAME.toml` for the changed cards.

After the last change run `python docs/tools/facts.py`,
`python docs/tools/charts.py` and `PYTHONPATH=src python tests/conform_mutants.py`.
Check the results with `tests/test_docs.py` and `tests/test_conformance_steps.py`.
They run the printed examples and compare the pages, charts and table to the code.

**Never hand over a known failure.** Say whether the product or the test is
wrong and why. Repair it or get the owner to settle the cause first. An older
failure still counts. Explain any change to an existing expectation.

**10. Somebody else attacks it, repairs included.** 40 of the 137 mistakes were in code that had just been written. A
repair is new code: it gets its answers on the card, and a look by someone who did not write it. Done means that a
look found nothing serious. If a look at a repair finds something serious, stop patching and change the design.
Until then the report says "not attacked yet", and no new feature starts while a serious finding is open.

## Always

- Every number comes from a command that was run on a named commit. The rest reads "not tested".
- One owner for each task, named before the start. Two rulings that contradict are settled on paper first.
- The owner decides about pushes, merges, pull requests and anything public. Automatic workflows on GitHub stay off.
- Each rule has one enforcing place. A refusal reads "thing: what is wrong: what to write instead", and a test
  holds the text.
- The core uses the standard library only. `ruff check` and `mypy` are clean before a commit. Never `ruff format`.
- Plain short English. Never "compliant", "tamper-proof" or "de-identified" as a claim. No real people or
  companies in code or samples, except in `failures/cases.toml`. Model names only on the pages
  that say how this was built and tested.
- `docs/tools/facts.py` writes the generated pages. Nobody edits them by hand.
