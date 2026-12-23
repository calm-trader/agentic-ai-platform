# Build your first capability

**For:** engineers. **You need:** the [quickstart](quickstart.md).
[Up: all pages](../index.md) · Next: [write a policy pack](write-a-policy-pack.md)

A **capability** is one action an agent may ask for. This page builds one from nothing: refund the
fee for a permit. The code on this page runs in order. A test runs it too.

## 1. Say it in one sentence

> Refund one permit fee, up to 200 dollars, to the applicant, if the permit was withdrawn, once a
> supervisor agrees.

If you need "and" to say what it does, it is two capabilities. If you need "any", stop. Nobody can
write a rule about "call the payments API".

The sentence already contains everything you will declare: the record, the person, the limit, the
fact and the approver.

## 2. Start with the other system

Here is a stand-in for it. In real life this is a client for your own system. The only thing to
notice is the key: the payments system remembers it.

```python run
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal


@dataclass
class PermitOffice:
    withdrawn: set[str] = field(default_factory=lambda: {"PER-100"})
    refunds: dict[str, Decimal] = field(default_factory=dict)  # by idempotency key

    def pay_back(self, key: str, amount: Decimal) -> str:
        self.refunds[key] = amount
        return f"payment/{len(self.refunds)}"


office = PermitOffice()
```

## 3. Write four small functions

```python run
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.errors import NotExecuted
from causeway.registry.capability import CapabilityResult


def refund(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    """Do it. The guard has already checked everything it was told about."""
    if intent.resource not in office.withdrawn:
        raise NotExecuted("the permit is still active")  # a promise: nothing happened
    reference = office.pay_back(intent.idempotency_key, intent.amount)
    return CapabilityResult({"status": "refunded"}, external_ref=reference)


def refund_is_there(intent: ActionIntent, result: CapabilityResult) -> bool:
    """Look, after it ran. "No error" is not the same as "it happened"."""
    return office.refunds.get(intent.idempotency_key) == intent.amount


def did_it_land(intent: ActionIntent, key: str | None) -> bool | None:
    """Answer after a crash or a timeout. Say None if you cannot tell."""
    return key in office.refunds


def show(intent: ActionIntent) -> dict[str, str]:
    """What the approver must see, read from the system and not from the agent."""
    return {"permit": intent.resource, "status": "withdrawn, fee paid in March"}
```

Three rules that matter more than the rest:

- **Use `intent`, not something you looked up elsewhere.** The guard checked what is in `intent`.
- **Raise `NotExecuted` only when you are sure.** Let every other error through. The guard then
  records "unknown" and does not try again. [Why](../how-it-works/states.md#how-a-handler-reports-failure).
- **The verifier asks for this action**, by its key or reference. "There is a refund for this
  person" may be true because of last week's.

## 4. Declare it

```python run
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    OutputSpec,
)

refund_fee = Capability(
    id="permit.refund_fee",
    version="1",
    owner="Head of Permits",
    domain="permits",
    summary="Refund the fee for one withdrawn permit",
    risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
    arguments=(
        ArgumentSpec("permit", ArgumentType.STRING, "Permit number", pattern=r"PER-\d{3}"),
        ArgumentSpec("applicant", ArgumentType.STRING, "Applicant", pattern=r"APP-\d{3}"),
        ArgumentSpec("amount", ArgumentType.DECIMAL, "In dollars"),
    ),
    bindings=ArgumentBindings(
        resource="permit", subject="applicant", amount="amount", fixed_currency="USD"
    ),
    outputs=(OutputSpec("status"),),
    irreversible=True,
    max_amount=Decimal(200),
    limits=(Limit(LimitScope.SUBJECT, timedelta(days=30), max_amount=Decimal(300)),),
    approval=ApprovalRequirement("permits", authority=frozenset({"permit_supervisor"})),
    handler=refund,
    verifier=refund_is_there,
    reconciler=did_it_land,
    preview=show,
)
```

`bindings` is the important part. It tells the guard which argument is the record, the person and
the amount. Rules and limits then read the value that will really be used. If a value matters and
you do not bind it, no rule can see it.

Some mistakes stop here, when the module loads. A tier R3 action must say who may approve it. An
action from tier R2 up needs a verifier, and a way to undo it or `irreversible=True`. A bound
text argument needs a pattern or a list of choices.

**Choosing the tier.** Ask what the worst result is for the person it lands on. Two R2 actions that
together do one R3 thing are still R3. [The tiers](../how-it-works/decision.md#risk-tiers).

## 5. Answer the fact

```python run
from causeway.contracts.facts import Fact, FactRequest
from causeway.gateway.facts import answer


class PermitFacts:
    names = frozenset({"permit.withdrawn"})

    def fetch(self, request: FactRequest) -> Fact | None:
        return answer(
            request,
            holds=request.resource in office.withdrawn,
            source="permit-office",
            ref=f"permit/{request.resource}",
        )
```

Return `None` if there is no record. Raise if the system is down. Both are a no for now, and the
second one may be tried again.

Keep the provider dull. It answers one closed question from one system. Never let it ask a model,
and never let it read what the agent wrote.

## 6. Allow it

Nothing works without a rule. In a real application this is a JSON file, so that a risk owner can
read it. [Write a policy pack](write-a-policy-pack.md) has the details.

```python run
import json
from pathlib import Path

Path("permits.json").write_text(json.dumps({
    "name": "permits",
    "version": "1",
    "kind": "domain",
    "description": "What the permits assistant may do.",
    "owns_domains": ["permits"],
    "rules": [{
        "id": "clerk-refunds-withdrawn-permits",
        "effect": "allow",
        "capabilities": ["permit.refund_fee"],
        "principal_roles": ["permit_clerk"],
        "purposes": ["customer_service"],
        "facts": [{"name": "permit.withdrawn", "max_age_seconds": 300}],
        "obligations": ["require_human_approval"],
        "description": "A clerk may ask for a refund when the permit was withdrawn.",
    }],
}))
```

## 7. Put it together and try it

```python run
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from causeway.errors import ApprovalRequired, PolicyDenied
from causeway.policy import load_pack
from causeway.profiles import load_profile
from causeway.sdk import AppSpec, Platform, UseCase
from causeway.sdk.app import Sample


def signed_in(name: str, role: str) -> Principal:
    """In production your identity provider says this."""
    return Principal(
        name,
        PrincipalKind.HUMAN,
        "example-agency",
        frozenset({role}),
        auth_strength=AuthStrength.MULTI_FACTOR,
        authenticated_at=datetime.now(UTC),
    )


CLERK = signed_in("clerk-1", "permit_clerk")
GOOD = {"permit": "PER-100", "applicant": "APP-100", "amount": "80"}

app = AppSpec(
    name="permits",
    profile=load_profile("general"),
    use_case=UseCase(
        id="AI-12",
        title="Permit fee refunds",
        owner="Head of Permits",
        impact="standard",
        review_by=date(2099, 1, 1),
    ),
    capabilities=(refund_fee,),
    domain_packs=(load_pack("permits.json"),),
    fact_providers=(PermitFacts(),),
    samples=(Sample("permit.refund_fee", GOOD, CLERK, "customer_service", "APP-100"),),
)
platform = Platform.build(app)


def start(applicant: str):
    return platform.begin(
        principal=CLERK,
        workload=WorkloadIdentity("permits", "1", "laptop"),
        purpose="customer_service",
        subject=applicant,
    )


def attempt(run, arguments: dict[str, str]) -> str:
    try:
        return run.act("permit.refund_fee", arguments, key=arguments["permit"]).external_ref
    except ApprovalRequired:
        return "waiting for a supervisor"
    except PolicyDenied as refusal:
        why = platform.why(refusal.action_id, reader="clerk-1", reason="trying it out")
        return f"{refusal} (on record: {why})"


run = start("APP-100")
print("too much:      ", attempt(run, GOOD | {"amount": "900"}))
print("someone else:  ", attempt(run, GOOD | {"applicant": "APP-200"}))
print("not withdrawn: ", attempt(run, GOOD | {"permit": "PER-200"}))
print("a good one:    ", attempt(run, GOOD))

(waiting,) = platform.approvals.pending()
item = platform.approvals.look(
    waiting.approval_id, reader="supervisor-1", reason="to decide the refund"
)
platform.approvals.vote(
    approval_id=item.approval_id,
    approver=signed_in("supervisor-1", "permit_supervisor"),
    outcome=DecisionOutcome.APPROVED,
    packet_digest=item.packet_digest,
    now=datetime.now(UTC),
)
print("after approval:", attempt(run, GOOD))
print("asked again:   ", attempt(run, GOOD))
print("refunds made:  ", len(office.refunds))
```

```text output
too much:       not_permitted (on record: amount_above_bound)
someone else:   not_permitted (on record: subject_mismatch)
not withdrawn:  not_permitted (on record: fact_missing:permit.withdrawn)
a good one:     waiting for a supervisor
after approval: payment/1
asked again:    payment/1
refunds made:   1
```

Write these attempts as tests, and check the other system in each of them. "It raised an error" is
not proof. "No refund was made" is.

## 8. Let something else attack it

```python run
from causeway.conformance import run_conformance

report = run_conformance(app)
print("all controls hold:", report.ok)
```

```text output
all controls hold: True
```

It starts from your sample and changes one thing at a time. With the application alone it builds its
own guard and store, so it says that it did not look at yours (`CW-APP-02`). In production, give it
the platform you run, `run_conformance(platform)`. It then fails if the guard, the rules or
the store are not the ones shipped here. Then run `causeway lint` over your
source, and the skill [`causeway-capability-review`](../development-cycle.md) on the
declaration. The script behind the skill finds shapes. The skill reads what the code means.

## A list to go through

- [ ] One sentence, no "and", no "any"
- [ ] The tier fits the worst result for the person it lands on
- [ ] Every value a rule could care about is bound
- [ ] Every argument has a pattern, choices or a type narrow enough to judge
- [ ] Protected outputs have a label
- [ ] A cumulative limit, or ten small ones get past the limit for a large one
- [ ] The verifier looks for this action
- [ ] The reconciler can say "I do not know"
- [ ] The preview comes from the system of record
- [ ] `writes_facts=True` if it changes something a rule relies on later
- [ ] A test for the refusal you care about most
