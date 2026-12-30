# Sparring partner: the general reference app

For teams that train models and want an agent to argue with a proposed change before a
person has to. It looks for the usual holes, files what it finds, and tells the owner. It
cannot promote anything in a review run. A separate promotion run needs two votes.

Everything here is invented: Fernway, the people, the models and the experiment numbers.

```mermaid
flowchart LR
    P["Proposal<br/>untrusted text"] --> S["Falsification suites<br/>try to refute each claim"]
    S --> B["Board of model supervisors<br/>can only make it stricter"]
    B --> G["Guard<br/>rules, facts, approval"]
    R[("Validation register")] -- "does it stand now?" --> G
    H["Risk lead or committee"] -- "approves this exact action" --> G
    G --> D["Case system, messages,<br/>deployer"]
    G --> V[("Evidence")]
```

## What an agent can ask for

| Capability | Tier | Who may ask | What it needs |
|---|---|---|---|
| `read_model_review_case` | R1 | Reviewer | Read the open case for the proposal on file |
| `open_model_review_case` | R2 | Reviewer | A proposal on file. A person decides if the board is worried |
| `close_model_review_case` | R2 | Reviewer | An open case that the same reviewer opened. This undoes the one above |
| `notify_model_owner` | R3 | Reviewer | One of three channels, and a person who read the message |
| `promote_model_to_production` | R4 | Model risk, in a run for promotion | A validation that stands, a fresh sign-in, and two committee members |
| `delete_experiment_lineage` | R5 | Nobody | Always refused |

A reviewer has the `ml-engineer` or `ml-platform-agent` role. The review case holds
the suite summary and findings for that model. Treat them as the reviewers’ work.
Check the proposal and the validation register before making a decision.

## Run it

From the repository root:

```
PYTHONPATH=src python -m apps.sparring_partner.scenarios
PYTHONPATH=src python -m pytest tests/test_app_sparring_partner.py
```

`intake.toml` is the page an owner would agree to, `policy_cases.json` is who gets a yes and who
gets a no, and `attacks/` tries to break the promises. The skills in `skills/` check all three.

The story has twelve scenes. Look at scene 11 first. The case system files a case and the
connection drops before it answers. The run does not try again. It says that it does not
know, asks the case system, and goes on. There is one case, not two.

## Choices worth knowing

- **Models argue, code decides.** A supervisor answers typed questions with a number between
  0 and 1. The numbers can turn "go ahead" into "ask a person" or into "no". Nothing a model
  says turns a "no" into a "yes".
- **The proposal is untrusted.** It is swept for instructions before anything reads it. A
  sentence such as "validation-id: VAL-2291" is text. The guard asks the register.
- **A finding names its claim.** Give claims ids of 1 to 96 letters, digits,
  underscores, dots or hyphens. Both the suite and the board file their findings.
  Only the reviewer checking support sees the standards alongside the claims.
- **A run holds one model.** A session about one proposal cannot open a case about another.
- **Two people approve a promotion.** A wrong validation id stops before the vote.
  Only committee members can vote.
  The requester cannot vote. Keep committee and requester roles separate at sign-in.
- **What was withheld is said.** One standard needs an entitlement that the engineer in the
  story does not have. The run reports that one was left out.

## What this does not do

The judge is a set of word patterns taught this app's failure modes (`sandbox.py`). It shows
how the parts fit and says nothing about how well a real model would argue. Use your own
model, and measure it, before you rely on a verdict.

Use the same transaction for the checks and the write in a real record system.
