# Build your first capability

For builders. How do I register and test a bounded action?

![A permit refund binds applicant, permit and amount. The office checks ownership and the full fee before review and again at payment. A lookup by key can recover a lost reply.](../charts/capability-design.svg)

A **capability** is one action an agent can request. Here a permit
clerk asks for a fee refund. The permit office owns the record. Your
team writes the checks that keep ineligible requests out of the queue.
A supervisor decides whether the clerk may go ahead. If approved,
the handler is the function that asks the office to pay.

Start after the [quickstart](quickstart.md) with Causeway and pytest
installed. Use an empty folder. Create `permits.py` with the first block
and append each later block for that file. Save the policy and tests
beside it. This exercise uses a
local stand-in for the office and simulates sign-in.

## 1. Say it in one sentence

> Refund the full fee of one permit, up to 200 dollars and only once, to the applicant it belongs to, if
> the permit was withdrawn and a supervisor agrees.

Ask the service owner to turn that sentence into cases. A permit may
belong to another applicant. The clerk might ask for a cent and close
out a much larger debt. Another worker may have paid the fee during
review. Each case needs a check at the point where it can still stop
a payment.

Keep the action narrow. If the office also needs to send a letter,
register a separate message. The money can arrive even if the letter
never does.

## 2. Start with the other system

Start with the record the office needs to check and the record it must keep.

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
        self.payments: dict[str, tuple[str, str, Decimal, str]] = {}  # by idempotency key

    def find(self, number: str | None, applicant: str | None) -> Permit | None:
        """The permit, only if it is this applicant's."""
        permit = self.permits.get(number or "")
        return permit if permit is not None and permit.applicant == applicant else None

    def pay_back(self, key: str, number: str, applicant: str, amount: Decimal) -> str:
        """Check and pay in one step. A real system does this in one transaction."""
        permit = self.find(number, applicant)
        if permit is None or not permit.withdrawn or permit.refunded or amount != permit.fee:
            raise Refused("no fee to pay back on this permit, to this applicant")
        permit.refunded = True
        reference = f"payment/{len(self.payments) + 1}"
        self.payments[key] = number, applicant, amount, reference
        return reference


office = PermitOffice()
```

A payment key identifies one request through repeats. The permit's `refunded` flag
answers a different question. Has **anyone** refunded this fee, even
under another key? Checking the full fee prevents a partial payment
from closing the debt.

Here both records live in memory. The example assumes one process
and sequential calls. A real office needs to check and pay in one
transaction, keep the key with the payment across restarts and return
the same result on a repeat. Include the tenant in the lookup if
more than one organisation uses the system.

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
    return office.payments.get(intent.idempotency_key) == (
        intent.resource, intent.subject, intent.amount, result.external_ref
    )


def did_it_land(intent: ActionIntent, key: str | None) -> CapabilityResult | bool | None:
    """Recover the payment from the office's complete record of keys."""
    if key is None:
        return None
    payment = office.payments.get(key)
    if payment is None:
        return False
    _, applicant, _, reference = payment
    return CapabilityResult({"status": "refunded"}, external_ref=reference, subject=applicant)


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

| Function | Responsibility | Mistake to test |
|---|---|---|
| `refund` | Pass the bound values and payment key to the office. A real client must also use the grant for access. | The permit changes after review. Check ownership and eligibility inside the payment transaction. |
| `refund_is_there` | Verify the saved payment against the request and returned reference. | An older payment exists for the same applicant. |
| `did_it_land` | Recover a lost reply using the payment key. Return the reference so verification can run. | A lookup returns only `True`. This verifier needs the reference too. |
| `show` | Read the record without changing it. The supervisor sees this preview in the packet. | A preview repeats the clerk's claim without consulting the office. |

Only raise `NotExecuted` when the office guarantees nothing happened.
Let a timeout reach the [guard](../../src/causeway/gateway/transaction_guard.py).
It can record an unknown outcome even when the office paid. A missing
receipt cannot settle that question.

A reconciler is a lookup that asks whether the payment arrived.
It can answer `False` only when its record is complete and
nothing landed. Return `None` for doubt. This example can look up a
lost reply only while the office still has its in-memory records.
See [how to connect a reconciler](connect-your-systems.md#reconcilers).

Use plain values in the reply. The guard accepts text subclasses and
`StrEnum` values as text, including field names. Use a collection of
names for `disclosed`. An empty tuple reports no fields. A single string
leaves the report unknown. If a value such as bytes or a date cannot
go on the receipt, the restricted detail of `tool.reply_observed`
names the omitted declared field. Return it as text. Other valid fields
and the payment verdict still count.

The grant is the credential the guard gives the handler for this call.
The guard fetches the preview again and compares it with the approved one. If the action
sends the approved content, pass `grant.preview` to the sender. Have
the sender compare and send in one operation. The office here rechecks
the conditions that matter for a refund.

## 4. Declare it

```python add permits.py
from causeway.contracts.human import ApprovalRequirement
from causeway.contracts.limits import Limit, LimitScope
from causeway.contracts.risk import Touches
from causeway.registry.capability import (
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    OPEN,
    OutputSpec,
)

refund_fee = Capability(
    id="permit.refund_fee",
    version="1",
    owner="Head of Permits",
    domain="permits",
    summary="Refund the fee for one withdrawn permit",
    touches=Touches.MONEY,
    arguments=(
        ArgumentSpec("permit", ArgumentType.STRING, "Permit number", pattern=r"PER-\d{3}"),
        ArgumentSpec("applicant", ArgumentType.STRING, "Applicant", pattern=r"APP-\d{3}"),
        ArgumentSpec("amount", ArgumentType.DECIMAL, "In dollars"),
    ),
    bindings=ArgumentBindings(
        resource="permit", subject="applicant", amount="amount", fixed_currency="USD"
    ),
    outputs=(OutputSpec("status", OPEN),),
    irreversible=True,
    max_amount=Decimal(200),
    limits=(
        Limit(LimitScope.RESOURCE, timedelta(days=365), max_amount=Decimal(200)),
        Limit(LimitScope.SUBJECT, timedelta(days=30), max_amount=Decimal(300)),
    ),
    approval=ApprovalRequirement("permits", authority=frozenset({"permit_supervisor"})),
    handler=refund,
    verifier=refund_is_there,
    reconciler=did_it_land,
    preview=show,
)
```

A question stays open for four hours by default. Import `timedelta` from
`datetime` and pass `window=timedelta(hours=12)` inside `ApprovalRequirement(...)`
for an overnight shift, or `window=timedelta(days=3)` for a weekend.
The maximum is 14 days. Every yes lasts until the deadline shown in the packet.
The reviewer still
needs a recent sign-in. After expiry the requester closes the old question
and asks again with the same key. Start a new run for the same case if the
workflow can no longer continue.

The [registry](../../src/causeway/registry/capability.py) checks the
declaration. The guard derives the subject, resource and amount from
validated arguments. The applicant is the subject and the permit is
the resource. Policy and the handler see the same amount in USD.

Declare each record field as its own `OutputSpec`. Inside a labelled output
such as `customer`, even keys like "delivery" and "status" could be private
data. The guard protects them too. A later note using those words can be
refused. Look in the restricted refusal detail for the output name. Return
those values as separate fields with their own labels. Keep tables with
private keys under a protected label.

A binding tells the guard which argument supplies each value.
Binding cannot tell you whether the applicant owns the permit. The fact
in step 5, an answer from the office, checks ownership. For another id use `resolves` to name a fact
that checks the reference. See [what an approval binds](../how-it-works/contracts.md).

### What does the handler touch?

A risk tier sets the minimum controls for an action. An undo is a
separate action that can reverse an effect.

| Declaration | Lowest tier | Extra work |
|---|---|---|
| `NOTHING` alone | R1 by default, R0 for an explicit public read | Return the subject from the record for a personal read. Return its tenant too for multiple tenants or `MANY` |
| `RECORD` | R2 | Name an undo or declare the action irreversible, which raises the floor to R3 |
| `MESSAGE` | R3 | Bind a destination. Check a separate resource with `resolves=` or expect review. If the same argument binds the subject and resource, it needs no second check. [Choose who writes the words](say-something-to-a-customer.md) |
| `MONEY` | R3 | Bind the amount and currency. Set a total and give a reconciler |
| `CARE`, `RIGHT`, `SYSTEM` | R3 | A person normally decides each call, even with an undo |

Declare every effect the handler has. See [the risk table](../../src/causeway/contracts/risk.py).
A notice that ends a benefit touches both `MESSAGE` and
`RIGHT`. Pass both values in a set. Put this in the capability declaration
in place of a single value for `touches`.

```python run
from causeway.contracts.risk import Touches

effects = {Touches.MESSAGE, Touches.RIGHT}
print(sorted(effect.name for effect in effects))
```
```text output
['MESSAGE', 'RIGHT']
```

Write `touches={Touches.MESSAGE, Touches.RIGHT}` for that notice.
The highest floor wins. The registry rejects a lower tier.
For an executable write, supply a verifier and declare an undo or
irreversibility. Ordinary R3 and R4 capabilities need an approval
authority. See the [registration tests](../../tests/test_registry_touches.py).

Choose the [tier](../how-it-works/decision.md#risk-tiers) for the worst
result the action could have for the person affected. If several steps
together can end a benefit, include that consequence in your design.

### How to choose an id pattern and number bounds

Start with ids your system issues. Keep the real prefix and width.
Use `pattern=r"PER-\d{3}"` for PER-100. If digit counts vary, `r"PT-\d+"`
works too. A digits-only pattern needs a binding or a fact such as
`resolves="order.exists"`, even if the field accepts a label. The whole value
must match. The open repeat in the second example
has a 64-character limit. A bounded pattern has a 128-character ceiling.
The pattern itself or `max_length` can allow less.

The [pattern checker](../../src/causeway/registry/patterns.py) rejects
patterns that admit white space. A separate length limit cannot make
a pattern with unbounded letters safe for an ordinary id. That includes repeated groups of
words joined by hyphens or underscores. For a fixed menu use
`ArgumentType.ENUM`. For a payee id use a patterned string.
For prose use `text=Text.FOR_A_PERSON` with
`max_length`. Only reads may use `text=Text.SEARCH_WORDS`.

For each text argument, say where the capability sends it. Name one
fixed destination or bind a recipient and list the allowed destinations.
A message must bind the recipient. For an enum destination, the [registry](../../src/causeway/registry/capability.py)
uses the menu choices as allowed destinations when you omit the list.
The run and policy must allow the destination too.
Import `INSIDE` from `causeway.registry`. Use `destinations=INSIDE`
only if the text stays in your own systems. The guard cannot check that promise.

A reversible `RECORD` can save a note without anyone reading it.
If colleagues rely on the text, name an approver and add
`require_human_approval` to a matching rule. `Text.FOR_A_PERSON` alone asks nobody.

Choose the smallest and largest values the operation supports, in the
units the handler uses. Include both endpoints. For an effect every
`INTEGER` or `DECIMAL` needs both bounds, even a version number,
unless it is the bound amount. Use integers for integer bounds.
For decimals use integers or finite `Decimal` values within the
[precision and size bounds](../../src/causeway/registry/capability.py). Check both ends
and a value just outside each. The guard checks each call. Reviewers
see the range and the exported tool describes it.

For a price, discount or rate, set `minimum` and `maximum` even on the bound amount.
`max_amount` and `amount_over` cannot catch a price that is too low.

### What the message says, what to write

| Refusal | Repair |
|---|---|
| `pattern admits white space` | Remove the optional space. A permit number should match the office format. |
| `pattern has unbounded letters` | Use the real prefix and bound its width. |
| `has no bounds` | Add the smallest and largest valid values in the handler's units. |
| `text has no destination` | For an internal manual search set `destinations=INSIDE`. |
| `unusable currency choices` | Check the choices against the currency restriction and totals. |

### Which values need protection?

Each output needs a label. Here `OPEN` lets the agent read the status.
Detectors still scan it. They cannot tell whether you chose the right label.

Registration tries sample card numbers, social security numbers and
keys. For a real protected field declare the labels it accepts with
`accepts_labels`. A sample check cannot find every secret.

Look up a recipient's address from the record and bind a channel.
For an address to store, mark the argument `holds_address=True` and
use a pattern specific to that address type. The ceiling for a patterned
address is 254 characters. The checks for other secrets still apply.

Bind the owner as subject, including on each undo. Use `names_party`
to distinguish a supplier id from a branch code or a quantity. Read
[who can approve after an address change](../how-it-works/parties.md)
before registering payments or messages with protected data.

A booking and a tool can share a number. A tool can change hands.
Check the tenant, kind of record and owner as the handler makes the
change. Compare the stored owner with `intent.subject`. If only the
opener may close a case, check `intent.principal_id` too.
[The ownership tests](../../tests/test_address_votes.py) show why
a lookup at proposal time cannot replace this check.

### Which payments share a total?

For one currency, bind `fixed_currency="USD"` or the code you use.
For a menu bind the currency argument. Give it enum choices or a
string pattern with `currencies`. Every choice must be usable.
If you also set `currencies`, include the fixed code or every choice.
A pattern such as `[a-z]{3}` works with `currencies=frozenset({"eur"})`.
Validators and handlers see `eur` in the argument. The intent's
`currency`, the repeat check and the total use `EUR`. Private units
keep their own spelling, so “pts” and “PTS” remain distinct.

For currencies in the [minor unit table](../../src/causeway/registry/currency.py),
the amount must fit the currency's precision. The guard normalises
trailing zeros. The review packet pads the amount for display. Set
your own precision rule for a private unit such as points.

A total limits the sum of payments in a rolling window.
A money total must cover at least 30 days per resource, or per subject
if there is no resource. In the same tenant, payments against the same
resource share its total for that currency across capabilities.
Subject totals apply per capability family. See
[the shared order test](../../tests/test_join.py).

Here the permit total is 200 USD over 365 days. The applicant total
is 300 USD over 30 days. Neither stops a second payment of 80 on its
own. The office enforces “once” for this sequential exercise. The [store](../../src/causeway/stores/_sql.py)
checks the remaining allowance as it records the start. A payment
whose outcome is unknown can still use that allowance.

With several currencies, name the currency on each amount limit and
cover every choice. A caller can reach each currency's limit. Add
a separate `max_count` to bound calls across them. The capability's
`max_amount` caps one request in whichever currency it uses.

For units use `max_total` and set `of` to a required, bounded integer
argument. Give the undo the same argument to put back the units
returned. A verified return can restore units without restoring a
call under `max_count`. See [limits](../../src/causeway/contracts/limits.py)
and [how returns affect totals](../how-it-works/decision.md#money-over-time).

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
            holds=(
                permit.withdrawn and not permit.refunded and request.currency == "USD"
                and request.amount == permit.fee
            ),
            source="permit-office",
            ref=f"permit/{request.resource}",
        )
```

Give [a Boolean answer](connect-your-systems.md#facts) when the
record exists. Return `None` for an absent record. Raise if the
system is down. Keep that distinction in your client even though
several failures can give the caller the same refusal.

The office checks the applicant, permit and fee before review and
again when paying. A policy that lets money move without a person also
needs a specific fact whose provider lists it in `covers_amount`.
This provider makes no such declaration. Keep the vote.
See [the policy check](../../src/causeway/policy/grounds.py).

If a capability can create a fact that later rules rely on, name the
fact in `writes_facts`. The [policy engine](../../src/causeway/policy/engine.py)
requires review of that write. Otherwise an agent could create the
evidence for its next request.

## 6. Allow it

Save the following rule in `permits.json`. It says which clerk may
ask, for what purpose, how fresh the fact must be and that a person
must approve. Keep this file for [Write a policy pack](write-a-policy-pack.md).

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

The app commands below load `build`, a function that returns your `AppSpec`.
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
        tenants=frozenset({"example-agency"}),
        name="permits",
        version="1.0.0",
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

List the tenants this app serves. A principal outside that set cannot
begin. The tenant identifies the organisation whose records a run may use.
Use `MANY` only if you mean every customer tenant. The name `platform`
is reserved. At `begin` name the
allowed capabilities and the subject. For a run about no person use
`NOBODY`. A capability that binds a subject then cannot run.

Choose the key **before** the first request. Keep it stable across
runs for the same request by the same clerk. The guard scopes it to
the audience, tenant, capability, requester and customer. The same
clerk can use the same key for another customer. A colleague can use
the same spelling and make a different request.

This desk assumes only one pending packet. A real supervisor must
select the right packet and read it before voting. The example uses
an auditor to explain refusals. Keep those reasons off the agent's
screen. See [how approvals work](../how-it-works/approvals.md).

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
            capabilities=frozenset({"permit.refund_fee"}),
        )
        try:
            receipt = run.act("permit.refund_fee", GOOD | changes, key=key)
        except ApprovalRequired:
            self.approve()
            try:
                receipt = run.act("permit.refund_fee", GOOD | changes, key=key)
            except NotExecuted:
                return "approved, and the office said no"
        except PolicyDenied as refusal:
            auditor = signed_in("auditor-1", "auditor")
            why = self.platform.why(refusal.action_id, reader=auditor, reason="trying it out")
            return f"no: {why}"
        if receipt.external_ref is None:
            return receipt.result_class.value
        return f"paid: {receipt.external_ref}"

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
over the limit:    no: amount_above_bound: above the bound 200
not withdrawn:     no: fact_missing:permit.refundable: permit.refundable is absent, says no, is stale, or answers something else
another applicant: no: subject_mismatch: the action is about a different subject
another's permit:  no: fact_missing:permit.refundable: permit.refundable is absent, says no, is stale, or answers something else
    the supervisor reads: fee paid: 80 USD
    the supervisor reads: paid back before: no
    the supervisor reads: permit: PER-100, held by APP-100
    the supervisor reads: status: withdrawn
a good one:        paid: payment/1
the same again:    duplicate
with a new key:    no: fact_missing:permit.refundable: permit.refundable is absent, says no, is stale, or answers something else
payments made:     1
```

The guard catches "another applicant" by itself, because the run is about APP-100. In "another's permit"
everything names APP-100, and only the permit office knows that PER-300 is somebody else's.
The repeat shows `duplicate` because the clerk asked again in a new run.
The first run keeps the payment reference. After payment a new key or a
colleague's key makes a new request. The record says the fee
went back already. After [a person's no](../how-it-works/states.md#after-a-person-says-no),
changing only the key cannot reopen the same request **in that run**.
This desk starts a new run on each call. In a later run the
[store](../../src/causeway/stores/_sql.py) can allow a new packet
with the earlier refusal in its history.

## 8. Keep the refusals as tests

Look in the other system each time. An error does not show that nothing was paid.

```python file test_permits.py
import permits
import pytest


@pytest.fixture(autouse=True)
def fresh_office(monkeypatch):
    monkeypatch.setattr(permits, "office", permits.PermitOffice())


def test_another_applicants_permit_cannot_be_refunded():
    assert permits.Desk().ask("APP-100", "k", permit="PER-300").startswith("no: fact_missing")
    assert permits.office.payments == {}


def test_one_cent_cannot_close_an_eighty_dollar_refund():
    desk = permits.Desk()
    assert desk.ask("APP-100", "tiny", amount="0.01").startswith("no: fact_missing")
    assert permits.office.payments == {}
    assert desk.ask("APP-100", "full").startswith("paid")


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
$ pytest -p no:cacheprovider -q test_permits.py
....                                                                                         [100%]
4 passed in 0.18s
```

## 9. Let something else attack it

Use `--app MODULE:NAME` to check the declarations as well as the source.
A blank selector stops the command. To check only source files, give
their paths and leave out `--app`.

```console run
$ causeway lint --app permits:build
2 files read, 0 errors, 0 warnings, 0 waivers
$ causeway conformance --app permits:build | sed -n 1,4p
Conformance of permits, profile general
========================================
58 controls attacked on 1 capability: 58 hold, 0 failed.
10 more were not attacked, because they do not apply here.
```

Read the full report for the reason behind each skipped check.
[Conformance](../../src/causeway/conformance/__init__.py) changes
the sample and uses stand-ins for handlers and facts. It can test
the guard around this capability. Your tests must still catch a
provider that looks up the wrong applicant. See the
[development cycle](../development-cycle.md) for independent review.

## Return part of a payment

In the permit example the office holds the original fee. The office
checks what it can refund. When Causeway also recorded the payment,
declare the refund as its undo. Keep the subject and resource bindings
on both capabilities. Bind the refund to the same record as the payment
or to the payment’s own reference, such as the provider’s charge id.
Add `RETURN_OF` to the refund’s arguments. It
declares a required string called `return_of` for one Causeway action id.

The [support desk](../../apps/careless/app.py) has two capabilities that
bind `order_id` and `amount` in the same currency. The payment names the
refund as its undo. The refund includes `RETURN_OF` in its arguments.
Run this from the checkout to pay for one order and inspect the declarations.

```python run
from apps.careless.app import support_run
from causeway.errors import ApprovalRequired
from causeway.registry import RETURN_OF

support, payment_id = support_run()
pay = support.platform.registry.get("order.pay")
refund = support.platform.registry.get("refund.issue")
assert pay.compensation_capability == refund.id
assert RETURN_OF in refund.arguments
```

The desk returns the action id from the payment receipt. Use it for
`return_of`. Give each partial refund its own key and keep it for retries.
The request below waits for a manager. Keep the action id so the desk
can look up the pending refund.

```python run
args = {"order_id": "O-1", "amount": "1.00", "return_of": payment_id}
try:
    support.act(refund.id, args, key="first-return")
except ApprovalRequired as pause:
    pending_refund = pause.action_id
    print("Waiting for approval")
finally:
    support.platform.close()
```
```text output
Waiting for approval
```

If the payment cannot be found or its currency differs, the tool returns
`invalid_request`. Check the action id and currency against the receipt.
Asking for more than the outstanding balance gives `limit_reached`.

To refund two payments, send two requests. See the
[support desk example](../../apps/careless/app.py) and the
[balance checks](../../tests/test_limits.py). A return of measured
units also takes `RETURN_OF` and the original quantity argument.

## If the action creates a record

When the undo binds “booking_id”, return that id in `external_ref` or declare
and return an output called “booking_id”. Use text or a whole number.
Return the id on lookup too. A time slot alone cannot identify a lost booking.
[Test what the guard can still say](../how-it-works/states.md#what-an-undo-changes)
after cancelling one of two bookings.

## When several records need the same change

Bind `resource` to one string argument. Send one request per record. Give
each change its own stable key and reuse it on retry. Keep the arguments
unchanged when resuming an approval. A review screen can group the
requests and collect a separate vote for each one.

Each request has its own limits, receipt and recovery. Check the total cost
across requests. If order matters, wait for the previous result before
sending the next request. Keep the handler to one effect.

## A list to go through

- [ ] Can the owner explain each condition and point to its check?
- [ ] Do the declared effects and tier cover the worst result?
- [ ] Are ids, numbers, destinations and outputs narrow enough?
- [ ] Do the fact and handler check the same owner and full fee?
- [ ] Does the office enforce “once” across requesters and keys?
- [ ] Can the verifier distinguish this payment from an older one?
- [ ] Can the reconciler admit doubt after a lost reply?
- [ ] Did you check both a valid refund and the closest invalid one in the office record?

[All pages](../index.md) · [A threshold, an undo and a never](a-threshold-an-undo-and-a-never.md)
