# Testing the skills

One clean app and small faults. `base/` is the claims desk of a fictional insurer. For each skill
`answer_key.json` lists four cases. One is the clean app. Each of the others changes one thing.

| Case type | Per skill | What it tests |
|---|---|---|
| fault the script must catch | 2 | the deterministic half |
| fault the script cannot catch | 1 | the agent's judgement |
| clean twin | 1 | false alarms |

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

Write down the date and the model, also when the result is bad. Nothing has been run yet.

| Date | Model | Skill | Script faults named | Judgement faults named | Clean twins left alone |
|---|---|---|---|---|---|
