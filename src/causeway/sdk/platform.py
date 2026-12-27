"""``Platform``: an ``AppSpec`` brought to life.

``Platform.build`` is where a deployment either meets its profile or does not start.
Everything it can check, it checks here: rules that name facts nobody can answer,
labels the profile does not know, a laptop signing key in production. A problem found
at start-up is a failed deploy. The same problem found later is an incident.
"""

from __future__ import annotations

import re
import warnings
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Self

from ..authority.issuer import DelegationIssuer
from ..authority.signer import HmacSigner, Signer
from ..authority.verifier import DelegationVerifier
from ..canonical import CanonicalEncodingError, canonical_json, digest, to_rfc3339
from ..contracts.action import ExecutionReceipt
from ..contracts.delegation import BreakGlass, Constraints
from ..contracts.evidence import EventDomain
from ..contracts.identity import (
    DataClass,
    Principal,
    SignInVerifier,
    UnknownTenant,
    UnprovenPerson,
    WorkloadIdentity,
    check_id,
    check_principal,
    check_reader,
)
from ..contracts.judgment import SystemOne
from ..contracts.policy import PublicCode
from ..contracts.risk import RiskTier
from ..contracts.store import OPEN_OUTCOMES, ActionRecord, ActionStatus, EventDraft, Store
from ..errors import ConfigurationError, ContractViolation, ProfileViolation
from ..evidence import events
from ..evidence.view import view
from ..gateway.credentials import CredentialBroker, LocalCredentialBroker
from ..gateway.facts import FactDirectory
from ..gateway.model_gateway import ModelGateway
from ..gateway.transaction_guard import SWEEP_EVERY, TransactionGuard
from ..human.decisions import FALLBACK_REQUIREMENT, HumanDecisionService, overdue_reviews
from ..ids import new_run_id
from ..judgment import _offline_validation, default_judge, is_offline
from ..knowledge.memory import MemoryPlane
from ..knowledge.retrieval import RetrievalGateway
from ..policy import grounds
from ..policy.engine import PolicyEngine
from ..policy.pack import PolicyPack, RuleEffect, _enough_reason, compose
from ..policy.reads import reads_asked_for_a_key
from ..policy.reviews import reviews_for_nobody
from ..protect.egress import class_fits
from ..registry import code
from ..registry.capability import CapabilityRegistry
from ..registry.code import CodeDigest
from ..registry.models import ModelCard, ModelCatalog, ModelStatus
from ..required import UNSET
from ..runtime.budgets import BudgetLedger, RunBudget
from ..runtime.workflow import ENDED, RunStatus
from ..stores import MemoryStore
from ..stores._rules import Release, next_release, scope_in_the_open
from ..stores._sql import utc_now
from .app import MANY, NOBODY, AppSpec, Nobody, _require_scope
from .release import REMAKE, ReleaseProof, check_release
from .speech import StatementResolver, Statements

if TYPE_CHECKING:  # pragma: no cover
    from .run import AgentRun


def audience_for(app: str, environment: str) -> str:
    """Who an envelope is for: the guard of one app in one environment.

    Apps can share a signing key. With one name for all of them, what a person was given in
    one app would be good in the next, and a sandbox would mint for production.
    """
    return f"tool-gateway:{environment}:{app}"


SANDBOX: Final = "sandbox"
PRODUCTION: Final = "production"

OFFLINE_JUDGE_ID: Final = "offline-judge"
"""The rule-based stand-in for a judgment model. It is not a model and sends nothing
anywhere, which is why it may see any label. It is also not good enough for real use."""


OFFLINE_CALL_TOKENS: Final = 10_000
"""It uses none. This lets the token budget work in a sandbox as it does with a real judge."""

MAX_SOURCES: Final = 20
"""How many of the last pages and records a reviewer is shown."""
_RUN_ID: Final = re.compile(r"run_(?:[0-9A-HJKMNP-TV-Z]{26}|[0-9a-f]{64})")
"""``ids.new_run_id`` or a keyed tag. Neither can be read, and neither can hold a name."""

_NO_VERSION: Final = frozenset({"unknown", "none", "unset", "todo", "tbd", "latest", "dev"})


def _unknown(version: str) -> bool:
    """Whether this says nothing about what is running. "latest" is another thing tomorrow."""
    return version.strip().lower() in _NO_VERSION


class _People:
    """A proof lasts for this platform. A restart needs another sign-in."""

    def __init__(self, verifier: SignInVerifier | None, production: bool) -> None:
        self._verifier = verifier
        self._required = production and verifier is not None
        # Platform.signer is available to the app, so it cannot vouch for a sign-in.
        self._seal = HmacSigner()

    def sign_in(self, token: str, now: datetime) -> Principal:
        if self._verifier is None:
            raise ConfigurationError(
                "sign_in: no verifier was configured: build with sign_in=YourVerifier()"
            )
        person = self._verifier.verify(token, now=now)
        check_reader(person)
        unsigned = replace(person, proof="")
        proof, _ = self._seal.sign("sign_in", unsigned)
        return replace(unsigned, proof=proof)

    def check(self, person: Principal) -> None:
        if not self._required:
            return
        if isinstance(person.proof, str) and person.proof:
            try:
                if self._seal.verify(
                    "sign_in", replace(person, proof=""), person.proof, self._seal.active_key_id
                ):
                    return
            except CanonicalEncodingError:
                # A changed field may not even have a spelling that could be signed.
                pass
        raise UnprovenPerson(
            "person: no valid proof of sign-in: use platform.sign_in(token)"
        )


@dataclass(slots=True)
class Platform:
    """Every service one application needs, wired once."""

    spec: AppSpec
    environment: str
    _store: Store
    signer: Signer
    registry: CapabilityRegistry
    policy: PolicyEngine
    facts: FactDirectory
    issuer: DelegationIssuer
    verifier: DelegationVerifier
    models: ModelGateway
    catalog: ModelCatalog
    approvals: HumanDecisionService
    guard: TransactionGuard
    retrieval: RetrievalGateway
    memory: MemoryPlane
    clock: Callable[[], datetime]
    _people: _People
    _code: CodeDigest

    def sign_in(self, token: str) -> Principal:
        """Ask the site's verifier who signed in."""
        return self._people.sign_in(token, self.clock())

    @property
    def code_digest(self) -> CodeDigest:
        """The build that this platform started with."""
        return self._code

    @property
    def store(self) -> Store:
        """The store, as an application may use it: to read, to hold, to dispose of and to
        switch off. It has no method that writes an event or moves an action."""
        return view(self._store)

    @property
    def audience(self) -> str:
        """The audience of every envelope of this platform. See ``audience_for``."""
        return audience_for(self.spec.name, self.environment)

    @staticmethod
    def build(
        spec: AppSpec,
        *,
        environment: str = SANDBOX,
        store: Store | None = None,
        signer: Signer | None = None,
        judge: SystemOne | None = None,
        judge_model_id: str = OFFLINE_JUDGE_ID,
        catalog: ModelCatalog | None = None,
        credentials: CredentialBroker | None = None,
        clock: Callable[[], datetime] = utc_now,
        delegation_lifetime: timedelta = timedelta(minutes=10),
        sign_in: SignInVerifier | None = None,
        release: ReleaseProof | str | Path | None = None,
        shares_store_with: frozenset[str] = frozenset(),
    ) -> Platform:
        """Wire the platform, or refuse with every reason at once.

        The defaults run on a laptop with no network and no keys. In ``production``
        those defaults are exactly what gets refused.
        """
        with ExitStack() as cleanup:
            active = store if store is not None else cleanup.enter_context(MemoryStore(clock=clock))
            platform = Platform._build(
                spec, environment=environment, store=active, own_store=store is None,
                signer=signer, judge=judge, judge_model_id=judge_model_id, catalog=catalog,
                credentials=credentials, clock=clock, delegation_lifetime=delegation_lifetime,
                sign_in=sign_in, release=release, shares_store_with=shares_store_with,
            )
            cleanup.pop_all()
            return platform

    @staticmethod
    def recover(
        spec: AppSpec, action_id: str, *, store: Store, signer: Signer,
        environment: str = SANDBOX, judge: SystemOne | None = None,
        judge_model_id: str = OFFLINE_JUDGE_ID, catalog: ModelCatalog | None = None,
        credentials: CredentialBroker | None = None, clock: Callable[[], datetime] = utc_now,
        sign_in: SignInVerifier | None = None, release: ReleaseProof | str | Path | None = None,
    ) -> ExecutionReceipt:
        """Ask the original build about one action. The caller owns the open store."""
        platform = Platform._build(
            spec, store=store, signer=signer, environment=environment, judge=judge,
            judge_model_id=judge_model_id, catalog=catalog, credentials=credentials,
            clock=clock, sign_in=sign_in, release=release, recovery=True,
        )
        record = store.action(action_id)
        if record.redacted:
            raise ConfigurationError("recovery: record disposed of: check the original system")
        if (record.intent.build != platform.code_digest.all
                or record.delegation.body.audience != platform.audience
                or not any(
                    event.event_type == events.PLATFORM_STARTED
                    and event.payload.get("app") == spec.name
                    and event.payload.get("tag_key_check") == platform._tag_key_check()
                    for event in store.events(run_id=events.PLATFORM)
                )):
            raise ConfigurationError(
                "recovery: wrong build or store: use the original build, environment and tag key"
            )
        return platform.guard.reconcile(action_id)

    def _tag_key_check(self) -> str:
        return events.tag_key_check(self.signer.tag)

    @staticmethod
    def _build(
        spec: AppSpec,
        *,
        store: Store,
        own_store: bool = False,
        recovery: bool = False,
        bench: Callable[[AppSpec, CapabilityRegistry], CodeDigest] | None = None,
        environment: str = SANDBOX,
        signer: Signer | None = None,
        judge: SystemOne | None = None,
        judge_model_id: str = OFFLINE_JUDGE_ID,
        catalog: ModelCatalog | None = None,
        credentials: CredentialBroker | None = None,
        clock: Callable[[], datetime] = utc_now,
        delegation_lifetime: timedelta = timedelta(minutes=10),
        sign_in: SignInVerifier | None = None,
        release: ReleaseProof | str | Path | None = None,
        shares_store_with: frozenset[str] = frozenset(),
    ) -> Platform:
        if environment not in (SANDBOX, PRODUCTION):
            raise ConfigurationError(f"environment must be {SANDBOX!r} or {PRODUCTION!r}")
        profile = spec.profile
        purposes = profile.purposes.extended(spec.purposes)
        active_signer = signer if signer is not None else HmacSigner()
        memory = MemoryPlane(store=store, labels=profile.labels, signer=active_signer)
        registry = CapabilityRegistry(spec.capabilities)
        statements = _compile(spec, registry, store, memory)
        tenants = None if spec.tenants is MANY else spec.tenants
        registry.freeze()
        if not isinstance(spec.retired, (tuple, frozenset)) or not all(
            isinstance(name, str) and name.strip() for name in spec.retired
        ):
            raise ConfigurationError("app: invalid retired ids: use retired=('old.id',)")
        for name in spec.retired:
            if registry.has(registry.family(name)[0]):
                raise ConfigurationError(f"{name}: still in use: remove it from retired")
        pack = compose(profile.guardrails, *spec.domain_packs)
        pack.validate_against(registry)
        directory = FactDirectory(spec.fact_providers)
        models = catalog if catalog is not None else offline_catalog(spec)
        models.require_agreements(profile.requirements.agreements_by_label)
        models.check(profile.labels)
        models.freeze()
        active_judge = judge if judge is not None else default_judge()

        _, missing = grounds.reachable_facts(
            registry.all(), pack.parts, profile.labels, purposes, directory.names(),
            cited={f"say.{s.id}": registry.get(s.about) for s in spec.statements if s.about},
        )
        problems = [*missing.values(), *_spec_problems(spec, registry, directory)]
        problems.extend(grounds.blocked_statements(registry.all(), pack, purposes))
        general = directory.general_facts(profile.general_facts)
        covers_amount = directory.covers_amount()
        declared = registry.all()
        build = (
            bench(spec, registry) if bench is not None and environment == SANDBOX
            else code.code_digest(spec, registry, environment=environment)
        )
        proof, faults = check_release(release, spec, build, pack.artifact_digest)
        problems += faults
        if sign_in is not None and not callable(getattr(sign_in, "verify", None)):
            problems.append("sign_in: missing verify: pass sign_in=YourVerifier()")
        problems += [
            f"{read}: a read never has an idempotency key, so require_idempotency_key "
            f"refuses it every time; {change}"
            for read, change in reads_asked_for_a_key(
                registry.all(), pack.parts, profile.labels
            )
        ]
        problems += reviews_for_nobody(
            registry.all(),
            pack.parts,
            profile.labels,
            purposes,
            roles=spec.roles,
            fallback=FALLBACK_REQUIREMENT,
        )
        if judge is None and judge_model_id != OFFLINE_JUDGE_ID:
            problems.append(
                f"judge_model_id says {judge_model_id!r} and no judge was given, so the test "
                "stand-in would answer under that name; pass judge="
            )
        if store.durable and getattr(active_signer, "made_up", False):
            problems.append(
                "the store outlives this process and the signing key does not. After a restart "
                "every repeat would look new and happen again. Pass the same key at each start: "
                "signer=HmacSigner({'k1': key}, 'k1', tag_key=other_key), or an EcdsaSigner "
                "with a tag_key; on the command line, --key-file FILE"
            )
        if environment != PRODUCTION and getattr(credentials, "sandbox", None) is False:
            problems.append(
                "sandbox: a broker for the site (sandbox = False) hands out real credentials: "
                "pass environment='production', or a broker with sandbox = True"
            )
        if environment == PRODUCTION:
            if sign_in is None:
                problems.append(
                    "production: in production a person comes from a sign-in: "
                    "pass sign_in=YourVerifier()"
                )
            if release is None:
                problems.append(f"production: a release proof is missing: {REMAKE}")
            if not _site_broker(credentials):
                problems.append(
                    "production: a site credential broker is required: implement Broker.mint in "
                    "production.py from `causeway init` and pass credentials=YourBroker()"
                )
            problems += _production_problems(
                spec,
                store,
                active_signer,
                models,
                judge_model_id,
                judge_offline=judge_model_id == OFFLINE_JUDGE_ID or is_offline(active_judge),
            )

        def check_start(now: datetime) -> None:
            # The default store shares the policy clock. A supplied store may have its own.
            faults = problems.copy()
            if any(cap.risk_tier.has_side_effect for cap in declared):
                faults += grounds._ungrounded_at(
                    now if own_store else clock(), declared, pack.parts, profile.labels,
                    general=general, covers_amount=covers_amount, purposes=purposes,
                )
            _check_start(spec, environment, now.date(), faults)

        if problems:
            check_start(clock().astimezone(UTC))

        for links in store.address_links(tenants):
            registry.address_undos(links)

        policy = PolicyEngine(
            pack,
            labels=profile.labels,
            purposes=purposes,
            retention_days=profile.retention_days,
            general_facts=general,
            covers_amount=covers_amount,
        )
        people = _People(sign_in, environment == PRODUCTION)
        verifier = DelegationVerifier(
            active_signer,
            # A prohibited action always reaches its unconditional denial.
            needs_subject=frozenset(
                c.id for c in registry.all()
                if c.bindings.subject and c.risk_tier is not RiskTier.R5_PROHIBITED
            ),
        )
        gateway = ModelGateway(
            models,
            store,
            profile.labels,
            signer=active_signer,
            judge=active_judge,
            judge_model_id=judge_model_id,
            daily=spec.daily,
            clock=clock,
            approved=lambda card: (
                environment != PRODUCTION
                or not _model_problems(spec, card, judge_model_id)
            ),
        )
        approvals = HumanDecisionService(
            store=store,
            signer=active_signer,
            build=build.all,
            sign_in_window=policy.step_up_window,
            prove=people.check,
        )

        def authorize_withdrawal(person: Principal) -> None:
            people.check(person)
            check_principal(person)
            approvals._authority(
                person, clock(), person.tenant, "", FALLBACK_REQUIREMENT, frozenset()
            )

        agent_card = models.get(spec.agent_model) if spec.agent_model else None
        guard = TransactionGuard(
            registry=registry,
            policy=policy,
            verifier=verifier,
            signer=active_signer,
            store=store,
            labels=profile.labels,
            facts=directory,
            models=gateway,
            approvals=approvals,
            credentials=credentials,
            agent_clear_labels=(
                models.cleared_labels(agent_card, profile.labels) if agent_card else frozenset()
            ),
            audience=audience_for(spec.name, environment),
            build=build.all,
            release=(spec.name, _rules_digest(spec, registry, pack)),
            statements=statements,
            single_tenant=_only(spec.tenants),
            clock=clock,
        )
        platform = Platform(
            spec=spec,
            environment=environment,
            _store=store,
            _people=people,
            _code=build,
            signer=active_signer,
            registry=registry,
            policy=policy,
            facts=directory,
            issuer=DelegationIssuer(
                active_signer,
                purposes=purposes,
                default_lifetime=delegation_lifetime,
            ),
            verifier=verifier,
            models=gateway,
            catalog=models,
            approvals=approvals,
            guard=guard,
            retrieval=RetrievalGateway(
                spec.knowledge, labels=profile.labels, purposes=purposes, store=store,
                tag=active_signer.tag, authorize=authorize_withdrawal,
            ),
            memory=memory,
            clock=clock,
        )
        guard.read_before = memory._read_before = platform._read_before
        if isinstance(statements, Statements):
            statements.connect(vault=guard.vault, retrieval=platform.retrieval)
        if recovery:
            check_start(clock().astimezone(UTC))
            return platform
        if lost := guard.beyond_reconciling(tenants):
            shown = ", ".join(
                f"{item.action_id} ({item.capability}@{item.capability_version})"
                for item in lost[:5]
            )
            warnings.warn(
                f"{len(lost)} open action(s) may have happened, and no capability registered here "
                f"can settle them: {shown}. Keep the version that ran them, or name it in "
                "reconciles_versions of the new one",
                RuntimeWarning,
                stacklevel=2,
            )
        # Last. A refused app start leaves no start event or change of retention.
        platform._record_start(
            pack, check_start, judge_offline=is_offline(active_judge), proof=proof,
            shares=shares_store_with, tenants=tenants,
        )
        return platform

    def _record_start(
        self, pack: PolicyPack, check_start: Callable[[datetime], None], *,
        judge_offline: bool, proof: ReleaseProof | None,
        shares: frozenset[str], tenants: frozenset[str] | None,
    ) -> None:
        """Write down what is in force from now on, for whoever asks later.

        Refuses to start when a pack was changed and kept its version, or when the tag key
        is not the one this store was filled with. There is no list
        of exceptions, because production has none: it meets the profile or does not start.
        The retention of the profile comes into force in the same transaction.
        """
        spec = self.spec
        packs = [f"{part.label}={part.artifact_digest}" for part in pack.parts]
        waivers = [w for part in pack.parts for w in part.no_person]
        build = self._code
        draft = EventDraft(
            domain=EventDomain.POLICY,
            event_type=events.PLATFORM_STARTED,
            run_id=events.PLATFORM,
            tenant=events.PLATFORM,
            actor="platform",
            payload={
                "app": spec.name,
                "agent_version": spec.version,
                "use_case_id": spec.use_case.id,
                "profile": spec.profile.id,
                "profile_version": spec.profile.version,
                "environment": self.environment,
                "policy_version": pack.label,
                "policy_digest": pack.artifact_digest,
                "policy_packs": packs,
                "registry_digest": self.registry.digest,
                "release": _rules_digest(spec, self.registry, pack),
                "capability_count": len(self.registry.ids()),
                "capability_ids": sorted(map(scope_in_the_open, self.registry.ids())),
                "formerly": sorted(
                    scope_in_the_open(old) for cap in self.registry.all() for old in cap.formerly
                ),
                # The successor of each name in "formerly", in the same order.
                "successors": [new for _, new in sorted(
                    (scope_in_the_open(old), scope_in_the_open(cap.id))
                    for cap in self.registry.all() for old in cap.formerly
                )],
                "retired": sorted(map(scope_in_the_open, spec.retired)),
                "model_catalog_digest": self.catalog.digest,
                "model_cards": self.catalog.card_digests(),
                "store_durable": self._store.durable,
                "signer_algorithm": self.signer.algorithm,
                "tag_key_check": self._tag_key_check(),
                "default_retention": spec.profile.default_retention,
                "judge_offline": judge_offline,
                "code": [
                    build.declarations, digest(build.files),
                    digest([build.packages, build.python]),
                ],
                "proof": None if proof is None else [
                    digest(proof), f"adapters={proof.adapters}",
                    *(f"{k}={v}" for k, v in sorted(proof.parts.items())),
                ],
            },
            # The store still has the default of the last start.
            retention_class=spec.profile.default_retention,
        )

        def at_start(now: datetime) -> EventDraft:
            today = now.date()
            check_start(now)
            return replace(draft, payload={
                **draft.payload,
                "waivers": sorted(w.id for w in waivers if today <= w.until),
                "waivers_ended": sorted(w.id for w in waivers if today > w.until),
                "old_workers_until": to_rfc3339(now + spec.overlap) if spec.overlap else "",
            })

        try:
            self._store.use_default_retention(
                spec.profile.default_retention,
                days=spec.profile.retention_days,
                shares_with=shares,
                build=build.all,
                tenants=tenants,
                start=at_start,
                tag=self.signer.tag,
            )
        except ContractViolation as exc:
            raise ConfigurationError(f"{spec.name} cannot start: {exc}") from None
        self._warn_if_replaced(draft.payload["release"])

    def _warn_if_replaced(self, rules: str) -> None:
        """An old release may start, to settle what only it can settle. It writes nothing."""
        release: Release | None = None
        for event in self._store.events(run_id=events.PLATFORM):
            if (event.event_type == events.PLATFORM_STARTED
                    and event.payload.get("app") == self.spec.name):
                release, now = next_release(release, event.payload), event.recorded_at
        if release is not None and not release.allows(rules, now):
            warnings.warn(
                f"a newer release replaced version {self.spec.version} of {self.spec.name}, so "
                "every effect gets stale_code here: start the newer one, or go back to these "
                "rules under a new AppSpec.version",
                RuntimeWarning,
                stacklevel=2,
            )

    def _read_before(self, run_id: str, tenant: str) -> tuple[str, ...]:
        """The pages and records a run has read, in order, each once."""
        seen: dict[tuple[str, str], None] = {}
        for event in self._store.events(run_id=run_id):
            if event.event_type == events.RETRIEVAL_PERFORMED:
                seen |= {("page", tag): None for tag in event.payload.get("pages", ())}
            elif event.event_type == events.MEMORY_READ and event.payload["returned_count"]:
                seen["note", "from memory"] = None
                seen |= {("page", tag): None for tag in event.payload.get("pages", ())}
            elif event.event_type == events.ACTION_SUCCEEDED:
                name = event.payload["capability"]
                if self.registry.has(name) and not self.registry.get(
                    name
                ).risk_tier.has_side_effect:
                    seen["record", name] = None
        pages = self.retrieval._names(tenant, [x for kind, x in seen if kind == "page"])
        shown = [f"{kind} {pages.get(x, x)}" for kind, x in seen]
        if (more := len(shown) - MAX_SOURCES) > 0:
            # Text on a page can ask for more reading, to push that page out of a list
            # that shows only the last ones.
            half = MAX_SOURCES // 2
            shown[half:-half] = [f"and {more} in between"]
        return tuple(shown)

    def close(self) -> None:
        """Close the store. Use the platform in a ``with`` block and this happens by itself."""
        close = getattr(self._store, "close", None)  # a store of your own may have none
        if close is not None:
            close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def begin(
        self,
        *,
        principal: Principal,
        workload: WorkloadIdentity,
        purpose: str,
        capabilities: frozenset[str],
        subject: str | Nobody,
        constraints: Constraints | None = None,
        budget: RunBudget | None = None,
        emergency: BreakGlass | None = None,
        run_id: str | None = None,
    ) -> AgentRun:
        """Start a run for one authenticated person.

        Leave ``run_id`` out and the run gets a new one. It stands in the open part of
        every event, so you cannot make one up: a run named after a visit would tell every
        reader of the ledger about the patient. To come back to the same run from something
        that you know, such as a case number, use ``run_id_for``.

        ``capabilities`` is the ceiling for the run and everything it spawns.
        ``subject`` ties the run to one patient, customer or claimant. Use NOBODY
        when the work is about nobody in particular.

        Also closes approvals that lapsed, of any run; see ``TransactionGuard.sweep``.

        A person whose last emergency was not reviewed in time cannot declare another one
        until somebody has answered that review. The refusal names it, so that whoever
        depends on the next emergency knows what to ask for. The run itself still starts
        without ``emergency``.

        A ``run_id`` that is already in use belongs to one person and one subject. Anyone
        else is refused: they would share its tokens, and its history would name the
        wrong person.
        """
        self._people.check(principal)
        _require_scope("begin", capabilities, subject)
        if principal.tenant == events.PLATFORM:
            raise ContractViolation("the tenant name 'platform' is kept for the platform itself")
        tenants = self.spec.tenants
        if tenants is not MANY and principal.tenant not in tenants:
            # Give the identity error first, as the issuer does for a listed tenant.
            check_id("a tenant", principal.tenant)
            raise UnknownTenant(
                "begin: tenant outside this app: list it in AppSpec.tenants or say tenants=MANY"
            )
        person = None if subject is NOBODY else subject
        self.guard.sweep(every=SWEEP_EVERY)
        unknown = sorted(capabilities - self.registry.ids())
        if unknown:
            raise ConfigurationError(f"unregistered capabilities: {unknown}")
        for what, value in (("service", workload.service), ("version", workload.version)):
            events.check_identifier(f"the {what} of a workload", value)
        if self.environment == PRODUCTION and _unknown(workload.version):
            raise ContractViolation("a run in production needs the version of its workload")
        if run_id is not None and not _RUN_ID.fullmatch(run_id):
            raise ContractViolation(
                "a run id is made by the platform. Leave it out, or turn a key of your own into "
                "one with Platform.run_id_for"
            )
        if emergency is not None:
            self._reviews_answered(principal)
        identifier = run_id or new_run_id()
        if run_id is not None:
            self._same_owner(run_id, principal, person)
        delegation = self.issuer.root(
            principal=principal,
            workload=workload,
            run_id=identifier,
            domain=self.spec.name,
            capabilities=capabilities,
            purpose=purpose,
            audience=self.audience,
            policy_version=self.policy.version,
            constraints=constraints,
            subject=person,
            break_glass=emergency,
            agent_version=self.spec.version,
            now=self.clock(),
        )
        from .run import AgentRun

        run = AgentRun(
            platform=self,
            delegation=delegation,
            budget=BudgetLedger(self.spec.profile.capped(budget)),
        )
        run._record(
            events.DELEGATION_MINTED,
            {
                "delegation_id": delegation.body.delegation_id,
                "purpose": purpose,
                "capability_count": len(capabilities),
                "break_glass": emergency is not None,
                **run.versions(),
            },
            protected={"emergency": emergency.reason} if emergency else None,
            domain=EventDomain.IDENTITY,
            by_principal=True,
        )
        if run_id is not None:
            # Two people can ask at the same moment and both find the id free. The chain
            # puts them in order, and only the first one keeps it.
            self._same_owner(run_id, principal, person)
        # Last, and only for the owner: from here on the run can ask a model.
        self.models.open_budget(
            identifier, tenant=principal.tenant, principal_id=principal.id, budget=run.budget.budget
        )
        run.budget._sync()
        return run

    # Keep both words required in editors. At runtime _require_scope gives examples.
    if not TYPE_CHECKING:
        begin.__kwdefaults__.update(capabilities=UNSET, subject=UNSET)

    def run_id_for(self, key: str, *, principal: Principal, subject: str | None = None) -> str:
        """The run id that belongs to a key of your own, such as a case or message number.

        The same key, person and subject give the same id at every start, so work that comes
        twice comes to the same run. The id is a keyed tag and says nothing about the key.
        """
        who = [principal.tenant, principal.id, subject]
        return f"run_{self.signer.tag('idempotency', canonical_json(['run', key, *who]))}"

    def _reviews_answered(self, principal: Principal) -> None:
        """Skipped checks are paid for with a review, so one that is overdue comes first."""
        overdue = overdue_reviews(self._store, self.signer, principal, now=self.clock())
        if not overdue:
            return
        item = overdue[0]
        self._store.append(
            EventDraft(
                domain=EventDomain.HUMAN,
                event_type=events.POLICY_DENIED,
                # This attempt never began. Leave any caller's run id free for a retry.
                run_id=new_run_id(),
                tenant=item.tenant,
                actor=principal.id,
                payload={"public_code": PublicCode.NOT_PERMITTED.value, "retryable": True},
                protected={
                    "reason_code": "emergency_review_overdue",
                    "approval_id": item.approval_id,
                },
            )
        )
        raise ContractViolation(
            f"{principal.id} cannot declare another emergency yet: review {item.approval_id} "
            f"in queue {item.queue!r} was due by {item.expires_at:%Y-%m-%d %H:%M} "
            f"UTC and nobody has answered it ({len(overdue)} overdue). Somebody else has to "
            "answer it now, or a colleague without an overdue review declares the emergency"
        )

    def _same_owner(
        self, run_id: str, principal: Principal, subject: str | None
    ) -> bool:
        """Whether the run has begun. Refuses an id that somebody else, or a run about
        somebody else, holds."""
        wanted = (
            events.DELEGATION_MINTED,
            principal.id,
            principal.tenant,
            events.subject_ref(self.signer, tenant=principal.tenant, subject=subject)
            if subject
            else None,
        )
        first = next(iter(self._store.events(run_id=run_id, limit=1)), None)
        held = first and (first.event_type, first.actor, first.tenant, first.subject_ref)
        if run_id == events.PLATFORM or (held is not None and held != wanted):
            raise ContractViolation("this run id is in use for another person or subject")
        return held is not None

    def rejoin(
        self,
        run_id: str,
        *,
        principal: Principal,
        workload: WorkloadIdentity,
        budget: RunBudget | None = None,
    ) -> AgentRun:
        """Get a handle on a stored run, with fresh authority, after a pause or restart.

        For a run without a workflow, call run.keep_budget() right after begin.
        The person must sign in again and must be the person who started it. The
        purpose, subject, ceiling, constraints and budget come from the store, not from the
        caller, who can only give a tighter budget. A declared emergency does not come back:
        it has to be declared again.
        """
        self._people.check(principal)
        raw = self._store.load_run(run_id)
        if raw is None:
            first = next(iter(self._store.events(run_id=run_id, limit=1)), None)
            if first is None or first.event_type != events.DELEGATION_MINTED:
                raise ContractViolation("rejoin: unknown run: use the id of a run that began")
            if (first.actor, first.tenant) != (principal.id, principal.tenant):
                raise ContractViolation("only the person who started a run can continue it")
            pending = self._store.overview(OPEN_OUTCOMES | {ActionStatus.WAITING})
            count = sum(item.run_id == run_id for item in pending)
            raise ContractViolation(
                f"This run saved no state. {count} of its actions wait or are open: "
                "look at them before you start again. Call run.keep_budget() right after begin "
                "to be able to rejoin."
            )
        if "owner" not in raw:
            # What a disposal leaves behind.
            raise ContractViolation(f"run {run_id} has ended, and its state was disposed of")
        owner = raw["owner"]
        if (owner["principal_id"], owner["tenant"]) != (principal.id, principal.tenant):
            raise ContractViolation("only the person who started a run can continue it")
        subject = owner["subject"]
        if subject is None:
            subject = NOBODY
        stored = RunBudget.from_json(raw["budget"]["ceilings"])
        run = self.begin(
            principal=principal,
            workload=workload,
            purpose=owner["purpose"],
            capabilities=frozenset(owner["capabilities"]),
            subject=subject,
            constraints=_stored_constraints(owner["constraints"]),
            budget=stored.meet(budget) if budget else stored,
            run_id=run_id,
        )
        run.budget.restore(raw["budget"])
        return run

    def end_run(self, run_id: str, *, person: Principal, reason: str) -> None:
        """Cancel an abandoned run. The person must be able to settle every
        pending action, or the last action if none waits. Without any action,
        the platform review authority applies.
        """
        self._people.check(person)
        check_principal(person)
        if not isinstance(reason, str) or not _enough_reason(reason):
            raise ContractViolation("end_run: short reason: write at least four words")
        first = next(iter(self._store.events(run_id=run_id, limit=1)), None)
        if first is None or first.event_type != events.DELEGATION_MINTED:
            raise ContractViolation("end_run: unknown run: use the id of a run that began")
        while True:
            raw = self._store.load_run(run_id)
            records = list(self._store.actions(tenant=first.tenant, run_id=run_id))
            self._check_end(person, first.tenant, first.actor, records)
            if any(r.status in OPEN_OUTCOMES and not r.accepted_by_person for r in records):
                raise ContractViolation(
                    "end_run: an action is still in doubt: reconcile it before ending the run"
                )
            if raw is not None and raw["status"] in ENDED:
                break
            state: dict[str, Any] = {"status": RunStatus.CANCELLED.value}
            if raw is not None:
                state = {**raw, **state, "error": "cancelled", "pending": None}
            event = EventDraft(
                domain=EventDomain.HUMAN, event_type=events.RUN_FAILED,
                run_id=run_id, tenant=first.tenant, actor=person.id, subject_ref=first.subject_ref,
                payload={"status": state["status"]},
                protected={"reason": reason,
                           "actions": {r.intent.action_id: r.status.value for r in records}},
            )
            try:
                if self._store.swap_run(run_id, state, was=raw, event=event):
                    break
            except ContractViolation:
                ended = self._store.load_run(run_id)
                if ended is None or ended["status"] not in ENDED:
                    raise
                break
        self.guard.end_run(run_id, tenant=first.tenant)
        self.memory._drop_task(first.tenant, run_id)

    def _check_end(
        self, person: Principal, tenant: str, owner: str, records: list[ActionRecord],
    ) -> None:
        pending = [r for r in records if r.status in (ActionStatus.PROPOSED, ActionStatus.WAITING)]
        if not records:
            self.approvals._authority(
                person, self.clock(), tenant, owner, FALLBACK_REQUIREMENT, frozenset()
            )
        for record in pending or records[-1:]:
            self.approvals._authority(
                person, self.clock(), tenant, owner, *self.approvals._terms(record)
            )

    def set_switch(self, scope: str, *, off: bool, by: str, reason: str) -> None:
        """Turn a stop switch off or on, and check that it names something.

        ``Store.set_switch`` takes any name. This refuses to stop a capability, domain or
        model this application does not have, because a misspelt switch stops nothing. For a
        tenant that never did anything here it warns: it may be right to stop one early.
        """
        kind, _, name = scope.partition(":")
        known = {
            "capability": self.registry.ids(),
            "domain": {capability.domain for capability in self.registry.all()},
            "model": {card.id for card in self.catalog.all()},
        }
        if off and kind in known and name not in known[kind]:
            raise ContractViolation(f"there is no {kind} {name!r} here, so this would stop nothing")
        self._store.set_switch(scope, off=off, by=by, reason=reason)
        if off and kind == "tenant" and all(e.tenant != name for e in self._store.events()):
            warnings.warn(
                f"{scope!r} is off, and no tenant {name!r} was ever seen here; check the spelling",
                RuntimeWarning,
                stacklevel=2,
            )

    def why(self, action_id: str, *, reader: Principal, reason: str) -> str:
        """The exact reason an action was refused, for an operator who may know it.

        The read is recorded, and somebody of another tenant is refused. Check the reader's
        role before you call this. Do not show the answer to the agent or the customer.
        """
        self._people.check(reader)
        check_reader(reader)
        found = [
            event
            for event in self._store.events()
            if event.action_id == action_id and event.protected_ref is not None
        ]
        # Newest first. But once an action went stale that is how it ended, and a slower
        # attempt that was refused afterwards does not explain it.
        for event in sorted(
            reversed(found), key=lambda item: item.event_type != events.ACTION_STALE
        ):
            detail = self._store.protected(str(event.protected_ref), reader=reader, reason=reason)
            if "reason_code" in detail:
                code = str(detail["reason_code"])
                explanation = detail.get("detail")
                return f"{code}: {explanation}" if explanation and explanation != code else code
        raise ContractViolation(f"no recorded reason for {action_id}")


def _only(tenants: object) -> str | None:
    """The one tenant of this app. With more than one, each read must say whose record it is."""
    if isinstance(tenants, frozenset) and len(tenants) == 1:
        return str(next(iter(tenants)))
    return None


def _compile(
    spec: AppSpec, registry: CapabilityRegistry, store: Store, memory: MemoryPlane
) -> StatementResolver | None:
    """Register built-ins here so policy, the build and the guard see the same tools."""
    if any("memory" in pack.owns_domains for pack in spec.domain_packs):
        memory._register(registry)
    return Statements(spec, registry=registry, store=store)


def _stored_constraints(raw: Mapping[str, Any]) -> Constraints:
    """Rebuild what ``AgentRun.identity`` wrote. A missing entry is an error, because
    reading it as "no bound" would widen the run."""

    def allowed(name: str) -> frozenset[str] | None:
        return None if raw[name] is None else frozenset(raw[name])

    amount, tier = raw["max_amount"], raw["max_risk_tier"]
    return Constraints(
        max_amount=None if amount is None else Decimal(amount),
        currencies=allowed("currencies"),
        destinations=allowed("destinations"),
        resources=allowed("resources"),
        data_classes=allowed("data_classes"),
        max_risk_tier=None if tier is None else RiskTier(tier),
    )


def offline_catalog(spec: AppSpec) -> ModelCatalog:
    """A catalog holding only the offline judge, cleared for the profile's labels."""
    return ModelCatalog(
        [
            ModelCard(
                id=OFFLINE_JUDGE_ID,
                version="1",
                provider="causeway",
                validation=_offline_validation(),
                serves=frozenset({default_judge().model_id, OFFLINE_JUDGE_ID}),
                max_call_tokens=OFFLINE_CALL_TOKENS,
                # Nothing leaves this process, so there is no provider to have a contract
                # with. Without this it would see only tokens.
                agreements=frozenset().union(
                    *spec.profile.requirements.agreements_by_label.values()
                ),
                allowed_data_classes=frozenset(DataClass),
                permitted_labels=frozenset(
                    label.id for label in spec.profile.labels.all() if label.storable
                ),
            )
        ]
    )


def _test_broker_source(source: object) -> bool:
    """Recognise the built-in brokers without importing the conformance kit."""
    module = getattr(source, "__module__", "")
    return module == LocalCredentialBroker.__module__ or f"{module}.".startswith(
        ("causeway.conformance.", "causeway.testing.", "causeway.sandbox.")
    )


def _rules_digest(spec: AppSpec, registry: CapabilityRegistry, pack: PolicyPack) -> str:
    """One digest for everything that decides: two workers with the same one agree."""
    return digest([
        registry.digest, pack.artifact_digest, spec.profile.id, spec.profile.version,
        repr(spec.daily),
    ])


def _site_broker(credentials: CredentialBroker | None) -> bool:
    """A flag cannot turn a test grant into a credential for the site."""
    if credentials is None or not callable(getattr(credentials, "mint", None)):
        return False
    if getattr(credentials, "sandbox", None) is not False:
        return False
    cls = type(credentials)
    if _test_broker_source(cls) or _test_broker_source(credentials.mint):
        return False
    return "mint" in vars(cls) or not any(_test_broker_source(base) for base in cls.__mro__[1:])


def _output_choices(spec: AppSpec) -> str:
    choices = [
        f"label={label.id!r} ({label.title})" for label in spec.profile.labels.all()
    ]
    public = "label=OPEN (anyone the agent talks to may read it)"
    return ", ".join(choices) + ", or " + public if choices else public


def _spec_problems(
    spec: AppSpec,
    registry: CapabilityRegistry,
    directory: FactDirectory,
) -> list[str]:
    """Declarations that do not fit together, whatever the environment."""
    problems: list[str] = []
    for pack in spec.domain_packs:
        for rule in pack.rules:
            # A stricter rule for a role that nobody has stops nobody.
            if rule.effect is not RuleEffect.ALLOW and rule.principal_roles - spec.roles:
                problems.append(
                    f"rule {rule.id!r} is for {sorted(rule.principal_roles - spec.roles)}, which "
                    "AppSpec.roles does not list: correct the role, or list every role that "
                    "your sign-in gives"
                )
    known = frozenset(spec.profile.labels.ids())
    for capability in registry.all():
        for argument in capability.arguments:
            if argument.resolves is not None and argument.resolves not in directory.names():
                problems.append(
                    f"{capability.id}.{argument.name}: no answer for {argument.resolves!r}: "
                    "register a fact provider for it in fact_providers"
                )
        for out in capability.outputs:
            if out.label is not None and out.label not in known:
                problems.append(
                    f"capability {capability.id!r}, output {out.name!r}: "
                    f"unknown label {out.label!r}: say who may read it with {_output_choices(spec)}"
                )
        used = capability.labels.union(
            *(argument.accepts_labels for argument in capability.arguments)
        )
        if used - known:
            problems.append(f"{capability.id} uses unknown labels {sorted(used - known)}")
        elif capability.destinations:
            minimum = spec.profile.labels.data_class(capability.labels)
            for channel in sorted(capability.destinations):
                if not class_fits(capability, channel, minimum):
                    problems.append(
                        f"{capability.id}: {channel} cannot carry the declared labels: "
                        f"raise the channel class to {minimum}"
                    )
        missing = {capability.compensation_capability, *capability.conflicts_with} - registry.ids()
        if missing - {None}:
            problems.append(
                f"{capability.id} refers to unregistered {sorted(filter(None, missing))}"
            )
    for workflow in spec.workflows:
        if workflow.capabilities - registry.ids():
            problems.append(f"workflow {workflow.id} calls an unregistered capability")
    if spec.use_case.impact not in spec.profile.impact_classes:
        problems.append(
            f"impact {spec.use_case.impact!r} is not one of {sorted(spec.profile.impact_classes)}"
        )
    return problems


def _model_problems(spec: AppSpec, card: ModelCard, judge_model_id: str) -> tuple[str, ...]:
    """What the profile holds against one model. The stand-in judge has no provider to have an
    agreement with, and only counts as the stand-in while it is the judge."""
    needs = spec.profile.requirements
    if card.id == judge_model_id == OFFLINE_JUDGE_ID:
        card = replace(card, agreements=card.agreements | needs.model_agreements)
    problems = needs.model_problems(card)
    if not card.serves:
        problems += ("does not say which model answers: write serves=frozenset({'...'})",)
    if card.max_call_tokens is None:
        problems += (
            "does not say max_call_tokens, so no budget can be set aside for a call",
        )
    if _unknown(card.version):
        problems += (f"has the version {card.version!r}, which names none",)
    return problems


def _production_problems(
    spec: AppSpec,
    store: Store,
    signer: Signer,
    models: ModelCatalog,
    judge_model_id: str,
    *,
    judge_offline: bool,
) -> list[str]:
    """What the profile asks of a real deployment."""
    needs, problems = spec.profile.requirements, []
    declared = {f"the app {spec.name}": spec.version}
    declared |= {f"workflow {workflow.id}": workflow.version for workflow in spec.workflows}
    problems += [
        f"{what} has the version {version!r}, which names none"
        for what, version in declared.items()
        if _unknown(version)
    ]
    if needs.durable_store and not store.durable:
        problems.append("the store does not survive a restart; use SqliteStore or your own")
    if needs.asymmetric_signer and signer.shared_secret:
        problems.append("the signing key is shared; use an asymmetric signer")
    if getattr(signer, "weak_key", False):
        problems.append(
            "the tag key is not random, so whoever has the evidence can find out who it is "
            "about by trying ids; make one with secrets.token_bytes(32), once, and keep it "
            "in your key service"
        )
    if needs.forbid_offline_judge and judge_offline:
        problems.append(
            "the offline judge is a test stand-in, whatever name it is given; pass judge= and "
            "name a validated judge model"
        )
    named = {judge_model_id, spec.agent_model}
    for model_id in filter(None, named):
        models.get(model_id)  # one that is not in the catalogue at all
    for card in models.all():
        # A retired card may stay for the record. No call can use it.
        if card.status is ModelStatus.RETIRED and card.id not in named:
            continue
        problems += [
            f"model {card.id} {problem}" for problem in _model_problems(spec, card, judge_model_id)
        ]
    return problems


def _check_start(spec: AppSpec, environment: str, today: date, problems: list[str]) -> None:
    """Report an overdue review with other faults, or check it at the time of the start."""
    if environment == PRODUCTION and spec.use_case.review_by < today:
        problems.append(f"the use case was due for review by {spec.use_case.review_by}")
    if problems:
        raise ProfileViolation(
            f"{spec.name} cannot start under {spec.profile.id}:\n- " + "\n- ".join(problems)
        )
