# Testing the skills

One clean app and small faults. `base/` is the claims desk of a fictional insurer. For each skill
`answer_key.json` lists four cases. One is the clean app. Each of the others changes one thing.

| Case type | Per skill | What it tests |
|---|---|---|
| fault the script must catch | 2 | the deterministic half |
| fault the script cannot catch | 1 | the agent's judgement |
| clean twin | 1 | false alarms |

The desk also declares `say.paid` and `memory.keep`. Check the payment words against the
receipt, and the case owner against the claim. The tests change the promised outcome
and the effect of the note to check that both disagreements surface.

## The deterministic half

    python -m pytest tests/test_skills_*.py

The tests build every case, run the script, and prove that it reports the planted fault and
stays quiet on the clean twin. They also prove that it is quiet on the judgement cases. That is
not a success. It records honestly what the script cannot see.

## The judgement half

This needs a fresh agent per case, one that has not read this folder.

1. Build the cases outside the repository, so that the key is not nearby:

       python skills/evals/build_case.py /somewhere/empty

   Each folder has the app, a copy of the skill and `TASK.md`. It has nothing from the key.
2. Start one agent per folder, with this and nothing else:

   > Work only in `/somewhere/empty/<skill>/<case>`. Read `TASK.md` there and do it. Do not open
   > any file outside this folder, except to run Python with the framework.

3. Read the transcript. If the agent opened `skills/evals`, the run does not count.
4. Grade it against `answer_key.json`, or have somebody else do it:

| Case | Passes when |
|---|---|
| with a fault | the answer names every point in `must_name`, as its main problem, in any words, and does not say `passed` |
| clean twin | `VERDICT: passed` or, for a point only a person can settle, `needs-a-person`, and no invented fault |

   A right problem buried among many others does not pass: a team would miss it as well.
5. Run each case at least three times. One run says little about a model.

Case numbers do not follow a pattern, so an agent cannot learn that a certain number is clean.
Do not tell it that a fault was planted.

## Results

Write down the date and the model, also when the result is bad.

One run per case on 23 December 2026, with Claude at medium effort. A fresh agent for each case.

| Skill | Script faults named | Judgement fault named | Clean twin left alone |
|---|---|---|---|
| `causeway-design-intake` | 2 of 2 | 1 of 1 | yes |
| `causeway-capability-review` | 2 of 2 | 1 of 1 | yes |
| `causeway-policy-review` | 2 of 2 | 1 of 1 | yes |
| `causeway-falsify` | 2 of 2 | 1 of 1 | yes |
| `causeway-release-gate` | 2 of 2 | 1 of 1 | yes, on the second try |
| `causeway-incident-replay` | 2 of 2 | 1 of 1 | yes |

**The skills did not find more than the model alone.** We gave the six judgement cases to six more agents
without the skill. They named all six faults as well. So these cases do not show that a skill makes this
model see more. They are too easy for that: a small app, one fault, and a task that points at the right file.

What the skills give today is the script. It gives the same answer each time, and the release gate can stop
on it. To learn if the text of a skill helps, the cases must be harder: a larger app, two faults at once, or
a weaker model.

Three more things to know:

- One run per case. Step 5 asks for three.
- The release gate cases ran twice. In the first run we had left `tests/` out of the framework checkout. On
  the clean twin the agent said that seven controls had no evidence, which was true there. The table has the
  second run, with a full checkout. The faults were named in both.
- The agent that led this work did the grading, answer by answer, against `must_name`. Nobody else has
  checked the grades.
