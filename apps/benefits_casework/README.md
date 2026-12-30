# Benefits casework

A reference application for a US federal civilian agency. It helps a caseworker read a case, ask for missing evidence and prepare a decision. It never makes the decision.

**Who it is for:** a team that builds an assistant around a benefits, licensing or claims process, and the privacy, records and legal staff who must agree to it.

```mermaid
flowchart LR
    person[Claimant] -->|application, documents| case[(Case system)]
    worker[Caseworker] --> agent[Casework agent]
    agent -->|proposes| guard{{Transaction guard}}
    case -->|facts| guard
    privacy[(Privacy office registers)] -->|facts| guard
    ai[(AI governance file)] -->|facts| guard
    guard -->|waits for| official[Deciding official or privacy officer]
    official -->|signed yes or no| guard
    guard -->|only then| effect[Notice sent, record released]
    guard --> evidence[(Evidence)]
```

| Capability | Tier | What it does | What must be true |
|---|---|---|---|
| `case.read` | R1 | Reads the parts of one case that the purpose needs | The case belongs to this person. Protected values arrive as tokens |
| `evidence.request` | R3 | Sends the standard letter for missing evidence | A current Privacy Act statement is in use. At most 3 letters in 30 days |
| `determination.draft` | R2 | Files a draft and its notice | Grounds come from the program's list. No personal trait, no raw match result |
| `determination.withdraw_draft` | R2 | Takes a draft back. It stays in the file, marked | The notice was not sent yet |
| `determination.issue_adverse` | R3 | Sends a notice that denies, reduces or ends a benefit | The notice states reasons and appeal rights and gives enough time. Any computer match was checked by a person and the time to contest it is over. A deciding official reads the letter itself, approves it, and it goes out over their name |
| `record.release` | R3 | Sends part of a record to an outside party | A Privacy Act condition covers this person and this recipient. A privacy officer approves. The disclosure is accounted for |
| `benefit.terminate` | R5 | Would stop payments at once | Always refused |

## Run it

```
PYTHONPATH=src python -m apps.benefits_casework.scenarios
PYTHONPATH=src python -m pytest tests/test_app_benefits_casework.py
```

`intake.toml` is the page an owner would agree to, `policy_cases.json` is who gets a yes and who
gets a no, and `attacks/` tries to break the promises. The skills in `skills/` check all three.

A sent letter cannot be undone. W-1 waives the usual R3 vote through 30 June 2027.
Step-up sign-in and an attested workload still apply. Each item must still be missing
from the case when the letter goes out. A supervisor decides when the waiver ends.

Each review run has its own letter key. The latest letter for the claimant and case
starts a 30-day response period. A notice of nonreceipt names that letter and needs
an item still missing after the period. An income notice must cite the income record
and the amount must exceed 900 per household member. These are invented rules.
Only reductions and endings mention how to keep an existing benefit during appeal.

Seven short scenes show what was tried, what happened and why. Three to look at first: a decision with no proper notice, a computer match nobody checked, and an uploaded letter with hidden instructions.

## Three ideas worth copying

**A routine use is not everyday use.** In the Privacy Act it means a published disclosure to someone *outside* the agency. Here it is its own purpose. Casework cannot turn into it.

**The check looks at the case, not at what the agent says about it.** An unchecked match blocks the decision even when the draft leaves the match out.

**Approving a number is not approval.** The deciding official is shown the text of the letter, not its id. If the text changes before it is sent, the approval no longer counts.

The agent is told only that something is not permitted. The reasons in the scenes come from protected evidence, read the way an operator would read them.

The linter waiver in `capabilities.py` covers drafts. They touch a file used by later checks. An official decides whether to issue the notice.

## What this does not do

- It does not hold a hearing, decide an appeal or judge whether a routine use really fits.
- It issues the notice. The payment system must still wait for the effective date and must stop the change when an appeal asks for the benefit to continue.
- It has no way to grant a benefit. A favourable draft goes back to the caseworker.
- The word check for personal traits is a backstop. It misses careful wording and proxies such as a postcode.
- Injection screening helps. The real protection is that text in a document holds no authority.
- The periods here (15 days of notice, 30 days to contest, 60 days to appeal) belong to an invented program. Take yours from your own rules, with counsel.

## What is invented

The agency, the program, every person, case, notice, recipient and number. A fresh
sample file has an assessment for 365 days from its clock. W-1 and the use case
still have their own review dates. The offline judge knows two phrases.

The in-memory bureau uses one lock for its writes. A new platform can use the
same bureau. A process restart loses it. In a real case system, record the dated
letter, check current rights and write the outcome in the system's own transaction.
A lock in this Python process cannot protect a separate service.
