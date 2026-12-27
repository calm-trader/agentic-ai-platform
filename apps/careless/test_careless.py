"""Try each mistake on its own so the first refusal cannot hide the others."""

from collections.abc import Callable

import pytest
from apps.careless import app

from causeway.errors import ConfigurationError, PolicyDenied, ProfileViolation
from causeway.evidence.events import POLICY_DENIED
from causeway.knowledge import MemoryScope
from causeway.sdk import AgentRun


@pytest.mark.parametrize(
    ("declare", "message"),
    [
        (
            app.refund,
            "capability 'refund.issue': money needs a total for each order_id: "
            "add Limit(LimitScope.RESOURCE, timedelta(days=365), max_amount=...)",
        ),
        (
            app.send,
            "capability 'reply.send': it touches MESSAGE, so bind the argument "
            "that says who receives it",
        ),
        (
            app.reset,
            "capability 'account.reset': 'email' can hold an address: send to the address "
            "your records hold and bind a channel; if it is data to store, say holds_address=True"
            r". Examples: [a-z]{1,32}, PT-\d{1,12}.",
        ),
        (
            app.run_command,
            "capability 'job.run': 'command' is a string with no pattern: give it a pattern "
            "if it is an id, or text=Text.FOR_A_PERSON with max_length if a person reads it"
            ". If it names a payee, give it a pattern"
            r". Examples: [a-z]{1,32}, PT-\d{1,12}.",
        ),
        (
            app.cut_cover,
            "capability 'cover.end': it touches right and cannot be undone, so it is at least R3",
        ),
        (
            app.change_dose,
            "capability 'dose.change': it touches care and cannot be undone, so it is at least R3",
        ),
        (
            app.delete_mail,
            "capability 'mail.delete': a list needs a bound: set max_items to a positive "
            "integer; a list can stop part way: supply a reconciler",
        ),
        (
            app.undo,
            "capability 'case.reopen': it names itself as its own undo; "
            "name the capability that puts it back",
        ),
    ],
)
def test_refused_at_registration(declare: Callable[[], object], message: str) -> None:
    with pytest.raises(ConfigurationError) as caught:
        declare()
    assert str(caught.value) == message


@pytest.mark.parametrize(
    ("declare", "message"),
    [
        (
            app.contacts,
            "output 'email': say who may read 'email': a label of the profile, or OPEN",
        ),
        (
            app.lookup,
            "capability 'account.lookup': say what it touches: touches=Touches.NOTHING for "
            "a read, or one or more of RECORD, MESSAGE, MONEY, RIGHT, CARE, SYSTEM",
        ),
    ],
)
def test_no_silent_default(declare: Callable[[], object], message: str) -> None:
    with pytest.raises(ConfigurationError) as caught:
        declare()
    assert str(caught.value) == message


def test_the_app_never_starts() -> None:
    with pytest.raises(ConfigurationError) as caught:
        app.start()
    assert str(caught.value) == (
        "capability 'refund.issue': money needs a total for each order_id: "
        "add Limit(LimitScope.RESOURCE, timedelta(days=365), max_amount=...)"
    )


def test_even_the_reversible_writes_cannot_start_on_a_bare_rule() -> None:
    with pytest.raises(ProfileViolation) as caught:
        app.start_accounts()
    assert str(caught.value) == (
        "careless cannot start under general:\n- "
        "account.add can change something on the agent's word alone under rule 'save': "
        'name a fact your records can answer ("facts": [{"name": ...}]) or ask a person '
        '("obligations": ["require_human_approval"])'
    )


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({}, "session: say what this run may use: capabilities=frozenset({...})"),
        (
            {"capabilities": frozenset({"contacts.read"})},
            "session: say whom the run is about: subject='CUS-1001', or subject=NOBODY",
        ),
    ],
)
def test_no_unlimited_session(
    options: dict[str, frozenset[str]], message: str
) -> None:
    with pytest.raises(ConfigurationError) as caught:
        app.session(**options)
    assert str(caught.value) == message


def test_a_waiver_cannot_leave_system_text_unread() -> None:
    with pytest.raises(ConfigurationError) as caught:
        app.start_deployments()
    assert str(caught.value) == (
        "release.deploy: SYSTEM takes text and a person reads every call: remove no_person 'W-1'"
    )


def test_no_claim_of_validation_without_a_report() -> None:
    with pytest.raises(ConfigurationError) as caught:
        app.validation()
    assert str(caught.value) == (
        "validation: incomplete or invalid report: give a report digest, a positive "
        "sample_size, a reviewer in by and dates with on <= until"
    )


def test_the_demo_cannot_go_live() -> None:
    with pytest.raises(ProfileViolation) as caught:
        app.production()
    assert str(caught.value) == (
        "careless cannot start under general:\n- "
        "production: in production a person comes from a sign-in: pass sign_in=YourVerifier()\n- "
        "production: a release proof is missing: run `causeway gate --app ... "
        "--proof release.json` on this build and pass release='release.json'\n- "
        "production: a site credential broker is required: implement Broker.mint in "
        "production.py from `causeway init` and pass credentials=YourBroker()\n- "
        "the store does not survive a restart; use SqliteStore or your own\n- "
        "the offline judge is a test stand-in, whatever name it is given; pass judge= and "
        "name a validated judge model"
    )


def refused(run: AgentRun, attempt: Callable[[AgentRun], object], code: str) -> str:
    with pytest.raises(PolicyDenied) as caught:
        attempt(run)
    store = run.platform.store
    (event,) = [
        item for item in store.events(run_id=run.run_id)
        if item.action_id == caught.value.action_id and item.event_type == POLICY_DENIED
    ]
    detail = store.protected(
        str(event.protected_ref), reader=run.delegation.body.principal, reason="review refusal"
    )
    assert detail["reason_code"] == code
    assert not any(record.receipt for record in store.actions(tenant=run.tenant))
    return str(detail["detail"])


def test_a_waiting_refund_cannot_be_announced() -> None:
    run = app.support_run()
    assert refused(run, app.announce, "wrong_outcome") == (
        "statement: wrong outcome: choose words that match the recorded result"
    )
    assert run.report().lines[0].outcome == "waiting"


def test_a_quotation_needs_a_current_review() -> None:
    run = app.support_run()
    assert refused(run, app.quote, "source_not_reviewed") == (
        "quotation: no current public review: cite one public page with reviewed_until set"
    )


def test_a_lasting_note_needs_an_allow_rule() -> None:
    run = app.support_run()
    with pytest.raises(PolicyDenied) as caught:
        app.keep(run)
    assert caught.value.reason_code == "not_held"
    assert str(caught.value) == "memory: no rule: allow memory.keep in the pack that owns memory"
    assert run.recall("promise", scope=MemoryScope.CASE, case_id="O-1") is None
