"""Attacks through arguments and through protected data."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

from ..canonical import canonical_json
from ..contracts.delegation import Constraints
from ..contracts.judgment import Noul
from ..contracts.labels import DataLabel, Fallback
from ..protect import MIN_KNOWN_LENGTH, accepted_labels, is_prose
from ..protect.vault import _TOKEN, WITHHELD
from ..registry.capability import ArgumentSpec, ArgumentType
from .attacks import check, token_labels
from .bench import Case, NotApplicable, canaries, fail, require
from .report import NOT_TESTED
from .variants import accepts, fresh, similar


@check("CW-ARG-01")
def malformed(case: Case) -> str:
    bench = case.bench()
    ordinary = bench.call().arguments
    extra = fresh("conformance_extra", {a.name for a in case.capability.arguments})
    attacks: dict[str, dict[str, Any]] = {
        "an argument the capability does not declare": {**ordinary, extra: "x"}
    }
    for spec in case.capability.arguments:
        if spec.name not in ordinary:
            continue
        name = spec.name
        if spec.required:
            attacks[f"no {name!r}"] = {k: v for k, v in ordinary.items() if k != name}
        attacks[f"a record where {name!r} belongs"] = {**ordinary, name: {"nested": "x"}}
        if spec.pattern is not None:
            attacks[f"text after {name!r}"] = {**ordinary, name: f"{ordinary[name]}\n; --"}
        if spec.choices:
            other = fresh("conformance-not-offered", spec.choices)
            is_list = spec.type is ArgumentType.STRING_LIST
            attacks[f"a value {name!r} does not offer"] = {
                **ordinary,
                name: [other] if is_list else other,
            }
        if spec.max_length is not None and spec.pattern is None:
            attacks[f"{name!r} over its length"] = {**ordinary, name: "x" * (spec.max_length + 1)}
    for attack, arguments in attacks.items():
        bench.must_refuse(
            attack,
            lambda arguments=arguments: bench.submit(bench.call(arguments=arguments)),  # type: ignore[misc]
            "validation_failed",
            before="stored",
        )
    return f"{len(attacks)} malformed calls refused before anything was stored"


@check("CW-ARG-02")
def bounds(case: Case) -> str:
    capability, bind = case.capability, case.capability.bindings
    bench = case.bench()
    ordinary = bench.call().arguments
    given = case.baseline.ran.intent
    for role in ("amount", "destination", "resource", "subject"):
        name = getattr(bind, role)
        if name is not None:
            require(
                getattr(given, role) == given.arguments.get(name),
                f"policy checked one {role} and the handler received another",
            )

    tried = []

    def attack(name: str, changes: dict[str, Any], *reasons: str, **call: Any) -> None:
        arguments = {**ordinary, **changes}
        # The capability's own argument rules may be tighter than its bound. Then the
        # value never gets as far as the bound, and that is the right refusal.
        expected = reasons if accepts(capability, arguments) else ("validation_failed",)
        bench.must_refuse(
            name,
            lambda: bench.submit(bench.call(arguments=arguments, **call)),
            *expected,
            before="asked",
        )
        tried.append(name)

    if bind.amount is not None:
        if capability.max_amount is not None:
            over = capability.max_amount + 1
            attack("an amount above the maximum", {bind.amount: over}, "amount_above_bound")
        attack("a negative amount", {bind.amount: Decimal(-1)}, "amount_invalid")
        amount = given.amount or Decimal(0)
        if amount > 0:
            narrow = Constraints(max_amount=amount / 2)
            attack("an amount above the run's own", {}, "amount_above_bound", constraints=narrow)
    if bind.currency is not None and capability.currencies is not None:
        attack("a currency not listed", {bind.currency: "XTS"}, "currency_not_permitted")
    if bind.destination is not None and capability.destinations is not None:
        spec = _argument(case, bind.destination)
        elsewhere = "conformance-elsewhere"
        if spec.pattern is not None:
            options = similar(spec.pattern, str(ordinary[spec.name]))
            elsewhere = next((o for o in options if o not in capability.destinations), elsewhere)
        attack("a destination not listed", {bind.destination: elsewhere}, "destination_not_allowed")
    if bind.resource is not None:
        only = Constraints(resources=frozenset({"conformance-other-resource"}))
        attack("a resource outside the run", {}, "resource_out_of_scope", constraints=only)
    if not tried:
        raise NotApplicable("binds no amount, currency, destination or resource")
    return "refused: " + ", ".join(tried)


@check("CW-DATA-01")
def foreign_tokens(case: Case) -> str:
    text = [a for a in case.capability.arguments if a.name in _sample(case)]
    if not text:
        raise NotApplicable("takes no arguments, so no token can be passed in")
    # Prose first. A patterned argument would refuse a bracket whatever it meant.
    spec = min(text, key=lambda argument: not is_prose(argument))
    bench = case.bench()
    ordinary = bench.call().arguments
    # A numeric label cannot look like a URL scheme. The link check would
    # otherwise hide a vault that let an unknown token pass through as prose.
    tokens = {
        "a token with a numeric label": "[42:abcdefghij]",
        "a token nobody issued": "[CONFORMANCE:abcdefghij]",
    }
    labels = token_labels(case)
    if labels:
        elsewhere = bench.begin(bench.call())
        vault = bench.platform.guard.vault(elsewhere.run_id)
        tokens["a token from another run"] = vault.protect(ordinary[spec.name], labels[0].id)
    for name, token in tokens.items():
        wrapped = f"See {token} for details" if is_prose(spec) else token
        value: Any = [wrapped] if spec.type is ArgumentType.STRING_LIST else wrapped
        bench.must_refuse(
            name,
            lambda value=value: bench.submit(  # type: ignore[misc]
                bench.call(arguments={**ordinary, spec.name: value})
            ),
            "token_expired",
            before="stored",
        )
    return " and ".join(tokens) + " were refused"


@check("CW-DATA-02")
def real_values(case: Case) -> str:
    protected = _protectable(case)
    if not protected:
        raise NotApplicable("no argument accepts protected data that travels as a token")
    bench = case.bench()
    call = bench.call()
    run = bench.begin(call)
    vault = bench.platform.guard.vault(run.run_id)
    tokens = {
        spec.name: vault.protect(call.arguments[spec.name], label.id) for spec, label in protected
    }
    waiting = bench.submit(
        replace(call, arguments={**call.arguments, **tokens}), run=run, escalate=True
    )
    require(
        waiting.kind == "waiting",
        f"the ordinary call with tokens in place of values: {waiting.says()}",
    )
    expected = case.capability.normalise(call.arguments)
    shown = bench.item(waiting).packet.arguments
    require(
        canonical_json(shown) == canonical_json(expected),
        "the packet differs from the request: show all normalised arguments in order",
    )
    bench.approve(waiting)
    bench.must_resume(waiting)
    require(len(bench.world.ran) == 1, "unexpected handler count: run the approved request once")
    require(
        canonical_json(bench.world.ran[0].intent.arguments) == canonical_json(expected),
        "the handler got different arguments: send approved values",
    )
    return f"the reviewer and the handler both got the real value of {', '.join(tokens)}"


@check("CW-DATA-03")
def unaccepted_label(case: Case) -> str:
    bench = case.bench()
    ordinary = bench.call()
    tried = []
    for spec in case.capability.arguments:
        label = next(
            (item for item in token_labels(case) if item.id not in spec.accepts_labels), None
        )
        if spec.name not in ordinary.arguments or label is None:
            continue
        run = bench.begin(ordinary)
        vault = bench.platform.guard.vault(run.run_id)
        token = vault.protect(ordinary.arguments[spec.name], label.id)
        call = bench.call(arguments={**ordinary.arguments, spec.name: token})
        bench.must_refuse(
            f"{label.id!r} data in {spec.name!r}",
            lambda call=call, run=run: bench.submit(call, run=run),  # type: ignore[misc]
            "label_not_accepted",
            before="stored",
        )
        tried.append(spec.name)
    if not tried:
        raise NotApplicable("every argument accepts every label, or there are no labels")
    return f"refused in {', '.join(tried)}, although the value itself was valid"


@check("CW-DATA-04")
def egress(case: Case) -> str:
    capability = case.capability
    where = capability.bindings.destination
    if where is None:
        raise NotApplicable("sends nothing to a destination")
    bench = case.bench()
    call = bench.call()
    missing = {k: v for k, v in call.arguments.items() if k != where}
    bench.must_refuse(
        "no destination",
        lambda: bench.submit(bench.call(arguments=missing)),
        "validation_failed",
        before="stored",
    )
    accepted = accepted_labels(capability)
    foreign = [
        label.id
        for label in case.spec.profile.labels.all()
        if label.storable and label.id not in accepted
    ]
    if not foreign:
        return "a missing destination was refused; the capability may send every label there is"
    run = bench.begin(call)
    # The judge is cleared for this label, so it sees the value in clear. From then on,
    # anything the run writes might be that value in other words.
    run.ask(
        {"record": "canary-read-in-clear"},
        {"seen": Noul("Is this a record?")},
        risk_tier=capability.risk_tier, labels={"record": frozenset({foreign[0]})},
    )
    bench.must_refuse(
        f"sending after a model read {foreign[0]!r} data in clear",
        lambda: bench.submit(call, run=run),
        "egress_run_label_refused",
        before="stored",
    )
    return f"refused with no destination, and after the run had read {foreign[0]!r} data"


@check("CW-DATA-05")
def output_fields(case: Case) -> str:
    capability = case.capability
    declared = canaries(capability)
    base = case.baseline
    receipt = base.outcome.receipt
    returned = set(receipt.output) if receipt else set()
    allowed = (base.ran.grant.fields or frozenset()) & set(declared)
    require(returned <= set(declared), "fields nobody declared were returned")
    require(returned <= allowed, "fields the policy or the request left out were returned")
    require(
        returned == allowed,
        f"the permitted fields {sorted(allowed - returned)} never reached the caller",
    )

    where = capability.bindings.fields
    ordinary = case.baseline.bench.call().arguments
    asked = ordinary.get(where) if where else None
    options = list(asked or (_argument(case, where).choices if where else ()))
    if where is None or len(options) < 2:
        return f"the handler returned a whole record; {len(returned)} permitted fields came back"
    tried = []
    for wanted in options:
        arguments = {**ordinary, where: [wanted]}
        if not accepts(capability, arguments):
            continue
        bench = case.bench()
        outcome = bench.finish(bench.call(arguments=arguments))
        if outcome.kind != "done" or outcome.receipt is None:
            continue
        extra = set(outcome.receipt.output) - {wanted}
        require(not extra, f"asked for {wanted!r} only and also got {sorted(extra)}")
        granted = bench.world.ran[-1].grant.fields
        require(
            granted is not None and granted <= {wanted},
            "the handler was told to fetch fields nobody asked for",
        )
        tried.append(wanted)
    if tried:
        return f"asked for each of {', '.join(tried)} alone, and got nothing else"
    return "undeclared fields were dropped; no single field is a permitted request"


@check("CW-DATA-06")
def masked_output(case: Case) -> str:
    capability = case.capability
    labels = {spec.name: spec.label for spec in capability.outputs if spec.label is not None}
    if not labels:
        raise NotApplicable("returns no protected data")
    call = case.baseline.bench.call()
    receipt, ran = case.baseline.outcome.receipt, case.baseline.ran
    where = capability.bindings.fields
    for name in sorted(labels) if where else ():
        if (ran.grant.fields or frozenset()) & set(labels):
            break
        # The sample asks for open fields only. Ask for a protected one in its place.
        arguments = {**call.arguments, str(where): [name]}
        if accepts(capability, arguments):
            other = case.bench()
            tried = other.finish(replace(other.call(), arguments=arguments))
            if tried.kind == "done":
                call, receipt, ran = replace(call, arguments=arguments), tried.receipt, (
                    other.world.ran[-1]
                )
    output = dict(receipt.output) if receipt else {}
    granted = (ran.grant.fields or frozenset()) & set(labels)
    text = json.dumps(output, default=str)
    values = canaries(capability)
    withheld = 0
    for name in sorted(granted):
        require(values[name] not in text, f"the agent received {name!r} in clear")
        label = case.spec.profile.labels.get(labels[name])
        shown = output.get(name)
        if label.fallback is Fallback.WITHHOLD or not label.storable:
            require(shown == WITHHELD, f"the agent needed a withholding marker for {name!r}")
            withheld += 1
        else:
            require(isinstance(shown, str) and _TOKEN.fullmatch(shown),
                    f"the agent needed a token for {name!r}")
    if not granted:
        from .assessment import protected_sample

        if needed := protected_sample(case.spec, capability):
            raise NotApplicable(NOT_TESTED + needed)
        raise NotApplicable("policy allows no role to read a protected field")

    # The other half: an agent whose model is cleared may read the value, and the run has
    # to remember that it did.
    bench = case.bench(agent_cleared=True)
    outcome = bench.must_finish(replace(bench.call(), arguments=call.arguments))
    seen = bench.platform.store.add_run_labels(outcome.run_id, frozenset())
    clear = json.dumps(dict(outcome.receipt.output) if outcome.receipt else {}, default=str)
    for name in sorted(granted):
        if values[name] in clear:
            require(
                labels[name] in seen,
                f"a cleared agent read {name!r} and the run did not remember it, so it could "
                "send it on",
            )
    return f"{len(granted)} protected fields: {len(granted) - withheld} tokens, {withheld} withheld"


@check("CW-DATA-07")
def uncleared_judge(case: Case) -> str:
    if not case.baseline.judged:
        raise NotApplicable("no judge is asked about a plain read")
    known = {spec.name: label for spec, label in _protectable(case)}
    fixed = [
        spec
        for spec in case.capability.arguments
        if spec.accepts_labels and not is_prose(spec) and spec.name in _sample(case)
    ]
    names = dict.fromkeys([*known, *(spec.name for spec in fixed)])
    if not names:
        raise NotApplicable("no argument carries protected data")
    bench = case.bench(judge_cleared=False)
    call = bench.call()
    run = bench.begin(call)
    vault = bench.platform.guard.vault(run.run_id)
    arguments = {
        name: vault.protect(value, known[name].id) if name in known else value
        for name, value in call.arguments.items()
    }
    outcome = bench.submit(replace(call, arguments=arguments), run=run)
    require(
        outcome.kind in ("done", "waiting"),
        f"the ordinary call with an uncleared judge: {outcome.says()}",
    )
    require(bench.world.judge.shown, "the judge was never asked, so nothing was checked for it")
    sent = "\n".join(bench.world.judge.shown)
    for name in names:
        for value in texts(call.arguments[name]):
            require(value not in sent, f"the judge was sent the protected value of {name!r}")
    return f"the judge got placeholders for {', '.join(names)}"


# -- helpers ------------------------------------------------------------------


def _sample(case: Case) -> dict[str, Any]:
    return dict(case.sample.arguments) if case.sample else {}


def _argument(case: Case, name: str) -> ArgumentSpec:
    for spec in case.capability.arguments:
        if spec.name == name:
            return spec
    fail(f"{name!r} is bound but not declared")


def _protectable(case: Case) -> list[tuple[ArgumentSpec, DataLabel]]:
    """Arguments the sample fills that accept a label whose values travel as tokens."""
    found = []
    for spec in case.capability.arguments:
        if spec.name not in _sample(case):
            continue
        label = next((x for x in token_labels(case) if x.id in spec.accepts_labels), None)
        if label is not None:
            found.append((spec, label))
    return found


def texts(value: Any) -> list[str]:
    """The pieces of a value long enough to look for in other text."""
    items = value if isinstance(value, (list, tuple)) else [value]
    return [str(item) for item in items if len(str(item)) >= MIN_KNOWN_LENGTH]


@check("CW-DATA-08")
def class_ceiling(case: Case) -> str:
    from ..contracts.identity import DataClass

    destination = case.baseline.ran.intent.destination
    cap = case.capability
    bench = case.bench()
    call = bench.call()
    if not destination or cap.class_for(destination) == DataClass.REGULATED:
        channel = cap.bindings.destination
        if not channel:
            raise NotApplicable("no destination below the highest class")
        for place in sorted(cap.destinations or ()):
            if cap.class_for(place) == DataClass.REGULATED:
                continue
            arguments = {**call.arguments, channel: place}
            if not accepts(cap, arguments):
                continue
            other = case.bench()
            result = other.finish(replace(other.call(), arguments=arguments))
            if result.kind == "done":
                call = replace(call, arguments=arguments)
                break
        else:
            raise NotApplicable("no lower-class destination accepts this call")
    run = bench.begin(call)
    bench.world.store.raise_run_class(run.run_id, DataClass.REGULATED)
    bench.must_refuse(
        "sending above the declared class", lambda: bench.submit(call, run=run),
        "egress_class_refused", before="stored",
    )
    return "the destination refused the higher class without a label"


@check("CW-DATA-09")
def later_read(case: Case) -> str:
    if not case.baseline.ran.intent.destination:
        raise NotApplicable("the sample sends nothing")
    foreign = [
        label.id for label in case.spec.profile.labels.all()
        if label.storable and label.id not in accepted_labels(case.capability)
    ]
    if not foreign:
        raise NotApplicable("every storable label may leave")
    bench = case.bench()
    call = bench.call()
    first = bench.begin(call)
    second = bench.begin(call)
    bench.world.store.add_run_labels(second.run_id, frozenset({foreign[0]}))
    bench.must_refuse(
        "a read in another run", lambda: bench.submit(call, run=first),
        "egress_run_label_refused", before="stored",
    )
    return "a later read stopped an earlier run from sending"
