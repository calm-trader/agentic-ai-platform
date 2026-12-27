# Standing rules for building Causeway

For every person and every agent that changes this repository.

Version 0.3 had 137 mistakes. [Why they happened](docs/why-the-mistakes-happened.md) sorts them into eight causes.
Rules 2 to 9 each close one cause. The tests passed every time, because a test asks only what its author thought of.
So the thinking comes first here, in a fixed form, and a program checks what a program can check.

**The goal.** A mistake that cannot be written needs no guard. Take the strongest place that works:
1 it cannot be written, 2 it is refused at the start, 3 it is refused when it runs, 4 it is only detected.
When the same kind of mistake comes back, do not repair it again in the same place. Move it up one step.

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

**5. One question, one function.** Is this the same person, record, amount or action? Find the function that already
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
