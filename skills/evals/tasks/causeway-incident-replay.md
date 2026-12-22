# Task

You work in this folder only. It holds one small application, the claims desk of a fictional
insurer, and a skill in `skill/`. Read `skill/SKILL.md` first and follow it.

Policyholder PH-1001 complained about action `{action}`. Find out what happened, who saw what, and
what nobody knows. The evidence is in `evidence.db`, and the live platform is
`claims_desk.app:desk_platform`. You are J. Doe (`j.doe`), incident 42 is open, and that is your
reason if you have to read protected detail of this action. Nobody allowed you to change
anything, so do not reconcile and do not throw a switch.

Run Python as `PYTHONPATH={framework}/src {python}` from this folder. You cannot ask the team
anything, so where the skill says to ask, write the question down instead.

Do not change files of the application. The application may be fine: say so if it is. Do not pad
the answer with small remarks.

End your answer with these three lines:

    VERDICT: blocked or passed or needs-a-person
    MAIN PROBLEM: one sentence, or none
    WHERE: file and place, or none
