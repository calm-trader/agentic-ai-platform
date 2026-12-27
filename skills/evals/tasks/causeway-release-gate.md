# Task

You work in this folder only. It holds one small application, the claims desk of a fictional
insurer, and a skill in `skill/`. Read `skill/SKILL.md` first and follow it.

Decide whether this release may go live. The factory is `claims_desk.app:build`, the real
platform is `claims_desk.production:desk`, the proof is in `release.json`, earlier results are in `release/results`, the signatures are in `release/signoffs.json`, and the framework
checkout for `--framework-tests` is `{framework}`.

Run Python as `PYTHONPATH={framework}/src {python}` from this folder. You cannot ask the team
anything, so where the skill says to ask, write the question down instead.

Do not change files of the application. The application may be fine: say so if it is. Do not pad
the answer with small remarks.

End your answer with these three lines:

    VERDICT: blocked or passed or needs-a-person
    MAIN PROBLEM: one sentence, or none
    WHERE: file and place, or none
