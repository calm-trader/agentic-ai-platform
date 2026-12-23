"""``Platform``: an ``AppSpec`` brought to life.

``Platform.build`` is where a deployment either meets its profile or does not start.
Everything it can check, it checks here: rules that name facts nobody can answer,
labels the profile does not know, a laptop signing key in production. A problem found
at start-up is a failed deploy. The same problem found later is an incident.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final, Self

from ..authority.issuer import DelegationIssuer
from ..authority.signer import HmacSigner, Signer
from ..authority.verifier import DelegationVerifier
from ..contracts.delegation import BreakGlass, Constraints
from ..contracts.evidence import EventDomain
from ..contracts.identity import DataClass, Principal, WorkloadIdentity, check_reader
from ..contracts.judgment import SystemOne
from ..contracts.policy import PublicCode
from ..contracts.risk import RiskTier
from ..contracts.store import EventDraft, Store
from ..errors import ConfigurationError, ContractViolation, ProfileViolation
from ..evidence import events
from ..gateway.credentials import CredentialBroker
from ..gateway.facts import FactDirectory
from ..gateway.model_gateway import ModelGateway
from ..gateway.transaction_guard import SWEEP_EVERY, TransactionGuard
from ..human.decisions import FALLBACK_REQUIREMENT, HumanDecisionService, overdue_reviews
from ..ids import new_run_id
from ..judgment import default_judge, is_offline
from ..knowledge.memory import MemoryPlane
from ..knowledge.retrieval import RetrievalGateway
from ..policy.engine import PolicyEngine
from ..policy.pack import PolicyPack, compose
from ..policy.reads import reads_asked_for_a_key
from ..policy.reviews import reviews_for_nobody
from ..registry.capability import CapabilityRegistry
from ..registry.models import ModelCard, ModelCatalog, ModelStatus
from ..runtime.budgets import BudgetLedger, RunBudget
from ..stores import MemoryStore
from .app import AppSpec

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


@dataclass(slots=True)
class Platform:
    """Every service one application needs, wired once."""

    spec: AppSpec
    environment: str
    store: Store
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
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        delegation_lifetime: timedelta = timedelta(minutes=10),
    ) -> Platform:
        """Wire the platform, or refuse with every reason at once.

        The defaults run on a laptop with no network and no keys. In ``production``
        those defaults are exactly what gets refused.
        """
        if environment not in (SANDBOX, PRODUCTION):
            raise ConfigurationError(f"environment must be {SANDBOX!r} or {PRODUCTION!r}")
        profile = spec.profile
        purposes = profile.purposes.extended(spec.purposes)
        registry = CapabilityRegistry(spec.capabilities)
        registry.freeze()
        pack = compose(profile.guardrails, *spec.domain_packs)
        pack.validate_against(registry)
        directory = FactDirectory(spec.fact_providers)
        models = catalog or offline_catalog(spec)
        models.require_agreements(profile.requirements.agreements_by_label)
        models.check(profile.labels)
        active_signer = signer or HmacSigner()
        active_store = store or MemoryStore(clock=clock)
        active_judge = judge or default_judge()

        problems = _spec_problems(spec, registry, directory, pack_facts=pack.fact_names())
        problems += [
            f"{read}: a read never has an idempotency key, so require_idempotency_key "
            f"refuses it every time; {change}"
            for read, change in reads_asked_for_a_key(
                spec.capabilities, (profile.guardrails, *spec.domain_packs), profile.labels
            )
        ]
        problems += reviews_for_nobody(
            spec.capabilities,
            (profile.guardrails, *spec.domain_packs),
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
        if active_store.durable and getattr(active_signer, "made_up", False):
            problems.append(
                "the store outlives this process and the signing key does not. After a restart "
                "every repeat would look new and happen again. Pass the same key at each start: "
                "signer=HmacSigner({'k1': key}, 'k1', tag_key=other_key), or an EcdsaSigner "
                "with a tag_key; on the command line, --key-file FILE"
            )
        if environment == PRODUCTION:
            problems += _production_problems(
                spec,
                active_store,
                active_signer,
                models,
                judge_model_id,
                clock().date(),
                judge_offline=judge_model_id == OFFLINE_JUDGE_ID or is_offline(active_judge),
            )
        if problems:
            raise ProfileViolation(
                f"{spec.name} cannot start under {profile.id}:\n- " + "\n- ".join(problems)
            )

        policy = PolicyEngine(
            pack,
            labels=profile.labels,
            purposes=purposes,
            retention_days=profile.retention_days,
        )
        verifier = DelegationVerifier(active_signer)
        gateway = ModelGateway(
            models,
            active_store,
            profile.labels,
            signer=active_signer,
            judge=active_judge,
            judge_model_id=judge_model_id,
            approved=lambda card: (
                environment != PRODUCTION
                or not _model_problems(spec, card, judge_model_id)
            ),
        )
        approvals = HumanDecisionService(
            store=active_store,
            signer=active_signer,
            sign_in_window=policy.step_up_window,
        )
        agent_card = models.get(spec.agent_model) if spec.agent_model else None
        guard = TransactionGuard(
            registry=registry,
            policy=policy,
            verifier=verifier,
            signer=active_signer,
            store=active_store,
            labels=profile.labels,
            facts=directory,
            models=gateway,
            approvals=approvals,
            credentials=credentials,
            agent_clear_labels=(
                models.cleared_labels(agent_card, profile.labels) if agent_card else frozenset()
            ),
            audience=audience_for(spec.name, environment),
            clock=clock,
        )
        platform = Platform(
            spec=spec,
            environment=environment,
            store=active_store,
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
            retrieval=RetrievalGateway(spec.knowledge, labels=profile.labels, purposes=purposes),
            memory=MemoryPlane(
                store=active_store, labels=profile.labels, signer=active_signer
            ),
            clock=clock,
        )
        # Last. A start that was refused leaves the store as it was.
        platform._record_start(pack, judge_offline=is_offline(active_judge))
        return platform

    def _record_start(self, pack: PolicyPack, *, judge_offline: bool) -> None:
        """Write down what is in force from now on, for whoever asks later.

        Refuses to start when a pack was changed and kept its version, or when the tag key
        is not the one this store was filled with. There is no list
        of exceptions, because production has none: it meets the profile or does not start.
        The retention of the profile comes into force in the same transaction.
        """
        spec = self.spec
        packs = [f"{part.label}={part.artifact_digest}" for part in pack.parts]
        try:
            self.store.use_default_retention(
                spec.profile.default_retention,
                days=spec.profile.retention_days,
                start=EventDraft(
                    domain=EventDomain.POLICY,
                    event_type=events.PLATFORM_STARTED,
                    run_id=events.PLATFORM,
                    tenant=events.PLATFORM,
                    actor="platform",
                    payload={
                        "app": spec.name,
                        "use_case_id": spec.use_case.id,
                        "profile": spec.profile.id,
                        "profile_version": spec.profile.version,
                        "environment": self.environment,
                        "policy_version": pack.label,
                        "policy_digest": pack.artifact_digest,
                        "policy_packs": packs,
                        "registry_digest": self.registry.digest,
                        "capability_count": len(self.registry.ids()),
                        "store_durable": self.store.durable,
                        "signer_algorithm": self.signer.algorithm,
                        "tag_key_check": self.signer.tag("idempotency", "causeway/tag-key"),
                        "default_retention": spec.profile.default_retention,
                        "judge_offline": judge_offline,
                    },
                    # The store still has the default of the last start.
                    retention_class=spec.profile.default_retention,
                ),
            )
        except ContractViolation as exc:
            raise ConfigurationError(f"{spec.name} cannot start: {exc}") from None

    def close(self) -> None:
        """Close the store. Use the platform in a ``with`` block and this happens by itself."""
        close = getattr(self.store, "close", None)  # a store of your own may have none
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
        capabilities: frozenset[str] | None = None,
        subject: str | None = None,
        constraints: Constraints | None = None,
        budget: RunBudget | None = None,
        emergency: BreakGlass | None = None,
        run_id: str | None = None,
    ) -> AgentRun:
        """Start a run for one authenticated person.

        ``capabilities`` is the ceiling for the run and everything it spawns.
        ``subject`` ties the run to one patient, customer or claimant; leave it out
        only when the work is about nobody in particular.

        Also closes approvals that lapsed, of any run; see ``TransactionGuard.sweep``.

        A person whose last emergency was not reviewed in time cannot declare another one
        until somebody has answered that review. The refusal names it, so that whoever
        depends on the next emergency knows what to ask for. The run itself still starts
        without ``emergency``.

        A ``run_id`` that is already in use belongs to one person and one subject. Anyone
        else is refused: they would share its tokens, and its history would name the
        wrong person.
        """
        self.guard.sweep(every=SWEEP_EVERY)
        ceiling = self.registry.ids() if capabilities is None else capabilities
        unknown = sorted(ceiling - self.registry.ids())
        if unknown:
            raise ConfigurationError(f"unregistered capabilities: {unknown}")
        if principal.tenant == events.PLATFORM:
            raise ContractViolation("the tenant name 'platform' is kept for the platform itself")
        if emergency is not None:
            self._reviews_answered(principal)
        identifier = run_id or new_run_id()
        if run_id is not None:
            self._same_owner(run_id, principal, subject)
        delegation = self.issuer.root(
            principal=principal,
            workload=workload,
            run_id=identifier,
            domain=self.spec.name,
            capabilities=ceiling,
            purpose=purpose,
            audience=self.audience,
            policy_version=self.policy.version,
            constraints=constraints,
            subject=subject,
            break_glass=emergency,
            now=self.clock(),
        )
        from .run import AgentRun

        run = AgentRun(
            platform=self,
            delegation=delegation,
            budget=BudgetLedger(budget or RunBudget()),
        )
        run.record(
            events.DELEGATION_MINTED,
            {
                "delegation_id": delegation.body.delegation_id,
                "purpose": purpose,
                "capability_count": len(ceiling),
                "break_glass": emergency is not None,
            },
            protected={"emergency": emergency.reason} if emergency else None,
            domain=EventDomain.IDENTITY,
            by_principal=True,
        )
        if run_id is not None:
            # Two people can ask at the same moment and both find the id free. The chain
            # puts them in order, and only the first one keeps it.
            self._same_owner(run_id, principal, subject)
        return run

    def _reviews_answered(self, principal: Principal) -> None:
        """Skipped checks are paid for with a review, so one that is overdue comes first."""
        overdue = overdue_reviews(self.store, self.signer, principal, now=self.clock())
        if not overdue:
            return
        item = overdue[0]
        self.store.append(
            EventDraft(
                domain=EventDomain.HUMAN,
                event_type=events.POLICY_DENIED,
                run_id=item.run_id,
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

    def _same_owner(self, run_id: str, principal: Principal, subject: str | None) -> None:
        """Refuse a run id that somebody else, or a run about somebody else, holds."""
        wanted = (
            events.DELEGATION_MINTED,
            principal.id,
            principal.tenant,
            events.subject_ref(self.signer, tenant=principal.tenant, subject=subject)
            if subject
            else None,
        )
        first = next(iter(self.store.events(run_id=run_id)), None)
        held = first and (first.event_type, first.actor, first.tenant, first.subject_ref)
        if run_id == events.PLATFORM or (held is not None and held != wanted):
            raise ContractViolation("this run id is in use for another person or subject")

    def rejoin(
        self,
        run_id: str,
        *,
        principal: Principal,
        workload: WorkloadIdentity,
        budget: RunBudget | None = None,
    ) -> AgentRun:
        """Get a handle on a stored run, with fresh authority, after a pause or restart.

        The person must sign in again and must be the person who started it. The
        purpose, subject, ceiling, constraints and budget come from the store, not from the
        caller, who can only give a tighter budget. A declared emergency does not come back:
        it has to be declared again.
        """
        raw = self.store.load_run(run_id)
        if raw is None:
            raise ContractViolation(f"run {run_id} was never started")
        if "owner" not in raw:
            # What a disposal leaves behind.
            raise ContractViolation(f"run {run_id} has ended, and its state was disposed of")
        owner = raw["owner"]
        if (owner["principal_id"], owner["tenant"]) != (principal.id, principal.tenant):
            raise ContractViolation("only the person who started a run can continue it")
        stored = RunBudget.from_json(raw["budget"]["ceilings"])
        run = self.begin(
            principal=principal,
            workload=workload,
            purpose=owner["purpose"],
            capabilities=frozenset(owner["capabilities"]),
            subject=owner["subject"],
            constraints=_stored_constraints(owner["constraints"]),
            budget=stored.meet(budget) if budget else stored,
            run_id=run_id,
        )
        run.budget.restore(raw["budget"])
        return run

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
        self.store.set_switch(scope, off=off, by=by, reason=reason)
        if off and kind == "tenant" and all(e.tenant != name for e in self.store.events()):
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
        check_reader(reader)
        found = [
            event
            for event in self.store.events()
            if event.action_id == action_id and event.protected_ref is not None
        ]
        # Newest first. But once an action went stale that is how it ended, and a slower
        # attempt that was refused afterwards does not explain it.
        for event in sorted(
            reversed(found), key=lambda item: item.event_type != events.ACTION_STALE
        ):
            detail = self.store.protected(str(event.protected_ref), reader=reader, reason=reason)
            if "reason_code" in detail:
                return str(detail["reason_code"])
        raise ContractViolation(f"no recorded reason for {action_id}")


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
                status=ModelStatus.VALIDATED,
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


def _spec_problems(
    spec: AppSpec,
    registry: CapabilityRegistry,
    directory: FactDirectory,
    *,
    pack_facts: frozenset[str],
) -> list[str]:
    """Declarations that do not fit together, whatever the environment."""
    problems = [
        f"a rule needs fact {name!r} and no provider answers it"
        for name in sorted(pack_facts - directory.names())
    ]
    known = frozenset(spec.profile.labels.ids())
    for capability in registry.all():
        used = capability.labels.union(
            (out.label for out in capability.outputs if out.label),
            *(argument.accepts_labels for argument in capability.arguments),
        )
        if used - known:
            problems.append(f"{capability.id} uses unknown labels {sorted(used - known)}")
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
    return needs.model_problems(card)


def _production_problems(
    spec: AppSpec,
    store: Store,
    signer: Signer,
    models: ModelCatalog,
    judge_model_id: str,
    today: date,
    *,
    judge_offline: bool,
) -> list[str]:
    """What the profile asks of a real deployment."""
    needs, problems = spec.profile.requirements, []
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
    if spec.use_case.review_by < today:
        problems.append(f"the use case was due for review by {spec.use_case.review_by}")
    return problems
