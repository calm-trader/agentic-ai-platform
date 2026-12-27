# Build your first capability

| Condition | Where to check it |
|---|---|
| One permit for this applicant | Bind both ids. Look them up together |
| Withdrawn and still refundable | Ask the office before approval and again when paying |
| The full fee, at most 200 dollars, once | Cap the amount, total it per permit and mark the fee refunded |
| A supervisor agrees | Show the record and bind the vote to the packet |
| The payment landed | Look it up by the key used to pay |

Start after the [quickstart](quickstart.md).
[Up: all pages](../index.md) · Next: [a threshold, an undo and a never](a-threshold-an-undo-and-a-never.md)

A **capability** is one action an agent may ask for. This page builds one from nothing: refund the
fee for a permit. You write one file, `permits.py`, part by part, and one policy file next to it.
Start in an empty folder. A test does the same and runs all of it.

## 1. Say it in one sentence

> Refund the full fee of one permit, up to 200 dollars and only once, to the applicant it belongs to, if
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

This stand-in keeps payments in memory. It can recover a lost reply in the
same process. A real office needs durable records across restarts.

The permit knows its applicant and whether the fee went back. The office remembers the key of each payment,
so that you can ask it later about this one. The amount must equal the
full fee. Otherwise paying one cent could mark an entire fee refunded.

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

- **Use what is in `intent`.** The guard checked those values and no others. If you look something
  up, look it up *with* them, as `find` does.
- **Send what the approver read.** `grant.preview` is that text. The guard compares it with your
  system just before the start, and your system can still change after that. So give it to the system
  that sends, and let that one compare and send in one step. Raise `NotExecuted` if it differs.
- **Raise `NotExecuted` only when you are sure.** Let every other error through. The guard then
  records "unknown" and does not try again. [Why](../how-it-works/states.md#how-a-handler-reports-failure).
- **The verifier asks for this action**, by its key or reference. "There is a refund for this
  person" may be true because of last week's.
- **Recover the record if you can.** After a timeout the verifier can only confirm
  what it can find. Here it needs the payment reference. A bare `True` says the
  payment landed but gives it no reference. Return `False` only for certain
  non-payment and `None` for doubt. [How recovery works](connect-your-systems.md#reconcilers).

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

`bindings` tells the guard which argument is the record, the person and the amount. Rules and limits then read
the value that will really be used. Use `resolves` to check a further id against a record.

Binding does not say that two values **belong together**. The guard sees that this run is about
APP-100 and that the action names APP-100. Only your records know whose permit PER-100 is. That is
what the fact is for.

### What does the handler touch?

| Declaration | Lowest tier | Extra work |
|---|---|---|
| `NOTHING` alone | R1 by default, R0 for an explicit public read | Return the subject from the record for a personal read. Return its tenant too for multiple tenants or `MANY` |
| `RECORD` | R2 | Name an undo or declare the action irreversible, which raises the floor to R3 |
| `MESSAGE` | R3 | Bind a destination. Check a separate resource with `resolves=` or expect review. If the same argument binds the subject and resource, it needs no second check. [Choose who writes the words](say-something-to-a-customer.md) |
| `MONEY` | R3 | Bind the amount and currency. Set a total and give a reconciler |
| `CARE`, `RIGHT`, `SYSTEM` | R3 | A person normally decides each call, even with an undo |

Declare every effect. A notice that ends a benefit touches both `MESSAGE` and
`RIGHT`. The highest floor wins. A lower tier fails when you construct the capability.
For a write, give the guard a verifier. For an ordinary R3 action, name who can approve.

### How to choose an id pattern and number bounds

Start with ids your system issues. Keep the real prefix and width.
Use `pattern=r"PER-\d{3}"` for PER-100. If digit counts vary, `r"PT-\d+"`
works too. A digits-only pattern needs a binding or a fact such as
`resolves="order.exists"`, even if the field accepts a label. The whole value must match. A pattern with an open repeat
allows at most 64 characters in the id. A bounded one allows 128.
A smaller `max_length` still applies.

The registry reads the pattern. White space and unbounded letters fail
even with a separate length limit. That includes repeated groups of
words joined by hyphens or underscores. For a fixed menu use
`ArgumentType.ENUM`. If it names a payee, give it a pattern.
For prose use `text=Text.FOR_A_PERSON` with
`max_length`. Only reads may use `text=Text.SEARCH_WORDS`.

For each text argument, say where the capability sends it. Name one
fixed destination or bind a recipient and list the allowed destinations.
A message must bind the recipient. A binding alone permits no sends.
Import `INSIDE` from `causeway.registry`. Use `destinations=INSIDE`
only if the text stays in your own systems. The guard cannot check that promise.

A reversible `RECORD` can save a note without anyone reading it.
If colleagues rely on the text, name an approver and add
`require_human_approval` to a matching rule. `Text.FOR_A_PERSON` alone asks nobody.

Choose the smallest and largest values the operation supports, in the
units the handler uses. Include both endpoints. For an effect every
`INTEGER` or `DECIMAL` needs both bounds, even a version number,
unless it is the bound amount. Use integers for integer bounds.
For decimals use integers or finite `Decimal` values. Check both ends
and a value just outside each. The guard checks each call. Reviewers
see the range and the exported tool describes it.

For a price, discount or rate, set `minimum` and `maximum` even on the bound amount.
`max_amount` and `amount_over` cannot catch a price that is too low.

### What the message says, what to write

| What the message says | What to write |
|---|---|
| `pattern admits white space` | For PER-100 replace `r"PER-\s*\d{3}"` with `r"PER-\d{3}"` |
| `pattern has unbounded letters` | If prefixes have two to four letters, replace `r"[A-Z]+-\d+"` with `r"[A-Z]{2,4}-\d+"` |
| `can hold a card number, SSN or key` | Keep the order prefix. Use `r"ORD-\d{16}"` in place of `r"\d{16}"` |
| `has no bounds` | For a loan of one to 365 days add `minimum=1, maximum=365` to the integer argument |
| No warning for a price without a floor | For prices from 5 to 500 set `minimum=5, maximum=500` on the amount argument. Test 4.99 and 5 |
| `text has no destination` | For a search of an internal manual add `destinations=INSIDE` to the capability |
| `items have no fact` | Remove the waiver for the tool list or add `resolves="on_loan"` to the list and supply that fact for each tool |
| `unusable currency choices` | For a USD desk use `choices=("USD",)` with `currencies=frozenset({"USD"})` and a USD total |

### Which values need protection?

Each output needs a label. Here `OPEN` lets the agent read the status.
Detectors still scan it. They cannot tell whether you chose the right label.

Registration tries sample card numbers, social security numbers and
keys. For a real protected field declare the labels it accepts with
`accepts_labels`. A sample check cannot find every secret.

Look up a recipient's address from the record and bind a channel.
For an address to store use `holds_address=True`. It allows unbounded
letters in an address pattern and sets a 254-character ceiling.
Use `r"[^@\s]+@[^@\s]+\.[^@\s]+"` for a simple shape. Both `\S` and `[^\s]`
exclude white space. The guard refuses Unicode white space anywhere in an id.
Secret checks still apply.

Bind the party whose address or account changes as the subject. Do this
even for a one-way write or an optional address. Each undo, including an
undo of an undo, must also bind the party. The argument names can differ.
For example, use `ArgumentBindings(subject="member_id", resource="tool_id")`
on the loan and `ArgumentBindings(subject="borrower", resource="booking_id")`
on the return.

**Known limit of the guard.** It cannot tell who owns a record in another
system. A booking and a tool can share a number. A tool can change hands.
Every write, including an undo, must check the owner in the operation
that changes the record. Compare the stored owner with the bound
`intent.subject`. For a case that only the opener may close, compare the
opener with `intent.principal_id` when closing it. Use the right tenant
and the right kind of id. Refuse a missing record or a different owner before
making any change. Raise `NotExecuted` only when nothing happened.
An earlier lookup or approval cannot replace this check.

For 72 hours after a write or a possible restoration starts, a payment
or a message with labelled data needs an independent reviewer. This applies
even with a fact or `no_person`. Include the supplier id on the payment.
A bill id alone may miss the supplier.

**Which arguments name a person or company?** Set `names_party` on
each `ArgumentSpec` that needs an answer. The guard compares whole
values in the same tenant. It checks each list item separately.

| Where the guard looks | What counts |
|---|---|
| Address write or possible restoration | The bound subject and resource, plus arguments with `names_party=True` |
| Payment or labelled message | The subject and resource, plus every argument that can hold an id unless it says `names_party=False` |
| Vote or settlement | The same as for a payment, with the [reviewer rules](../how-it-works/decision.md). A fixed destination also counts for a vote |

On an address write and each undo declared by this build, give an
answer for free text, patterned strings, whole numbers and lists
without choices. This includes a bound destination, a bound list and
an id checked by `resolves`. The address itself needs no answer.
The subject and resource always count. They cannot say `False`.
Choices count on the change only if marked `True`. A decimal or a
yes or no cannot hold an id and cannot say `True`.

For example, if the destination is the supplier, use
`ArgumentSpec("supplier", ArgumentType.STRING, "Supplier", pattern=r"SUP-\d{3}", names_party=True)`.
For a shared branch use `resolves="branch_open", names_party=False`.
Use `names_party=False` for a note, a channel or a count such as days.
Check the meaning in the handler. A wrong `False` can hide a payee.
A wrong `True` can hold up unrelated payments.

On a payment, vote or settlement, a whole number can be an id.
A whole note or list item can match an id too. A sentence that
merely mentions it does not match. Binding a field as currency,
selecting outputs with it or counting it with `Limit.of` does
not exclude it. A return needs its own declaration.

The proposal digest covers the declarations. A later release cannot
change which arguments count for an earlier vote. Each write saves its
extra parties at the first start, including the whole declared list.
A later release may name that write as an undo. The guard follows both
stored and current undo declarations. Disposal keeps keyed references.

Each start counts separately. For a list the last item to start counts.
If another item starts after review, ask for a new approval. For an
unfinished list the packet gives the attempt time. Say the address changed
only after the verifier confirmed the effect. Otherwise it may have changed,
even if a person confirmed delivery. The requester and everyone who approved the change
cannot approve the payment. This includes changes that also moved money.
**Even a harmless change that was undone still warns.
Someone else must approve.** A return can warn even if the original
omitted an optional address. A match or a late id clears nothing.
A warning ends at exactly 72 hours or when it is certain the action never ran.
Plain reminders and statements without labelled slots keep their usual rules.

Patterns use ASCII by default. For bound ids in another script set
`any_script=True`. Other scripts' digits and some look-alike forms still
fail. At proposal the guard stores a party key. It uses NFC, matches
upper and lower case and ignores leading zeros in each digit group.
It keeps different letters apart. For example, ß matches ẞ and differs
from ss. ORD-7 and ord-007 name the same party. This applies to limits,
address warnings, refusals, open requests, payments, lists, returns and
reports. The handler gets the trimmed spelling. Use distinct ids for
separate limits.

People are compared by the id from their sign-in. Upper and lower case,
ß and ss, and full-width letters count as one person. Leading zeros
count: clerk-1 and clerk-01 are two people. The store indexes this key
for limits per person. Disposal clears the key and keeps a keyed reference
for starts that still count.

When the store format changes,
[start on a new file](take-it-to-production.md#when-you-take-a-newer-version).
Old totals and warnings stay in the old file.

### Which payments share a total?

For one currency, bind `fixed_currency="USD"` or the code you use.
For a menu bind the currency argument. Give it enum choices or a
string pattern with `currencies`. Every choice must be usable.
If you also set `currencies`, include the fixed code or every choice.

For an ISO 4217 currency, the amount must fit its minor unit.
USD accepts `25.50` and refuses `0.001`. Extra trailing zeros do not
change the value. Write `52439` for fifty-two thousand four hundred
and thirty-nine. The reviewer sees `52,439.00 USD`. For a private unit
such as points, set any precision rule your system needs.

A money total must cover at least 30 days per resource, or per subject
if there is no resource. Two capabilities paying against the same resource
share its currency total. Subject totals are per capability. A total of
200 still admits two payments of 80. The office enforces "once".

A total is kept for each currency, because euros and dollars do not add up. So if a capability takes more
than one currency, each amount limit names its own, as in `Limit(..., max_amount=Decimal(300),
currency="EUR")`, and every currency needs one. A person can then reach each of those limits. To bound
them together, add a limit with `max_count`: it counts over all currencies. `max_amount` on the
capability is one number for whatever currency is used.

For units, use `Limit(LimitScope.RESOURCE, timedelta(hours=1), max_total=40, of="quantity")`.
Make the argument required and give both bounds, for example
`ArgumentSpec("quantity", ArgumentType.INTEGER, "Units", minimum=1, maximum=20)`.
Two calls for 20 use the whole allowance for
this capability on this order. Give the undo the same integer argument
to put back the units it returns. A verified return of five makes room
for five more. It never restores a call under `max_count`.
[How returns affect totals](../how-it-works/decision.md#money-over-time).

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
            holds=(
                permit.withdrawn and not permit.refunded and request.currency == "USD"
                and request.amount == permit.fee
            ),
            source="permit-office",
            ref=f"permit/{request.resource}",
        )
```

Give [a Boolean answer](connect-your-systems.md#facts) when the record exists.
Return `None` if there is no record. Raise if the system is down so the caller can try later.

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
begin. Use `MANY` only if you mean every tenant. At `begin` name the
allowed capabilities and the subject. For a run about no person use
`NOBODY`. A capability that binds a subject then cannot run.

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
            capabilities=frozenset({"permit.refund_fee"}),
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
over the limit:    no: amount_above_bound: above the bound 200
not withdrawn:     no: fact_missing:permit.refundable: permit.refundable is absent, says no, is stale, or answers something else
another applicant: no: subject_mismatch: the action is about a different subject
another's permit:  no: fact_missing:permit.refundable: permit.refundable is absent, says no, is stale, or answers something else
    the supervisor reads: fee paid: 80 USD
    the supervisor reads: paid back before: no
    the supervisor reads: permit: PER-100, held by APP-100
    the supervisor reads: status: withdrawn
a good one:        paid: payment/1
the same again:    paid: payment/1
with a new key:    no: fact_missing:permit.refundable: permit.refundable is absent, says no, is stale, or answers something else
payments made:     1
```

The guard catches "another applicant" by itself, because the run is about APP-100. In "another's permit"
everything names APP-100, and only the permit office knows that PER-300 is somebody else's.
After payment a new key or a colleague's key makes a new request. The record says the fee
went back already. After [a person's no](../how-it-works/states.md#after-a-person-says-no),
changing the key alone cannot open another approval.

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

```console run
$ causeway lint --app permits:build
2 files read, 0 errors, 0 warnings, 0 waivers
$ causeway conformance --app permits:build | sed -n 1,4p
Conformance of permits, profile general
========================================
58 controls attacked on 1 capability: 58 hold, 0 failed.
11 more were not attacked, because they do not apply here.
```

The full report says for each of the others why it does not apply.

`conformance` starts from your sample and changes one thing at a time. It attacks **the guard around your
capability**, with stand-ins for your handler and your facts. So it cannot tell you that your fact asks the
wrong question: the version of this page that paid the wrong person passed it. The tests in step 8 cover
that, and so does the skill [`causeway-capability-review`](../development-cycle.md).

## If the action creates a record

When the undo binds “booking_id”, return that id in `external_ref` or declare
and return an output called “booking_id”. Use text or a whole number.
Return the id on lookup too. A slot alone cannot identify a lost booking.
[Test what the guard can still say](../how-it-works/states.md#what-an-undo-changes)
after cancelling one of two bookings.

## If the action takes a list

Bind `items` to a required list of ids with a pattern. Set `max_items`
and provide a reconciler. Give the list argument a fact such as
`resolves="on_loan"`. For each item check the subject and the item
(`request.resource`) against the loan (`request.parent_resource`).
If there is no parent binding the parent is `None`. An unresolved
reference stops the list before the handler runs.

Without that fact a person must check the ordered list. The refusal
above applies if you try to waive that review. The guard compares
items like resources and refuses duplicates and overlong
lists. A list action cannot move money, declare outputs or be a read.
The approval covers the order. The handler and verifier receive one
item at a time. [Plan for a partial result](operate-and-handle-incidents.md#a-list-stopped-part-way).

## A list to go through

- [ ] One sentence, one action, no "any"
- [ ] Each condition in the sentence has a place in the code
- [ ] The fact and the handler ask whose record it is, and whether it was done already
- [ ] The tier fits the worst result for the person it lands on
- [ ] Every value a rule could care about is bound
- [ ] Every argument has a pattern, choices or a type narrow enough to judge
- [ ] Every output names a label or explicitly says `OPEN`
- [ ] A cumulative limit, or ten small ones get past the limit for a large one
- [ ] The verifier looks for this action
- [ ] The reconciler can say "I do not know"
- [ ] The preview comes from the system of record
- [ ] `writes_facts=frozenset({"permit.refundable"})`, with the names of the facts it can change, if a rule
  relies on them later. Each action then waits for a person, so that an agent cannot make its own fact
- [ ] A limit or a fact for "once", whoever asks. A key covers one person
- [ ] A test for the refusal you care about most
