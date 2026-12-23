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
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from ..canonical import canonical_json
from ..contracts.identity import AuthStrength, Principal, PrincipalKind, WorkloadIdentity
from ..errors import ConfigurationError, PolicyDenied
from ..policy import strict
from ..runtime.budgets import RunBudget

if TYPE_CHECKING:  # pragma: no cover
    from ..authority.signer import Signer
    from ..sdk.platform import Platform
    from ..sdk.run import AgentRun

DEFAULT_MINUTES: Final = 60
"""How long one server may act for a person before they have to start it again."""


@dataclass(frozen=True, slots=True)
class Session:
    """One person, one purpose, and what this server may do for them."""

    principal: Principal
    workload: WorkloadIdentity
    purpose: str
    subject: str | None = None
    capabilities: frozenset[str] | None = None
    max_tool_calls: int = RunBudget().max_tool_calls
    lifetime: timedelta = timedelta(minutes=DEFAULT_MINUTES)
    id: str | None = None
    """Names this conversation, and stays the same when the server restarts. A server on a
    durable store refuses to start without it. The same call in the same session happens
    once, so give a new conversation a new id."""

    def run_id(self, signer: Signer) -> str | None:
        """The run this session continues at every start, or ``None`` without an id.

        Idempotency keys belong to the run, so a client that repeats a call after a crash
        gets the first answer. The run also follows from who, for what and about whom: a
        file that reuses an id for somebody else is another run, and reads nothing of this
        one.
        """
        if self.id is None:
            return None
        who = [self.principal.tenant, self.principal.id, self.purpose, self.subject]
        return f"run_{signer.tag('idempotency', canonical_json(['session', self.id, *who]))}"


def load_session(path: str | Path) -> Session:
    """Read a session file strictly. An unknown key is refused, not ignored."""
    file = Path(path)
    try:
        mode = file.stat().st_mode
    except OSError as exc:
        raise ConfigurationError(f"{file} cannot be read: {exc.strerror}") from exc
    if os.name == "posix" and stat.S_IMODE(mode) & stat.S_IWOTH:
        raise ConfigurationError(f"{file} can be changed by anyone on this machine: chmod o-w")
    with strict.StrictObject(strict.read_json(file), file.name) as obj:
        return Session(
            id=obj.get("id", strict.text, None),
            principal=obj.need("principal", _principal),
            workload=obj.need("workload", _workload),
            purpose=obj.need("purpose", strict.name),
            subject=obj.get("subject", strict.text, None),
            capabilities=obj.get("capabilities", strict.set_of(strict.name), None),
            max_tool_calls=obj.get("max_tool_calls", strict.integer(1), RunBudget().max_tool_calls),
            lifetime=timedelta(
                minutes=obj.get("session_minutes", strict.integer(1), DEFAULT_MINUTES)
            ),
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
            # Left out, there is no sign-in time, and anything needing a fresh one fails.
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
        self._ends = platform.clock() + session.lifetime
        run_id = session.run_id(platform.signer)
        if run_id is None and platform.store.durable:
            raise ConfigurationError(
                "the store outlives this server, so the session needs an id that does too. "
                'Add "id" to the session file, and a new one for each new conversation'
            )
        self._run = self._begin(run_id)
        # Or every restart would hand the client a full budget again.
        self._run.keep_budget()

    @property
    def run_id(self) -> str:
        """The id of the run every call belongs to."""
        return self._run.run_id

    def current(self) -> AgentRun:
        """The run with live authority. Refuses once the session is over."""
        now = self._platform.clock()
        if now >= self._ends:
            raise PolicyDenied("the session is over", reason_code="session_over")
        body = self._run.delegation.body
        if now >= body.issued_at + (body.expires_at - body.issued_at) / 2:
            fresh = self._begin(self._run.run_id)
            fresh.budget = self._run.budget
            self._run = fresh
        return self._run

    def _begin(self, run_id: str | None) -> AgentRun:
        session = self._session
        return self._platform.begin(
            principal=session.principal,
            workload=session.workload,
            purpose=session.purpose,
            capabilities=session.capabilities,
            subject=session.subject,
            budget=replace(RunBudget(), max_tool_calls=session.max_tool_calls),
            run_id=run_id,
        )
