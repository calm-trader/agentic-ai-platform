"""An app's capabilities as model tools, and one safe way to run what a model asks for.

``export_tools`` describes every capability once, as JSON Schema. Each vendor wants the
same three things under different names, so there is no adapter per vendor:

Anthropic::

    tools = [{"name": t.name, "description": t.description, "input_schema": t.schema}
             for t in export_tools(platform.registry.all())]

OpenAI (chat completions)::

    tools = [{"type": "function", "function": {"name": t.name, "description": t.description,
              "parameters": t.schema}} for t in export_tools(platform.registry.all())]

MCP (``causeway serve-mcp`` does this for you)::

    tools = [{"name": t.name, "description": t.description, "inputSchema": t.schema}
             for t in export_tools(platform.registry.all())]

``dispatch`` takes the call a model made and always returns a plain dictionary that is
safe to send back. A refusal is an answer, not an exception: an exception's text ends up
in the conversation sooner or later, and 0.1 put exact reasons in it.

The schema helps a model get a call right. It protects nothing. The guard validates
every call again, against the capability itself.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any, Final

from ..canonical import digest, one_spelling
from ..contracts.action import ExecutionReceipt
from ..contracts.risk import RiskTier
from ..errors import (
    ApprovalRequired,
    AuthorityError,
    BudgetExhausted,
    CausewayError,
    ConfigurationError,
    ContractViolation,
    NotExecuted,
    OutcomeUnknown,
    PolicyDenied,
    PublicCode,
)
from ..human.decisions import record_answer
from ..life import action as life
from ..registry.capability import ArgumentSpec, ArgumentType, Capability, Text
from ..runtime.budgets import _timed

if TYPE_CHECKING:  # pragma: no cover
    from ..sdk.run import AgentRun

_NAME: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
"""What every vendor accepts. A capability id has dots, so it is not a tool name."""

_PYTHON_ONLY: Final = re.compile(r"\(\?(?![:=!])|\\[AZ]|[*+?}]\+")
"""Pattern syntax that JSON Schema's dialect lacks or reads differently."""

_TOKEN: Final = {"type": "string", "pattern": r"^\[[A-Za-z0-9_.\-]+:[a-p]{10,64}\]$"}
"""A token on its own, for an argument that is otherwise not a text."""

ToolResult = dict[str, Any]
"""The tool status is ``done``, ``needs_approval``, ``unknown`` or ``refused``."""

NEXT = life.NEXT
_refused = life.refused


@dataclass(frozen=True, slots=True)
class ToolSchema:
    """One capability, described for a model."""

    name: str
    """The capability id with dots replaced, because most vendors refuse a dot."""
    capability: str
    title: str
    description: str
    schema: Mapping[str, Any]
    """JSON Schema 2020-12 for the arguments."""
    side_effect: bool
    irreversible: bool


def _spelling(capability_id: str) -> str:
    return capability_id.replace(".", "_")


def tool_name(capability_id: str) -> str:
    """The name a model uses for a capability: ``chart.read`` becomes ``chart_read``."""
    name = _spelling(capability_id)
    if _NAME.fullmatch(name) is None:
        raise ConfigurationError(
            f"capability id {capability_id!r} cannot be a tool name: use up to 64 letters, "
            "digits, dots, underscores or hyphens"
        )
    return name


def export_tools(capabilities: Iterable[Capability]) -> tuple[ToolSchema, ...]:
    """Describe capabilities as tools, sorted by name so a prompt cache keeps working.

    Prohibited (R5) capabilities are left out: offering a model something that can never
    run only invites it to try. A call to one is still refused, and recorded.
    """
    tools: dict[str, ToolSchema] = {}
    for capability in capabilities:
        if capability.risk_tier is RiskTier.R5_PROHIBITED:
            continue
        name = tool_name(capability.id)
        if name in tools:
            raise ConfigurationError(
                f"{capability.id!r} and {tools[name].capability!r} would both be tool {name!r}"
            )
        tools[name] = _describe(name, capability)
    return tuple(tools[name] for name in sorted(tools))


def _describe(name: str, capability: Capability) -> ToolSchema:
    parts = [capability.summary.rstrip(".") + "."]
    if capability.risk_tier.has_side_effect:
        parts.append(
            "This changes something and cannot be undone."
            if capability.irreversible
            else "This changes something."
        )
    if capability.approval is not None:
        parts.append("A person may have to approve it first.")
    if any(out.label for out in capability.outputs):
        parts.append(
            "Never reuse [withheld]. Other protected values may be tokens. "
            "Pass a token on exactly as you got it."
        )
    return ToolSchema(
        name=name,
        capability=capability.id,
        title=capability.summary,
        description=" ".join(parts),
        schema={
            "type": "object",
            "properties": {
                spec.name: _argument(spec, capability) for spec in capability.arguments
            },
            "required": [spec.name for spec in capability.arguments if spec.required],
            "additionalProperties": False,
        },
        side_effect=capability.risk_tier.has_side_effect,
        irreversible=capability.irreversible,
    )


def _argument(spec: ArgumentSpec, capability: Capability) -> dict[str, Any]:
    text = [spec.description.rstrip(".") + "."]
    if spec.text is Text.FOR_A_PERSON:
        text.append("Write for a person.")
    elif spec.text is Text.SEARCH_WORDS:
        text.append("Give search words only.")
    tokens = bool(spec.accepts_labels)
    if tokens:
        # A token does not match the value's own pattern, so a client that checks the
        # schema would stop it. The guard checks the pattern on the real value instead.
        text.append(
            f"May be, or contain, a token such as [{sorted(spec.accepts_labels)[0].upper()}:...] "
            "that another tool gave you. Never make one up."
        )
    match spec.type:
        case ArgumentType.INTEGER:
            schema: dict[str, Any] = {"type": "integer"}
        case ArgumentType.BOOLEAN:
            schema = {"type": "boolean"}
        case ArgumentType.ENUM:
            schema = {"type": "string", "enum": list(spec.choices)}
        case ArgumentType.DECIMAL:
            # A JSON number becomes a binary float in most clients. Money should not.
            schema = {"type": "string"}
            text.append('An exact decimal number, written as text, such as "12.50".')
            if not tokens:
                schema["pattern"] = r"^-?[0-9]+(\.[0-9]+)?$"
        case ArgumentType.STRING_LIST:
            schema = {"type": "array", "items": _text_schema(spec, text, tokens=tokens)}
            if tokens and "enum" in schema["items"]:
                schema["items"] = {"anyOf": [schema["items"], _TOKEN]}
        case _:
            schema = _text_schema(spec, text, tokens=tokens)
    if spec.name == capability.bindings.amount:
        text.append("Use a nonnegative amount.")
        if capability.max_amount is not None:
            text.append(f"Per call maximum={capability.max_amount}.")
    if spec.bounds:
        text.append(f"{spec.bounds}.")
        if spec.type is ArgumentType.INTEGER:
            schema.update(minimum=spec.minimum, maximum=spec.maximum)
    if tokens and (schema["type"] != "string" or "enum" in schema):
        schema = {"anyOf": [schema, _TOKEN]}
    return {**schema, "description": " ".join(text)}


def _text_schema(spec: ArgumentSpec, text: list[str], *, tokens: bool) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string"}
    if spec.choices:
        schema["enum"] = list(spec.choices)
    if tokens:
        return schema
    if spec.length_limit is not None:
        schema["maxLength"] = spec.length_limit
    if spec.pattern is not None:
        if spec.any_script or _PYTHON_ONLY.search(spec.pattern):
            text.append(f"It must match the Python pattern {spec.pattern}")
        else:
            # The guard matches the whole value; JSON Schema matches anywhere in it.
            schema["pattern"] = f"^(?:{spec.pattern})$"
    return schema


def needs_client_key(capability: Capability) -> bool:
    """Reads have no key. The guard chooses a statement's delivery key."""
    return capability.risk_tier.has_side_effect and not capability.compiled


@_timed
def dispatch(
    run: AgentRun, name: str, arguments: Mapping[str, Any], key: str, *, note: str = ""
) -> ToolResult:
    """Run one tool call and return something a model may read.

    The model's call number belongs to this run. MCP can supply a transaction
    key instead. In a workflow leave effects to the step.
    """
    return _dispatch(run, name, arguments, key, note, local=True)


def _dispatch(
    run: AgentRun, name: str, arguments: Mapping[str, Any], key: str, note: str = "",
    *, local: bool = False,
) -> ToolResult:
    capability = _held(run, name)
    if capability is None:
        # A tool that does not exist and one this run lacks get the same words.
        return turn_away(run, "not_held", name, PublicCode.NOT_PERMITTED)
    effect = capability.risk_tier.has_side_effect
    try:
        state = run.platform._store.load_run(run.run_id) if effect else None
        workflow = (state or {}).get("workflow_id")
    except CausewayError:
        return _refused(PublicCode.UNAVAILABLE)
    if effect and workflow:
        reply = turn_away(run, "effect_in_tool", capability.id, PublicCode.INVALID_REQUEST)
        return life.proposal_only(reply)
    try:
        if not isinstance(arguments, Mapping):
            raise TypeError("arguments must be an object")
        digest([arguments, key])
        if local and key:
            local_id = digest(["tool", run.run_id, one_spelling(key)])
            key = run.platform.signer.tag("idempotency", local_id)
    except (TypeError, ValueError, RecursionError):
        # Such as half a character, or nesting without end. No store could keep it.
        return turn_away(run, "unreadable_arguments", capability.id, PublicCode.INVALID_REQUEST)
    needs_key = needs_client_key(capability)
    if needs_key and not key:
        return turn_away(
            run, "missing_idempotency_key", capability.id, PublicCode.INVALID_REQUEST
        )
    # A tool session has independent calls. A workflow must keep its step's wait,
    # including when it uses the adapter or hands a call to a helper.
    call = run
    if run._declared() is None:
        call = replace(run, delegation=run._delegation, pending=None, _done=[])
        call._until, call._deadline = run._until, run._deadline
    return _safely(
        run,
        lambda: call.act(
            capability.id, arguments, key=key if needs_key else None,
            note=note,
        ),
        effect=effect, request=(capability, key, arguments) if needs_key else None,
    )


@_timed
def resume(run: AgentRun, action_id: str) -> ToolResult:
    """Finish an action that was waiting for a person, by the id ``dispatch`` returned.

    Call it from your own code when the approval arrives. Do not offer it to the model.
    """
    try:
        record = run.platform.guard.known(run.run_id, run.principal, action_id)
    except ContractViolation:
        return _refused(PublicCode.NOT_PERMITTED)
    except CausewayError:
        return _refused(PublicCode.UNAVAILABLE)
    if record is None:
        return _refused(PublicCode.NOT_PERMITTED)
    intent = record.intent
    action_id = intent.action_id
    if intent.capability not in run._delegation.body.capabilities:
        return _refused(PublicCode.NOT_PERMITTED)

    def finish() -> ExecutionReceipt:
        run._check_step(intent.capability)
        step = run._step()
        if step.pending and step._pending_id() != action_id:
            raise PolicyDenied("step: another action waits: finish that action first")
        guard = run.platform.guard
        receipt = guard.resume(action_id, run_id=run.run_id, caller=run.delegation)
        if step.pending and step._pending_id() == action_id:
            step.pending = None
        return receipt

    return _safely(run, finish, effect=True, action_id=action_id)


def _held(run: AgentRun, name: str) -> Capability | None:
    """The capability behind a tool name, if this run may use it at all."""
    held = run._delegation.body.capabilities
    found = _named((c for c in run.platform.registry.all() if c.id in held), name)
    return found[0] if len(found) == 1 else None


def _named(capabilities: Iterable[Capability], name: str) -> list[Capability]:
    visible, prohibited = [], []
    for cap in capabilities:
        if cap.risk_tier is RiskTier.R5_PROHIBITED:
            if name in (cap.id, _spelling(cap.id)):
                prohibited.append(cap)
        elif name in (cap.id, _spelling(cap.id)):
            visible.append(cap)
    return visible or prohibited


@_timed
def turn_away(run: AgentRun, reason_code: str, name: str, code: PublicCode) -> ToolResult:
    """Refuse a call that never gets to the guard. It costs budget and leaves a record,
    or trying tools until one works would be free and unseen."""
    try:
        run._charge_tool_call()
        run._reject(reason_code, name, code=code)
    except BudgetExhausted as spent:
        run._reject(spent.reason_code, name, code=PublicCode.LIMIT_REACHED)
        return _refused(PublicCode.LIMIT_REACHED)
    except PolicyDenied as refusal:
        return _refused(refusal.public_code)  # the run has ended
    except CausewayError:
        return _refused(PublicCode.UNAVAILABLE)
    return _refused(code)


def _not_started(
    run: AgentRun, action_id: str | None,
    request: tuple[Capability, str, Mapping[str, Any]] | None,
) -> str | None:
    """Recheck the very same action. A bare id can only name a local action."""
    guard, body = run.platform.guard, run._delegation.body
    try:
        if request is not None and request[1]:
            cap, key, raw = request
            record = guard.known(run.run_id, run.principal, (cap, key, cap.as_written(raw)),
                                 body.subject, body.purpose, resolve=True)
        elif action_id:
            record = guard.known(run.run_id, run.principal, action_id)
        else:
            return None
    except CausewayError:
        return None
    if record is None or (action_id and record.intent.action_id != action_id):
        return None
    answer = record_answer(record, body.audience, caller=(run.run_id, run.principal),
                           keyed=request is not None)
    return record.intent.action_id if answer in ("waiting", "not_started") else None


def _safely(
    run: AgentRun | None, call: Callable[[], ExecutionReceipt], *,
    effect: bool, action_id: str | None = None,
    request: tuple[Capability, str, Mapping[str, Any]] | None = None,
) -> ToolResult:
    try:
        receipt = call()
    except ApprovalRequired as pause:
        return life.paused(pause.action_id)
    except OutcomeUnknown as unknown:
        return _refused(PublicCode.OUTCOME_UNKNOWN, unknown.action_id or None)
    except PolicyDenied as refusal:
        target = refusal.action_id or action_id
        stopped = (_not_started(run, target, request)
                   if run and life.needs_record(refusal) else None)
        return life.guidance(
            refusal, target, stopped=stopped,
            room=bool(run and run.budget.tool_calls < run.budget.budget.max_tool_calls),
            part=bool(run and run._declared() is not None),
            expired=bool(stopped and run and run.platform.clock() >= run._deadline),
        )
    except NotExecuted:
        return life.absent_reply(action_id)
    except BudgetExhausted:
        return _refused(PublicCode.LIMIT_REACHED, action_id)
    except AuthorityError:
        # Raised before the guard took the action on. The guard turns its own into a refusal.
        return _refused(PublicCode.NOT_PERMITTED, action_id)
    except Exception:
        # The store failed, or another process is finishing the same action. The effect may
        # be there, and "nothing happened" would be a lie that leads to a second payment.
        code = PublicCode.OUTCOME_UNKNOWN if effect else PublicCode.UNAVAILABLE
        return _refused(code, action_id)
    return life.completed(receipt, plain(receipt.output))


def plain(value: Any) -> Any:
    """``value`` as JSON can hold it. Decimals become text, so no cent is lost."""
    match value:
        case Enum():
            return plain(value.value)
        case float() if not math.isfinite(value):
            return str(value)  # JSON has no NaN
        case None | bool() | int() | float() | str():
            return value
        case Decimal():
            return str(value)
        case datetime() | date():
            return value.isoformat()
        case Mapping():
            return {str(name): plain(item) for name, item in value.items()}
        case set() | frozenset():
            return sorted((plain(item) for item in value), key=str)
        case list() | tuple():
            return [plain(item) for item in value]
        case _:
            return str(value)
