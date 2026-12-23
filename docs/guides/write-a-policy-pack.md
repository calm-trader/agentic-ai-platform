# Write a policy pack

**For:** engineers and risk owners, together. **You need:** a [capability](build-a-capability.md).
[Up: all pages](../index.md) · Next: [connect your systems](connect-your-systems.md) · How it
works: [how a decision is made](../how-it-works/decision.md) · Look up: [every
field](../reference/profiles.md)

A policy pack is a JSON file that says who may do what, and what must be true. It is data, so somebody who
does not read Python can review it, and two versions can be compared.

<!-- after: build-a-capability.md -->

This page goes on with the permits app. Stay in the folder with `permits.py` and `permits.json`.

## Two kinds of pack

| | Guardrail pack | Domain pack |
|---|---|---|
| Who writes it | The organisation, or a [profile](../industries/healthcare.md) | The team that owns the application |
| May allow | Nothing | Only capabilities in the domains it owns |
| May deny and require | Yes | Yes |
| Sets demands for each tier, and thresholds | Yes | No |

So an application can never loosen what the organisation decided. Loading fails if it tries.

## One rule, read aloud

```json
{
  "id": "clerk-refunds-withdrawn-permits",
  "effect": "allow",
  "capabilities": ["permit.refund_fee"],
  "principal_roles": ["permit_clerk"],
  "purposes": ["customer_service"],
  "facts": [{"name": "permit.refundable", "max_age_seconds": 300}],
  "obligations": ["require_human_approval"],
  "description": "A clerk may ask for a refund when the applicant's permit was withdrawn."
}
```

"A permit clerk, working on customer service, may refund a fee, if the permit office said within the last
five minutes that this fee can go back to this applicant, and a person agrees."

Write rules that you can read aloud like this. The parts used most, and [all of
them](../reference/profiles.md#a-rule):

| Part | What it does |
|---|---|
| `effect` | `allow` permits. `deny` refuses and always wins. `require` adds a condition and permits nothing |
| `capabilities`, `domains`, `labels`, `purposes`, `principal_roles`, `risk_tier_at_least`, `amount_over` | When the rule matches. All that are present must fit |
| `facts` | What a system must confirm, and how fresh the answer must be |
| `waivable_facts` | Which of them a declared emergency may skip |
| `obligations` | What must also happen: a person, two people, a fresh sign-in, a disclosure record, and more |
| `permitted_fields` | Which output fields may come back. Several rules together give the overlap |
| `retention_class` | How long the record is kept |
| `source` | The law or policy behind the rule. Write it. Somebody will ask |

A misspelled **key**, effect, obligation, label or purpose is an error that names the place in the file. So
is a fact that nobody provides. A misspelled **role** is not: roles come from your sign-in, and the pack
cannot know them all. A rule for `permit_clark` loads and then matches nobody. An allow rule fails safely
that way. A deny rule does not. Nothing in Causeway reports it, so keep a case for each role in
`policy_cases.json`, or run `simulate --role`.

## A purpose reads differently for yes and for no

Purposes form a tree: `treatment.referral` sits under `treatment`. What a rule for `treatment` covers
depends on its effect.

| Effect | A rule that names `treatment` covers |
|---|---|
| `allow` | `treatment`, and nothing under it |
| `deny`, `require` | `treatment` and everything under it |

So a grant does not spread, and nobody gets around a ban by working under a narrower name. The clinic allows
reading a chart for `treatment`. For a referral somebody has to allow it too:

```console run
$ causeway policy simulate --app apps.patient_access.app:build chart.read_summary --all-facts | sed -n 1,3p
ALLOW chart.read_summary
reason: allowed: chart.read_summary at R1: permitted
rules: hc-treating, pa-clinician-reads-chart
$ causeway policy simulate --app apps.patient_access.app:build chart.read_summary --all-facts --purpose treatment.referral | sed -n 1,3p
DENY chart.read_summary
reason: no_matching_rule: no rule in composed@healthcare-guardrails@2026.12.22+patient-access@2026.12.22 allows this
rules: hc-treating
```

`labels` differ too. An `allow` rule needs every label of the action to be on its list. A `deny` or
`require` rule needs only one. If a model of the run read a label in clear, these rules also apply to
each later write of that run that has a text of its own.

## Try it before you use it

```console run
$ causeway policy simulate --app permits:build permit.refund_fee --all-facts
REVIEW permit.refund_fee
reason: approval_required: permit.refund_fee at R3: deterministic part only; signals still to come
rules: clerk-refunds-withdrawn-permits
obligations: emit_enhanced_evidence, require_human_approval, require_idempotency_key, verify_after_execute
a person is asked because it cannot be undone and is R3
a person is asked because rule clerk-refunds-withdrawn-permits asks for it
facts assumed: permit.refundable=True
guardrail judge: not asked; add --signal injection_probability=0.1 to include one
policy: composed@general-guardrails@2026.12.22+permits@1
$ causeway policy simulate --app permits:build permit.refund_fee --all-facts --role visitor
DENY permit.refund_fee
reason: no_matching_rule: no rule in composed@general-guardrails@2026.12.22+permits@1 allows this
rules: none matched
obligations: none
facts assumed: permit.refundable=True
guardrail judge: not asked; add --signal injection_probability=0.1 to include one
policy: composed@general-guardrails@2026.12.22+permits@1
```

`simulate` uses the same engine as the real decision. It calls no system, so facts you do not state are
missing. The exit code is 0 when the action could go on and 1 when it is refused.

## See what a change does

Suppose somebody edits the pack: the fact may now be a day old, and the rule no longer asks for an approval.

```python run
import json
from pathlib import Path

pack = json.loads(Path("permits.json").read_text())
(rule,) = [rule for rule in pack["rules"] if rule["id"] == "clerk-refunds-withdrawn-permits"]
rule["facts"][0]["max_age_seconds"] = 86400
del rule["obligations"]
pack["version"] = "2"
Path("new.json").write_text(json.dumps(pack, indent=2))
```

```console run
$ causeway policy diff permits.json new.json
WIDENING   rules[clerk-refunds-withdrawn-permits].obligations: one duty fewer
           require_human_approval -> None
WIDENING   rules[clerk-refunds-withdrawn-permits].facts[permit.refundable].max_age: may be older
           0:05:00 -> 1 day, 0:00:00
NEUTRAL    version: identifies the pack, decides nothing
           1 -> 2
2 widening: a person must agree to each
```

Does the refund now go out without a person? Put the new pack in place and ask.

```console run
$ cp new.json permits.json
$ causeway policy simulate --app permits:build permit.refund_fee --all-facts | sed -n 1,4p
REVIEW permit.refund_fee
reason: approval_required: permit.refund_fee at R3: deterministic part only; signals still to come
rules: clerk-refunds-withdrawn-permits
obligations: emit_enhanced_evidence, require_human_approval, require_idempotency_key, verify_after_execute
```

It still waits for one. The refund is tier R3 and cannot be undone, and for such an action the engine adds
`require_human_approval` itself. `diff` compares two files and does not know your capabilities, so it
reports the change anyway. For an action that names an undo, the same edit [would have removed the
person](a-threshold-an-undo-and-a-never.md#the-threshold-depends-on-the-undo).

The older fact is a real change. With five minutes, a permit that was reinstated this morning is a no. With
a day it can still be a yes, if your provider says how old its answer is.

Exit code 1 from `diff` means that the new version may let more through, and somebody must agree to that by
name. In a pipeline, compare with the version on your main branch: `causeway policy diff main:permits.json
permits.json`.

If the tool cannot tell, it says "widening". It does not see changes outside the pack, such as a higher
`max_amount` in a capability.

## Keep the cases

`causeway init` writes a second file next to the pack. `policy_cases.json` is a table of who should get a
yes and who should get a no. Someone who does not read code can check it. The skill
[`causeway-policy-review`](../../skills/causeway-policy-review/SKILL.md) runs the table against the pack,
and wants at least one yes and one no for each capability.

## Common mistakes

- **A `deny` for everything you can think of.** Without a rule the answer is no already. Write a deny for
  what must stay forbidden even when a colleague later writes an allow.
- **One rule for a broad purpose, because it "covers the rest".** An `allow` does not. Name each purpose
  that you mean.
- **A fact with no `max_age`** for something that can be withdrawn. Consent from last year is still "on
  file".
- **An approval for everything.** People who approve a hundred a day approve without reading. Set limits
  first, and ask a person where judgment is needed.
- **A role that everybody holds.** Ask who would be surprised to have this right.

## Make your own profile

If your organisation has its own labels, purposes and guardrails, write a folder with three files and load
it with `load_profile(Path("our_profile"))`. [Every field, with its allowed
values](../reference/profiles.md).

**Start from a copy of [`general`](../../src/causeway/profiles/general).** Choose an industry's folder only
if that industry's rules apply to you, because you take over its rules, labels and legal sources with it.
Then, in this order:

1. Change `id` in `profile.json` and `profile` in `controls.json`.
2. Write your labels, purposes and retention classes.
3. Write your controls. **Labels and guardrail rules cite them by `id` in `source`.** If you replace the
   controls, change each `source` in the same step. Otherwise the profile does not load, and the error names
   every place.
4. Change the guardrails: rules, the demands of each tier, thresholds.
5. Load it in a test.

| File | Holds |
|---|---|
| `profile.json` | Labels, purposes, retention times, impact classes, what production must have |
| `guardrails.json` | A guardrail pack |
| `controls.json` | Each source you must follow, who covers it, which check shows it, and what people must do |

An unknown key, a purpose under a parent that does not exist, or a control that claims to be enforced and
names no check is an error.
