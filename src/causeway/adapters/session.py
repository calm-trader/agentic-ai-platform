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
from contextlib import AbstractContextManager
from dataclasses import KW_ONLY, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, TypeVar

from ..canonical import canonical_json
from ..contracts.action import ActionIntent
from ..contracts.delegation import Constraints
from ..contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from ..contracts.store import ActionStatus
from ..errors import ConfigurationError, PolicyDenied
from ..policy import strict
from ..required import UNSET
from ..runtime.budgets import RunBudget
from ..sdk.app import NOBODY, Nobody, _require_scope
from .tools import ToolResult, resume

if TYPE_CHECKING:  # pragma: no cover
    from ..authority.signer import Signer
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
        for name in ("resources", "destinations"):
            bound = getattr(self, name)
            if bound is not None and not isinstance(bound, frozenset):
                raise ConfigurationError(
                    f"session: {name} needs a set of ids: write {name}=frozenset({{...}})"
                )

    def run_id(self, signer: Signer) -> str | None:
        """The run this session continues at every start, or ``None`` without an id.

        Idempotency keys belong to the run, so a client that repeats a call after a crash
        gets the first answer. The run also follows from who, for what and about whom: a
        file that reuses an id for somebody else is another run, and reads nothing of this
        one.
        """
        if self.id is None:
            return None
        subject = None if self.subject is NOBODY else self.subject
        who = [self.principal.tenant, self.principal.id, self.purpose, subject]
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
            resources=obj.get("resources", strict.set_of(strict.name), None),
            destinations=obj.get("destinations", strict.set_of(strict.name), None),
            max_tool_calls=obj.get("max_tool_calls", strict.integer(1), RunBudget().max_tool_calls),
            lifetime=timedelta(
                minutes=obj.get("session_minutes", strict.integer(1), DEFAULT_MINUTES)
            ),
        )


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
            id=obj.need("id", strict.text),
            kind=PrincipalKind.HUMAN,
            tenant=obj.need("tenant", strict.text),
            roles=obj.need("roles", names),
            entitlements=obj.get("entitlements", names, frozenset()),
            auth_strength=obj.need("auth_strength", _strength),
            # Left out, anything that needs a fresh sign-in fails, and so does a durable store.
            authenticated_at=obj.get("authenticated_at", _moment, None),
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


def _moment(raw: Any, path: str) -> datetime:
    try:
        moment = datetime.fromisoformat(strict.text(raw, path))
    except ValueError:
        strict.fail(path, "must be a time such as 2026-01-31T09:00:00+00:00")
    if moment.tzinfo is None:
        strict.fail(path, "needs a time zone")
    return moment


class SessionRun:
    """One run that outlives its envelopes, and ends with the session.

    A signed envelope lasts minutes and a server may be up for an hour. So this mints a
    fresh one for the same run when the old one is about to end, and keeps the run's
    budget, or restarting the clock would refill it.
    """

    def __init__(self, platform: Platform, session: Session) -> None:
        self._platform = platform
        self._session = session
        now, signed_in = platform.clock().astimezone(UTC), session.principal.authenticated_at
        if signed_in is not None and signed_in.tzinfo is None:
            raise ConfigurationError("authenticated_at needs a time zone")
        if signed_in is None and platform.store.durable:
            raise ConfigurationError(
                "the store outlives this server, so the session needs the time the person "
                'signed in, or every restart would give it more time. Add "authenticated_at" '
                "to the principal in the session file"
            )
        if signed_in is not None and signed_in.astimezone(UTC) > now + _CLOCK_SKEW:
            raise ConfigurationError("authenticated_at is in the future")
        # In UTC. In local time, an hour on the clock is not an hour when the clocks change.
        self._ends = (signed_in or now).astimezone(UTC) + session.lifetime
        run_id = session.run_id(platform.signer)
        if run_id is None and platform.store.durable:
            raise ConfigurationError(
                "the store outlives this server, so the session needs an id that does too. "
                'Add "id" to the session file, and a new one for each new conversation'
            )
        self._run = self._begin(run_id)
        # Or every restart would hand the client a full budget again.
        self._run.keep_budget()
        self._closed = False

    def close(self) -> None:
        """Finish the shared run, even if its last envelope has lapsed."""
        self._run.end(reason="The session has ended")
        self._closed = True

    def _working(self) -> AbstractContextManager[None]:
        """Include protocol work in the call, never the wait for input."""
        return self._run.budget._working()

    @property
    def _over(self) -> bool:
        return self._platform.clock().astimezone(UTC) >= self._ends

    def _expire(self) -> None:
        """End the run with its session, unless a person still has a question of it open.
        An approval may take longer than a sign-in lasts, and must not be wasted by that."""
        if self._closed or not self._over:
            return
        if not self._platform.guard.actions_of(
            self.run_id, tenant=self._session.principal.tenant, status=ActionStatus.WAITING
        ):
            self.close()

    @property
    def run_id(self) -> str:
        """The id of the run every call belongs to."""
        return self._run.run_id

    def current(self) -> AgentRun:
        """The run with live authority. Refuses once the session is over."""
        self._expire()
        if self._closed or self._over:
            raise PolicyDenied(
                "session: ended: sign in again with a new session id", reason_code="session_over"
            )
        now = self._platform.clock().astimezone(UTC)
        body = self._run.delegation.body
        issued, expires = body.issued_at.astimezone(UTC), body.expires_at.astimezone(UTC)
        if now >= issued + (expires - issued) / 2:
            fresh = self._begin(self._run.run_id)
            fresh.budget = self._run.budget
            self._run = fresh
        return self._run

    def answered(self, capability: str, key: str) -> ActionIntent | None:
        """The action of this very call, if a person was still asked when the session ended.

        Nothing else goes on by then. Without this the yes would be lost, and somebody would
        be asked the same again.
        """
        if self._closed:
            return None
        return self._platform.guard.waiting_under(
            self.run_id, capability, self._session.principal, f"{self.run_id}:{key}"
        )

    def finish(self, action_id: str) -> ToolResult:
        """Resume it. The guard reads votes, rules and facts again, as for every action."""
        try:
            return resume(self._run, action_id)
        finally:
            self._expire()

    def _begin(self, run_id: str | None) -> AgentRun:
        session = self._session
        return self._platform.begin(
            principal=session.principal,
            workload=session.workload,
            purpose=session.purpose,
            capabilities=session.capabilities,
            subject=session.subject,
            constraints=Constraints(
                resources=session.resources, destinations=session.destinations
            ),
            budget=replace(
                self._platform.spec.profile.default_budget, max_tool_calls=session.max_tool_calls
            ),
            run_id=run_id,
        )
