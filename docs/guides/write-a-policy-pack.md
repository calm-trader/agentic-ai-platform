# Write a policy pack

**For:** engineers and risk owners, together. **You need:** a [capability](build-a-capability.md).
[Up: all pages](../index.md) · Next: [connect your systems](connect-your-systems.md) · How it
works: [how a decision is made](../how-it-works/decision.md)

A policy pack is a JSON file that says who may do what, and what must be true. It is data, so
somebody who does not read Python can review it, and two versions can be compared.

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
  "facts": [{"name": "permit.withdrawn", "max_age_seconds": 300}],
  "obligations": ["require_human_approval"],
  "description": "A clerk may ask for a refund when the permit was withdrawn."
}
```

"A permit clerk, working on customer service, may refund a fee, if the permit office said within the
last five minutes that the permit was withdrawn, and a person agrees."

If you cannot read your rule aloud like this, split it.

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

A word you misspell is an error that names the place in the file. It is not ignored.

## Try it before you use it

```console run
$ causeway init permits_app
wrote permits_app/README.md
wrote permits_app/__init__.py
wrote permits_app/app.py
wrote permits_app/capabilities.py
wrote permits_app/facts.py
wrote permits_app/intake.toml
wrote permits_app/policy.json
wrote permits_app/policy_cases.json
wrote permits_app/session.json
wrote permits_app/test_app.py

Read permits_app/README.md, then try:
  pytest permits_app
  causeway conformance --app permits_app.app:build
$ causeway policy simulate --app permits_app.app:build refund.issue --all-facts --role visitor
DENY refund.issue
reason: no_matching_rule: no rule in composed@general-guardrails@2026.12.22+permits-app@1 allows this
rules: none matched
obligations: none
facts assumed: order.in_return_window=True
guardrail judge: not asked; add --signal injection_probability=0.1 to include one
policy: composed@general-guardrails@2026.12.22+permits-app@1
```

`simulate` uses the same engine as the real decision. It calls no system, so facts you do not state
are missing. The exit code is 0 when the action could go on and 1 when it is refused.

## See what a change does

Suppose somebody edits the pack: the fact may now be a day old, and there is no approval any more.

```python run
import json
from pathlib import Path

pack = json.loads(Path("permits_app/policy.json").read_text())
rule = pack["rules"][1]
rule["facts"][0]["max_age_seconds"] = 86400
del rule["obligations"]
Path("new-policy.json").write_text(json.dumps(pack))
```

```console run
$ causeway policy diff permits_app/policy.json new-policy.json
WIDENING   rules[care-refunds-returns].obligations: one duty fewer
           require_human_approval -> None
WIDENING   rules[care-refunds-returns].facts[order.in_return_window].max_age: may be older
           0:05:00 -> 1 day, 0:00:00
2 widening: a person must agree to each
```

Exit code 1 means that the new version lets more through. That is not always wrong. It means that
somebody must agree to it by name. In a pipeline, compare with the version on your main branch:
`causeway policy diff main:permits_app/policy.json permits_app/policy.json`.

If the tool cannot tell, it says "widening". It does not see changes outside the pack, such as a
higher `max_amount` in a capability.

## Keep the cases

`policy_cases.json`, next to the pack, is a table of who should get a yes and who should get a no.
Someone who does not read code can check it. The skill
[`causeway-policy-review`](../../skills/causeway-policy-review/SKILL.md) runs the table against the
pack, and wants at least one yes and one no for each capability.

## Common mistakes

- **A `deny` for everything you can think of.** Silence already means no. Write a deny for what
  must stay forbidden even when a colleague later writes an allow.
- **The purpose at the top of the tree.** `treatment` covers everything under it. Name the narrow one.
- **A fact with no `max_age`** for something that can be withdrawn. Consent from last year is
  still "on file".
- **An approval for everything.** People who approve a hundred a day approve without reading. Set
  limits first, and ask a person where judgment is needed.
- **A role that everybody holds.** Ask who would be surprised to have this right.

## Make your own profile

If your organisation has its own labels, purposes and guardrails, write a folder with three files
and load it with `load_profile(Path("our_profile"))`. Start from a copy of
[`general`](../../src/causeway/profiles/general).

| File | Holds |
|---|---|
| `profile.json` | Labels, purposes, retention times, impact classes, what production must have |
| `guardrails.json` | A guardrail pack |
| `controls.json` | Each source you must follow, who covers it, which check shows it, and what people must do |

Loading is strict: an unknown key, a purpose under a parent that does not exist, or a control that
claims to be enforced and names no check stops it.
