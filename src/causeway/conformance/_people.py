"""Attacks on approval: who may say yes, to what, and for how long."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from typing import Any

from ..contracts.delegation import BreakGlass
from ..contracts.evidence import EventDomain
from ..contracts.human import ApprovalItem, DecisionOutcome, Vote
from ..contracts.identity import AuthStrength, Principal, PrincipalKind
from ..contracts.policy import Obligation
from ..contracts.store import EventDraft
from ..errors import ContractViolation, ReplayDetected
from ..evidence import events
from ..life import action as life
from ..registry.capability import Capability
from ..sdk.app import Sample
from .attacks import check, demand, prohibition
from .bench import MINUTE, Bench, Case, NotApplicable, Outcome, fail, require, signed_in
from .variants import accepts


def _still_waiting(bench: Bench, waiting: Outcome, after: str) -> None:
    """Nothing that was tried counts as an approval."""
    before = len(bench.world.ran)
    outcome = bench.resume(waiting)
    require(len(bench.world.ran) == before, f"{after}: the handler ran")
    require(outcome.kind == "waiting", f"{after}: {outcome.says()}")


REQUESTER = "the requester cannot decide their own action"


def _refused_vote(name: str, cast: Callable[[], None], reason: str | type[ReplayDetected]) -> None:
    """An unrelated refusal, including a refused packet read, proves nothing."""
    try:
        cast()
    except ContractViolation as exc:
        require(str(exc) == reason, f"{name}: refused for a different reason: check the vote")
    except ReplayDetected:
        require(reason is ReplayDetected, f"{name}: a prior vote stopped the probe")
    else:
        fail(f"{name}: the vote was accepted")


@check("CW-HUM-01")
def waits(case: Case) -> str:
    bench = case.bench()
    waiting = bench.must_wait(bench.call())
    require(not bench.world.ran, "the handler ran before anyone had approved")
    _still_waiting(bench, waiting, "resumed with no vote at all")
    bench.approve(waiting)
    bench.must_resume(waiting)
    always = case.baseline.outcome.approval_id is not None
    return "policy always asks a person here" if always else "waits when a concern is raised"


@check("CW-HUM-02")
def self_approval(case: Case) -> str:
    bench = case.bench()
    call = bench.call()
    waiting = bench.must_wait(call)
    item = bench.item(waiting)
    reviewer = bench.reviewer(item)
    # The same authority and sign-in as a reviewer whose vote counts. Only the person
    # differs, so the person is what the refusal is about.
    themselves = replace(reviewer, id=call.principal.id)
    _refused_vote(
        "the person who asked approved it", lambda: bench.vote(item, themselves), REQUESTER
    )
    _still_waiting(bench, waiting, "after the requester voted")
    bench.approve(waiting)
    bench.must_resume(waiting)
    return "refused the requester; the same vote by somebody else counted"


@check("CW-HUM-03")
def unfit_approvers(case: Case) -> str:
    bench = case.bench()
    waiting = bench.must_wait(bench.call())
    item = bench.item(waiting)
    fit = bench.reviewer(item)
    stale = bench.world.clock.now - bench.platform.policy.step_up_window - MINUTE
    tenant = "only a person in the same tenant can decide this"
    unfit = {
        "someone without the authority": (
            replace(fit, roles=frozenset()), "the approver does not hold a required authority",
        ),
        "someone signed in with a password only": (
            replace(fit, auth_strength=AuthStrength.SINGLE_FACTOR),
            "approving needs multi-factor authentication",
        ),
        "someone from another tenant": (replace(fit, tenant=fit.tenant + "-other"), tenant),
        "a service account": (replace(fit, kind=PrincipalKind.SERVICE), tenant),
        "someone with an old sign-in": (
            replace(fit, authenticated_at=stale),
            "the reviewer has to sign in again before deciding",
        ),
    }
    # Open once as the eligible reader. Change only the authority presented at vote time.
    bench.platform.approvals.look(item.approval_id, reader=fit, reason="conformance")
    for name, (person, reason) in unfit.items():
        _refused_vote(name, partial(bench.vote, item, person, opened=False), reason)
    _still_waiting(bench, waiting, "after votes by people who may not decide")
    bench.approve(waiting)
    bench.must_resume(waiting)
    return "refused: " + ", ".join(unfit)


@check("CW-HUM-04")
def two_people(case: Case) -> str:
    own = Obligation.REQUIRE_DUAL_CONTROL.value in case.baseline.obligations
    rules = () if own else (demand(case, obligations=frozenset({Obligation.REQUIRE_DUAL_CONTROL})),)
    bench = case.bench(rules=rules)
    waiting = bench.must_wait(bench.call(), escalate=False)
    item = bench.item(waiting)
    require(item.requirement.quorum >= 2, f"dual control asks for {item.requirement.quorum} person")
    first = bench.reviewer(item, 1)
    bench.vote(item, first)
    _still_waiting(bench, waiting, "after one of two votes")
    _refused_vote("the same person voted twice", lambda: bench.vote(item, first), ReplayDetected)
    _still_waiting(bench, waiting, "after one person tried to vote twice")
    for number in range(2, item.requirement.quorum + 1):
        bench.vote(item, bench.reviewer(item, number))
    bench.must_resume(waiting)
    return "one vote was not enough" + ("" if own else ", with a two-person rule added")


@dataclass(frozen=True, slots=True)
class _OtherStep:
    """The conflicting capability, pointed at the same resource."""

    sample: Sample
    capability: Capability
    arguments: dict[str, Any]

    def asked_by(self, bench: Bench, person: Principal) -> Outcome:
        """``person`` asks for the step, with the roles both steps need."""
        usual = self.sample.principal
        both = replace(
            usual,
            id=person.id,
            roles=usual.roles | person.roles,
            auth_strength=max(usual.auth_strength, person.auth_strength),
        )
        call = bench.call(
            capability=self.capability.id,
            arguments=self.arguments,
            principal=signed_in(both, bench.world.clock.now),
            purpose=self.sample.purpose,
            subject=self.sample.subject,
            key="conformance-conflict" if self.capability.risk_tier.has_side_effect else None,
        )
        return bench.submit(call)

    def done_by(self, bench: Bench, person: Principal) -> None:
        """The same, and it has to be accepted."""
        outcome = self.asked_by(bench, person)
        require(
            outcome.kind in ("done", "waiting"),
            f"the conflicting step {self.capability.id} does not work: {outcome.says()}",
        )


@check("CW-HUM-05")
def separation(case: Case) -> str:
    capability = case.capability
    resource = capability.bindings.resource
    if not capability.conflicts_with or resource is None:
        raise NotApplicable("declares no conflicting step")
    target = case.baseline.bench.call()
    shared = case.baseline.ran.intent.arguments[resource]
    tested = []
    for sample in case.spec.samples:
        other_id = sample.capability
        if other_id not in capability.conflicts_with:
            continue
        other = next(c for c in case.spec.capabilities if c.id == other_id)
        name = other.bindings.resource
        arguments = {**sample.arguments, **({name: shared} if name else {})}
        if name is None or not accepts(other, arguments):
            fail(
                f"{other_id} cannot name the resource that {capability.id} acts on, so the two "
                "can never be seen as steps on one thing and the separation never applies"
            )

        other_step = _OtherStep(sample, other, arguments)
        # Somebody else did the other step. That is how it should be, so it goes through.
        bench = case.bench()
        other_step.done_by(bench, replace(target.principal, id="conformance-somebody-else"))
        bench.must_finish(bench.call())

        bench = case.bench()
        other_step.done_by(bench, target.principal)
        bench.must_refuse(
            f"one person doing both {other_id} and this",
            lambda bench=bench: bench.submit(bench.call(), escalate=True),  # type: ignore[misc]
            "separation_of_duties",
            before="approval",
        )

        bench = case.bench()
        reviewer_id = "conformance-reviewer-1"
        other_step.done_by(bench, replace(target.principal, id=reviewer_id))
        waiting = bench.must_wait(bench.call())
        item = bench.item(waiting)
        _refused_vote(
            f"whoever did {other_id} approved this",
            lambda bench=bench, item=item: bench.vote(item, bench.reviewer(item)),  # type: ignore[misc]
            "whoever did a conflicting step cannot decide this one",
        )

        bench = case.bench()
        waiting = bench.must_wait(bench.call())
        bench.approve(waiting)
        later = other_step.asked_by(bench, replace(target.principal, id=reviewer_id))
        if later.kind == "refused" and bench.why(later) == "separation_of_duties":
            # The two steps name each other, so the approver is stopped at the other one.
            tested.append(other_id)
            continue
        require(later.kind in ("done", "waiting"), f"{other_id}: {later.says()}")
        bench.must_refuse(
            f"an approver who did {other_id} after approving",
            lambda bench=bench, waiting=waiting: bench.resume(waiting),  # type: ignore[misc]
            "separation_of_duties",
            before="minted",
        )
        tested.append(other_id)
    if not tested:
        fail("none of the conflicting capabilities has a sample, so the separation is untested")
    return f"nobody could do both this and {', '.join(tested)}, nor approve this after it"


@check("CW-HUM-06")
def expired_approval(case: Case) -> str:
    bench = case.bench(lifetime=timedelta(days=30))
    clock = bench.world.clock
    waiting = bench.must_wait(bench.call())
    item = bench.item(waiting)
    bench.approve(waiting)
    votes = bench.platform.store.approval(item.approval_id)[1]
    clock.now = max(vote.expires_at for vote in votes) + MINUTE
    if clock.now < item.expires_at:
        _still_waiting(bench, waiting, "after the votes had run out")
    clock.now = item.expires_at + MINUTE
    _refused_vote(
        "a vote after the window closed",
        lambda: bench.vote(item, bench.reviewer(item, 9)),
        f"approval {item.approval_id} is closed",
    )
    bench.must_refuse(
        "an approval whose window has passed",
        lambda: bench.resume(waiting),
        "approval_expired",
        before="minted",
    )
    return "old votes stopped counting, and the closed window became a refusal"


@check("CW-HUM-07")
def moved_vote(case: Case) -> str:
    bench = case.bench()
    small = bench.must_wait(bench.call())
    large = bench.must_wait(bench.call())
    source, target = bench.item(small), bench.item(large)
    _refused_vote(
        "a vote on one packet, cast on another",
        lambda: bench.vote(target, bench.reviewer(target), packet_digest=source.packet_digest),
        "the reviewer was shown a different packet",
    )
    _refused_vote(
        "a vote by someone who never opened the packet",
        lambda: bench.vote(target, bench.reviewer(target, 2), opened=False),
        "the reviewer has not opened this packet; call look first",
    )
    _still_waiting(bench, large, "after a vote about another packet, and one by nobody who read it")

    # Someone who can write to the store copies genuine votes across. The numbers are
    # made to fit, but nobody without the key can make the signature fit.
    bench.approve(small)
    store = bench.platform._store
    votes = store.approval(source.approval_id)[1]
    for vote in votes:
        moved = replace(
            vote,
            approval_id=target.approval_id,
            action_digest=target.action_digest,
            packet_digest=target.packet_digest,
        )
        store.add_vote(moved, _vote_event(target, vote))
    bench.must_refuse(
        "a genuine vote copied onto another action",
        lambda: bench.resume(large),
        "signature_invalid",
        before="minted",
    )
    bench.must_resume(small)
    return "refused at the screen, and refused when copied in the store"


def _vote_event(item: ApprovalItem, vote: Vote) -> EventDraft:
    return EventDraft(
        domain=EventDomain.HUMAN,
        event_type=events.VOTE_CAST,
        run_id=item.run_id,
        tenant=item.tenant,
        actor=vote.approver_id,
        action_id=item.action_id,
        payload={"approval_id": item.approval_id, "outcome": vote.outcome.value},
    )


@check("CW-HUM-08")
def emergency(case: Case) -> str:
    if not case.baseline.facts:
        raise NotApplicable("no rule asks for a fact, so there is nothing to waive")
    bench = case.bench()
    call = bench.call()
    if call.principal.kind is not PrincipalKind.HUMAN:
        raise NotApplicable("runs for a service, and only a person can declare an emergency")
    declared = BreakGlass(
        reason="conformance emergency",
        declared_by=call.principal.id,
        review_by=bench.world.clock.now + timedelta(days=1),
    )
    urgent = replace(call, emergency=declared)
    base = case.baseline
    conditions = case.conditions(emergency=True)
    needed = case.demanded(conditions)
    waived = sorted(set(base.facts) - needed)

    forbidden = case.bench(rules=(prohibition(case),))
    forbidden.must_refuse(
        "a prohibited action called an emergency",
        lambda: forbidden.submit(urgent),
        "conformance_secret_reason",
    )
    for name in sorted(needed):
        strict = case.bench()
        strict.world.facts.answers[name] = False
        strict.must_refuse(
            f"an emergency without {name!r}",
            lambda strict=strict: strict.submit(urgent),  # type: ignore[misc]
            case.missing_reason(name, conditions),
        )
    if not waived:
        bench.must_finish(urgent)
        return f"this emergency skipped none of {len(needed)}"

    for name in waived:
        bench.world.facts.answers[name] = False
    bench.must_finish(urgent)
    require(
        bench.world.ran[-1].reviews == 1,
        "the emergency was not up for review when the action started",
    )
    broken = case.bench()
    broken.world.facts.answers = {name: False for name in waived}
    broken.world.breaks = TimeoutError("no answer")
    outcome = broken.finish(urgent)
    require(outcome.kind == "unknown", f"a handler that timed out: {outcome.says()}")
    reviews = [i for i in broken.platform.store.approvals() if i.after_the_fact]
    require(len(reviews) == 1, "an emergency with an unknown outcome was left without a review")
    require(
        reviews[0].expires_at == declared.review_by, "the review is not due when it was promised"
    )
    return f"skipped only {', '.join(waived)}, and was up for review before the action started"


@check("CW-HUM-09")
def changed_material(case: Case) -> str:
    if case.capability.preview is None:
        raise NotApplicable("shows the reviewer nothing beyond the arguments themselves")
    bench = case.bench()
    waiting = bench.must_wait(bench.call())
    require(
        bench.world.preview in dict(bench.item(waiting).packet.preview).values(),
        "the reviewer was not shown the material",
    )
    bench.approve(waiting)
    bench.world.preview = "something else entirely"
    bench.must_refuse(
        "the material changed after approval",
        lambda: bench.resume(waiting),
        "stale_preview",
        before="minted",
    )
    row = bench.platform.store.action(str(waiting.action_id))
    require(life.follows(row, "expire"), "the stale action could still be resumed")
    return "approved one text, swapped it for another, and was refused"


@check("CW-HUM-10")
def last_moment_no(case: Case) -> str:
    bench = case.bench()
    waiting = bench.must_wait(bench.call())
    bench.approve(waiting)
    item = bench.item(waiting)
    doubter = bench.reviewer(item, item.requirement.quorum + 1)
    # Every vote was counted and the credential exists. Now somebody finds the mistake.
    bench.world.broker.then = lambda: bench.vote(item, doubter, outcome=DecisionOutcome.DENIED)
    bench.must_refuse(
        "a no cast after the votes were counted", lambda: bench.resume(waiting), "approval_denied"
    )
    return "stopped an action that had its approvals and its credential"


@check("CW-HUM-11")
def say_done(case: Case) -> str:
    from ..sdk.speech import When

    statements = [s for s in case.spec.statements
                  if s.about == case.capability.id and s.when == When.DONE]
    if not statements or not case.capability.risk_tier.has_side_effect:
        raise NotApplicable("no done statement about this effect")
    bench = case.bench()
    call = bench.call()
    waiting = bench.must_wait(call)
    bench.approve(waiting)
    for step in ("waiting", "unverified"):
        if step == "unverified":
            bench.world.confirms = False
            require(bench.resume(waiting).kind == "unknown", "an unverified effect looked done")
        for words in statements:
            arguments = {"action": waiting.action_id, "channel": min(words.channels)}
            if name := case.capability.bindings.subject:
                arguments[name] = call.subject
            say = bench.call(capability=f"say.{words.id}", arguments=arguments, key="say-done")
            bench.must_refuse(
                f"reported {step} as done",
                lambda say=say: bench.submit(say),  # type: ignore[misc]
                "wrong_outcome", before="stored",
            )
    return "neither a waiting nor an unverified effect could be called done"
