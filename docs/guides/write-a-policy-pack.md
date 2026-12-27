# Write a policy pack

| Question | Where the answer belongs |
|---|---|
| Who may ask, and why? | An allow rule in the domain pack |
| What must never happen? | A deny rule or a prohibited capability |
| What must the record confirm? | A fact name and age in JSON, a lookup in Python |
| Who decides? | The combined rules, profile and effects decide when. The capability names the reviewers |
| May one action skip its usual vote? | A dated `no_person` exception in the owning pack |

A pack is a JSON file. Have someone who knows the work read each rule
back to you. Then try a request that should fail.
[Build the permits app](build-a-capability.md) first.

<!-- after: build-a-capability.md -->

This page goes on with the permits app. Stay in the folder with `permits.py` and `permits.json`.

## Two kinds of pack

| | Guardrail pack | Domain pack |
|---|---|---|
| Who writes it | The organisation, or a [profile](../industries/healthcare.md) | The team that owns the application |
| May allow | Nothing | Only capabilities in the domains it owns |
| May deny and require | Yes | Yes |
| Sets demands for each tier, and thresholds | Yes | No |

A domain allow cannot cancel a guardrail denial or remove a required check.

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
| `capabilities`, `domains`, `labels`, `purposes`, `principal_roles`, `risk_tier_at_least`, `touches`, `amount_over` | When the rule matches. All that are present must fit |
| `facts` | What a system must confirm, and how fresh the answer must be |
| `unless` | One fact that can lift this `require` rule's other facts |
| `waivable_facts` | Which of them a declared emergency may skip |
| `obligations` | What must also happen: a person, two people, a fresh sign-in, a disclosure record, and more |
| `permitted_fields` | Which output fields may come back. Several rules together give the overlap |
| `retention_class` | How long the record is kept |
| `source` | The law or policy behind the rule. Write it. Somebody will ask |

A misspelled **key**, effect, obligation, label or purpose is an error.
Roles come from sign-in. The pack
cannot know them all. A rule for `permit_clark` loads and then matches nobody. An allow rule fails safely
that way. A deny rule does not. So a rule that denies or requires something of a role starts only
if `AppSpec.roles` lists that role. List every role your sign-in can give.
Keep a case for each role in `policy_cases.json`.

At build time the platform checks providers for rules a capability
can reach. If in doubt it requires a provider. It also checks every
argument's `resolves` fact. Leave out providers for unrelated checks.

## When a fact can replace other facts

The [government profile](../../src/causeway/profiles/government/guardrails.json)
uses `"unless": {"name": "no_match_used"}` on a `require` rule.
The guard asks the case record first. A fresh yes for this request skips
that rule's two match checks. A no, a stale answer or no record leaves
both checks in force. A provider error stops the call.

Supply a provider for the exception or for all the usual facts.
Supply both paths if both kinds of case occur. If neither path gives
the evidence needed at run time, the action stops.

If the rule is the only basis for acting without review, both paths must supply a specific
fact. For money both paths must cover the amount. Other rules still
apply. Put any demand for a vote in a separate rule. Adding `unless`
widens access.

## Ask a question your records can answer

For an ordinary change, check the combined decision. It needs a person or a specific
fact about the bound subject or resource. A separate require rule can supply
that fact. A general permission such as `ai_use_authorized` says nothing
about this claimant. List your own general facts in the provider's `general`.
The platform checks for gaps at build time and the guard checks each call.
[Compiled statements](say-something-to-a-customer.md) use the fixed words
or the cited record instead.

Look up the tenant, subject and resource together. Check the destination
for consent. For payments check the amount and currency. The request digest
includes both. An answer for 25 cannot authorize 2,500. Use the time the
source knew the answer. A fresh timestamp on a cached answer defeats the age limit.

A fact that a customer exists cannot show they asked for a refund.
For a payment without a vote the provider must list a fact in `covers_amount`.
Check that the implementation really compares the amount. A provider
that always answers yes can fool the guard.

A rule with `"touches": ["right"]` can require checks across domains
even if a new capability has a different name. Use this condition to
deny or require. It cannot grant permission.

## A purpose reads differently for yes and for no

Purposes form a tree: `treatment.referral` sits under `treatment`. What a rule for `treatment` covers
depends on its effect.

| Effect | A rule that names `treatment` covers |
|---|---|
| `allow` | `treatment`, and nothing under it |
| `deny`, `require` | `treatment` and everything under it |

So a grant does not spread, and nobody gets around a ban by working under a narrower name. The clinic allows
reading a chart for `treatment`. For a referral somebody has to allow it too.
Run the next two commands from the repository root so the example clinic
is on the import path. Then return to the permits folder.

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

It still waits. Money normally requires a vote even with an undo.
The diff looks only at the files. It correctly reports one fewer duty there.

## When a vote may be waived

The [invoice exercise](a-threshold-an-undo-and-a-never.md#the-threshold-depends-on-the-exception)
writes a working exception. Put `no_person` beside `rules` in the owning
domain pack. Name one capability, a unique id, a responsible role, a reason
of at least four words and a last day no more than 366 days away. It cannot cover a system
action with text or an `items` list without `resolves`.

An exception lifts only the built-in demand for a person on each call.
A rule, label, tier or signal can still require review. The fact requirement
stays. For free text the message may then go out without a vote.

The last day counts until the next midnight UTC. A start after the deadline
cannot use the exception, even if the decision came earlier. Ask again
for a fresh decision. Startup lists expired exceptions and still works.
The release gate fails until you remove or replace them. A new exception
or later end widens policy. Review the reason and check the id on
`tool.action_started`.

## Check the age of the fact too

The older fact is a real change. With five minutes, a permit that was reinstated this morning is a no. With
a day it can still be a yes, if your provider says how old its answer is.

Exit code 1 from `diff` means that the new version may let more through, and somebody must agree to that by
name. Compare with the pack that is deployed.

If the tool cannot tell, it says "widening". It does not see changes outside the pack, such as a higher
`max_amount` in a capability.

## Keep the cases

Each starter has a second file beside the pack. `policy_cases.json` is a table of who should get a
yes and who should get a no. Someone who does not read code can check it. The skill
[`causeway-policy-review`](../../skills/causeway-policy-review/SKILL.md) runs the table against the pack,
and wants at least one yes and one no for each capability.

Next, [connect your systems](connect-your-systems.md).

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
