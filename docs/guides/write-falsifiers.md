# Write falsifiers

| Result | What to do |
|---|---|
| Survived | Keep checking the other conditions |
| Refuted | Investigate the finding before continuing |
| Inconclusive | Send the question to a person |

**For:** the people who know how things go wrong in your field.
[Up: all pages](../index.md) · Why it works this way:
[decision 0003](../decisions/0003-falsification-over-confirmation.md) · Used in: [the sparring
partner](../../apps/sparring_partner/falsifiers.py)

A **falsifier** is one question about one way in which a claim could be wrong. A **suite** is a list of
them. A model answers each question with a probability. The suite reports `survived`, `refuted` or
`inconclusive`. It never says "correct".

## The one rule

**Write each question so that "yes" is bad news.**

| | |
|---|---|
| Not like this | "Is the evaluation split clean?" |
| Like this | "Is there evidence that evaluation data overlaps with training data?" |

A model that is asked to confirm tends to confirm. A question the wrong way round looks like a check and is
none.

## One falsifier

```python run
from causeway.judgment import default_judge
from causeway.verify import FalsificationSuite, Falsifier, Severity

RELEASE_LETTER = FalsificationSuite(
    id="release_letter",
    description="Ways a letter to a patient can go wrong",
    falsifiers=(
        Falsifier(
            id="gives_medical_advice",
            claim="The letter gives no medical advice",
            question="Does the letter tell the patient to start, stop or change a treatment?",
            criteria={
                "true": "It names a drug or a dose and says what to do with it",
                "false": "It repeats an existing order, or says whom to call",
            },
            threshold=0.3,
            severity=Severity.BLOCKING,
            rationale="Only a clinician may do this, and patients act on letters.",
        ),
    ),
)
report = RELEASE_LETTER.run(default_judge(), {"letter": "Your visit on Tuesday is confirmed."})
print(report.verdict, "after", len(report.findings), "question")
```

```text output
survived after 1 question
```

Inside an application use `run.falsify(suite, state)`. It goes through the model gateway, counts against the
budget and leaves an event. The offline judge knows a few phrases, so this only shows how it fits together.
Test the questions with your own model and with letters you have already judged.

| Field | How to fill it |
|---|---|
| `claim` | One sentence that could be false. If you need two, write two falsifiers. A reviewer reads it |
| `question` | About one thing. "Are there problems with the letter?" gets a number that means nothing |
| `criteria` | Where the line is. Most arguments between a check and a reviewer are about the line |
| `threshold` | From the damage. A one in three chance of a wrong dose is too much. A missing footnote is not |
| `severity` | `BLOCKING`, `CONCERN` or `ADVISORY`. How bad it is in your field |
| `rationale` | Why this matters. People read it. The model does not see it |

If a suite blocks for small things, people stop reading it.

## What a result does

It is a signal, so it can only make the answer stricter. A refuted claim raises the concern of the review
board, and the guard may then stop or ask a person. A claim that survived opens nothing.

`inconclusive` means that the answer was too close to call. Send it to a person, and never count it as a
pass.

A board in this framework is a group of **model supervisors**. They criticise. They cannot approve.

## Make it grow

After every incident ask: which question would have caught this? `extend` gives you a new suite with that
question added. Write the date and the reason next to it.

## What it cannot do

It covers only the failures that someone wrote down. The answers come from a model, and a model can be wrong
or be steered by the text it reads. That is why a falsifier can never allow an action.
