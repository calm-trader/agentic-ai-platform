"""Who an MCP server acts for, read once from its start-up file.

The file is the only place a person, tenant, role, purpose or subject comes from. A tool
call that names one is a call with an unknown argument. Whoever starts the server has to
have signed that person in; this module cannot check that they did.

``workload.attested`` is false unless the file says otherwise. Whoever sets it vouches that
the agent runs from the reviewed image. Nothing here checks it, and rules that demand an
attested workload will believe it.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import KW_ONLY, dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, TypeVar

from .. import strict
from ..canonical import canonical_json, utc
from ..contracts.delegation import Constraints
from ..contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from ..errors import (
    ConfigurationError,
    KeyConflict,
    PolicyDenied,
    PublicCode,
    StoreUnavailable,
)
from ..ids import new_run_id
from ..life import action as life
from ..life import run as runs
from ..life.signin import sign_in_time
from ..required import UNSET
from ..runtime.budgets import RunBudget, observe_session
from ..sdk.app import NOBODY, Nobody, _require_scope
from .tools import ToolResult, _refused, _safely

if TYPE_CHECKING:  # pragma: no cover
    from ..authority.signer import Signer
    from ..registry.capability import Capability
    from ..sdk.platform import Platform
    from ..sdk.run import AgentRun

DEFAULT_MINUTES: Final = 60
"""How long after the sign-in a server may act for a person."""

_CLOCK_SKEW: Final = timedelta(minutes=1)


@dataclass(frozen=True, slots=True)
class Session:
    """One person, one purpose, and what this server may do for them."""

    principal: Principal
    workload: WorkloadIdentity
    purpose: str
    _: KW_ONLY
    capabilities: frozenset[str]
    subject: str | Nobody
    if not TYPE_CHECKING:
        capabilities = subject = UNSET
    max_tool_calls: int = RunBudget().max_tool_calls
    lifetime: timedelta = timedelta(minutes=DEFAULT_MINUTES)
    """Counted from ``principal.authenticated_at``, so starting the server again gives no more
    time. Without a sign-in time it counts from the start, which only a store in memory
    accepts."""
    id: str | None = None
    """Names this conversation, and stays the same when the server restarts. A server on a
    durable store refuses to start without it. The same call in the same session happens
    once, so give a new conversation a new id."""

    resources: frozenset[str] | None = None
    destinations: frozenset[str] | None = None

    def __post_init__(self) -> None:
        _require_scope("session", self.capabilities, self.subject)
        if self.id is not None:
            strict.text(self.id, "session.id")
        strict.name(self.purpose, "session.purpose")
        strict.integer(1)(self.max_tool_calls, "session.max_tool_calls")
        strict.duration(self.lifetime, "session.lifetime")
        for name in ("capabilities", "resources", "destinations"):
            bound = getattr(self, name)
            if bound is not None:
                ids = strict.members(bound, f"session.{name}", strict.text, kind=frozenset,
                                     empty=name != "capabilities")
                object.__setattr__(self, name, ids)

    @property
    def _bounds(self) -> Constraints:
        return Constraints(resources=self.resources, destinations=self.destinations)

    def run_id(self, signer: Signer, *, audience: str) -> str | None:
        """The conversation, including its budget and local call numbers."""
        if self.id is None:
            return None
        subject = None if self.subject is NOBODY else self.subject
        who = [audience, self.principal.tenant, self.principal.id, self.purpose, subject]
        return f"run_{signer.tag('idempotency', canonical_json(['session', self.id, *who]))}"


def load_session(path: str | Path) -> Session:
    """Read a session file strictly. An unknown key is refused, not ignored."""
    file = Path(path)
    try:
        with file.open("rb") as handle:
            # The open file is checked, so it cannot be swapped between the look and the read.
            refuse_if_others_can_change(file, os.fstat(handle.fileno()))
            text = handle.read().decode("utf-8")
    except OSError as exc:
        raise ConfigurationError(f"{file} cannot be read: {exc.strerror}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigurationError(f"{file} is not UTF-8 text") from exc
    with strict.StrictObject(strict.parse_json(text, str(file)), file.name) as obj:
        return Session(
            id=obj.get("id", strict.text, None),
            principal=obj.need("principal", _principal),
            workload=obj.need("workload", _workload),
            purpose=obj.need("purpose", strict.name),
            capabilities=_scope_word(
                obj, "capabilities", strict.set_of(strict.name), '"capabilities": ["order.read"]'
            ),
            subject=_scope_word(
                obj, "subject",
                lambda value, at: NOBODY if value is None else strict.text(value, at),
                '"subject": "CUS-1001", or "subject": null for nobody',
            ),
            resources=obj.get("resources", _bound, None),
            destinations=obj.get("destinations", _bound, None),
            max_tool_calls=obj.get("max_tool_calls", strict.integer(1), RunBudget().max_tool_calls),
            lifetime=strict.read(
                lambda value, _: timedelta(minutes=value),
                obj.get("session_minutes", strict.integer(1), DEFAULT_MINUTES),
                "session.session_minutes",
            ),
        )


def _bound(raw: object, path: str) -> frozenset[str]:
    ids = strict.set_of(strict.text, allow_empty=True)(raw, path)
    if not ids:
        strict.fail(path, "empty list: list permitted IDs or remove the capability if none "
                    "are permitted. Omit this key only to add no restriction")
    return ids


T = TypeVar("T")


def _scope_word(obj: strict.StrictObject, key: str, read: strict.Parser[T], hint: str) -> T:
    """Give a JSON example for a missing word as well as a malformed one."""
    try:
        return obj.need(key, read)
    except ConfigurationError as exc:
        raise ConfigurationError(f"{exc}: write {hint}") from None


def refuse_if_others_can_change(file: Path, status: os.stat_result) -> None:
    """Refuse a file that anyone but its owner, the server's user or root, could change.

    Also when they could put another one in its place, which takes only a folder they can
    write. The folders above that one are not checked.
    """
    if os.name != "posix":
        return
    trusted, others = {0, os.geteuid()}, stat.S_IWGRP | stat.S_IWOTH
    if status.st_uid not in trusted:
        raise ConfigurationError(f"{file} belongs to another user, who can change it")
    if status.st_mode & others:
        raise ConfigurationError(f"{file} can be changed by others: chmod go-w {file}")
    for folder in {file.absolute().parent, file.resolve().parent}:
        found = folder.stat()
        if found.st_uid not in trusted:
            raise ConfigurationError(f"the folder {folder} belongs to another user")
        # With the sticky bit, as on /tmp, only the owner of a file can replace it.
        if found.st_mode & others and not found.st_mode & stat.S_ISVTX:
            raise ConfigurationError(
                f"others can replace {file}, because they can write in its folder: "
                f"chmod go-w {folder}"
            )


def _principal(raw: Any, path: str) -> Principal:
    names = strict.set_of(strict.name, allow_empty=True)
    with strict.StrictObject(raw, path) as obj:
        return Principal(
            id=obj.need("id", strict.identifier),
            kind=PrincipalKind.HUMAN,
            tenant=obj.need("tenant", strict.identifier),
            roles=obj.need("roles", names),
            entitlements=obj.get("entitlements", names, frozenset()),
            auth_strength=obj.need("auth_strength", _strength),
            # Left out, anything that needs a fresh sign-in fails, and so does a durable store.
            authenticated_at=obj.get("authenticated_at", strict.moment, None),
        )


def _workload(raw: Any, path: str) -> WorkloadIdentity:
    with strict.StrictObject(raw, path) as obj:
        return WorkloadIdentity(
            service=obj.need("service", strict.text),
            version=obj.need("version", strict.text),
            environment=obj.need("environment", strict.text),
            image_digest=obj.get("image_digest", strict.text, None),
            attested=obj.get("attested", strict.boolean, False),
        )


def _strength(raw: Any, path: str) -> AuthStrength:
    word = strict.name(raw, path)
    try:
        return AuthStrength[word.upper()]
    except KeyError:
        known = ", ".join(level.name.lower() for level in AuthStrength)
        strict.fail(path, f"must be one of {known}")


class SessionRun:
    """One run that outlives its envelopes, and ends with the session.

    A signed envelope lasts minutes and a server may be up for an hour. So this mints a
    fresh one for the same run when the old one is about to end, and keeps the run's
    budget, or restarting the clock would refill it.
    """

    def __init__(self, platform: Platform, session: Session) -> None:
        self._platform = platform
        self._session = session
        now, signed_in = utc(platform.clock()), session.principal.authenticated_at
        if signed_in is not None and signed_in.tzinfo is None:
            raise ConfigurationError("authenticated_at needs a time zone")
        if signed_in is None and platform.store.durable:
            raise ConfigurationError(
                "the store outlives this server, so the session needs the time the person "
                'signed in, or every restart would give it more time. Add "authenticated_at" '
                "to the principal in the session file"
            )
        if signed_in is not None and utc(signed_in) - now > _CLOCK_SKEW:
            raise ConfigurationError("authenticated_at is in the future")
        # In UTC. In local time, an hour on the clock is not an hour when the clocks change.
        self._ends = strict.read(
            lambda value, _: utc(value) + session.lifetime, signed_in or now, "session.lifetime"
        )
        run_id = session.run_id(platform.signer, audience=platform.audience)
        if run_id is None and platform.store.durable:
            raise ConfigurationError(
                "the store outlives this server, so the session needs an id that does too. "
                'Add "id" to the session file, and a new one for each new conversation'
            )
        self._id = run_id or new_run_id()
        self._signed_in = sign_in_time(signed_in)
        self._closed = False
        self._run: AgentRun | None = None
        if now >= self._ends:
            platform._people.check(session.principal)
        else:
            try:
                self._run = self._begin(self._id)
                self._run.keep_budget()
            except PolicyDenied as exc:
                if exc.reason_code != "session_over":
                    raise
        self._expire(opening=True)

    def close(self) -> None:
        """Finish the shared run, even if its last envelope has lapsed."""
        self._platform._stop(self.run_id, self._session.principal, "The session has ended",
                             session=self._session)
        self._closed = True

    def _working(self) -> AbstractContextManager[None]:
        """Include protocol work in the call, never the wait for input."""
        return self._run.budget._working(charged=True) if self._run else nullcontext()

    def _expire(self, *, opening: bool = False) -> None:
        """Register a live sign-in or observe its end. Older pipes can only ask for status."""
        if self._closed:
            return
        store = self._platform._store
        if opening and self._run is None:
            observe_session(store, self.run_id, self._signed_in, self._platform.clock(),
                            opening=True, until=self._ends)
        raw = store.load_run(self.run_id)
        if not raw or runs.next_work(raw) == "closed":
            self._closed = True
            return
        if observe_session(store, self.run_id, self._signed_in, self._platform.clock()):
            return
        self._run = None
        if not opening:
            self._platform._stop(self.run_id, self._session.principal, "The session has ended",
                                 session=self._session, expiry=self._signed_in)

    @property
    def run_id(self) -> str:
        """The id of the run every call belongs to."""
        return self._id

    def current(self) -> AgentRun:
        """The run with live authority. Refuses once the session is over."""
        self._expire()
        if self._closed or self._run is None:
            raise PolicyDenied(
                "session: ended: check the original request", reason_code="session_over"
            )
        self._run._delegation = self._run._renew()
        return self._run

    def finish(
        self, capability: Capability, key: str | None, written: Mapping[str, Any]
    ) -> ToolResult | None:
        """Report a recorded outcome after expiry. Never start work here."""
        guard, session = self._platform.guard, self._session
        try:
            original = guard.known(
                self.run_id, session.principal, (capability, key, written),
                None if isinstance(session.subject, Nobody) else session.subject, session.purpose,
            )
        except KeyConflict:
            return life.conflict()
        except (PolicyDenied, StoreUnavailable):
            return _refused(PublicCode.OUTCOME_UNKNOWN)
        if original is None or capability.id not in session.capabilities:
            if self._closed and self._run:
                self._run._reject("run_ended", capability.id, code=PublicCode.NOT_PERMITTED)
            return None
        action_id = original.intent.action_id
        return _safely(self._run, lambda: guard._status_only(original),
                       effect=capability.risk_tier.has_side_effect, action_id=action_id)

    def _begin(self, run_id: str | None) -> AgentRun:
        session = self._session
        return self._platform.begin(
            principal=session.principal,
            workload=session.workload,
            purpose=session.purpose,
            capabilities=session.capabilities,
            subject=session.subject,
            constraints=session._bounds,
            budget=replace(self._platform.spec.profile.default_budget,
                           max_tool_calls=session.max_tool_calls),
            until=self._ends,
            run_id=run_id,
        )
