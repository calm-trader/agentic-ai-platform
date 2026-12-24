# Build your first capability

**For:** engineers. **You need:** the [quickstart](quickstart.md).
[Up: all pages](../index.md) · Next: [a threshold, an undo and a never](a-threshold-an-undo-and-a-never.md)

A **capability** is one action an agent may ask for. This page builds one from nothing: refund the
fee for a permit. You write one file, `permits.py`, part by part, and one policy file next to it.
Start in an empty folder. A test does the same and runs all of it.

## 1. Say it in one sentence

> Refund the fee of one permit, up to 200 dollars and only once, to the applicant it belongs to, if
> the permit was withdrawn and a supervisor agrees.

If it does two things, make two capabilities. If it needs the word "any", make it narrower: nobody can write
a rule about "call the payments API".

Mark each condition: one permit, up to 200, only once, **to the applicant it belongs to**, withdrawn, a
supervisor. Each needs a place in the code. The first version of this page forgot two of them. It never asked
whose permit it was, or whether the fee had been paid back already, and it passed every automatic check.

## 2. Start with the other system

Here is a stand-in for it. In real life this is a client for your own system.

```python file permits.py
"""Permit fee refunds: one capability, its fact, and the app around them."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path


@dataclass
class Permit:
    applicant: str
    fee: Decimal
    withdrawn: bool
    refunded: bool = False


class Refused(Exception):
    """The office said no, and paid nothing."""


class PermitOffice:
    def __init__(self) -> None:
        self.permits = {
            "PER-100": Permit("APP-100", Decimal(80), withdrawn=True),
            "PER-200": Permit("APP-100", Decimal(80), withdrawn=False),
            "PER-300": Permit("APP-300", Decimal(80), withdrawn=True),
        }
        self.payments: dict[str, Decimal] = {}  # by idempotency key

    def find(self, number: str | None, applicant: str | None) -> Permit | None:
        """The permit, only if it is this applicant's."""
        permit = self.permits.get(number or "")
        return permit if permit is not None and permit.applicant == applicant else None

    def pay_back(self, key: str, number: str, applicant: str, amount: Decimal) -> str:
        """Check and pay in one step. A real system does this in one transaction."""
        permit = self.find(number, applicant)
        if permit is None or not permit.withdrawn or permit.refunded or amount > permit.fee:
            raise Refused("no fee to pay back on this permit, to this applicant")
        permit.refunded = True
        self.payments[key] = amount
        return f"payment/{len(self.payments)}"


office = PermitOffice()
```

The permit knows its applicant and whether the fee went back. The office remembers the key of each payment,
so that you can ask it later about this one.

## 3. Write four small functions

```python add permits.py
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.errors import NotExecuted
from causeway.registry.capability import CapabilityResult


def refund(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    """Do it. The office checks once more, because time has passed since the guard asked."""
    try:
        reference = office.pay_back(
            intent.idempotency_key, intent.resource, intent.subject, intent.amount
        )
    except Refused as no:
        raise NotExecuted(str(no)) from no  # a promise: nothing happened
    return CapabilityResult({"status": "refunded"}, external_ref=reference)


def refund_is_there(intent: ActionIntent, result: CapabilityResult) -> bool:
    """Look, after it ran. "No error" is not the same as "it happened"."""
    return office.payments.get(intent.idempotency_key) == intent.amount


def did_it_land(intent: ActionIntent, key: str | None) -> bool | None:
    """Answer after a crash or a timeout. Say None if you cannot tell."""
    return key in office.payments


def show(intent: ActionIntent) -> dict[str, str]:
    """What the approver reads, taken from the record and not from the agent."""
    permit = office.find(intent.resource, intent.subject)
    if permit is None:
        return {"permit": "no such permit for this applicant"}
    return {
        "permit": f"{intent.resource}, held by {permit.applicant}",
        "status": "withdrawn" if permit.withdrawn else "active",
        "fee paid": f"{permit.fee} USD",
        "paid back before": "yes" if permit.refunded else "no",
    }
```

- **Use what is in `intent`.** The guard checked those values and no others. If you look something
  up, look it up *with* them, as `find` does.
- **Send what the approver read.** `grant.preview` is that text. The guard compares it with your
  system just before the start, and your system can still change after that. So give it to the system
  that sends, and let that one compare and send in one step. Raise `NotExecuted` if it differs.
- **Raise `NotExecuted` only when you are sure.** Let every other error through. The guard then
  records "unknown" and does not try again. [Why](../how-it-works/states.md#how-a-handler-reports-failure).
- **The verifier asks for this action**, by its key or reference. "There is a refund for this
  person" may be true because of last week's.

## 4. Declare it

```python add permits.py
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

`bindings` tells the guard which argument is the record, the person and the amount. Rules and limits then read
the value that will really be used. If you do not bind a value, no rule can see it.

Binding does not say that two values **belong together**. The guard sees that this run is about
APP-100 and that the action names APP-100. Only your records know whose permit PER-100 is. That is
what the fact is for.

Some mistakes stop here, when the module loads. A tier R3 action must say who may approve it. An
action from tier R2 up needs a verifier, and a way to undo it or `irreversible=True`. A bound
text argument needs a pattern or a list of choices.

A pattern reads `\d`, `\w` and `\s` as ASCII only, and a bound id takes ASCII only. Otherwise one person
written in the digits of another script would have a second limit. If your ids really hold other letters,
set `any_script=True` on the argument. Digits of other scripts and look-alike forms are still refused.
For limits and separation of duties, the letters a to z in upper and lower case are one id. Other letters
are not folded.

A total is kept for each currency, because euros and dollars do not add up. So if a capability takes more
than one currency, each amount limit names its own, as in `Limit(..., max_amount=Decimal(300),
currency="EUR")`, and every currency needs one. A person can then reach each of those limits. To bound
them together, add a limit with `max_count`: it counts over all currencies. `max_amount` on the
capability is one number for whatever currency is used.

**Choosing the tier.** Ask what the worst result is for the person it lands on. Two R2 actions that
together do one R3 thing are still R3. [The tiers](../how-it-works/decision.md#risk-tiers).

## 5. Answer the fact

```python add permits.py
from causeway.contracts.facts import Fact, FactRequest
from causeway.gateway.facts import answer


class PermitFacts:
    """Is there a fee to pay back on this permit, to this applicant?"""

    names = frozenset({"permit.refundable"})

    def fetch(self, request: FactRequest) -> Fact | None:
        permit = office.find(request.resource, request.subject)
        if permit is None:
            return None  # no such permit for this person
        return answer(
            request,
            holds=permit.withdrawn and not permit.refunded,
            source="permit-office",
            ref=f"permit/{request.resource}",
        )
```

Return `None` if there is no record. Raise if the system is down. Both are a no for now, and the
second one may be tried again.

The request carries the record **and** the person. Use both. The fact and the handler check the same
conditions, and both are needed: the fact stops a wrong request before a person reads it, and the
handler stops the second of two that were approved at the same time.

A provider answers one closed question from one system. Never let it ask a model, and never let it read what
the agent wrote.

## 6. Allow it

No action runs without a rule. Rules live in a JSON file, so that a risk owner can read them. [Write a
policy pack](write-a-policy-pack.md) goes on from this one.

```json file permits.json
{
  "name": "permits",
  "version": "1",
  "kind": "domain",
  "description": "What the permits assistant may do.",
  "owns_domains": ["permits"],
  "rules": [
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
  ]
}
```

## 7. Put it together

Every command line tool takes a function that returns your `AppSpec`. By custom it is called `build`.
Find the policy file from `__file__`, or it works in one folder only.

```python add permits.py
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from causeway.errors import ApprovalRequired, NotExecuted, PolicyDenied
from causeway.policy import load_pack
from causeway.profiles import load_profile
from causeway.sdk import AppSpec, Platform, UseCase
from causeway.sdk.app import Sample

GOOD = {"permit": "PER-100", "applicant": "APP-100", "amount": "80"}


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


def build() -> AppSpec:
    """The whole app as one value."""
    clerk = signed_in("clerk-1", "permit_clerk")
    return AppSpec(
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
        domain_packs=(load_pack(Path(__file__).with_name("permits.json")),),
        fact_providers=(PermitFacts(),),
        samples=(Sample("permit.refund_fee", GOOD, clerk, "customer_service", "APP-100"),),
    )
```

Now try it. The part under `if __name__ == "__main__"` runs when you start the file, and not when a
tool imports it.

```python add permits.py
class Desk:
    """One platform, and what a clerk and a supervisor do with it."""

    def __init__(self) -> None:
        self.platform = Platform.build(build())

    def ask(self, about: str, key: str, **changes: str) -> str:
        """Ask for a refund in a run about one applicant, and say what came back."""
        run = self.platform.begin(
            principal=signed_in("clerk-1", "permit_clerk"),
            workload=WorkloadIdentity("permits", "1", "laptop"),
            purpose="customer_service",
            subject=about,
        )
        try:
            run.act("permit.refund_fee", GOOD | changes, key=key)
        except ApprovalRequired:
            self.approve()
        except PolicyDenied as refusal:
            auditor = signed_in("auditor-1", "auditor")
            why = self.platform.why(refusal.action_id, reader=auditor, reason="trying it out")
            return f"no: {why}"
        try:
            return f"paid: {run.act('permit.refund_fee', GOOD | changes, key=key).external_ref}"
        except NotExecuted:
            return "approved, and the office said no"

    def approve(self) -> None:
        supervisor = signed_in("supervisor-1", "permit_supervisor")
        (waiting,) = self.platform.approvals.pending(reader=supervisor)
        item = self.platform.approvals.look(  # opening it is on record, and a vote needs it
            waiting.approval_id, reader=supervisor, reason="to decide the refund"
        )
        for name, text in item.packet.preview.items():
            print(f"    the supervisor reads: {name}: {text}")
        self.platform.approvals.vote(
            approval_id=item.approval_id,
            approver=supervisor,
            outcome=DecisionOutcome.APPROVED,
            packet_digest=item.packet_digest,
            now=datetime.now(UTC),
        )


if __name__ == "__main__":
    desk = Desk()
    print("over the limit:   ", desk.ask("APP-100", "a", amount="900"))
    print("not withdrawn:    ", desk.ask("APP-100", "b", permit="PER-200"))
    print("another applicant:", desk.ask("APP-100", "c", applicant="APP-300"))
    print("another's permit: ", desk.ask("APP-100", "d", permit="PER-300"))
    print("a good one:       ", desk.ask("APP-100", "e"))
    print("the same again:   ", desk.ask("APP-100", "e"))
    print("with a new key:   ", desk.ask("APP-100", "f"))
    print("payments made:    ", len(office.payments))
```

```console run
$ python permits.py
over the limit:    no: amount_above_bound
not withdrawn:     no: fact_missing:permit.refundable
another applicant: no: subject_mismatch
another's permit:  no: fact_missing:permit.refundable
    the supervisor reads: fee paid: 80 USD
    the supervisor reads: paid back before: no
    the supervisor reads: permit: PER-100, held by APP-100
    the supervisor reads: status: withdrawn
a good one:        paid: payment/1
the same again:    paid: payment/1
with a new key:    no: fact_missing:permit.refundable
payments made:     1
```

The guard catches "another applicant" by itself, because the run is about APP-100. In "another's permit"
everything names APP-100, and only the permit office knows that PER-300 is somebody else's. A new key is a
new request to the guard, so only the record can say that the fee went back already. A colleague's agent
with the same key is a new request too.

## 8. Keep the refusals as tests

Look in the other system each time. An error does not show that nothing was paid.

```python file test_permits.py
import permits
import pytest


@pytest.fixture(autouse=True)
def fresh_office(monkeypatch):
    monkeypatch.setattr(permits, "office", permits.PermitOffice())


def test_a_fee_goes_only_to_the_applicant_who_paid_it():
    assert permits.Desk().ask("APP-100", "k", permit="PER-300").startswith("no: fact_missing")
    assert permits.office.payments == {}


def test_a_fee_goes_back_once_even_under_another_key():
    desk = permits.Desk()
    assert desk.ask("APP-100", "first").startswith("paid")
    assert desk.ask("APP-100", "second").startswith("no: fact_missing")
    assert len(permits.office.payments) == 1


def test_the_office_says_no_when_the_permit_changed_at_the_last_moment():
    desk = permits.Desk()
    pay_back = permits.office.pay_back

    def someone_was_faster(*asked):
        permits.office.permits["PER-100"].refunded = True
        return pay_back(*asked)

    permits.office.pay_back = someone_was_faster
    assert desk.ask("APP-100", "k") == "approved, and the office said no"
    assert permits.office.payments == {}
```

```console run
$ pytest -q test_permits.py
...                                                                                          [100%]
3 passed in 0.27s
```

## 9. Let something else attack it

```console run
$ causeway lint --app permits:build
2 files read, 0 errors, 0 warnings, 0 waivers
$ causeway conformance --app permits:build | sed -n 1,4p
Conformance of permits, profile general
========================================
54 controls attacked on 1 capability: 54 hold, 0 failed.
7 more were not attacked, because they do not apply here.
```

The full report says for each of the others why it does not apply.

`conformance` starts from your sample and changes one thing at a time. It attacks **the guard around your
capability**, with stand-ins for your handler and your facts. So it cannot tell you that your fact asks the
wrong question: the version of this page that paid the wrong person passed it. The tests in step 8 cover
that, and so does the skill [`causeway-capability-review`](../development-cycle.md).

## A list to go through

- [ ] One sentence, one action, no "any"
- [ ] Each condition in the sentence has a place in the code
- [ ] The fact and the handler ask whose record it is, and whether it was done already
- [ ] The tier fits the worst result for the person it lands on
- [ ] Every value a rule could care about is bound
- [ ] Every argument has a pattern, choices or a type narrow enough to judge
- [ ] Protected outputs have a label
- [ ] A cumulative limit, or ten small ones get past the limit for a large one
- [ ] The verifier looks for this action
- [ ] The reconciler can say "I do not know"
- [ ] The preview comes from the system of record
- [ ] `writes_facts=frozenset({"permit.refundable"})`, with the names of the facts it can change, if a rule
  relies on them later. Each action then waits for a person, so that an agent cannot make its own fact
- [ ] A limit or a fact for "once", whoever asks. A key covers one person
- [ ] A test for the refusal you care about most
