"""Check that an intake is complete, and that the code still does what it says.

    python check_intake.py intake.toml
    python check_intake.py intake.toml --app my_team.app:build

Exit codes: 0 passed, 1 blocked, 2 not checked.
"""

from __future__ import annotations

import tomllib
from collections.abc import Collection, Iterator
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from _support import (
    CannotCheck,
    Finding,
    Refused,
    asks_a_person,
    finish,
    load_app,
    parser,
    possible_labels,
    reaches,
    release_id,
    run,
    statement_fields,
)

from causeway.cli.proof import answered
from causeway.contracts.risk import FLOOR, Touches
from causeway.errors import CausewayError, check_removed
from causeway.lint import lint_app
from causeway.policy import RuleEffect
from causeway.policy.pack import NoPerson, Rule
from causeway.profiles import Profile, available_profiles, load_profile
from causeway.registry.capability import ArgumentType, Capability
from causeway.sdk import Platform, When
from causeway.sdk.app import AppSpec

USE_CASE = {
    "id": str,
    "title": str,
    "owner": str,
    "impact": str,
    "review_by": date,
    "profile": str,
    "purposes": list,
    "people_affected": str,
    "words": str,
}
CAPABILITY = {
    "id": str,
    "does": str,
    "touches": list,
    "tier": int,
    "why_this_tier": str,
    "subject": str,
    "labels": list,
    "facts": list,
    "approved_by": list,
    "undo": str,
}
SOMETIMES = {"asked_when": str}
"""Only for an approver who is not always asked, such as one who looks after an emergency."""
NEVER: dict[str, type] = {"outcome": str, "stopped_by": str}
EXCEPTION: dict[str, type] = {
    "capability": str,
    "version": str,
    "rule": str,
    "acknowledged_by": str,
}
CHANGES_NOTHING, NO_UNDO, NEVER_RUNS = "changes nothing", "cannot be undone", "never runs"
STOPS = ("prohibited", "limit", "fact", "rule", "approval", "people")


def main() -> int:
    """Read the intake, check it alone, then against the app if there is one."""
    options = parser("Check a use-case intake.")
    options.add_argument("intake", type=Path)
    options.add_argument("--app", help="module:function returning the AppSpec, once code exists")
    options.add_argument("--profile", type=Path, help="directory of your own profile")
    args = options.parse_args()

    intake = read(args.intake)
    release = None
    excepted: list[dict[str, str]] = []
    findings = list(shape(intake))
    if not findings:  # the rest reads these fields, so they have to be there first
        profile = profile_of(intake["use_case"]["profile"], args.profile)
        try:
            spec = load_app(args.app) if args.app else None
        except Refused as exc:
            broken = Finding("REGISTRATION", args.app, str(exc), "Repair the declaration.")
            return finish("Design intake", [broken], as_json=args.json)
        excepted, refused = exceptions(intake, spec)
        findings += refused
        findings += meaning(intake, profile, {item["capability"] for item in excepted})
        findings += [acknowledged(item) for item in excepted]
        if spec is not None:
            release = release_id(spec)
            findings += against(intake, spec)
    notes = [f"intake: {args.intake}"]
    if not args.app:
        notes.append("compared with code: no. Run again with --app once there is an AppSpec.")
    return finish(
        "Design intake",
        findings,
        as_json=args.json,
        notes=notes,
        data={"exceptions": excepted},
        release=release,
    )


def read(path: Path) -> dict[str, Any]:
    """Parse the file."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise CannotCheck(f"{path} cannot be read: {exc}") from exc


def profile_of(name: str, folder: Path | None) -> Profile:
    """The industry profile the intake names."""
    if folder is not None:
        return load_profile(folder)
    if name not in available_profiles():
        raise CannotCheck(f"no profile {name!r}; there is {', '.join(available_profiles())}")
    return load_profile(name)


# -- is everything filled in? -------------------------------------------------


def shape(intake: dict[str, Any]) -> Iterator[Finding]:
    """Every field is there, has the right type, and says something."""
    for extra in sorted(set(intake) - {"use_case", "capabilities", "must_never", "exceptions"}):
        yield gap(extra, "is not part of an intake")
    use_case = intake.get("use_case")
    if isinstance(use_case, dict):
        yield from fields("use_case", use_case, USE_CASE)
        if use_case.get("purposes") == []:
            yield gap("use_case.purposes", "is empty", "Name why the data is used.")
    else:
        yield gap("use_case", "is missing")
    tables: list[tuple[str, dict[str, type], str]] = [
        ("capabilities", CAPABILITY, "List what the agent may do."),
        ("must_never", NEVER, "Ask the owner what would be in the newspaper."),
    ]
    if "exceptions" in intake:
        tables.append(("exceptions", EXCEPTION, "Take the table out."))
    for name, wanted, why in tables:
        entries = intake.get(name)
        if not isinstance(entries, list) or not entries:
            yield gap(name, "has no entry", why)
            continue
        for index, entry in enumerate(entries):
            label = entry.get("id", index) if isinstance(entry, dict) else index
            if isinstance(entry, dict):
                yield from fields(f"{name}[{label}]", entry, wanted)
            else:
                yield gap(f"{name}[{label}]", "is not a table")
        ids = [entry.get("id") for entry in entries if isinstance(entry, dict)]
        if name == "capabilities" and len(set(map(str, ids))) != len(ids):
            yield gap(name, "names one capability twice")


def fields(place: str, entry: dict[str, Any], wanted: dict[str, type]) -> Iterator[Finding]:
    """One table against its list of fields."""
    if wanted is CAPABILITY:
        if "asked_when" in entry:
            wanted = wanted | SOMETIMES
        name = str(entry.get("id"))
        if name.startswith("say.") and name != "say.quote":
            wanted = wanted | {"text": str, "about": str, "when": str, "channels": list}
    for name in sorted(set(entry) - set(wanted)):
        yield gap(f"{place}.{name}", "is not a field of the intake")
    for name, kind in wanted.items():
        value = entry.get(name)
        if type(value) is not kind:
            problem = "is missing" if value is None else f"must be a {kind.__name__}"
            yield gap(f"{place}.{name}", problem)
        elif isinstance(value, str) and not answered(value):
            yield gap(f"{place}.{name}", f"is not decided: {value!r}")
        elif isinstance(value, list) and not all(answered(item) for item in value):
            yield gap(f"{place}.{name}", "must be a list of names")


def gap(where: str, problem: str, fix: str = "Ask the team, and write down the answer.") -> Finding:
    """An unanswered question."""
    return Finding("INTAKE-GAP", where, problem, fix)


# -- do the answers fit together? ---------------------------------------------


def meaning(
    intake: dict[str, Any], profile: Profile, excepted: Collection[str] = ()
) -> Iterator[Finding]:
    """Check that the tier and the need for a person match the answers."""
    use_case = intake["use_case"]
    if use_case["impact"] not in profile.impact_classes:
        yield Finding(
            "INTAKE-IMPACT",
            "use_case.impact",
            f"{use_case['impact']!r} is no class of this profile",
            f"Choose one of {', '.join(profile.impact_classes)}.",
        )
    # The linter already knows what a role looks like. An app without parts asks only that.
    owner_only = SimpleNamespace(
        name="intake",
        use_case=SimpleNamespace(owner=use_case["owner"], review_by=use_case["review_by"]),
        capabilities=(),
        domain_packs=(),
        fact_providers=(),
        extra_outbound={},
        roles=frozenset(),
    )
    for item in lint_app(owner_only).findings:  # type: ignore[arg-type]
        yield Finding(item.rule, "use_case", item.message, item.fix)
    known = profile.labels.ids()
    capabilities = {entry["id"]: entry for entry in intake["capabilities"]}
    for name, entry in capabilities.items():
        yield from one_capability(name, entry, known, set(capabilities), name in excepted)
    for entry in intake["must_never"]:
        yield from one_never(entry, capabilities)


def one_capability(
    name: str, entry: dict[str, Any], known: frozenset[str], ids: set[str], excepted: bool
) -> Iterator[Finding]:
    """Tier, undo and approvers have to agree with each other."""
    where, tier, undo = f"capabilities[{name}]", entry["tier"], entry["undo"]
    if not 0 <= tier <= 5:
        yield Finding("INTAKE-TIER", where, f"there is no tier {tier}", "Use 0 to 5.")
        return
    allowed = {NEVER_RUNS} if tier == 5 else {CHANGES_NOTHING} if tier < 2 else {NO_UNDO} | ids
    try:
        check_removed(name)
    except CausewayError as exc:
        yield gap(where, str(exc), "Declare the capability for that record.")
    if name.startswith("say.") and name != "say.quote":
        if entry["when"] not in set(When) or not entry["channels"]:
            yield gap(where, "give a statement outcome and at least one channel")
        if entry["about"] == "fixed" and entry["when"] != "done":
            yield gap(where, "fixed words need when = 'done'")
    if undo not in allowed - {name}:
        yield Finding(
            "INTAKE-UNDO",
            where,
            f"undo {undo!r} does not fit tier {tier}",
            f"Below 2: {CHANGES_NOTHING!r}. From 2: the capability that reverses it, or "
            f"{NO_UNDO!r}. At 5: {NEVER_RUNS!r}.",
        )
    effects = set(entry["touches"])
    if not effects or not effects <= set(Touches) or len(effects) != len(entry["touches"]):
        yield gap(f"{where}.touches", "name each effect once", "Choose from " + ", ".join(Touches))
    elif (tier != 5 and (tier < 2) != (effects == {"nothing"})) or (
        "nothing" in effects and len(effects) > 1
    ) or any(tier < FLOOR[Touches(t)] for t in effects - {"nothing"}):
        yield Finding(
            "INTAKE-TIER", where, "the tier and effects disagree",
            "Use nothing alone for a read, 2 or more for a record and 3 or more otherwise.",
        )
    if undo == NO_UNDO and tier < 3:
        yield Finding("INTAKE-TIER", where, "it cannot be undone and is below 3", "Use 3 or more.")
    if 3 <= tier <= 4 and not entry["approved_by"] and not name.startswith("say."):
        yield Finding(
            "INTAKE-APPROVER", where, "nobody is named to approve it", "Name the approving role."
        )
    if "asked_when" in entry and ((tier >= 3 and not excepted) or not entry["approved_by"]):
        yield Finding(
            "INTAKE-APPROVER",
            where,
            "from tier 3, asked_when needs an acknowledged no_person waiver"
            if tier >= 3
            else "asked_when names a moment, and nobody to ask",
            "Take it out, or name the role.",
        )
    for label in sorted(set(entry["labels"]) - known):
        yield Finding(
            "INTAKE-LABEL",
            where,
            f"the profile has no label {label!r}",
            f"Use one of {', '.join(sorted(known))}.",
        )


def one_never(entry: dict[str, Any], capabilities: dict[str, Any]) -> Iterator[Finding]:
    """Each forbidden outcome names the thing that stops it."""
    kind, _, name = entry["stopped_by"].partition(":")
    where = f"must_never[{entry['outcome']}]"
    if kind not in STOPS or not name.strip():
        yield Finding(
            "INTAKE-NEVER",
            where,
            f"{entry['stopped_by']!r} does not say what stops it",
            f"Write kind:name, with a kind from {', '.join(STOPS)}.",
        )
    elif kind == "people":
        yield Finding(
            "INTAKE-PEOPLE",
            where,
            "only people stop this",
            "The owner must accept that in words.",
            blocks=False,
        )
    elif kind in ("prohibited", "limit", "approval") and name not in capabilities:
        yield Finding("INTAKE-NEVER", where, f"no capability {name!r} here", "Correct the name.")
    elif kind == "prohibited" and capabilities[name]["tier"] != 5:
        yield Finding("INTAKE-NEVER", where, f"{name} is not tier 5", "Make it tier 5.")
    elif kind == "fact" and not any(name in c["facts"] for c in capabilities.values()):
        yield Finding("INTAKE-NEVER", where, f"no capability needs {name!r}", "Add the fact.")


# -- exceptions an owner acknowledged -------------------------------------------


def exceptions(
    intake: dict[str, Any], spec: AppSpec | None
) -> tuple[list[dict[str, str]], list[Finding]]:
    """Compare what the owner acknowledged with the actual waiver in the pack."""
    accepted, refused = [], []
    built = {c.id: c for c in spec.capabilities} if spec else {}
    for entry in intake.get("exceptions", ()):
        name = entry["capability"]
        waiver = next(
            (w for pack in spec.domain_packs for w in pack.no_person if w.capability == name),
            None,
        ) if spec else None
        wrong = not_excepted(entry, intake["use_case"]["owner"], built.get(name), waiver)
        if wrong or waiver is None:
            refused.append(
                Finding(
                    "INTAKE-EXCEPTION",
                    f"exceptions[{name}]",
                    wrong,
                    "Match the no_person waiver in the domain pack or ask a person.",
                )
            )
            continue
        accepted.append(
            {
                "capability": name,
                "version": entry["version"],
                "acknowledged_by": entry["acknowledged_by"],
                "reason": waiver.reason,
                "waiver": waiver.id,
                "owner": waiver.owner,
                "until": waiver.until.isoformat(),
            }
        )
    if spec:
        listed = {entry["capability"] for entry in intake.get("exceptions", ())}
        for pack in spec.domain_packs:
            for item in pack.no_person:
                if item.capability not in listed:
                    refused.append(Finding(
                        "INTAKE-EXCEPTION", item.capability, f"{item.id} has no acknowledgement",
                        "Ask the owner to review no_person and record the decision in exceptions.",
                    ))
    return accepted, refused


def not_excepted(
    entry: dict[str, Any], owner: str, capability: Capability | None, waiver: NoPerson | None
) -> str:
    """Why this exception does not count, or an empty string."""
    if capability is None:
        return "no code was given that has this capability, and the reason for a waiver is there"
    if entry["rule"] != "no_person":
        return f"{entry['rule']} cannot be excepted here, only no_person"
    if entry["version"] != capability.version:
        return (
            f"it is for version {entry['version']} and the code is {capability.version}. "
            "A new version needs a new exception"
        )
    if entry["acknowledged_by"] != owner:
        return f"it is not acknowledged by the owner, {owner}"
    if waiver is None:
        return "there is nothing to except: the code has no waiver for this capability"
    if capability.bindings.amount or any(
        a.type is ArgumentType.DECIMAL for a in capability.arguments
    ):
        return "it carries an amount. Have a person review the payment and the amount fact"
    # Registration already refuses an unbounded string or an id that accepts prose.
    prose = [a.name for a in capability.arguments if a.text is not None]
    if prose:
        return (
            f"it carries free text in {', '.join(prose)}, so nobody knows beforehand what it says"
        )
    return ""


def acknowledged(item: dict[str, str]) -> Finding:
    """An exception is never silent."""
    return Finding(
        "INTAKE-ACKNOWLEDGED",
        f"capabilities[{item['capability']}]",
        f"version {item['version']} uses {item['waiver']} until {item['until']} "
        f"under {item['owner']}. Acknowledged by a "
        f"named owner, {item['acknowledged_by']}: {item['reason']}",
        "Read the reason again. It counts for this version only, and no key signs it.",
        blocks=False,
    )


# -- does the code still say the same? ----------------------------------------


def against(intake: dict[str, Any], spec: AppSpec) -> Iterator[Finding]:
    """Compare every answer with the declaration it became."""
    use_case = intake["use_case"]
    for name in ("id", "title", "owner", "impact", "review_by"):
        if use_case[name] != getattr(spec.use_case, name):
            yield drift(f"use_case.{name}", use_case[name], getattr(spec.use_case, name))
    if use_case["profile"] != spec.profile.id:
        yield drift("use_case.profile", use_case["profile"], spec.profile.id)
    used = {
        purpose
        for pack in spec.domain_packs
        for rule in pack.rules
        if rule.effect.value == "allow"
        for purpose in rule.purposes or {"any purpose"}
    }
    if set(use_case["purposes"]) != used:
        yield drift("use_case.purposes", sorted(use_case["purposes"]), sorted(used))

    planned = {entry["id"]: entry for entry in intake["capabilities"]}
    try:
        with Platform.build(spec) as platform:
            built = {c.id: c for c in platform.registry.all()}
    except CausewayError as exc:
        yield Finding("REGISTRATION", spec.name, str(exc), "Correct the declaration.")
        return
    for name in sorted(set(built) - set(planned)):
        yield Finding(
            "INTAKE-NEW",
            f"capabilities[{name}]",
            "it is in the code and nobody agreed to it here",
            "Have the owner agree and add it, or remove it from the code.",
        )
    for name in sorted(set(planned) - set(built)):
        yield Finding(
            "INTAKE-NOT-BUILT",
            f"capabilities[{name}]",
            "it is agreed and not in the code",
            "Build it, or take it out of the intake.",
        )
    for name in sorted(set(planned) & set(built)):
        yield from compare(planned[name], built[name], spec)
        undo = built[name].compensation_capability
        if undo and built[name].risk_tier != 5 and (
            undo not in built or built[undo].risk_tier == 5
            or any(undo in pack.hard_deny_capabilities
                   for pack in (spec.profile.guardrails, *spec.domain_packs))
            or not any(rule.effect is RuleEffect.ALLOW and reaches(rule, built[undo])
                       for pack in spec.domain_packs for rule in pack.rules)
        ):
            yield Finding(
                "INTAKE-UNDO", name, f"no rule permits {undo}",
                "Agree who may undo this action and give them a rule.",
            )
    for entry in intake["must_never"]:
        yield from still_stopped(entry, spec, built)


def compare(entry: dict[str, Any], capability: Capability, spec: AppSpec) -> Iterator[Finding]:
    """One planned capability and the one that was built."""
    where = f"capabilities[{capability.id}]"
    prohibited = capability.risk_tier == 5
    undo = (
        NEVER_RUNS
        if prohibited
        else CHANGES_NOTHING
        if not capability.risk_tier.has_side_effect
        else capability.compensation_capability or NO_UNDO
    )
    facts = {
        condition.name
        for pack in (spec.profile.guardrails, *spec.domain_packs)
        for rule in pack.rules
        if reaches(rule, capability) and in_use(rule, capability, spec)
        for condition in rule.questions
    }
    always, when = asks_a_person(spec, capability), entry.get("asked_when")
    # An inherited reviewer can decide if asked. The statement itself requests no vote.
    approvers = capability.approval.authority if capability.approval else frozenset()
    if capability.compiled and not always:
        approvers = frozenset()
    for field, actual in statement_fields(spec, capability).items():
        agreed = sorted(entry[field]) if field == "channels" else entry[field]
        if agreed != actual:
            yield drift(f"{where}.{field}", agreed, actual)
    pairs = (
        ("touches", sorted(entry["touches"]), sorted(capability.touches)),
        ("tier", entry["tier"], int(capability.risk_tier)),
        ("subject", entry["subject"], capability.bindings.subject or "nobody"),
        ("labels", sorted(entry["labels"]), sorted(possible_labels(capability))),
        ("facts", sorted(entry["facts"]), [] if prohibited else sorted(facts)),
        ("approved_by", sorted(entry["approved_by"]), sorted(approvers)),
        ("undo", entry["undo"], undo),
    )
    for name, said, found in pairs:
        if said != found:
            yield drift(f"{where}.{name}", said, found)
    if when and always:
        yield drift(f"{where}.asked_when", when, "always")
    elif when:
        yield Finding(
            "INTAKE-SOMETIMES",
            where,
            f"{', '.join(entry['approved_by'])} is asked {when}. Otherwise nobody is",
            "The owner must know that this usually happens without a person.",
            blocks=False,
        )
    elif entry["approved_by"] and not prohibited and not always:
        yield Finding(
            "INTAKE-NOT-ASKED",
            where,
            "an approver is named, but no control always asks one",
            "Add a require rule with require_human_approval, or say when in asked_when.",
        )


def in_use(rule: Rule, capability: Capability, spec: AppSpec) -> bool:
    """Whether ``rule`` speaks about a purpose this capability is allowed for.

    A profile has rules for every purpose in its industry. "An outside disclosure needs a
    condition" is no condition on a read that is only ever allowed for casework, and an
    intake that lists it tells the owner about a check that never happens.
    """
    allowed = [
        other.purposes
        for pack in spec.domain_packs
        for other in pack.rules
        if other.effect is RuleEffect.ALLOW and reaches(other, capability)
    ]
    if not rule.purposes or not allowed or not all(allowed):  # empty means any purpose
        return True
    nested = spec.profile.purposes.extended(spec.purposes).may_narrow
    return any(
        nested(mine, theirs) or nested(theirs, mine)
        for mine in rule.purposes
        for purposes in allowed
        for theirs in purposes
    )


def still_stopped(
    entry: dict[str, Any], spec: AppSpec, built: dict[str, Capability]
) -> Iterator[Finding]:
    """The named control exists in the code."""
    kind, _, name = entry["stopped_by"].partition(":")
    rules = [rule for pack in (spec.profile.guardrails, *spec.domain_packs) for rule in pack.rules]
    denied = {name for pack in spec.domain_packs for name in pack.hard_deny_capabilities}
    capability = built.get(name)
    there = {
        "prohibited": name in denied or (capability is not None and capability.risk_tier == 5),
        "limit": capability is not None and bool(capability.limits or capability.max_amount),
        "approval": capability is not None and asks_a_person(spec, capability),
        "fact": any(name == item.name for rule in rules for item in rule.questions),
        "rule": any(name == rule.id and rule.effect.value != "allow" for rule in rules),
        "people": True,
    }
    if not there[kind]:
        yield Finding(
            "INTAKE-NOT-STOPPED",
            f"must_never[{entry['outcome']}]",
            f"nothing in the code is {entry['stopped_by']}",
            "Build the control. This is the outcome the owner said must never happen.",
        )


def drift(where: str, said: Any, found: Any) -> Finding:
    """The page and the code disagree."""
    return Finding(
        "INTAKE-DRIFT",
        where,
        f"the intake says {said!r}, the code says {found!r}",
        "Find out which one is right. If the code is, the owner agrees to the new page first.",
    )


if __name__ == "__main__":
    run(main)
