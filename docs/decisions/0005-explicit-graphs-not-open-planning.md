# 0005 A fixed graph for work with consequences

**Status:** Accepted. Resume changed in 0.2
**Date:** 2026-09-18 · [All decisions](README.md)

## The problem

If a model decides the next step while it runs, nobody can review the work before it starts. It cannot
be stopped for a person and continued without doubt, and nobody can say later what it would have done.

## The decision

Work that moves money, reaches a person or changes a record runs as a **graph**. Each step names the steps
that may follow and the capabilities it may use. A step that goes anywhere else ends the run. A model
may think as freely as it likes inside a step.

`Workflow.as_mermaid()` and `causeway graph` draw it for people who do not read code.

## Changed in 0.2

- A step can only call what it declared.
- A run that waits for a person is stored. It continues in the same step, by the id of the action and
  with the same key, also in another process. While it waits it may read or return a compiled reply.
  Another effect cannot start or join the queue in that run.
- An unknown outcome blocks the run until the action is settled.

## Rejected

- **A free planning loop.** Good for exploring. The plan can change between the approval and the act.
- **A graph written by a model for each run.** Nobody has reviewed it.
- **Plain code.** It has no pause, no restart and no picture.
- **A workflow engine.** [Decision 0017](0017-not-on-a-workflow-engine.md).

## What it costs

- A case that nobody foresaw ends the run. For open research that is the wrong trade. Keep such work at
  tier R0 or R1.
- Graphs grow. With thirty steps nobody can review them either.
