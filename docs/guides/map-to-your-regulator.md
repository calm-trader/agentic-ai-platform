# Map to your regulator

**For:** risk, privacy, security and legal. No code needed.
[Up: all pages](../index.md) · Industry pages: [healthcare](../industries/healthcare.md),
[financial](../industries/financial.md), [government](../industries/government.md)

**This is not legal advice**, and using Causeway does not make you meet a law. It gives you controls,
evidence for them, and an honest list of what is left for you. The sources were checked on
<!-- fact:sources.date -->2026-12-22<!-- /fact -->. Rules change. Check them again.

## Three words, used strictly

| Word | Means |
|---|---|
| **Enforced** | The code refuses otherwise. A named check attacks it, and you can run that check on your application |
| **Supported** | The code does part of it, or gives you the data. People do the rest |
| **Organisation** | Software cannot do this. The entry is there so that nobody forgets it |

<!-- fact:controls.summary -->

| Profile | Enforced | Supported | Your organisation |
| --- | --- | --- | --- |
| `healthcare` | 6 | 12 | 7 |
| `financial` | 1 | 18 | 5 |
| `government` | 6 | 15 | 4 |

<!-- /fact -->

If you see a high number under "enforced" in any product, ask what was tested. Here the largest part
is "supported", because most of what a regulator asks for is done by people.

## Get the list for your application

```console run
$ causeway controls --app apps.benefits_casework.app:build | cut -c1-110 | sed -n 1,16p
US federal civilian agency, version 2026.12

control      coverage      status               checks                                                        
--------------------------------------------------------------------------------------------------------------
GOV-AI-01    supported     in_force             CW-FACT-01, CW-FACT-04                                        
GOV-AI-02    supported     in_force             CW-EV-01, CW-OPS-01                                           
GOV-AI-03    enforced      in_force             CW-HUM-01, CW-HUM-02, CW-HUM-03, CW-HUM-06, CW-HUM-07, CW-OPS-
GOV-AI-04    supported     in_force             CW-FACT-01                                                    
GOV-AI-05    organisation  in_force             -                                                             
GOV-AI-06    supported     in_force             -                                                             
GOV-PA-01    enforced      in_force             CW-FACT-01, CW-FACT-04, CW-POL-06, CW-HUM-01                  
GOV-PA-02    supported     in_force             CW-POL-06, CW-FACT-01                                         
GOV-PA-03    supported     in_force             CW-EV-04, CW-FACT-01                                          
GOV-PA-04    supported     in_force             CW-FACT-01, CW-FACT-04, CW-DATA-03                            
GOV-PA-05    supported     in_force             CW-FACT-01                                                    
GOV-DP-01    supported     in_force             CW-FACT-01, CW-FACT-04, CW-HUM-01, CW-POL-01                  
```

The full output ends with "what your organisation still has to do", one line for each source. That
list is the start of your own plan. Put a name next to each line.

`causeway controls --run` runs the checks behind every enforced control and shows which ones hold
for your application.

## Questions people ask in a review

**Who is accountable for a decision?** Your organisation decides that. The record names the person who
asked and each person who approved. It never names a model as the one who decided. The deciding official in the government
example signs the letter that goes out.

**Can the AI approve something?** No. An approver must be a person, signed in with two factors,
with the right role, and not the one who asked. The framework has *model supervisors*. They are
models that criticise a proposal. They cannot vote. They are not supervisors or principals in the
sense of FINRA rules.

**Can we show what happened in March?** Yes: who asked, for what purpose, which rules in which
version, which facts with their record numbers, who approved, what they saw, and how it ended. As
long as the retention time runs.

**Is the audit log tamper-proof?** No. It is tamper-evident, and only together with an anchor that
is kept somewhere else. [What it proves and what not](../how-it-works/evidence.md).

**Where does our data go?** Only to models that have a card in the catalogue with the agreement you
demand. Everything they are not cleared for reaches them as a token.

**Does it find personal data in free text?** Not in a way you should rely on. It knows a few
patterns. The control is the label that your system puts on a field.

**Is a person in the loop enough?** Often not. OMB M-25-21 says that a use stays high-impact even when
a person reviews the output. A person who clicks "approve" two hundred times a day is not a
control.

**What if the model is wrong?** Then it asks for the wrong thing. The guard checks whether it may.
It does not check whether it is wise. For that you have the approver, the limits, and the way to
undo it.

## Evidence for a file

| What an auditor asks for | Where it comes from |
|---|---|
| The controls, tested | `causeway conformance --app ... --json` |
| Rules, and who agreed to a change | The policy pack in git, and `causeway policy diff` |
| A sample of cases | `forensic_package` for each run |
| Proof that the log was not cut | An anchor from that time, and `causeway evidence verify` |
| The inventory entry | `UseCase` in the `AppSpec`: owner, impact, next review |
| What is not covered | The `you_must` lines, and the [threat model](../threat-model.md) |

## If your regulator is not here

Write a profile. Copy the folder of the nearest one, and go through your sources one by one. For
each: what it demands, in one sentence. Its status: in force, final and not in effect, proposed, or
guidance. Who covers it. Which check shows it. What people must do. An entry that claims
"enforced" and names no check does not load.
[How to make a profile](write-a-policy-pack.md#make-your-own-profile).
