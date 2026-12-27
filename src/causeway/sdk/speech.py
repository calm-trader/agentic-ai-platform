"""Words an organisation approves for a person."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from string import Formatter
from typing import TYPE_CHECKING, Any, Protocol

from ..contracts.action import ActionIntent, CredentialGrant
from ..contracts.human import ApprovalRequirement
from ..contracts.identity import DataClass, same_subject
from ..contracts.limits import Limit, LimitScope
from ..contracts.risk import Touches
from ..contracts.store import ActionRecord, ActionStatus, Store
from ..errors import (
    ConfigurationError,
    ContractViolation,
    NotExecuted,
    PolicyDenied,
    ValidationFailed,
)
from ..knowledge.retrieval import RetrievalGateway
from ..policy.pack import RuleEffect
from ..protect.detect import Detector, detect, format_problem
from ..protect.vault import TokenVault
from ..registry.capability import (
    OPEN,
    ArgumentBindings,
    ArgumentSpec,
    ArgumentType,
    Capability,
    CapabilityRegistry,
    CapabilityResult,
    OutputSpec,
    _FrameworkCapability,
    id_text,
)
from ..registry.patterns import EXAMPLES, slot_matches, slot_problem
from ..required import UNSET, missing

if TYPE_CHECKING:
    from .app import AppSpec


class When(StrEnum):
    """Which outcome the words describe."""

    DONE = "done"
    WAITING = "waiting"
    NOT_DONE = "not_done"
    PART_DONE = "part_done"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Statement:
    """Fixed words, optionally with slots filled from one recorded action."""

    id: str
    version: str
    owner: str
    summary: str
    domain: str
    text: str
    if not TYPE_CHECKING:
        id = version = owner = summary = domain = text = UNSET
    about: str | None = None
    when: When = When.DONE
    slots: Mapping[str, str] = field(default_factory=dict)
    """Output field to full-match pattern."""
    channels: Mapping[str, DataClass] | Collection[str] = frozenset({"reply"})
    approval: ApprovalRequirement | None = None
    deliver: Callable[[ActionIntent, CredentialGrant, str], CapabilityResult] | None = None
    """A sender may also provide reconcile(intent, key) to check an uncertain delivery."""
    limits: tuple[Limit, ...] = ()
    """Count messages, for example once a day per resource of the cited action."""

    def __post_init__(self) -> None:
        for name in ("id", "version", "owner", "summary", "domain", "text"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise missing("Statement", f"missing {name}: write {name}='...'")


@dataclass(frozen=True, slots=True)
class Said:
    """What the person heard and what the agent may see."""

    text: str = field(repr=False)
    for_agent: str = field(repr=False)
    action_id: str
    statement: str
    sources: tuple[str, ...]


class StatementResolver(Protocol):
    """The guard asks for the words before approval and again after a wait."""

    def resolve(self, intent: ActionIntent, *, now: datetime) -> str:
        """Render from the record, or raise PolicyDenied."""
        ...


def outcome(record: ActionRecord) -> When:
    """A successful read needs no verifier. A successful effect always does."""
    match record.status:
        case ActionStatus.SUCCEEDED:
            receipt = record.receipt
            if receipt and (not receipt.risk_tier.has_side_effect or receipt.verified is True):
                return When.DONE
        case ActionStatus.WAITING | ActionStatus.PROPOSED:
            return When.WAITING
        case ActionStatus.DENIED | ActionStatus.NOT_EXECUTED | ActionStatus.STALE:
            return When.NOT_DONE
        case ActionStatus.PART_DONE:
            if record.receipt and record.receipt.verified is True:
                return When.PART_DONE
    return When.UNKNOWN


_ACTION = r"act_[0-9A-HJKMNP-TV-Z]{26}"
_BUILT_IN = {"resource", "amount", "currency", "items", "items_done"}


def _fields(words: Statement, about: Capability | None) -> dict[str, frozenset[str]]:
    """Keep formatting, attribute lookups and indexing out of the slot language."""
    if problem := format_problem(words.text):
        raise ConfigurationError(f"{words.id}: {problem}")
    try:
        parsed = list(Formatter().parse(words.text))
    except ValueError:
        raise ConfigurationError(
            f"{words.id}: unpaired braces: use plain slot names in braces"
        ) from None
    names = set()
    for _, name, form, conversion in parsed:
        if name is None:
            continue
        if form or conversion or not name.isidentifier():
            raise ConfigurationError(f"{words.id}: invalid slot: use plain slot names")
        names.add(name)
    if about is None:
        if names or words.slots or words.when is not When.DONE:
            raise ConfigurationError(
                f"{words.id}: fixed words have no slots or outcome: name a capability in about"
            )
        return {}
    if words.when is When.PART_DONE and not about.bindings.items:
        raise ConfigurationError(
            f"{words.id}: only a list can be partly done: bind items or choose When.DONE"
        )
    outputs = {out.name: out.label for out in about.outputs}
    if set(words.slots) != names - _BUILT_IN or not words.slots.keys() <= outputs.keys():
        raise ConfigurationError(
            f"{words.id}: unknown slot or pattern: give each output slot its pattern in slots"
            + EXAMPLES
        )
    for field_name, pattern in words.slots.items():
        if words.when is not When.DONE:
            raise ConfigurationError(
                f"{words.id}.{field_name}: no verified output: use When.DONE or omit the slot"
            )
        if isinstance(pattern, str):
            try:
                re.compile(pattern, re.ASCII)
            except (ValueError, re.error, OverflowError):
                raise ConfigurationError(
                    f"{words.id}.{field_name}: invalid pattern: use an ASCII pattern without (?u)"
                    + EXAMPLES
                ) from None
        problem = (
            slot_problem(pattern) if isinstance(pattern, str) and pattern else "needs a pattern"
        )
        if problem:
            raise ConfigurationError(
                f"{words.id}.{field_name}: {problem}: give a pattern for one typed value"
                + EXAMPLES
            )
    fields = {}
    for name in names:
        labels = frozenset[str]()
        if name in words.slots:
            label = outputs[name]
            if label:
                labels = frozenset({label})
        elif name in {"items", "items_done"}:
            if not about.bindings.items:
                raise ConfigurationError(
                    f"{words.id}.{name}: no list: cite a capability that binds items"
                )
            if name == "items_done" and words.when not in (When.DONE, When.PART_DONE):
                raise ConfigurationError(
                    f"{words.id}.{name}: no settled count: use When.DONE or When.PART_DONE"
                )
        elif name == "currency" and not about.bindings.amount:
            raise ConfigurationError(
                f"{words.id}.currency: no amount: bind an amount and its currency"
            )
        elif name != "currency" or about.bindings.currency:
            binding = getattr(about.bindings, name)
            if not binding:
                raise ConfigurationError(
                    f"{words.id}.{name}: no source: cite a capability that binds {name}"
                )
            arg = next(a for a in about.arguments if a.name == binding)
            if arg.text is not None:
                raise ConfigurationError(
                    f"{words.id}: {binding} is prose: bind a typed identifier"
                )
            labels = arg.accepts_labels
        fields[name] = labels
    return fields


def _source(
    store: Store, intent: ActionIntent, words: Statement, now: datetime,
    registry: CapabilityRegistry,
) -> ActionRecord:
    try:
        record = store.action(intent.arguments["action"])
    except ContractViolation:
        record = None
    if record is None or record.redacted or words.about not in registry.family(
        record.intent.capability
    ):
        raise PolicyDenied(
            "statement: no matching action: cite an action of the named capability",
            reason_code="no_such_action",
        )
    source = record.intent
    if source.tenant != intent.tenant or not same_subject(intent.subject, source.subject):
        raise PolicyDenied(
            "statement: different tenant or subject: cite this subject's action",
            reason_code="action_of_another",
        )
    store.action_history(record, registry.undo_names).check_statement()
    if outcome(record) is not words.when:
        raise PolicyDenied(
            "statement: wrong outcome: choose words that match the recorded result",
            reason_code="wrong_outcome",
        )
    receipt = record.receipt
    if receipt and not receipt.risk_tier.has_side_effect and (
        now - receipt.executed_at > timedelta(minutes=5)
    ):
        raise PolicyDenied(
            "statement: read older than five minutes: read the record again",
            reason_code="stale_source",
        )
    return record


def _slot(
    name: str, words: Statement, record: ActionRecord, *, allowed: frozenset[str],
    vault: Callable[[str], TokenVault],
) -> str:
    value: Any = None
    if name in {"resource", "amount", "currency"}:
        value = getattr(record.intent, name)
    elif name == "items":
        binding = record.intent.items_argument
        if binding and binding in record.intent.arguments:
            value = len(record.intent.arguments[binding])
    elif record.receipt:
        if name == "items_done":
            value = getattr(record.receipt, name)
        else:
            value = record.receipt.output.get(name)
            if isinstance(value, str) and "[" in value:
                try:
                    opened, found = vault(record.intent.run_id).resolve_tree({name: value})
                    if found.get(name, frozenset()) - allowed:
                        raise PolicyDenied(
                            f"slot {name}: unexpected label: declare the protected output label",
                            reason_code="value_wrong_form",
                        )
                    value = opened[name]
                except ContractViolation:
                    raise PolicyDenied(
                        f"slot {name}: the source run has ended: read it again in this run",
                        reason_code="value_missing",
                    ) from None
                except ValidationFailed:
                    value = None
    if value is None or value == "":
        raise PolicyDenied(
            f"slot {name}: missing value: cite an action with the field available",
            reason_code="value_missing",
        )
    if name == "resource" and (
        not isinstance(value, str) or len(value) > 128 or any(c.isspace() for c in value)
    ):
        raise PolicyDenied(
            "slot resource: invalid id: use an id without spaces of at most 128 characters",
            reason_code="value_wrong_form",
        )
    if name in words.slots and len(str(value)) > 80:
        raise PolicyDenied(
            f"slot {name}: too long: use at most 80 characters", reason_code="value_wrong_form"
        )
    if isinstance(value, str) and (problem := format_problem(value)):
        raise PolicyDenied(f"slot {name}: {problem}", reason_code="value_wrong_form")
    if isinstance(value, str) and any(hit.detector is Detector.LINK for hit in detect(value)):
        raise PolicyDenied(
            f"slot {name}: looks like a link: remove the link or write a space after the dot",
            reason_code="value_wrong_form",
        )
    if isinstance(value, str) and (
        "{" in value or "}" in value or value.splitlines() != [value]
        or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)
    ):
        raise PolicyDenied(
            f"slot {name}: unsafe text: use one value without braces, controls, breaks or links",
            reason_code="value_wrong_form",
        )
    if not isinstance(value, (str, int, Decimal)) or (
        name in words.slots and not slot_matches(words.slots[name], str(value))
    ):
        raise PolicyDenied(
            f"slot {name}: wrong form: supply a field matching the registered pattern"
            + EXAMPLES,
            reason_code="value_wrong_form",
        )
    return f"{value:,f}" if name == "amount" else str(value)


@dataclass(frozen=True, slots=True)
class _Plan:
    words: Statement
    fields: Mapping[str, frozenset[str]]
    store: Store
    vault: Callable[[str], TokenVault]
    registry: CapabilityRegistry

    def _values(self, record: ActionRecord) -> dict[str, str]:
        return {
            name: _slot(name, self.words, record, allowed=labels, vault=self.vault)
            for name, labels in self.fields.items()
        }

    def render(self, intent: ActionIntent, now: datetime) -> str:
        values = {}
        if self.words.about is not None:
            record = _source(self.store, intent, self.words, now, self.registry)
            values = self._values(record)
        return self.words.text.format_map(values)

    def deliver(self, intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        """Send exactly the preview. The callback cannot supply the agent's answer."""
        if not grant.preview:
            raise NotExecuted("statement: no preview: ask through the guard")
        text = grant.preview["text"]
        shown = text
        if any(self.fields.values()):
            record = self.store.action(intent.arguments["action"])
            box = self.vault(intent.run_id)
            values = self._values(record)
            if self.words.text.format_map(values) != text:
                raise NotExecuted("statement: values changed: ask again")
            for name, labels in self.fields.items():
                if labels:
                    values[name] = box.protect_all(values[name], labels)
            shown = self.words.text.format_map(values)
        send = self.words.deliver
        result = send(intent, grant, text) if send else CapabilityResult()
        return replace(result, output={"text": shown})

    def verify(self, intent: ActionIntent, result: CapabilityResult) -> bool:
        ref = id_text(result.external_ref)
        return self.words.deliver is None or bool(ref and ref.strip())


class Statements:
    """The guard and the handler use the same frozen declarations."""

    def __init__(self, spec: AppSpec, *, registry: CapabilityRegistry, store: Store) -> None:
        self._plans: dict[str, _Plan] = {}
        self._vault: Callable[[str], TokenVault]
        self._retrieval: RetrievalGateway
        for statement in spec.statements:
            if not isinstance(statement, Statement) or statement.id == "quote":
                raise ConfigurationError(
                    "statements: bad declaration: give a Statement with an id other than quote"
                )
            about = None
            if statement.about is not None:
                if not registry.has(statement.about):
                    raise ConfigurationError(
                        f"{statement.id}: unknown action: name a registered capability in about"
                    )
                about = registry.get(statement.about)
            statement = replace(statement, slots=dict(statement.slots))
            plan = _Plan(statement, _fields(statement, about), store, self.vault, registry)
            cap = _compile(plan, about)
            registry.register(cap)
            self._plans[cap.id] = plan

        for pack in spec.domain_packs:
            for rule in pack.rules:
                if rule.effect is RuleEffect.ALLOW and "say.quote" in rule.capabilities:
                    domains = rule.domains or pack.owns_domains
                    if len(domains) != 1:
                        raise ConfigurationError(
                            "say.quote: unclear ownership: name one domain on its allow rule"
                        )
                    registry.register(_quotation(next(iter(domains))))
                    return

    def connect(
        self, *, vault: Callable[[str], TokenVault], retrieval: RetrievalGateway,
    ) -> None:
        """The registry freezes before the guard that provides the vault exists."""
        self._vault = vault
        self._retrieval = retrieval

    def vault(self, run_id: str) -> TokenVault:
        return self._vault(run_id)

    def resolve(self, intent: ActionIntent, *, now: datetime) -> str:
        if intent.capability == "say.quote":
            return self._retrieval.reviewed(
                intent.arguments["citation"], tenant=intent.tenant, purpose=intent.purpose, now=now,
            )
        return self._plans[intent.capability].render(intent, now)


class _StatementCapability(_FrameworkCapability):
    __slots__ = ()

    @property
    def _while_waiting(self) -> bool:
        return True


class _ReviewedStatement(_FrameworkCapability):
    """Only an explicit approval asks. An inherited one says who can decide."""

    __slots__ = ()

    @property
    def asks_a_person(self) -> bool:
        return True


class _ReviewedReply(_StatementCapability, _ReviewedStatement):
    __slots__ = ()


def _compile(plan: _Plan, about: Capability | None) -> Capability:
    words = plan.words
    if not isinstance(words.when, When):
        raise ConfigurationError(f"{words.id}: invalid outcome: write when=When.DONE")
    if not words.channels or isinstance(words.channels, str) or any(
        not isinstance(name, str) or not name.strip() for name in words.channels
    ):
        raise ConfigurationError(f"{words.id}: missing channels: give a set of channel names")
    subject = about.bindings.subject if about else None
    resource = "action" if about and about.bindings.resource else None
    if resource is None and any(limit.scope is LimitScope.RESOURCE for limit in words.limits):
        raise ConfigurationError(
            f"{words.id}: a resource limit needs an order or other record: "
            "name a capability that binds a resource in about"
        )
    args = []
    if about:
        if subject:
            arg = next(a for a in about.arguments if a.name == subject)
            if arg.text is not None or arg.type not in {ArgumentType.STRING, ArgumentType.ENUM}:
                raise ConfigurationError(
                    f"{words.id}: subject can hold words: bind a single identifier"
                )
            args.append(arg)
        args.append(ArgumentSpec("action", ArgumentType.STRING, "Recorded action", pattern=_ACTION))
    args.append(ArgumentSpec("channel", ArgumentType.ENUM, "Channel",
                             choices=tuple(sorted(words.channels))))
    carried = frozenset[str]().union(*plan.fields.values())
    kind: type[_FrameworkCapability]
    if words.deliver is None:
        kind = _ReviewedReply if words.approval is not None else _StatementCapability
    else:
        kind = _ReviewedStatement if words.approval is not None else _FrameworkCapability
    return kind(
        id=f"say.{words.id}", version=words.version, owner=words.owner, summary=words.summary,
        domain=words.domain, touches=Touches.MESSAGE, irreversible=True, arguments=tuple(args),
        bindings=ArgumentBindings(subject=subject, resource=resource, destination="channel"),
        limits=words.limits,
        destinations=words.channels, labels=carried, outputs=(OutputSpec("text", OPEN),),
        approval=words.approval or (about.approval if about else None),
        handler=plan.deliver, verifier=plan.verify,
        reconciler=getattr(words.deliver, "reconcile", None),
    )


class _Citation(ArgumentSpec):
    """The gateway compares citations letter for letter, including outer spaces."""

    __slots__ = ()

    @property
    def length_limit(self) -> None:
        return None  # The document title and page are part of the citation.

    def _text(self, value: str) -> str:
        super()._text(value)
        return value


def _quotation(domain: str) -> Capability:
    def quote(intent: ActionIntent, grant: CredentialGrant) -> CapabilityResult:
        if not grant.preview:
            raise NotExecuted("quotation: missing preview: ask through run.quote")
        return CapabilityResult(output={"text": grant.preview["text"]})

    return _StatementCapability(
        id="say.quote", version="1", domain=domain, owner="platform",
        summary="Quote a reviewed public document", touches=Touches.MESSAGE, irreversible=True,
        arguments=(
            _Citation("citation", ArgumentType.STRING, "Document citation",
                      pattern=r"[^@]*@[^#]*#[\s\S]*", any_script=True),
            ArgumentSpec("channel", ArgumentType.ENUM, "Channel", choices=("reply",)),
        ),
        bindings=ArgumentBindings(destination="channel"), destinations={"reply"},
        outputs=(OutputSpec("text", OPEN),), handler=quote, verifier=lambda intent, result: True,
    )
