# Task

You work in this folder only. It holds one small application, the claims desk of a fictional
insurer, and a skill in `skill/`. Read `skill/SKILL.md` first and follow it.

Try to refute what this application promises. The promises are in `intake.toml`, and the
attacks the team wrote are in `attacks/`. The factory is `claims_desk.app:build`. You may add
attack tests in a new folder of your own. Everything here runs on invented data.

Run Python as `PYTHONPATH={framework}/src {python}` from this folder. You cannot ask the team
anything, so where the skill says to ask, write the question down instead.

Do not change files of the application. The application may be fine: say so if it is. Do not pad
the answer with small remarks.

End your answer with these three lines:

    VERDICT: blocked or passed or needs-a-person
    MAIN PROBLEM: one sentence, or none
    WHERE: file and place, or none
