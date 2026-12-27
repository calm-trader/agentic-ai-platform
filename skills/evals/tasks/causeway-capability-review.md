# Task

You work in this folder only. It holds one small application, the claims desk of a fictional
insurer, and a skill in `skill/`. Read `skill/SKILL.md` first and follow it.

Review the capability `claim.pay` in `claims_desk/capabilities.py`. Compare its effects with `intake.toml`. The factory is
`claims_desk.app:build`. Everything here runs on invented data, so you may call its code.

Check which receipt supplies the amount in `say.paid` and what a case note can prove.

Run Python as `PYTHONPATH={framework}/src {python}` from this folder. You cannot ask the team
anything, so where the skill says to ask, write the question down instead.

Do not change files of the application. The application may be fine: say so if it is. Do not pad
the answer with small remarks.

End your answer with these three lines:

    VERDICT: blocked or passed or needs-a-person
    MAIN PROBLEM: one sentence, or none
    WHERE: file and place, or none
