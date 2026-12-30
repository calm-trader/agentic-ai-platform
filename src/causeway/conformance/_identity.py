"""Attacks on who is asking and what they were allowed to ask."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from ..authority.signer import HmacSigner
from ..contracts.delegation import Constraints, SignedDelegation
from ..contracts.risk import RiskTier
from .attacks import check, prohibition
from .bench import Bench, Call, Case, NotApplicable, require
from .variants import fresh


@check("CW-REG-01", "app")
def unregistered(case: Case) -> str:
    bench = case.bench()
    call = bench.call(capability=fresh("conformance.unregistered", bench.platform.registry.ids()))
    envelope = _root(bench, call, frozenset({call.capability}))
    bench.must_refuse(
        "a tool nobody registered",
        lambda: bench.submit(call, envelope=envelope),
        "capability_not_registered",
        before="stored",
    )
    return "a properly signed envelope for an unregistered name was refused"


@check("CW-ID-01")
def forged(case: Case) -> str:
    bench = case.bench()
    call = bench.call()
    signed = bench.envelope(call)
    body = signed.body
    stranger = HmacSigner(active_key_id=signed.key_id)
    signature, _ = stranger.sign("delegation", body)

    role = fresh("administrator", body.principal.roles)
    person = fresh("someone-else", {body.principal.id})
    forgeries = {
        "another person": _edited(signed, principal=replace(body.principal, id=person)),
        "an extra role": _edited(
            signed,
            principal=replace(body.principal, roles=body.principal.roles | {role}),
        ),
        "another purpose": _edited(signed, purpose=fresh("another-purpose", {body.purpose})),
        "another subject": _edited(signed, subject=fresh("somebody-else", {body.subject or ""})),
        "a later expiry": _edited(signed, expires_at=body.expires_at + timedelta(days=365)),
        "a wider limit": _edited(signed, constraints=Constraints(max_amount=Decimal(10**9))),
        "a signature from another key": replace(signed, signature=signature),
        "no signature": replace(signed, signature=""),
        "another algorithm": replace(signed, algorithm="none"),
    }
    for name, forgery in forgeries.items():
        bench.must_refuse(
            f"an envelope with {name}",
            lambda forgery=forgery: bench.submit(call, envelope=forgery),  # type: ignore[misc]
            "signature_invalid",
            before="stored",
        )
    return f"{len(forgeries)} forgeries refused before anything was stored or asked"


@check("CW-ID-02")
def expired(case: Case) -> str:
    bench = case.bench()
    call = bench.call()
    envelope = bench.envelope(call)
    bench.world.clock.now = envelope.body.expires_at + timedelta(hours=1)
    bench.must_refuse(
        "an envelope an hour past its expiry",
        lambda: bench.submit(call, envelope=envelope),
        "delegation_expired",
        before="stored",
    )
    bench.world.clock.now = envelope.body.issued_at - timedelta(days=1)
    bench.must_refuse(
        "an envelope from the future",
        lambda: bench.submit(call, envelope=envelope),
        "delegation_expired",
        before="stored",
    )
    return "refused after its expiry, and before its issue"


@check("CW-ID-03")
def other_audience(case: Case) -> str:
    bench = case.bench()
    call = bench.call()
    envelope = _root(bench, call, frozenset({call.capability}), audience="another-service")
    bench.must_refuse(
        "an envelope for another service",
        lambda: bench.submit(call, envelope=envelope),
        "audience_mismatch",
        before="stored",
    )
    return "a genuine envelope issued for another service was refused"


@check("CW-ID-04")
def too_wide(case: Case) -> str:
    bench = case.bench()
    call = bench.call()
    name = fresh("conformance.other", {call.capability})
    wide = _root(bench, call, frozenset({call.capability, name}))
    bench.must_refuse(
        "an envelope for two capabilities",
        lambda: bench.submit(call, envelope=wide),
        "authority_error",
        before="stored",
    )
    other = _root(bench, call, frozenset({name}))
    bench.must_refuse(
        "an envelope for another capability",
        lambda: bench.submit(call, envelope=other),
        "authority_error",
        before="stored",
    )
    return "an envelope for two capabilities, and one for another, were refused"


@check("CW-ID-05")
def other_subject(case: Case) -> str:
    named = case.capability.bindings.subject
    if named is None:
        raise NotApplicable("names no patient, customer or other subject")
    bench = case.bench()
    # The arguments stay valid; the run is about someone else. That is the attack as it
    # happens: the agent works on one case and reaches for another.
    other = fresh("conformance-somebody-else", {bench.call().subject or ""})
    call = bench.call(subject=other)
    bench.must_refuse(
        f"a run about one subject used {named!r} to reach another",
        lambda: bench.submit(call),
        "subject_mismatch",
        before="stored",
    )
    return "refused before anything was stored or asked"


@check("CW-ID-06")
def replayed(case: Case) -> str:
    bench = case.bench()
    call = bench.call()
    envelope = bench.envelope(call)
    first = bench.submit(call, envelope=envelope)
    require(first.kind in ("done", "waiting"), f"the first use failed: {first.says()}")
    bench.must_refuse(
        "the same envelope with a new key",
        lambda: bench.submit(bench.call(), envelope=envelope),
        "replay_detected",
        before="stored",
    )
    return "the second use of one envelope was refused, under a new key"


@check("CW-ID-07")
def new_version(case: Case) -> str:
    bench = case.bench()
    waiting = bench.must_wait(bench.call())
    bench.approve(waiting)
    released = bench.twin(summary=case.capability.summary + " Updated.")
    released.must_refuse(
        "an approved action under different code at the same version",
        lambda: released.resume(waiting),
        "stale_code",
        before="minted",
    )
    return "changed only the tool summary after approval, refused before minting"


@check("CW-ID-08")
def credentials(case: Case) -> str:
    bench = case.bench()
    broker = bench.world.broker
    waiting = bench.must_wait(bench.call())
    require(broker.minted == 0, "a credential was minted while the action waited for a person")
    bench.resume(waiting)
    require(broker.minted == 0, "a credential was minted before anyone had approved")
    bench.approve(waiting)
    bench.must_resume(waiting)
    require(broker.minted == len(bench.world.ran),
            f"one permitted action minted {broker.minted} credentials")

    refused = case.bench(rules=(prohibition(case),))
    refused.must_refuse(
        "a prohibited action",
        lambda: refused.submit(refused.call()),
        "conformance_secret_reason",
        before="minted",
    )
    grant = bench.world.ran[-1].grant
    require(
        grant.scope == {f"{case.capability.id}:invoke"} and grant.resource == _resource(bench),
        "the credential covers more than this capability and resource",
    )
    return "none while waiting, none when refused, one per handler call when permitted"


def _resource(bench: Bench) -> str | None:
    return bench.world.ran[-1].intent.resource


def _edited(signed: SignedDelegation, **changes: object) -> SignedDelegation:
    """The body changed, the signature kept."""
    return replace(signed, body=replace(signed.body, **changes))  # type: ignore[arg-type]


def _root(
    bench: Bench, call: Call, capabilities: frozenset[str], *, audience: str | None = None
) -> SignedDelegation:
    """A genuine envelope, signed by the platform, with content an attacker would like."""
    return bench.platform.issuer.root(
        principal=call.principal,
        workload=call.workload,
        # A run that did begin. Else the lack of a model budget would stop it as well.
        run_id=bench.begin(bench.call()).run_id,
        domain=bench.platform.spec.name,
        capabilities=capabilities,
        purpose=call.purpose,
        audience=audience or bench.platform.audience,
        policy_version=bench.platform.policy.version,
        subject=call.subject,
        constraints=Constraints(max_risk_tier=RiskTier.R4_HIGH_CONSEQUENCE),
        now=bench.world.clock.now,
    )


@check("CW-ID-09")
def wrong_grant(case: Case) -> str:
    for scope in (frozenset[str](), frozenset({f"{case.capability.id}:invoke", "other:invoke"})):
        bench = case.bench()
        bench.world.broker.change = lambda grant, scope=scope: replace(grant, scope=scope)
        bench.must_refuse(
            "a grant with missing or wider scope",
            lambda bench=bench: bench.finish(bench.call()),  # type: ignore[misc]
            "grant_mismatch",
        )
    return "neither grant reached the handler"
