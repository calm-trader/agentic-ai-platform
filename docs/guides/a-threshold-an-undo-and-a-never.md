# A threshold, an undo and a never

| Request | Decision | Why |
|---|---|---|
| Pay a supplier up to 500 USD | Normally wait. In this exercise a dated exception allows payment | A fact checks this supplier, invoice, currency and amount |
| Pay more than 500 USD | Ask a controller even with the exception | A separate rule still applies |
| Record a request to recall a payment | Ask a controller | This request cannot be undone |
| Change a supplier's bank account | Refuse | R5 has no handler |

Start in an empty folder after [building a capability](build-a-capability.md).
Build `invoices.py` in order. Save the JSON as `invoices.json`.
Run the Python exercises in one session. The ledger is invented.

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
from causeway.contracts.risk import RiskTier, Touches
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


INVOICE = ArgumentSpec("invoice", ArgumentType.STRING, "Invoice", pattern=r"INV-\d{3}")
SUPPLIER = ArgumentSpec("supplier", ArgumentType.STRING, "Supplier", pattern=r"SUP-\d{2}")
CONTROLLER = ApprovalRequirement("payments", authority=frozenset({"controller"}))

pay_invoice = Capability(
    id="invoice.pay",
    version="1",
    owner="Head of Accounts Payable",
    domain="payables",
    summary="Pay one supplier invoice",
    touches=Touches.MONEY,
    arguments=(INVOICE, SUPPLIER, ArgumentSpec("amount", ArgumentType.DECIMAL, "In dollars")),
    bindings=ArgumentBindings(
        resource="invoice", subject="supplier", amount="amount", fixed_currency="USD"
    ),
    irreversible=True,  # the ledger cannot bring the money back
    max_amount=Decimal(5000),
    limits=(
        Limit(LimitScope.RESOURCE, timedelta(days=365), max_amount=Decimal(5000)),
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
    summary="Record a recall request for one invoice",
    touches=Touches.RECORD,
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
    touches=Touches.RECORD,
    arguments=(SUPPLIER,),
    bindings=ArgumentBindings(resource="supplier"),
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
    covers_amount = names

    def fetch(self, request: FactRequest) -> Fact | None:
        invoice = ledger.find(request.resource, request.subject)
        if invoice is None:
            return None
        return answer(
            request, source="ledger", ref=f"invoice/{request.resource}",
            holds=(
                request.currency == "USD" and request.amount is not None
                and 0 < request.amount <= invoice.open
            ),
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
        tenants=frozenset({"example-company"}),
        version="1.0.0",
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

## The threshold depends on the exception

First try 120 dollars without an exception. This payment touches money
and is irreversible. Either reason alone would require a controller.

```console run
$ causeway policy simulate --app invoices:build invoice.pay --all-facts | sed -n 1,3p
REVIEW invoice.pay
partial decision, more checks are required
public code: needs_approval
```

For this exercise, add a short exception to the domain pack. The script
sets a date once when you prepare the file. Never renew it on application start.
The provider declares `covers_amount` because it checks the exact sum and currency.

```python run
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

path = Path("invoices.json")
pack = json.loads(path.read_text())
pack["no_person"] = [{
    "id": "pilot-1",
    "capability": "invoice.pay",
    "owner": "Head of Accounts Payable",
    "reason": "Pilot for ledger-checked payments with one payment per invoice.",
    "until": (datetime.now(UTC).date() + timedelta(days=7)).isoformat(),
}]
path.write_text(json.dumps(pack, indent=2))
```

## See the threshold

`policy simulate` starts from the app's sample. `--arguments` replaces the values.

```console run
$ causeway policy simulate --app invoices:build invoice.pay --all-facts | sed -n 1,3p
ALLOW invoice.pay
partial decision, more checks are required
reason: allowed: invoice.pay at R3: deterministic part only; signals still to come
$ causeway policy simulate --app invoices:build invoice.pay --all-facts --arguments '{"invoice": "INV-300", "supplier": "SUP-10", "amount": "700"}' | sed -n 1,3p
REVIEW invoice.pay
partial decision, more checks are required
public code: needs_approval
$ causeway policy simulate --app invoices:build supplier.change_bank_account --arguments '{"supplier": "SUP-10"}' --purpose internal_operations | sed -n 1,2p
DENY supplier.change_bank_account
public code: not_permitted
```

`ALLOW` for 120 dollars, `REVIEW` for 700 with the second rule in the list, `DENY` for the bank account.
"Signals still to come" means that the judge has not been asked. A sign of injection can still stop the
small payment.

The never has no sample, so `simulate` wants its arguments and purpose. Leave the sample out on purpose:
each sample is a call that should work, and the conformance suite reports one that no rule allows.

`simulate` does not count. It knows nothing of what was paid before, so it cannot show a `Limit`.

## When a recall is an undo

A recall request needs its own capability. Here `invoice.recall_payment`
records the request and its verifier checks that entry. The invoice
stays paid. Both actions say `irreversible=True`. A controller must
approve each request, even under the payment exception.

Only declare a `compensation_capability` if the action actually puts
things back. For this payment that means verifying the money came back.
Bind the same subject and invoice. [Add `RETURN_OF`](build-a-capability.md#return-part-of-a-payment)
to the refund arguments and supply `return_of` from the payment receipt’s `action_id`.
The guard never calls an undo automatically. The gate cannot tell what
the bank did. If you declare the request as an undo, the report can say
“Done, later undone” while the supplier still has the money.

Here the reconciler can answer yes or no because the verifier looks
up the key directly. After a timeout prefer the recovered
[`CapabilityResult`](connect-your-systems.md#reconcilers) if the
verifier needs a reference or other fields.

## A threshold can be split

Invoice INV-200 is for 900 dollars. Two payments of 450 are each below 500, and the ledger accepts both,
because 900 is what is owed. So the threshold needs a limit next to it: one payment for each invoice. Remove only the count limit for comparison.
The mandatory total stays in both versions.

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
        capabilities=frozenset({"invoice.pay"}),
    )
    arguments = {"invoice": invoice, "supplier": "SUP-10", "amount": amount}
    try:
        receipt = run.act("invoice.pay", arguments, key=key)
        return receipt.external_ref if receipt.external_ref is not None else receipt.result_class.value
    except CausewayError as answer:
        return answer


app = invoices.build()
payment = invoices.pay_invoice
unlimited = replace(payment, limits=tuple(l for l in payment.limits if l.max_count is None))
careless = Platform.build(replace(app, capabilities=(unlimited, *app.capabilities[1:])))
print("without count cap:", ask(careless, "clerk-1", "first half", "INV-200", "450"))
print("                  ", ask(careless, "clerk-1", "second half", "INV-200", "450"))

invoices.ledger = invoices.Ledger()
platform = Platform.build(app)
print("with count cap:   ", ask(platform, "clerk-1", "first half", "INV-200", "450"))
print("                  ", ask(platform, "clerk-1", "second half", "INV-200", "450"))
```

```text output
without count cap: payment/INV-200
                   payment/INV-200
with count cap:    payment/INV-200
                   limit_reached
```

The count limit stops the second half. It still lets the first half
through. If the pilot must pay only whole invoices, compare the amount
with the entire outstanding balance in both the fact and the ledger.
The separate supplier total bounds payments across many invoices.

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
clerk-1 again: duplicate
clerk-2:       not_permitted
half, clerk-2: limit_reached
payments made: 2
```

The second line reports a duplicate. Each call opens a new run, so only
the first sees the payment reference. The third is a new action. The fact
`invoice.open` stops it because the ledger shows nothing left to pay. In the fourth, 450 dollars are still
open. The count limit stops the payment. Each check covers a different failure.

| | Holds for | Two at the same moment |
|---|---|---|
| The key | One person's agent | One runs |
| `Limit(LimitScope.RESOURCE, ..., max_count=1)` | Everyone in the tenant, within the window | One runs. The store checks it in the transaction that starts the action |
| A fact from your records | Everyone, for as long as the record says so | Both may pass. Your handler must check again, as `Ledger.pay` does |

An open payment can also stop a new key on the same invoice in that
currency. [Check the first payment](operate-and-handle-incidents.md#unknown-outcomes)
before asking again.

A limit counts what ran and what may have run. A recall request
neither restores the balance nor frees a place under the limit.
A verified undo with an amount reduces the payment total. The call
still counts toward the one payment allowed per invoice.

## The never

`supplier.change_bank_account` has tier R5 and no handler. That alone is enough: no role, rule or approval
opens it.
The pack repeats it under `hard_deny_capabilities`, so that a person who reads only the JSON sees it, and
the linter does not report an action that no rule mentions. It needs no verifier and no approver.

Why register something that never runs? The attempt is then on record with a reason, and nobody can
later register the same name in a lower tier without removing this line.

## Let something else attack it

```console run
$ causeway lint --app invoices:build
invoices.py:118: CWL206 warning: invoice.recall_payment: does 'invoice' mean you change fact 'invoice.open'?
    fix: Check the handler. If it changes the fact, name it in writes_facts.
1 files read, 0 errors, 1 warnings, 0 waivers
$ causeway conformance --app invoices:build | sed -n 3p
56 controls attacked on 3 capabilities: 56 hold, 0 failed.
```

Lint asks about `invoice.open` because it found a verb for writing
and the word `invoice`. Check the ledger before acting on that warning.
Recording a request changes only `recalled`.
If a future capability restores the balance, declare that dependency
in its `writes_facts` and test the new decision.

[Write a policy pack](write-a-policy-pack.md) explains what happens when
the exception ends. [All pages](../index.md)
