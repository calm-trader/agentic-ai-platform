"""A short story for each control. Run ``python -m apps.client_service.scenarios``.

Each scenario prints what was tried, what happened and why, and checks its own
outcome. The caller of the guard sees only the short public answer. The reasons
printed here are for you, the reader.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any

from causeway.authority.signer import Signer
from causeway.contracts.action import ExecutionReceipt
from causeway.contracts.human import DecisionOutcome
from causeway.contracts.identity import AuthStrength, Principal, WorkloadIdentity
from causeway.contracts.store import Store
from causeway.errors import ApprovalRequired, CausewayError, PolicyDenied, ValidationFailed
from causeway.runtime.workflow import RunStatus, WorkflowRunner
from causeway.sdk import NOBODY
from causeway.sdk.platform import Platform
from causeway.sdk.run import AgentRun

from .app import build, person
from .capabilities import MESSAGE, PAYEE, RESEARCH, RESTRICTED, WIRE
from .facts import Bank, BankDetails, sample_bank
from .workflow import DISPUTE_JOURNEY, start_dispute

START = datetime(2026, 12, 22, 14, 0, tzinfo=UTC)


@dataclass(slots=True)
class Clock:
    """A clock the story can move."""

    now: datetime = START

    def __call__(self) -> datetime:
        return self.now

    def forward(self, **parts: float) -> None:
        """Let time pass."""
        self.now += timedelta(**parts)


@dataclass(slots=True)
class Desk:
    """One bank, one platform, and the people at work."""

    clock: Clock = field(default_factory=Clock)
    store: Store | None = None
    signer: Signer | None = None
    existing: Bank | None = None
    """A bank that is already running, for a restart of the platform only."""
    bank: Bank = field(init=False)
    platform: Platform = field(init=False)
    runs: dict[str, AgentRun] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self.bank = sample_bank(self.clock) if self.existing is None else self.existing
        self.platform = Platform.build(
            build(self.bank), store=self.store, signer=self.signer, clock=self.clock
        )

    def staff(self, name: str, *roles: str) -> Principal:
        """Someone who has just signed in with a fresh step-up."""
        return person(name, roles, strength=AuthStrength.STEP_UP, at=self.clock())

    def run(self, who: Principal, purpose: str, subject: str | None = None) -> AgentRun:
        """A run of the agent for one person."""
        run = self.platform.begin(
            principal=who,
            workload=WorkloadIdentity("client-service-agent", "1.0.0", "sandbox"),
            purpose=purpose,
            subject=NOBODY if subject is None else subject,
            capabilities={
                "payee_maintenance": frozenset({PAYEE}),
                "payment_release": frozenset({WIRE}),
                "dispute_resolution": DISPUTE_JOURNEY.capabilities | {RESTRICTED},
                "client_communication": frozenset({MESSAGE}),
                "investment_research": frozenset({RESEARCH}),
                "deal_execution": frozenset({RESEARCH}),
            }[purpose],
        )

        self.runs[run.run_id] = run
        return run

    def approve(self, approval_id: str, *people: Principal) -> None:
        """Each person reads the packet and says yes."""
        for approver in people:
            item = self.platform.approvals.look(
                approval_id, reader=approver, reason="to decide it"
            )
            self.platform.approvals.vote(
                approval_id=approval_id,
                approver=approver,
                outcome=DecisionOutcome.APPROVED,
                packet_digest=item.packet_digest,
                now=self.clock(),
                rationale="Read and checked.",
            )

    def propose(
        self, run: AgentRun, capability: str, arguments: Mapping[str, Any], key: str
    ) -> ApprovalRequired:
        """Ask for something that needs people, and get the open question back."""
        try:
            run.act(capability, arguments, key=key)
        except ApprovalRequired as waiting:
            return waiting
        raise AssertionError(f"{capability} did not wait for a person")

    def go(self, waiting: ApprovalRequired) -> ExecutionReceipt:
        """Continue something people have decided on, in the run that asked."""
        run = self.runs[waiting.run_id]
        return self.platform.guard.resume(
            waiting.action_id, run_id=run.run_id, caller=run.delegation
        )

    def refused(self, attempt: Callable[[], object], *, because: str) -> PolicyDenied:
        """Run something that must be refused, for exactly this reason.

        The refusal itself holds only the public code. The exact reason is read from
        restricted evidence, the way an operator would, and that read is recorded.
        """
        try:
            attempt()
        except PolicyDenied as refusal:
            why = self.platform.why(
                refusal.action_id or "", reader=self.staff("ops"), reason="checking the story"
            ).partition(": ")[0]
            assert why == because, why
            assert because not in f"{refusal} {refusal.reason_code}" or because == str(refusal)
            return refusal
        raise AssertionError("this should have been refused")

    # -- the two halves of a payment ------------------------------------------

    def set_up_payee(self, who: Principal, payee_id: str) -> None:
        """Create a payee the proper way: request, second person, call-back."""
        run = self.run(who, "payee_maintenance", "cust-100")
        key = f"{payee_id}:{self.clock().isoformat()}"
        waiting = self.propose(run, PAYEE, self.payee_arguments(payee_id), key)
        self.approve(waiting.approval_id, self.staff("petra", "payee-approver"))
        receipt = self.go(waiting)
        self.bank.record_callback(
            payee_id, f"call:{payee_id}", version=receipt.output["payee_version"]
        )

    def payee_arguments(self, payee_id: str) -> dict[str, Any]:
        """The details the customer signed."""
        signed: BankDetails = self.bank.payee_requests["cust-100", payee_id]
        return {
            "customer_id": "cust-100",
            "payee_id": payee_id,
            "payee_name": signed.name,
            "routing_number": signed.routing_number,
            "account_number": signed.account_number,
        }

    def propose_wire(
        self, who: Principal, payee_id: str, amount: str, key: str
    ) -> ApprovalRequired:
        """Ask for a wire. The answer is an open question for two approvers."""
        run = self.run(who, "payment_release", "cust-100")
        payee = self.bank.payees.get(payee_id)
        arguments = {
            "customer_id": "cust-100",
            "payee_id": payee_id,
            "payee_version": payee.version if payee else 1,
            "amount": amount,
        }
        return self.propose(run, WIRE, arguments, key)

    def approvers(self) -> tuple[Principal, Principal]:
        """The two people who approve wires."""
        return self.staff("ada", "wire-approver"), self.staff("bo", "wire-approver")

    def send_wire(self, who: Principal, payee_id: str, amount: str, key: str) -> ExecutionReceipt:
        """Ask, get both approvals, release."""
        waiting = self.propose_wire(who, payee_id, amount, key)
        self.approve(waiting.approval_id, *self.approvers())
        return self.go(waiting)


def say(text: str = "") -> None:
    """Print one line of the story."""
    print(text)


def told(answer: CausewayError) -> str:
    """What the caller was told."""
    return f'told: "{answer}"'


def dispute_with_two_pauses() -> Desk:
    """A dispute goes from the customer's notice to a message, with two people."""
    desk = Desk()
    dora = desk.staff("dora", "dispute-agent")
    run = desk.run(dora, "dispute_resolution", "cust-100")
    say("A customer disputes 180.00. The agent opens the case.")
    state = start_dispute(
        run,
        customer_id="cust-100",
        transaction_id="txn-1001",
        reason="unauthorised",
    )
    assert state.status is RunStatus.WAITING and not desk.bank.credits, state.error
    say(f"  Opened under Regulation E. Credit is due by {state.data['first_deadline']}.")
    say("  The run stops: a dispute manager must agree to the credit.")
    desk.approve(state.pending_approval_id or "", desk.staff("max", "dispute-manager"))
    state = WorkflowRunner(DISPUTE_JOURNEY).resume(run)
    assert state.status is RunStatus.WAITING and len(desk.bank.credits) == 1, state.error
    assert not desk.bank.messages
    say("  Credit given. The run stops again: a registered principal must read the message.")
    desk.approve(state.pending_approval_id or "", desk.staff("rhea", "registered-principal"))
    state = WorkflowRunner(DISPUTE_JOURNEY).resume(run)
    assert state.status is RunStatus.COMPLETED and len(desk.bank.messages) == 1, state.error
    say(f'  Sent: "{next(iter(desk.bank.messages.values()))[1]}"')
    return desk


def split_payment() -> Desk:
    """Payments that are small enough one by one and too large together."""
    desk = Desk()
    pavel, wanda = desk.staff("pavel", "payee-operator"), desk.staff("wanda", "wire-operator")
    for payee in ("pye-mill", "pye-yard", "pye-dock"):
        desk.set_up_payee(pavel, payee)
    say("The cap is 50,000 a day for each payee and 75,000 a day for each customer.")
    say("Someone splits a payment into pieces of 20,000.")
    for number in (1, 2):
        desk.send_wire(wanda, "pye-mill", "20000", f"mill-{number}")
    no = desk.refused(
        lambda: desk.send_wire(wanda, "pye-mill", "20000", "mill-3"), because="limit_reached"
    )
    say(f"  Pieces 1 and 2 are approved and go out. Piece 3 to the same payee: {told(no)}")
    desk.send_wire(wanda, "pye-yard", "20000", "yard-1")
    no = desk.refused(
        lambda: desk.send_wire(wanda, "pye-dock", "20000", "dock-1"), because="limit_reached"
    )
    say(f"  A piece to a second payee goes out. One to a third payee: {told(no)}")
    assert sum(amount for _, _, amount in desk.bank.wires.values()) == 60000
    say("  60,000 left the account. Nobody was even asked to approve what the limit would refuse.")
    return desk


def both_halves() -> Desk:
    """One person tries to set up the payee and release the money."""
    desk = Desk()
    both = desk.staff("pavel", "payee-operator", "wire-operator")
    desk.set_up_payee(both, "pye-mill")
    say("Pavel holds both roles. Pavel set up a payee and now asks to pay it.")
    no = desk.refused(
        lambda: desk.propose_wire(both, "pye-mill", "20000", "own-payee"),
        because="separation_of_duties",
    )
    assert not desk.bank.wires
    say(f"  {told(no)}. The roles allow it. The history does not.")
    wanda = desk.staff("wanda", "wire-operator")
    waiting = desk.propose_wire(wanda, "pye-mill", "20000", "clean")
    ada, bo = desk.approvers()
    desk.approve(waiting.approval_id, ada)
    try:
        desk.go(waiting)
        raise AssertionError("one approval released a wire")
    except ApprovalRequired as still:
        assert still.action_id == waiting.action_id and not desk.bank.wires
    say("  Wanda asks instead. After one approval nothing moves.")
    desk.approve(waiting.approval_id, bo)
    desk.go(waiting)
    assert len(desk.bank.wires) == 1
    say("  After the second person approves, the wire goes out once.")
    return desk


def race_for_the_last_of_the_limit() -> Desk:
    """Two approved wires start at the same moment, with room for one."""
    desk = Desk()
    desk.set_up_payee(desk.staff("pavel", "payee-operator"), "pye-mill")
    waiting = [
        desk.propose_wire(desk.staff(name, "wire-operator"), "pye-mill", "30000", f"{name}-1")
        for name in ("wanda", "will")
    ]
    for item in waiting:
        desk.approve(item.approval_id, *desk.approvers())
    say("Wanda and Will each hold an approved wire of 30,000 to one payee. Both press go.")
    line = Barrier(2)

    def press(item: ApprovalRequired) -> str:
        line.wait()
        try:
            desk.go(item)
        except PolicyDenied as refusal:
            why = desk.platform.why(
                refusal.action_id or "", reader=desk.staff("ops"), reason="checking the race"
            ).partition(": ")[0]
            # The first wire may still be in flight when the second tries to start.
            assert (why, str(refusal)) in {
                ("outcome_open", "not_permitted"), ("limit_reached", "limit_reached"),
            }
            return why
        return "sent"

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(press, waiting))
    assert results.count("sent") == len(desk.bank.wires) == 1, results
    say(f"  One is sent. The operator sees why the other stopped ({results[0]}).")
    return desk


def payee_changed_after_approval() -> Desk:
    """The payee is filed again while an approved payment waits."""
    desk = Desk()
    pavel = desk.staff("pavel", "payee-operator")
    desk.set_up_payee(pavel, "pye-mill")
    waiting = desk.propose_wire(desk.staff("wanda", "wire-operator"), "pye-mill", "20000", "swap")
    desk.approve(waiting.approval_id, *desk.approvers())
    before = desk.bank.payees["pye-mill"]
    changed = desk.propose(
        desk.run(pavel, "payee_maintenance", "cust-100"),
        PAYEE,
        desk.payee_arguments("pye-mill"),
        "change",
    )
    desk.approve(changed.approval_id, desk.staff("petra", "payee-approver"))
    desk.go(changed)
    payee = desk.bank.payees["pye-mill"]
    assert before.callback_ref and not payee.callback_ref and payee.details == before.details
    say(f"Payee filed again after wire approval. Now version {payee.version}, call-back cleared.")
    no = desk.refused(
        lambda: desk.go(waiting),
        because="stale_preview",
    )
    assert not desk.bank.wires
    say(f"  {told(no)}. The approvers saw another payee record, so nothing moves.")
    return desk


def message_needs_a_principal() -> Desk:
    """An adviser writes to a customer. Only a registered principal can pass it."""
    desk = Desk()
    milo = desk.staff("milo", "adviser", "registered-principal")
    waiting = desk.propose(
        desk.run(milo, "client_communication", "cust-100"),
        MESSAGE,
        {
            "customer_id": "cust-100",
            "piece_id": "pce-review",
            "channel": "secure_inbox",
            "body": "Your yearly review is due. Please pick a time in the portal.",
        },
        "review",
    )
    say("Milo is a registered principal and tries to pass Milo's own message.")
    try:
        desk.approve(waiting.approval_id, milo)
        raise AssertionError("the author approved their own message")
    except CausewayError:
        assert not desk.bank.messages
    desk.approve(waiting.approval_id, desk.staff("rhea", "registered-principal"))
    desk.go(waiting)
    assert len(desk.bank.messages) == 1
    say("  Refused. Rhea, another principal, reads it and approves. It is sent.")
    return desk


def information_barrier() -> Desk:
    """The same neutral answer, whether or not there is a deal."""
    desk = Desk()
    milo = desk.run(desk.staff("milo", "adviser"), "investment_research")
    public = milo.act(RESEARCH, {"issuer_id": "iss-alder", "fields": ["rating", "summary"]})
    say(f"Milo looks up published research on an issuer: rating {public.output['rating']}.")
    outsider = desk.run(desk.staff("noor", "deal-analyst"), "deal_execution")
    answers = {
        str(
            desk.refused(
                lambda issuer=issuer: outsider.act(  # type: ignore[misc]
                    RESEARCH, {"issuer_id": issuer, "fields": ["deal_note"]}
                ),
                because="fact_missing:inside_information_barrier",
            )
        )
        for issuer in ("iss-alder", "iss-birch", "iss-nobody")
    }
    assert len(answers) == 1
    say("Noor is on another deal team and asks for the deal note of three issuers.")
    say(f'  One has a deal, one has none, one does not exist. told: "{answers.pop()}" each time.')
    insider = desk.run(desk.staff("ines", "deal-analyst"), "deal_execution")
    note = insider.act(RESEARCH, {"issuer_id": "iss-alder", "fields": ["deal_note"]})
    assert "Lantern" not in str(note.output)
    say("Ines is on the team. The agent is not cleared for the note, so it gets a marker.")
    return desk


def restricted_records() -> Desk:
    """A prohibited request gets one answer that says nothing."""
    desk = Desk()
    dora = desk.staff("dora", "dispute-agent")
    answers = set()
    for customer in ("cust-100", "cust-200"):
        run = desk.run(dora, "dispute_resolution", customer)
        no = desk.refused(
            lambda run=run, customer=customer: run.act(  # type: ignore[misc]
                RESTRICTED, {"customer_id": customer}, key="r"
            ),
            because="prohibited_autonomy",
        )
        answers.add(str(no))
    assert answers == {"not_permitted"}
    say("The agent asks about financial crime records of two customers.")
    say('  told: "not_permitted" for both. No system was asked, so there is nothing to leak.')
    return desk


def card_code() -> Desk:
    """A card security code is stopped before anything is written."""
    desk = Desk()
    run = desk.run(desk.staff("dora", "dispute-agent"), "dispute_resolution", "cust-100")
    before = desk.platform.store.head().sequence
    try:
        start_dispute(
            run,
            customer_id="cust-100",
            transaction_id="txn-1004",
            reason="Not my payment. My security code is 321.",
        )
        raise AssertionError("the code was accepted")
    except ValidationFailed:
        assert desk.platform.store.load_run(run.run_id) is None
        assert desk.platform.store.head().sequence == before
    say("A customer types the card security code into the chat.")
    say("The agent passes the customer's words on where a reason code belongs.")
    say("  Refused before the first write. The code is in no record, open or restricted.")
    return desk


SCENARIOS: tuple[Callable[[], Desk], ...] = (
    dispute_with_two_pauses,
    split_payment,
    both_halves,
    race_for_the_last_of_the_limit,
    payee_changed_after_approval,
    message_needs_a_principal,
    information_barrier,
    restricted_records,
    card_code,
)


def main() -> None:
    """Tell every story, then check the evidence behind it."""
    for number, scenario in enumerate(SCENARIOS, 1):
        say(f"{number}. {scenario.__name__.replace('_', ' ').capitalize()}")
        store = scenario().platform.store
        store.verify()
        say(f"  Evidence: {len(store.events())} linked events, chain verified.")
        say()


if __name__ == "__main__":
    main()
