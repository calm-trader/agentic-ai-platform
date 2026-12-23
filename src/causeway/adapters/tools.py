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
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any, Final

from ..canonical import digest
from ..contracts.action import ExecutionReceipt, ResultClass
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
from ..registry.capability import ArgumentSpec, ArgumentType, Capability

if TYPE_CHECKING:  # pragma: no cover
    from ..sdk.run import AgentRun

_NAME: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
"""What every vendor accepts. A capability id has dots, so it is not a tool name."""

_PYTHON_ONLY: Final = re.compile(r"\(\?(?![:=!])|\\[AZ]|[*+?}]\+")
"""Pattern syntax that JSON Schema's dialect lacks or reads differently."""

_TOKEN: Final = {"type": "string", "pattern": r"^\[[A-Za-z0-9_.\-]+:[a-p]{10,64}\]$"}
"""A token on its own, for an argument that is otherwise not a text."""

ToolResult = dict[str, Any]
"""What a model gets back. ``status`` is ``done``, ``needs_approval`` or ``refused``."""

NEXT: Final[Mapping[PublicCode, str]] = {
    PublicCode.NOT_PERMITTED: (
        "Do not try this again, and do not look for another way to do it. "
        "Tell the person that you cannot do this."
    ),
    PublicCode.NEEDS_APPROVAL: (
        "Nothing has happened yet. A person has to approve this first. "
        "Do not call the tool again. Say that it is waiting for approval."
    ),
    PublicCode.INVALID_REQUEST: (
        "Compare your arguments with the tool's schema and correct them. "
        "If they already match, stop and tell the person."
    ),
    PublicCode.LIMIT_REACHED: "A limit is used up. Stop, and tell the person.",
    PublicCode.UNAVAILABLE: (
        "Nothing has happened. A system could not be reached. "
        "You may make the same call once more later."
    ),
    PublicCode.DUPLICATE: "This was already done before. It was not done a second time.",
    PublicCode.OUTCOME_UNKNOWN: (
        "This may or may not have happened. Do not call the tool again. "
        "Tell the person that somebody has to check it."
    ),
}
"""What the model may do next, for each public code. Fixed text, so no detail leaks."""

_DID_NOT_RUN: Final = (
    "Nothing has happened: the system that was asked did not do it. "
    "Check that you named the right record. If you did, tell the person."
)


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


def tool_name(capability_id: str) -> str:
    """The name a model uses for a capability: ``chart.read`` becomes ``chart_read``."""
    name = capability_id.replace(".", "_")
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
            "Protected values come back as tokens in square brackets. "
            "Pass a token on exactly as you got it."
        )
    return ToolSchema(
        name=name,
        capability=capability.id,
        title=capability.summary,
        description=" ".join(parts),
        schema={
            "type": "object",
            "properties": {spec.name: _argument(spec) for spec in capability.arguments},
            "required": [spec.name for spec in capability.arguments if spec.required],
            "additionalProperties": False,
        },
        side_effect=capability.risk_tier.has_side_effect,
        irreversible=capability.irreversible,
    )


def _argument(spec: ArgumentSpec) -> dict[str, Any]:
    text = [spec.description.rstrip(".") + "."]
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
    if tokens and (schema["type"] != "string" or "enum" in schema):
        schema = {"anyOf": [schema, _TOKEN]}
    return {**schema, "description": " ".join(text)}


def _text_schema(spec: ArgumentSpec, text: list[str], *, tokens: bool) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string"}
    if spec.choices:
        schema["enum"] = list(spec.choices)
    if tokens:
        return schema
    if spec.max_length is not None:
        schema["maxLength"] = spec.max_length
    if spec.pattern is not None:
        if spec.any_script or _PYTHON_ONLY.search(spec.pattern):
            text.append(f"It must match the Python pattern {spec.pattern}")
        else:
            # The guard matches the whole value; JSON Schema matches anywhere in it.
            schema["pattern"] = f"^(?:{spec.pattern})$"
    return schema


def dispatch(
    run: AgentRun, name: str, arguments: Mapping[str, Any], key: str, *, note: str = ""
) -> ToolResult:
    """Run one tool call and return something a model may read.

    ``key`` is the id the model API gave this tool call. It becomes the idempotency key,
    joined to the run because some APIs count calls from one again in every
    conversation. Send the same call twice, in the same run and on the same store, and
    it happens once, also after a crash.

    The result never holds the exact reason for a refusal. An operator reads that with
    ``Platform.why(result["action_id"], reader=..., reason=...)``. When an approval has
    come in, finish the action with ``resume``.
    """
    capability = _held(run, name)
    if capability is None:
        # A tool that does not exist and one this run lacks get the same words.
        return turn_away(run, "not_held", name, PublicCode.NOT_PERMITTED)
    try:
        if not isinstance(arguments, Mapping):
            raise TypeError("arguments must be an object")
        digest([arguments, key])
    except (TypeError, ValueError, RecursionError):
        # Such as half a character, or nesting without end. No store could keep it.
        return turn_away(run, "unreadable_arguments", capability.id, PublicCode.INVALID_REQUEST)
    effect = capability.risk_tier.has_side_effect
    if effect and not key:
        return turn_away(
            run, "missing_idempotency_key", capability.id, PublicCode.INVALID_REQUEST
        )
    waiting, run.pending = run.pending, None
    try:
        # ``pending`` makes a workflow step repeat itself exactly. A model that waits for
        # one approval may do other things in the meantime, so it does not apply here.
        return _safely(
            lambda: run.act(
                capability.id,
                arguments,
                key=f"{run.run_id}:{key}" if effect else None,
                note=note,
            ),
            effect=effect,
        )
    finally:
        run.pending = waiting


def resume(run: AgentRun, action_id: str) -> ToolResult:
    """Finish an action that was waiting for a person, by the id ``dispatch`` returned.

    Call it from your own code when the approval arrives. Do not offer it to the model.
    """
    try:
        ours = run.platform.store.action(action_id).intent.run_id == run.run_id
    except ContractViolation:
        ours = False
    except CausewayError:
        return _refused(PublicCode.UNAVAILABLE)
    if not ours:
        return _refused(PublicCode.NOT_PERMITTED)
    return _safely(
        lambda: run.platform.guard.resume(action_id, run_id=run.run_id),
        effect=True,
        action_id=action_id,
    )


def _held(run: AgentRun, name: str) -> Capability | None:
    """The capability behind a tool name, if this run may use it at all."""
    held = run.delegation.body.capabilities
    found = [
        capability
        for capability in run.platform.registry.all()
        if capability.id in held and name in (capability.id, capability.id.replace(".", "_"))
    ]
    return found[0] if len(found) == 1 else None


def turn_away(run: AgentRun, reason_code: str, name: str, code: PublicCode) -> ToolResult:
    """Refuse a call that never gets to the guard. It costs budget and leaves a record,
    or trying tools until one works would be free and unseen."""
    try:
        run.budget.charge_tool_call()
        run.reject(reason_code, name, code=code)
    except BudgetExhausted as spent:
        run.reject(spent.reason_code, name, code=PublicCode.LIMIT_REACHED)
        return _refused(PublicCode.LIMIT_REACHED)
    except PolicyDenied as refusal:
        return _refused(refusal.public_code)  # the run has ended
    except CausewayError:
        return _refused(PublicCode.UNAVAILABLE)
    return _refused(code)


def _safely(
    call: Callable[[], ExecutionReceipt], *, effect: bool, action_id: str | None = None
) -> ToolResult:
    try:
        receipt = call()
    except ApprovalRequired as pause:
        return {
            "status": "needs_approval",
            "code": PublicCode.NEEDS_APPROVAL.value,
            "action_id": pause.action_id,
            "next": NEXT[PublicCode.NEEDS_APPROVAL],
        }
    except OutcomeUnknown as unknown:
        return _refused(PublicCode.OUTCOME_UNKNOWN, unknown.action_id)
    except PolicyDenied as refusal:
        # Its text and ``reason_code`` are left behind on purpose, also when a rule
        # discloses them: that choice was made for the caller, who is not the model.
        return _refused(refusal.public_code, refusal.action_id or action_id)
    except NotExecuted:
        return {**_refused(PublicCode.UNAVAILABLE, action_id), "next": _DID_NOT_RUN}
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
    result: ToolResult = {
        "status": "done",
        "action_id": receipt.action_id,
        "output": plain(receipt.output),
    }
    if receipt.result_class is ResultClass.DUPLICATE:
        result |= {
            "code": PublicCode.DUPLICATE.value,
            "next": NEXT[PublicCode.DUPLICATE],
        }
    return result


def _refused(code: PublicCode, action_id: str | None = None) -> ToolResult:
    result: ToolResult = {"status": "refused", "code": code.value, "next": NEXT[code]}
    if action_id is not None:
        result["action_id"] = action_id
    return result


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
