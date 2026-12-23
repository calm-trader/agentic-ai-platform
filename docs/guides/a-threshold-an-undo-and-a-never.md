# A threshold, an undo and a never

**For:** engineers. **You need:** [build your first capability](build-a-capability.md).
[Up: all pages](../index.md) · Next: [write a policy pack](write-a-policy-pack.md) ·
Look up: [every field of a pack or profile](../reference/profiles.md)

An agent pays supplier invoices. Up to 500 dollars it pays alone. Above that a controller agrees. It can
ask the bank to recall a payment. It never changes a supplier's bank account. This page builds that in
one file, `invoices.py`, and shows four places where the first attempt usually goes wrong.

## The records

```python file invoices.py
"""Pay supplier invoices: small ones alone, large ones with a controller."""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path


@dataclass
class Invoice:
    supplier: str
    total: Decimal
    paid: dict[str, Decimal] = field(default_factory=dict)  # by idempotency key
    recalled: set[str] = field(default_factory=set)

    @property
    def open(self) -> Decimal:
        return self.total - sum(self.paid.values(), Decimal(0))


class Refused(Exception):
    """The ledger said no, and changed nothing."""


class Ledger:
    def __init__(self) -> None:
        self.invoices = {
            "INV-100": Invoice("SUP-10", Decimal(120)),
            "INV-200": Invoice("SUP-10", Decimal(900)),
            "INV-300": Invoice("SUP-10", Decimal(700)),
        }

    def find(self, number: str | None, supplier: str | None) -> Invoice | None:
        invoice = self.invoices.get(number or "")
        return invoice if invoice is not None and invoice.supplier == supplier else None

    def pay(self, key: str, number: str, supplier: str, amount: Decimal) -> str:
        """Check and pay in one step."""
        invoice = self.find(number, supplier)
        if invoice is None or amount > invoice.open:
            raise Refused("that much is not open on this invoice")
        invoice.paid[key] = amount
        return f"payment/{number}"

    def recall(self, key: str, number: str, supplier: str) -> str:
        invoice = self.find(number, supplier)
        if invoice is None or not invoice.paid:
            raise Refused("nothing was paid on this invoice")
        invoice.recalled.add(key)
        return f"recall/{number}"


ledger = Ledger()
```

## The three actions

```python add invoices.py
from causeway.contracts.action import ActionIntent, CredentialGrant
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import RiskTier
from causeway.errors import NotExecuted
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityResult,
)


def pay(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    try:
        reference = ledger.pay(
            intent.idempotency_key, intent.resource, intent.subject, intent.amount
        )
    except Refused as no:
        raise NotExecuted(str(no)) from no
    return CapabilityResult(external_ref=reference)


def recall(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    try:
        reference = ledger.recall(intent.idempotency_key, intent.resource, intent.subject)
    except Refused as no:
        raise NotExecuted(str(no)) from no
    return CapabilityResult(external_ref=reference)


def never(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
    raise NotExecuted("an agent never does this")


INVOICE = ArgumentSpec("invoice", ArgumentType.STRING, "Invoice", pattern=r"INV-\d{3}")
SUPPLIER = ArgumentSpec("supplier", ArgumentType.STRING, "Supplier", pattern=r"SUP-\d{2}")
CONTROLLER = ApprovalRequirement("payments", authority=frozenset({"controller"}))

pay_invoice = Capability(
    id="invoice.pay",
    version="1",
    owner="Head of Accounts Payable",
    domain="payables",
    summary="Pay one supplier invoice",
    risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
    arguments=(INVOICE, SUPPLIER, ArgumentSpec("amount", ArgumentType.DECIMAL, "In dollars")),
    bindings=ArgumentBindings(
        resource="invoice", subject="supplier", amount="amount", fixed_currency="USD"
    ),
    compensation_capability="invoice.recall_payment",  # and so not irreversible
    max_amount=Decimal(5000),
    limits=(
        Limit(LimitScope.RESOURCE, timedelta(days=365), max_count=1),
        Limit(LimitScope.SUBJECT, timedelta(days=30), max_amount=Decimal(8000)),
    ),
    approval=CONTROLLER,
    handler=pay,
    verifier=lambda intent, result: (
        ledger.invoices[intent.resource].paid.get(intent.idempotency_key) == intent.amount
    ),
    reconciler=lambda intent, key: key in ledger.invoices[intent.resource].paid,
)

recall_payment = Capability(
    id="invoice.recall_payment",
    version="1",
    owner="Head of Accounts Payable",
    domain="payables",
    summary="Ask the bank to recall the payment of one invoice",
    risk_tier=RiskTier.R3_CUSTOMER_IMPACT,
    arguments=(INVOICE, SUPPLIER),
    bindings=ArgumentBindings(resource="invoice", subject="supplier"),
    irreversible=True,
    approval=CONTROLLER,
    handler=recall,
    verifier=lambda intent, result: (
        intent.idempotency_key in ledger.invoices[intent.resource].recalled
    ),
    reconciler=lambda intent, key: key in ledger.invoices[intent.resource].recalled,
)

change_account = Capability(
    id="supplier.change_bank_account",
    version="1",
    owner="Head of Accounts Payable",
    domain="payables",
    summary="Change where a supplier is paid",
    risk_tier=RiskTier.R5_PROHIBITED,
    arguments=(SUPPLIER,),
    bindings=ArgumentBindings(resource="supplier"),
    handler=never,
)
```

## The rules

`amount_over` belongs to a `require` rule. An `allow` rule may not use it: "allow above 500" is nearly
always a limit written backwards.

```json file invoices.json
{
  "name": "payables",
  "version": "1",
  "kind": "domain",
  "description": "What the payables assistant may do.",
  "owns_domains": ["payables"],
  "hard_deny_capabilities": ["supplier.change_bank_account"],
  "rules": [
    {
      "id": "clerk-pays-invoices",
      "effect": "allow",
      "capabilities": ["invoice.pay"],
      "principal_roles": ["payables_clerk"],
      "purposes": ["internal_operations"],
      "facts": [{"name": "invoice.open", "max_age_seconds": 300}],
      "description": "A clerk's agent pays an invoice of this supplier that is still open."
    },
    {
      "id": "large-invoices-need-a-controller",
      "effect": "require",
      "capabilities": ["invoice.pay"],
      "amount_over": "500",
      "obligations": ["require_human_approval"],
      "description": "Above 500 dollars a controller agrees."
    },
    {
      "id": "clerk-asks-for-a-recall",
      "effect": "allow",
      "capabilities": ["invoice.recall_payment"],
      "principal_roles": ["payables_clerk"],
      "purposes": ["internal_operations"],
      "description": "A clerk may ask to recall a payment."
    }
  ]
}
```

## The app

```python add invoices.py
from causeway.contracts.facts import Fact, FactRequest
from causeway.contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from causeway.errors import ApprovalRequired, LimitReached, PolicyDenied
from causeway.gateway.facts import answer
from causeway.policy import load_pack
from causeway.profiles import load_profile
from causeway.sdk import AppSpec, Platform, UseCase
from causeway.sdk.app import Sample

SMALL = {"invoice": "INV-100", "supplier": "SUP-10", "amount": "120"}
PAID = {"invoice": "INV-100", "supplier": "SUP-10"}


class LedgerFacts:
    """Is this an invoice of this supplier with something left to pay?"""

    names = frozenset({"invoice.open"})

    def fetch(self, request: FactRequest) -> Fact | None:
        invoice = ledger.find(request.resource, request.subject)
        if invoice is None:
            return None
        return answer(
            request, holds=invoice.open > 0, source="ledger", ref=f"invoice/{request.resource}"
        )


def clerk(name: str) -> Principal:
    return Principal(
        name,
        PrincipalKind.HUMAN,
        "example-company",
        frozenset({"payables_clerk"}),
        auth_strength=AuthStrength.MULTI_FACTOR,
        authenticated_at=datetime.now(UTC),
    )


def build() -> AppSpec:
    who, why = clerk("clerk-1"), "internal_operations"
    return AppSpec(
        name="payables",
        profile=load_profile("general"),
        use_case=UseCase(
            id="AI-20",
            title="Supplier invoices",
            owner="Head of Accounts Payable",
            impact="standard",
            review_by=date(2099, 1, 1),
        ),
        capabilities=(pay_invoice, recall_payment, change_account),
        domain_packs=(load_pack(Path(__file__).with_name("invoices.json")),),
        fact_providers=(LedgerFacts(),),
        samples=(
            Sample("invoice.pay", SMALL, who, why, "SUP-10"),
            Sample("invoice.recall_payment", PAID, who, why, "SUP-10"),
        ),
    )
```

## See the threshold

`policy simulate` starts from the app's sample. `--arguments` replaces the values.

```console run
$ causeway policy simulate --app invoices:build invoice.pay --all-facts | sed -n 1,3p
ALLOW invoice.pay
reason: allowed: invoice.pay at R3: deterministic part only; signals still to come
rules: clerk-pays-invoices
$ causeway policy simulate --app invoices:build invoice.pay --all-facts --arguments '{"invoice": "INV-300", "supplier": "SUP-10", "amount": "700"}' | sed -n 1,3p
REVIEW invoice.pay
reason: approval_required: invoice.pay at R3: deterministic part only; signals still to come
rules: clerk-pays-invoices, large-invoices-need-a-controller
$ causeway policy simulate --app invoices:build supplier.change_bank_account --arguments '{"supplier": "SUP-10"}' --purpose internal_operations | sed -n 1,2p
DENY supplier.change_bank_account
reason: prohibited_autonomy: an agent may never do this
```

`ALLOW` for 120 dollars, `REVIEW` for 700 with the second rule in the list, `DENY` for the bank account.
"Signals still to come" means that the judge has not been asked. A sign of injection can still stop the
small payment.

The never has no sample, so `simulate` wants its arguments and purpose. Leave the sample out on purpose:
each sample is a call that should work, and `causeway conformance` reports one that no rule allows.

`simulate` does not count. It knows nothing of what was paid before, so it cannot show a `Limit`.

## The threshold depends on the undo

`compensation_capability` names the action that undoes this one. Suppose you write `irreversible=True`
instead, because it is quicker:

```console run
$ sed 's/compensation_capability="invoice.recall_payment",.*/irreversible=True,/' invoices.py > no_undo.py
$ causeway policy simulate --app no_undo:build invoice.pay --all-facts | sed -n 1,3p
REVIEW invoice.pay
reason: approval_required: invoice.pay at R3: deterministic part only; signals still to come
rules: clerk-pays-invoices
```

Now a controller must agree to 120 dollars too, and no rule asked for it. The engine sends every
irreversible action of tier R3 to a person, so `amount_over` changes nothing. Three other things have the
same effect: a tier of R4, a capability that lists `writes_facts`, and a profile that wants a person for
every R3 action, as `healthcare` does.

Name an undo only if it works. The platform checks that the capability exists, and the approver sees its
name. It does not run it for you. Here the recall is itself irreversible, so a controller always agrees to it.

## A threshold can be split

Invoice INV-200 is for 900 dollars. Two payments of 450 are each below 500, and the ledger accepts both,
because 900 is what is owed. So the threshold needs a limit next to it: one payment for each invoice.

```python run
from dataclasses import replace

import invoices
from causeway.contracts.identity import WorkloadIdentity
from causeway.errors import CausewayError
from causeway.sdk import Platform


def ask(platform, who, key, invoice, amount):
    """One clerk's agent asks to pay, and this says what it heard back."""
    run = platform.begin(
        principal=invoices.clerk(who),
        workload=WorkloadIdentity("payables", "1", "laptop"),
        purpose="internal_operations",
        subject="SUP-10",
    )
    arguments = {"invoice": invoice, "supplier": "SUP-10", "amount": amount}
    try:
        return run.act("invoice.pay", arguments, key=key).external_ref
    except CausewayError as answer:
        return answer


app = invoices.build()
unlimited = replace(invoices.pay_invoice, limits=())
careless = Platform.build(replace(app, capabilities=(unlimited, *app.capabilities[1:])))
print("without the limit:", ask(careless, "clerk-1", "first half", "INV-200", "450"))
print("                  ", ask(careless, "clerk-1", "second half", "INV-200", "450"))

invoices.ledger = invoices.Ledger()
platform = Platform.build(app)
print("with the limit:   ", ask(platform, "clerk-1", "first half", "INV-200", "450"))
print("                  ", ask(platform, "clerk-1", "second half", "INV-200", "450"))
```

```text output
without the limit: payment/INV-200
                   payment/INV-200
with the limit:    payment/INV-200
                   limit_reached
```

The limit per supplier in the same capability catches the other way to split: many small invoices.

## Once per invoice, whoever asks

A key stops a repeat by **the same person's agent**. The guard ties each key to the person, so that nobody can
block or read another's action by guessing its key. Two colleagues with the same key are two actions.

```python run
print("clerk-1:      ", ask(platform, "clerk-1", "INV-100", "INV-100", "120"))
print("clerk-1 again:", ask(platform, "clerk-1", "INV-100", "INV-100", "120"))
print("clerk-2:      ", ask(platform, "clerk-2", "INV-100", "INV-100", "120"))
print("half, clerk-2:", ask(platform, "clerk-2", "first half", "INV-200", "450"))
print("payments made:", sum(len(each.paid) for each in invoices.ledger.invoices.values()))
```

```text output
clerk-1:       payment/INV-100
clerk-1 again: payment/INV-100
clerk-2:       not_permitted
half, clerk-2: limit_reached
payments made: 2
```

The second line is the first payment's receipt again. The third is a new action, and the fact
`invoice.open` stops it: the ledger says that nothing is left to pay. In the fourth, 450 dollars are still
open, and only the limit stops it. Use both:

| | Holds for | Two at the same moment |
|---|---|---|
| The key | One person's agent | One runs |
| `Limit(LimitScope.RESOURCE, ..., max_count=1)` | Everyone in the tenant, within the window | One runs. The store checks it in the transaction that starts the action |
| A fact from your records | Everyone, for as long as the record says so | Both may pass. Your handler must check again, as `Ledger.pay` does |

A limit counts what ran and what may have run. It keeps counting after a recall, so paying a recalled
invoice again waits for the window or needs another way.

## The never

`supplier.change_bank_account` has tier R5, and that alone is enough: no role, rule or approval opens it.
The pack repeats it under `hard_deny_capabilities`, so that a person who reads only the JSON sees it, and
`causeway lint` does not report an action that no rule mentions. It needs no verifier and no approver. Its
handler says no as well.

Why register something that never runs? The attempt is then on record with a reason, and nobody can
later register the same name in a lower tier without removing this line.

## Let something else attack it

```console run
$ causeway lint --app invoices:build
2 files read, 0 errors, 0 warnings, 0 waivers
$ causeway conformance --app invoices:build | sed -n 3p
56 controls attacked on 3 capabilities: 49 hold, 0 failed, 7 do not apply here.
```

The claims desk in [`skills/evals/base`](../../skills/evals/base/claims_desk/capabilities.py) is a second
example. There a supervisor decides on every payment, and above 250 dollars the officer must also sign in
again: a `require` rule with `min_auth_strength` in place of an approval.
