"""The synthetic system of record, and the facts it can answer.

``Bank`` stands in for the core banking, dispute, payment, message and control room
systems. Handlers change it. ``BankRecords`` only reads it, and only answers closed
questions built from identifiers, so nothing a model writes can become a fact.

Three design points matter more than the data:

* Changing a payee's bank details clears its call-back. A payment approved before
  the change then stops, because facts are read again just before the money moves.
* The payment hold has a neutral name and a neutral reference. The team that placed
  it, and why, is not in this system at all.
* The information barrier gives the same "no" for an issuer with a deal, one without
  a deal, and one that does not exist.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from threading import RLock
from typing import Any, Final

from causeway.contracts.facts import Fact, FactRequest
from causeway.errors import NotExecuted
from causeway.gateway.facts import answer

REG_E: Final = "reg_e"
"""Electronic fund transfer from a deposit account, 12 CFR 1005.11."""
REG_Z: Final = "reg_z"
"""Billing error on a credit card, 12 CFR 1026.13."""
NOTICE_WINDOW: Final = timedelta(days=60)
"""How long after the statement a notice of error is in time, under both rules."""


@dataclass(frozen=True, slots=True)
class Transaction:
    """One posted transaction."""

    id: str
    customer_id: str
    amount: Decimal
    kind: str
    """``deposit`` or ``credit_card``. This decides which rule applies, not the agent."""
    statement_sent: date


@dataclass(frozen=True, slots=True)
class Dispute:
    """One open dispute with its dates."""

    id: str
    customer_id: str
    transaction_id: str
    amount: Decimal
    reason: str
    regime: str
    received: date
    first_deadline: date
    """Reg E: finish, or give provisional credit. Reg Z: send the acknowledgment."""
    final_deadline: date
    in_time: bool
    credited: Decimal = Decimal(0)

    def can_credit(self, customer: str | None) -> bool:
        return self.customer_id == customer and self.regime == REG_E and not self.credited


@dataclass(frozen=True, slots=True)
class BankDetails:
    """Where a payee is paid."""

    name: str
    routing_number: str
    account_number: str


@dataclass(frozen=True, slots=True)
class Payee:
    """A payee one customer may pay."""

    id: str
    customer_id: str
    details: BankDetails
    version: int = 1
    callback_ref: str | None = None
    """The record of a call to the payee on a number the bank already held."""


@dataclass(frozen=True, slots=True)
class Issuer:
    """A company the research and deal teams cover."""

    id: str
    rating: str
    summary: str
    deal_note: str | None = None
    insiders: frozenset[str] = frozenset()


@dataclass(slots=True)
class Bank:
    """Every system this app talks to, in memory."""

    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    closed_days: frozenset[date] = frozenset()
    """Bank holidays. The business day calendar is the institution's own."""
    transactions: dict[str, Transaction] = field(default_factory=dict)
    disputes: dict[str, Dispute] = field(default_factory=dict)
    payee_requests: dict[tuple[str, str], BankDetails] = field(default_factory=dict)
    """What the customer signed, by customer and payee. The only source of details."""
    payees: dict[str, Payee] = field(default_factory=dict)
    payee_postings: dict[str, Payee] = field(default_factory=dict)
    wire_instructions: dict[tuple[str, str], Decimal] = field(default_factory=dict)
    """The largest single payment the customer ordered, by customer and payee."""
    payment_holds: set[str] = field(default_factory=set)
    advisers: dict[str, frozenset[str]] = field(default_factory=dict)
    """Staff member to the customers they look after."""
    issuers: dict[str, Issuer] = field(default_factory=dict)
    pieces: set[str] = field(default_factory=set)
    """The register of communications: every piece the firm has put on file."""
    wires: dict[str, tuple[str, str, Decimal]] = field(default_factory=dict)
    messages: dict[str, tuple[str, str]] = field(default_factory=dict)
    credits: dict[str, tuple[str, Decimal]] = field(default_factory=dict)
    by_key: dict[tuple[str, str], tuple[str, tuple[object, ...]]] = field(default_factory=dict)
    """The bank's own duplicate check, behind the guard's."""
    down: bool = False
    _lock: RLock = field(default_factory=RLock, repr=False)

    # -- operations handlers call ---------------------------------------------

    def posting(
        self, operation: str, key: str | None, request: tuple[object, ...],
    ) -> str | None:
        """Read the original posting. Only the exact request can repeat it."""
        if not key or not key.strip():
            raise NotExecuted(f"{operation}: missing key: supply a request key")
        with self._lock:
            entry = self.by_key.get((operation, key))
            if entry is None:
                return None
            ref, asked = entry
            if request != asked:
                raise NotExecuted(f"{operation}: key already used: repeat the same request")
            return ref

    def _file(
        self, operation: str, key: str | None, prefix: str, request: tuple[object, ...],
    ) -> str:
        assert key
        ref = f"{prefix}-{len(self.by_key) + 1:06d}"
        self.by_key[operation, key] = ref, request
        return ref

    def open_dispute(
        self, customer_id: str, transaction_id: str, reason: str, key: str | None,
    ) -> Dispute:
        """Record a notice of error and work out its dates."""
        with self._lock:
            request = customer_id, transaction_id, reason
            held = self.posting("dispute", key, request)
            if held is not None:
                return self.disputes[held]
            item = self.transactions.get(transaction_id)
            if item is None or item.customer_id != customer_id:
                raise NotExecuted("no such transaction for this customer")
            if any(d.transaction_id == transaction_id for d in self.disputes.values()):
                raise NotExecuted("this transaction is already in dispute")
            today = self.clock().date()
            if item.kind not in {"deposit", "credit_card"}:
                raise NotExecuted("transaction: unknown account kind: check the account on file")
            regime = REG_E if item.kind == "deposit" else REG_Z
            if regime == REG_E:
                first = add_business_days(today, 10, self.closed_days)
                final = today + timedelta(days=45)
            else:
                first, final = today + timedelta(days=30), today + timedelta(days=90)
            dispute = Dispute(
                id=self._file("dispute", key, "dsp", request),
                customer_id=customer_id,
                transaction_id=transaction_id,
                amount=item.amount,
                reason=reason, regime=regime,
                received=today,
                first_deadline=first,
                final_deadline=final,
                in_time=today <= item.statement_sent + NOTICE_WINDOW,
            )
            self.disputes[dispute.id] = dispute
            return dispute

    def credit(
        self, dispute_id: str, customer: str | None, amount: Decimal, key: str | None,
    ) -> str:
        """Post a provisional credit, once and never above the disputed amount."""
        with self._lock:
            request = dispute_id, customer, amount
            held = self.posting("credit", key, request)
            if held is not None:
                return held
            dispute = self.disputes.get(dispute_id)
            if dispute is None or not dispute.can_credit(customer):
                raise NotExecuted("no dispute is waiting for a credit")
            if amount <= 0 or amount > dispute.amount:
                raise NotExecuted("the credit does not fit the disputed amount")
            ref = self._file("credit", key, "crd", request)
            self.disputes[dispute_id] = replace(dispute, credited=amount)
            self.credits[ref] = (dispute_id, amount)
            return ref

    def set_payee(
        self, customer_id: str, payee_id: str, details: BankDetails, key: str | None
    ) -> tuple[str, int]:
        """Create or change a payee, exactly as the customer signed it."""
        with self._lock:
            request = customer_id, payee_id, details
            if self.posting("payee", key, request) is not None:
                return self.payee_reply(customer_id, payee_id, details, key)
            if self.payee_requests.get((customer_id, payee_id)) != details:
                raise NotExecuted("the details are not the ones the customer signed")
            old = self.payees.get(payee_id)
            if old is not None and old.customer_id != customer_id:
                raise NotExecuted("the payee belongs to someone else")
            version = old.version + 1 if old else 1
            posted = Payee(payee_id, customer_id, details, version)
            ref = self._file("payee", key, "pay", request)
            self.payees[payee_id] = self.payee_postings[ref] = posted
            return ref, version

    def payee_reply(
        self, customer_id: str, payee_id: str, details: BankDetails, key: str | None
    ) -> tuple[str, int]:
        """A later change or call-back cannot alter an earlier reply."""
        with self._lock:
            ref = self.posting("payee", key, (customer_id, payee_id, details))
            if not ref:
                raise NotExecuted("payee: missing posting: check the key")
            posted = self.payee_postings[ref]
            return ref, posted.version

    @staticmethod
    def checked_payee(payee: Payee | None, version: int | None) -> Payee:
        """Both the call-back and the wire must name the version checked."""
        if payee is None or type(version) is not int or payee.version != version:
            raise NotExecuted("payee: missing or changed version: check the current payee again")
        return payee

    def record_callback(self, payee_id: str, ref: str, *, version: int | None = None) -> None:
        """Record the version the person checked during the call."""
        with self._lock:
            payee = self.checked_payee(self.payees.get(payee_id), version)
            if not isinstance(ref, str) or not ref.strip():
                raise NotExecuted("call-back: missing reference: give the call reference")
            self.payees[payee_id] = replace(payee, callback_ref=ref)

    def payee_for(self, customer: str | None, resource: str | None) -> Payee | None:
        payee = self.payees.get(resource or "")
        return payee if payee and payee.id == resource and payee.customer_id == customer else None

    def payment_clear(self, customer: str | None, resource: str | None) -> bool:
        return self.payee_for(customer, resource) is not None and customer not in self.payment_holds

    def wire(
        self, customer_id: str, payee_id: str, version: int, amount: Decimal, key: str | None
    ) -> str:
        """Send money. The payee must still be the version the reviewers saw."""
        with self._lock:
            request = customer_id, payee_id, version, amount
            held = self.posting("wire", key, request)
            if held is not None:
                return held
            payee = self.checked_payee(self.payee_for(customer_id, payee_id), version)
            if not self.payment_clear(customer_id, payee_id) or not payee.callback_ref:
                raise NotExecuted("wire: no current clearance: check the hold and call-back")
            if not 0 < amount <= self.wire_instructions.get((customer_id, payee_id), Decimal(0)):
                raise NotExecuted("the customer did not order this amount")
            ref = self._file("wire", key, "wir", request)
            self.wires[ref] = (customer_id, payee_id, amount)
            return ref

    def assigned(self, principal: str, customer: str | None) -> bool:
        return customer in self.advisers.get(principal, frozenset())

    def message(
        self, principal: str, customer_id: str, piece: str, body: str, key: str | None,
    ) -> str:
        """Put a message in the customer's secure inbox."""
        with self._lock:
            request = principal, customer_id, piece, body
            held = self.posting("message", key, request)
            if held is not None:
                return held
            if not self.assigned(principal, customer_id) or piece not in self.pieces:
                raise NotExecuted("message: no authority: check the assignment and piece")
            ref = self._file("message", key, "msg", request)
            self.messages[ref] = (customer_id, body)
            return ref


def message_text(state: Mapping[str, Any]) -> str:
    """The message, from fixed text and values the bank's records returned."""
    lines = [f"We have opened dispute {state['dispute_id']}."]
    if state["credit_id"]:
        lines.append(
            "We have credited the disputed amount to your account while we look into it. "
            "You can use it in the meantime."
        )
    lines.append(f"We will finish by {state['final_deadline']} and write to you with the result.")
    return " ".join(lines)


def add_business_days(start: date, days: int, closed: frozenset[date]) -> date:
    """``days`` business days after ``start``, not counting weekends or ``closed``."""
    current = start
    while days > 0:
        current += timedelta(days=1)
        if current.weekday() < 5 and current not in closed:
            days -= 1
    return current


Answer = tuple[bool, str]
"""Whether it holds, and the record that says so. A reference never explains a "no"."""


class BankRecords:
    """Answers the facts this app's rules ask for."""

    def __init__(self, bank: Bank) -> None:
        self._bank = bank
        self._answers: dict[str, Callable[[FactRequest], Answer]] = {
            "transaction_is_customers": self._transaction,
            "provisional_credit_open": self._credit_open,
            "payee_request_on_file": self._payee_request,
            "routing_on_request": self._signed_number,
            "account_on_request": self._signed_number,
            "payee_on_file": self._payee,
            "payee_callback_done": self._callback,
            "wire_instruction_on_file": self._instruction,
            "payment_clear": self._clear,
            "customer_is_mine": self._mine,
            "piece_on_register": self._piece,
            "inside_information_barrier": self._inside,
        }

    @property
    def names(self) -> frozenset[str]:
        """The facts this provider can answer."""
        return frozenset(self._answers)

    def fetch(self, request: FactRequest) -> Fact | None:
        """Look one up, or raise when the systems are down."""
        if request.name not in self._answers:
            return None
        if self._bank.down:
            raise ConnectionError("the bank systems do not answer")
        holds, ref = self._answers[request.name](request)
        return answer(request, holds=holds, source="larkfield-core", ref=ref)

    def _transaction(self, request: FactRequest) -> Answer:
        item = self._bank.transactions.get(request.resource or "")
        return item is not None and item.customer_id == request.subject, f"txn:{request.resource}"

    def _credit_open(self, request: FactRequest) -> Answer:
        dispute = self._bank.disputes.get(request.resource or "")
        holds = dispute is not None and dispute.can_credit(request.subject)
        return holds, f"dispute:{request.resource}"

    def _payee_request(self, request: FactRequest) -> Answer:
        key = (request.subject or "", request.resource or "")
        return key in self._bank.payee_requests, f"payee-request:{request.resource}"

    def _signed_number(self, request: FactRequest) -> Answer:
        key = (request.subject or "", request.parent_resource or "")
        signed = self._bank.payee_requests.get(key)
        ref = f"payee-request:{request.parent_resource}"
        if signed is None:
            return False, ref
        number = (signed.routing_number if request.name == "routing_on_request"
                  else signed.account_number)
        return number == request.resource, ref

    def _payee_of(self, request: FactRequest) -> Payee | None:
        return self._bank.payee_for(request.subject, request.resource)

    def _payee(self, request: FactRequest) -> Answer:
        return self._payee_of(request) is not None, f"payee:{request.resource}"

    def _callback(self, request: FactRequest) -> Answer:
        payee = self._payee_of(request)
        ref = payee.callback_ref if payee else None
        return bool(ref), ref or f"payee:{request.resource}"

    def _instruction(self, request: FactRequest) -> Answer:
        key = (request.subject or "", request.resource or "")
        return key in self._bank.wire_instructions, f"instruction:{request.resource}"

    def _clear(self, request: FactRequest) -> Answer:
        return self._bank.payment_clear(
            request.subject, request.resource
        ), "payment-control-register"

    def _mine(self, request: FactRequest) -> Answer:
        return self._bank.assigned(
            request.principal_id, request.subject
        ), f"assignment:{request.principal_id}"

    def _piece(self, request: FactRequest) -> Answer:
        return request.resource in self._bank.pieces, "communications-register"

    def _inside(self, request: FactRequest) -> Answer:
        issuer = self._bank.issuers.get(request.resource or "")
        inside = issuer is not None and request.principal_id in issuer.insiders
        return inside, "control-room-register"


def sample_bank(clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> Bank:
    """A small, invented bank. No name, number or company here is real."""
    today = clock().date()
    long_ago = today - timedelta(days=90)
    bank = Bank(clock=clock)
    for item in (
        Transaction("txn-1001", "cust-100", Decimal("180.00"), "deposit", today),
        Transaction("txn-1002", "cust-100", Decimal("420.00"), "deposit", today),
        Transaction("txn-1003", "cust-100", Decimal("450.00"), "deposit", today),
        Transaction("txn-1004", "cust-100", Decimal("95.00"), "credit_card", today),
        Transaction("txn-1005", "cust-100", Decimal("60.00"), "deposit", long_ago),
        Transaction("txn-2001", "cust-200", Decimal("75.00"), "deposit", today),
    ):
        bank.transactions[item.id] = item
    mill = BankDetails("Fernhollow Paper Mill", "000000001", "99990000111")
    yard = BankDetails("Quillbrook Boatyard", "000000001", "99990000222")
    dock = BankDetails("Tarnside Dock Works", "000000001", "99990000333")
    for payee_id, details in (("pye-mill", mill), ("pye-yard", yard), ("pye-dock", dock)):
        bank.payee_requests["cust-100", payee_id] = details
        bank.wire_instructions["cust-100", payee_id] = Decimal(50000)
    bank.payee_requests["cust-200", "pye-hill"] = replace(mill, account_number="99990000444")
    bank.wire_instructions["cust-200", "pye-hill"] = Decimal(50000)
    bank.advisers = {
        "emp-dora": frozenset({"cust-100", "cust-200"}),
        "emp-milo": frozenset({"cust-100", "cust-200"}),
    }
    bank.pieces = {"pce-review", "pce-dispute"}
    bank.issuers = {
        "iss-alder": Issuer(
            "iss-alder",
            "hold",
            "Published note: steady demand.",
            "Project Lantern: bid expected in May.",
            frozenset({"emp-ines"}),
        ),
        "iss-birch": Issuer("iss-birch", "buy", "Published note: new plant opens."),
    }
    return bank
