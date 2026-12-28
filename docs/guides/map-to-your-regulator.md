# Map to your regulator

| Word | Means |
|---|---|
| **Enforced** | The code refuses otherwise. A named check attacks it, and you can run that check on your application |
| **Supported** | The code does part of it, or gives you the data. People do the rest |
| **Organisation** | Software cannot do this. The entry is there so that nobody forgets it |

**For:** risk, privacy, security and legal. No code needed.
[Up: all pages](../index.md) · Industry pages: [healthcare](../industries/healthcare.md),
[financial](../industries/financial.md), [government](../industries/government.md)

Causeway has never run in production.
**This is not legal advice**, and using Causeway does not make you meet a law. It gives you controls,
evidence for them, and an honest list of what is left for you. The sources were checked on
<!-- fact:sources.date -->2026-12-23<!-- /fact -->. Rules change. Check them again.

**Checked on 23 December 2026.** Each citation in the profiles was compared with its source: the section,
what it says, its status and its dates. An AI agent did this, not a lawyer. The pages were read through a
fetching tool. It often gives a stored copy, some from October 2026, and it can shorten the text. **Open the
source yourself before you rely on an entry.** The link is in `controls.json`.

## Three words, used strictly

Use the categories above to assign the remaining work.

<!-- fact:controls.summary -->

| Profile | Enforced | Supported | Your organisation |
| --- | --- | --- | --- |
| `healthcare` | 3 | 15 | 7 |
| `financial` | 0 | 19 | 5 |
| `government` | 4 | 16 | 5 |

<!-- /fact -->

The largest part is "supported", because people do most of what a regulator asks for.

## Get the list for your application

```console run
$ causeway controls --app apps.benefits_casework.app:build | cut -c1-35 | sed -n 1,16p
US federal civilian agency, version

control      coverage      status  
-----------------------------------
GOV-AI-01    supported     in_force
GOV-AI-02    supported     in_force
GOV-AI-04    supported     in_force
GOV-AI-05    organisation  in_force
GOV-AI-06    supported     in_force
GOV-AI-07    organisation  in_force
GOV-PA-01    enforced      in_force
GOV-PA-02    supported     in_force
GOV-PA-03    supported     in_force
GOV-PA-04    supported     in_force
GOV-PA-05    supported     in_force
GOV-DP-01    supported     in_force
```

The full output ends with "what your organisation still has to do", one line for each source. That list is
the start of your own plan. Put a name next to each line.

The controls command with `--run` runs the checks behind every enforced control and shows which ones hold for your
application. The banking profile has no enforced control, so there it runs nothing. Use conformance for the guard checks.

## Questions people ask in a review

**Who is accountable for a decision?** Your organisation decides that. The record names the person who asked
and each person who approved. It never names a model as the one who decided. The deciding official in the
government example is named on the letter that goes out.

**Can the AI approve something?** No. An approver must be a person, signed in with two factors, with the
right role, and not the one who asked. The framework has *model supervisors*. They are models that criticise
a proposal. They cannot vote. They are not supervisors or principals in the sense of FINRA rules.

**Can we show what happened in March?** Yes: who asked, for what purpose, which rules in which version,
which facts with their record numbers, who approved, the exact packet their vote is tied to, and how it
ended. Not whether they read it. As long as the retention time runs.

**Is the audit log tamper-proof?** No. Somebody can replace it. Compare the export with a signed anchor
kept somewhere else to detect changes to the anchored history. [What it proves and what not](../how-it-works/evidence.md).

**Where does our data go?** Review model cards, permissions for each label
and destination classes. Follow the data through the actual handlers too.
A card cannot verify what a provider does with the data.

**Does it find personal data in free text?** Not in a way you should rely on. It knows a few patterns. The
control is the label that your system puts on a field.

**Does a review remove the risk?** Reviewers need time and context to
challenge the proposal. Measure how much work reaches them and how
often they send it back.

**What if the model is wrong?** Then it asks for the wrong thing. The guard checks whether it may do that,
and not whether it is a good idea. The approver, the limits and a way to undo it are there for that.

## Evidence for a file

| What an auditor asks for | Where it comes from |
|---|---|
| The controls, tested | The conformance report in JSON |
| Rules, and who agreed to a change | The versioned pack, policy diff and review record |
| A sample of cases | `forensic_package` for each run |
| Proof that the log was not cut before the last anchor | [Three files they can check alone](hand-evidence-to-an-auditor.md) |
| The inventory entry | `UseCase` in the `AppSpec`: owner, impact, next review |
| What is not covered | The `you_must` lines, and the [threat model](../threat-model.md) |

## If your regulator is not here

Write a profile. Start from a copy of `general`, and go through your sources one by one. For each, write
what it demands in one sentence, its status, who covers it, which check shows it, and what people must do.
[How to make a profile](write-a-policy-pack.md#make-your-own-profile) · [Every field of a
control](../reference/profiles.md#controlsjson).
