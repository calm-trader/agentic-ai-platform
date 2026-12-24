# 0004 A board of model supervisors, added up by code

**Status:** Accepted
**Date:** 2026-09-18 · [All decisions](README.md)

## The problem

After many small checks something has to add them up. If a model does it, all the old problems are back:
one number, one dominant concern, and an attacker who can argue with the summary.

## The decision

Several **model supervisors**, each with one concern and its own questions. They do not see each other's
answers. A plain function adds them up:

1. If a member with a veto at this risk tier blocks, that decides.
2. Otherwise a weighted mean, but never lower than the highest worry of a member that named a finding.
3. Little confidence, or strong disagreement, goes to a person.

The result is two signals, `board_concern` and `board_confidence`. The board allows nothing. Its
members are models. They are not supervisors or principals in the sense of any financial rule, and
they cannot vote on an approval.

## Rejected

- **One judge.** See the problem.
- **A majority.** One member found an injection. Four others were looking at something else. They must not
  win.
- **A plain mean.** This was our first version, and it was wrong: five quiet members averaged one real
  finding away. A test keeps rule 2 in place:
  [`test_supervisors.py`](../../tests/test_supervisors.py).

## What it costs

- One model call for each member. So it is for actions with consequences and not for every read.
- Weights and limits have to be set, and badly set ones fire all day or never.
- A member for a concern that nobody owns has nothing useful to say.
