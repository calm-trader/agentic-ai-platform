# Write a policy pack

For builders. How can a team test a change in permission?

Compare the two rule files, then simulate the same refund with each.
Removing a vote from one rule still leaves the payment's default review.

![Two edits weaken the refund rule. Simulating the clerk and a visitor shows that the payment still needs review. A separate age test exposes the difference.](../charts/pack-change.svg)

A permit office wants fewer people checking refunds. Someone proposes
removing a vote from the rule and accepting yesterday's evidence. Which
requests could now go further? Ask the person responsible for refunds
to predict the answer before you run the checks.

Use the original `permits.py` and `permits.json` from
[Build a capability](build-a-capability.md). Work in a scratch copy of
that folder. The commands below try a replacement pack there. This is
a local exercise.

<!-- after: build-a-capability.md -->

## Two kinds of pack

A pack is a JSON file of rules. Decide who owns each decision before
editing one.

| Kind | What the author can do |
|---|---|
| Guardrail | Set duties by [risk tier](../how-it-works/decision.md#risk-tiers) and thresholds for model scores. Deny work or add conditions across domains. |
| Domain | Allow named capabilities in domains the pack owns. Deny work or add conditions. |

[Composition](../../src/causeway/policy/pack.py) needs a guardrail pack.
It refuses duplicate names, shared domain ownership and repeated rule
ids. It keeps the stronger requirements across packs and combines
thresholds in the more restrictive direction. Only the composed policy
goes to the [decision engine](../how-it-works/decision.md).

## One rule, read aloud

Read the actual rule from the exercise. Keep the same Python session
for the Python blocks on this page.

```python run
import json
from pathlib import Path

pack = json.loads(Path("permits.json").read_text())
(rule,) = [r for r in pack["rules"] if r["id"] == "clerk-refunds-withdrawn-permits"]
print(json.dumps(rule, indent=2))
```

```text output
{
  "id": "clerk-refunds-withdrawn-permits",
  "effect": "allow",
  "capabilities": [
    "permit.refund_fee"
  ],
  "principal_roles": [
    "permit_clerk"
  ],
  "purposes": [
    "customer_service"
  ],
  "facts": [
    {
      "name": "permit.refundable",
      "max_age_seconds": 300
    }
  ],
  "obligations": [
    "require_human_approval"
  ],
  "description": "A clerk may ask for a refund when the applicant's permit was withdrawn."
}
```

A permit clerk working in customer service can ask for a refund.
The office must have confirmed within the last five minutes that
this permit is refundable. A person must agree. Look in the capability for the
supervisor role and in the provider for what “refundable” means.

| When writing a [rule](../reference/profiles.md#a-rule) | What to check |
|---|---|
| `effect` | `allow` grants permission subject to checks. `deny` wins. `require` adds a demand and grants nothing. |
| `capabilities`, `domains`, `principal_roles` | All supplied conditions must match. One listed role suffices. An allow must name capabilities. |
| `touches`, `risk_tier_at_least`, `amount_over` | Use on a denial or requirement. Any listed effect matches. The amount must be strictly above the threshold. Use a nonnegative Decimal in Python or amount text in JSON, with at most 64 digits on either side of the point. |
| `facts`, `waivable_facts` | Name the record checks, their freshness and which may be skipped in an emergency. |
| `obligations`, `permitted_fields` | Duties accumulate. Output restrictions narrow to the common fields. |
| `retention_class`, `source` | Specify the retention rule and cite the authority for the policy. |

Choose from the [purposes for your profile](../reference/profiles.md#purposes-supplied-with-each-profile).
A misspelt purpose or label fails the build. A role such as
`permit_clark` in an allow rule may simply match nobody. Losing a
denial that way could let work through. [Startup](../../src/causeway/sdk/platform.py)
requires roles on deny and require rules to appear in `AppSpec.roles`.
List the roles your sign-in service can issue and test each one.

## When a fact can replace other facts

For certain changes to rights, the [government guardrails](../../src/causeway/profiles/government/guardrails.json)
require independent verification of a match and a closed contest period.
The rule accepts an alternative. If the record confirms `no_match_used`,
those match checks serve no purpose.

Put `unless` on a `require` rule with facts. A fresh yes for this
request lifts only those facts. Another rule can still require them.
A no, missing record or stale answer
leaves the usual checks in force. A provider error stops the request.
Keep any vote requirement in another rule.

[Startup checks](../../src/causeway/policy/grounds.py) accept a provider
for the exception or providers for all the ordinary facts. Supply both
paths if both occur. When this rule alone justifies acting without a
vote, either path must supply specific evidence. For money it must
cover the amount.

## Ask a question your records can answer

For an ordinary change without review, require a specific fact about
the bound subject or resource. A separate matching rule can supply
it. List general facts in the provider's `general` set. An organisation's
permission to use software says nothing about an applicant's refund.

The permit provider checks the applicant and permit together, then the
withdrawal, prior refund, amount and currency. In a shared service also
check the tenant. A payment without review needs a provider that lists
a specific fact in `covers_amount`. Inspect its implementation. The
guard cannot tell whether a provider that says yes really compared
the fee. [Fact requests](../how-it-works/contracts.md#follow-the-fee)

## A purpose reads differently for yes and for no

A permission for treatment covers that exact purpose. A denial or
requirement for treatment also covers referral, a child purpose.
Try both from the checkout root, then return to the permit folder.

```console run
$ causeway policy simulate --app apps.patient_access.app:build chart.read_summary --all-facts | sed -n 1,3p
ALLOW chart.read_summary
reason: allowed: chart.read_summary at R1: permitted
rules: hc-treating, pa-clinician-reads-chart
$ causeway policy simulate --app apps.patient_access.app:build chart.read_summary --all-facts --purpose treatment.referral | sed -n 1,3p
DENY chart.read_summary
public code: not_permitted
reason: no_matching_rule: no rule in composed@healthcare-guardrails@2026.12.22+patient-access@2026.12.22 allows this
```

The treating relationship requirement still matches on referral.
The permission falls away. [What happens to a helper](../how-it-works/delegation.md)

Labels also depend on the rule's effect. An allow with a label list
needs a labelled action and must cover every relevant label. A denial
or requirement needs only one match. When a run writes prose, labels
it has [read in clear](../how-it-works/data.md) can restrict the write.

## Try it before you use it

Use the app's sample clerk, then change only the role. Finally take
away the office's confirmation. The first command shows the
duties the rules impose. The shorter outputs isolate the reasons for refusal.

```console run
$ causeway policy simulate --app permits:build permit.refund_fee --all-facts
REVIEW permit.refund_fee
partial decision, more checks are required
public code: needs_approval
reason: approval_required: permit.refund_fee at R3: deterministic part only; signals still to come
rules: clerk-refunds-withdrawn-permits
obligations: emit_enhanced_evidence, require_human_approval, require_idempotency_key, verify_after_execute
a person is asked because it cannot be undone and is R3
a person is asked because rule clerk-refunds-withdrawn-permits asks for it
facts assumed: permit.refundable=True
guardrail judge: signals not supplied: ['injection_probability']: give --signal NAME=NUMBER for each missing signal
policy: composed@general-guardrails@2026.12.22+permits@1
permitted fields: ['status']
$ causeway policy simulate --app permits:build permit.refund_fee --all-facts --role visitor | sed -n 1,3p
DENY permit.refund_fee
public code: not_permitted
reason: no_matching_rule: no rule in composed@general-guardrails@2026.12.22+permits@1 allows this
$ causeway policy simulate --app permits:build permit.refund_fee --fact permit.refundable=false | sed -n 1,3p
DENY permit.refund_fee
public code: not_permitted
reason: fact_missing:permit.refundable: permit.refundable is absent, says no, is stale, or answers something else
```

[Simulation](../../src/causeway/cli/look.py) uses the guard's policy
path with assumptions. `--all-facts` assumes yes for names that have
providers. An explicit `--fact` overrides that answer. Without
`--all-facts`, unstated facts are missing. Without `--signal`, the result covers only the deterministic
checks. When signals are still required, the command exits 2 and names
them. Give each one with `--signal NAME=NUMBER`. A supplied signal is also an assumption. The command neither
asks a judge nor pays the fee. It skips the start checks, including
live limits and stop switches. It also skips the provider calls for
[`resolves` references](../../src/causeway/gateway/transaction_guard.py)
and the address check that can add a reviewer. A decision of allow or review returns
exit code 0. A denial returns 1. Omit the output filter when
checking the exit code.

## See what a change does

Let a fact be a day old and remove the explicit vote. Give the draft
a new version.

```python run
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

[Diff](../../src/causeway/policy/diff.py) compares the files. A widening
can permit more, require less or reveal a previously private reason.
Uncertain changes count as widening. A tightening can restrict work.
A neutral change such as the version leaves the rule's answer alone,
though it can still [change the build](../how-it-works/approvals.md).

[Exit code 1](../../src/causeway/cli/check.py) flags widening. Compare
against the pack in use and record who accepts each consequence.
A higher ceiling in a capability or a changed fact provider is outside
this comparison.

Try the draft with the same callers. The last command restores the
original pack.

```console run
$ cp permits.json original.json
$ cp new.json permits.json
$ causeway policy simulate --app permits:build permit.refund_fee --all-facts | sed -n 1,5p
REVIEW permit.refund_fee
partial decision, more checks are required
public code: needs_approval
reason: approval_required: permit.refund_fee at R3: deterministic part only; signals still to come
rules: clerk-refunds-withdrawn-permits
$ causeway policy simulate --app permits:build permit.refund_fee --all-facts --role visitor | sed -n 1,3p
DENY permit.refund_fee
public code: not_permitted
reason: no_matching_rule: no rule in composed@general-guardrails@2026.12.22+permits@2 allows this
$ cp original.json permits.json
```

The visitor still lacks permission. The clerk still needs a supervisor.
The [capability](../../src/causeway/registry/capability.py) moves money
and is irreversible. Either reason is enough for the default vote.

## When a vote may be waived

The [invoice exercise](a-threshold-an-undo-and-a-never.md#the-threshold-depends-on-the-exception)
shows a dated `no_person` exception. Put it beside `rules` in the owning
domain pack. Give it a unique id, a capability, an owner role, a clear
reason and a last day no more than 366 days away. The [pack loader](../../src/causeway/policy/pack.py)
requires at least four space-separated words containing letters or ten letters in supported scripts that
normally omit spaces.

The waiver lifts only the built-in vote. It cannot cover a system action
with text. Rules, labels, risk tiers,
signals and address warnings can still require a person. The specific
fact requirement still applies.

The waiver ends at midnight UTC after its last day. When policy relies
on the waiver, the start transaction checks the deadline. Startup records
expired waivers.
The [release gate](../../src/causeway/cli/check.py) fails until you
remove or replace them. Review extensions as widenings.

## Check the age of the fact too

The draft changes which answers can reach a supervisor. Try a cached
yes from an hour ago. Both versions get exactly the same question and
observation time.

```python run
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from causeway.contracts.facts import Fact, FactRequest
from causeway.policy.pack import load_pack

now = datetime.now(UTC)
request = FactRequest(
    name="permit.refundable", tenant="example-agency", principal_id="clerk-1",
    capability="permit.refund_fee", purpose="customer_service", at=now,
    subject="APP-100", resource="PER-100", amount=Decimal("80"), currency="USD",
)
old_yes = Fact(
    name=request.name, holds=True, source="permit-office", ref="permit/PER-100",
    observed_at=now - timedelta(hours=1), request_digest=request.digest,
)
for file in ("permits.json", "new.json"):
    rules = load_pack(Path(file)).rules
    condition = next(r for r in rules if r.id == rule["id"]).facts[0]
    print(file, condition.met_by(old_yes, request))
```

```text output
permits.json False
new.json True
```

For a permit reinstated in that hour, the draft's age check accepts an
obsolete yes. This tests [fact freshness](../../src/causeway/contracts/facts.py)
alone. The sample office reads current data and checks withdrawal again
when paying. In your provider keep the real observation time.

## Keep the cases

Record the expected allow, review or denial in `policy_cases.json`.
Include the precise reason for each refusal. Add a permitted and a
refused case per capability, then cases for each widening.
[How to run the case table](../../skills/causeway-policy-review/SKILL.md)

## Common mistakes

- Removing an allow can remove its duties while another allow still
  matches. [Compare overlapping rules](../../tests/test_policy_diff.py).
- A rule asking for a vote above a threshold can change nothing when
  every call already waits.
- A successful simulation cannot establish what the provider checks.
  Test the actual lookup and an office refusal after approval.

## Make your own profile

Start with [general](../../src/causeway/profiles/general) unless the
industry rules apply to you. Change the id in `profile.json` and the
matching profile in `controls.json`. Define labels, purposes, retention
and deployment needs. Update the controls and every label or rule that
cites a changed control id. Set tier requirements and thresholds in
`guardrails.json`. [Load the folder](../../src/causeway/profiles/__init__.py)
in a test before building the app.

[All pages](../index.md) · [Profile fields](../reference/profiles.md) · [Connect your systems](connect-your-systems.md)
