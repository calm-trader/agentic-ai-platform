"""Retrieval that filters before it searches.

A model that has been shown a document has been shown it. Telling it to ignore the
document afterwards is a request, not access control. So the gateway first builds the
set of chunks this run may see, from the run's signed envelope, and only then
compares the query with their text. In 0.1 the order was the other way round, and
another tenant's matching documents were counted in the answer.

Labelled chunks stay out unless the caller names the labels it was approved for. The
normal way to read protected data is a registered capability, which the guard
authorizes and records.

Everything retrieved is untrusted input. A document is data, never policy.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from threading import Lock
from typing import TYPE_CHECKING, Any

from .. import strict
from ..canonical import CanonicalEncodingError, utc
from ..contracts.delegation import Delegation, SignedDelegation
from ..contracts.evidence import EventDomain
from ..contracts.identity import DataClass, Principal, same_subject
from ..contracts.labels import Fallback, LabelScheme
from ..contracts.purpose import PurposeRegistry
from ..contracts.store import EventDraft, Store
from ..errors import ConfigurationError, ContractViolation, PolicyDenied
from ..evidence import events
from ..policy.pack import _enough_reason
from ..protect.detect import format_problem, one_break
from ..protect.vault import WITHHELD, Path, TokenVault
from ..registry.models import ModelCard
from ..required import UNSET, missing
from .access import EnvelopeCheck, class_within, open_envelope

PageRule = Callable[[SignedDelegation, datetime], bool]
SHARED = "*"
"""The tenant of reference material every tenant may read."""


@dataclass(frozen=True, slots=True)
class Chunk:
    """One retrievable unit, with the provenance that makes it citable."""

    id: str
    text: str = field(repr=False)
    source_id: str
    source_version: str
    owner: str
    classification: DataClass
    updated_at: datetime
    entitlements: frozenset[str] = field(default_factory=frozenset)
    """Entitlements a caller must hold, all of them. Empty means everyone in the
    tenant. In 0.1 holding any one was enough."""
    tenant: str = field(kw_only=True)
    if not TYPE_CHECKING:
        tenant = UNSET
    tags: frozenset[str] = field(default_factory=frozenset)
    subject: str | None = None
    """The one person the text is about, when it is about one."""
    resource: str | None = None
    """The account, claim, deal or case it belongs to. Only a run that names it gets it."""
    label: str | None = None
    """The kind of protected data it holds."""
    purposes: frozenset[str] = field(default_factory=frozenset)
    """Purposes it may be used for, including any purpose beneath them. Empty means
    any purpose, which is not allowed for a labelled chunk."""

    reviewed_until: date | None = None
    read_via: str | None = None
    """The registered read that covers this entire page about a person."""

    def __post_init__(self) -> None:
        if not isinstance(self.tenant, str) or not self.tenant.strip():
            raise missing(
                f"chunk {self.id!r}", "say whose document this is: tenant='...', or tenant=SHARED"
            )
        for field_name, values in (("entitlements", self.entitlements), ("tags", self.tags),
                                   ("purposes", self.purposes)):
            strict.members(values, f"chunk.{field_name}", strict.text, kind=frozenset, empty=True)
        for name, part in (("source_id", self.source_id), ("source_version", self.source_version),
                           ("id", self.id)):
            strict.text(part, f"chunk.{name}")
            if "@" in part or "#" in part:
                raise ConfigurationError(f"chunk.{name}: reserved separator: leave out @ and #")
        strict.text(self.owner, "chunk.owner")
        strict.optional_text(self.text, "chunk.text")  # a blank page is a page
        for name in ("subject", "resource", "label", "read_via"):
            strict.optional(strict.text)(getattr(self, name), f"chunk.{name}")
        if not isinstance(self.classification, DataClass):
            raise ConfigurationError("chunk.classification: invalid class: use a DataClass")
        try:
            object.__setattr__(self, "updated_at", utc(self.updated_at))
        except CanonicalEncodingError as exc:
            raise ConfigurationError(
                "chunk.updated_at: invalid time: give an aware datetime"
            ) from exc
        if self.reviewed_until is not None and type(self.reviewed_until) is not date:
            raise ConfigurationError(
                f"chunk {self.id!r}: invalid date: write reviewed_until=date(year, month, day)"
            )

    def citation(self) -> str:
        """A short, stable citation string for use in answers and evidence."""
        return f"{self.source_id}@{self.source_version}#{self.id}"


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    """What a query returned.

    ``chunks`` holds text in clear, for trusted code. Give a model ``as_state``.
    """

    query: str = field(repr=False)
    chunks: tuple[Chunk, ...]
    withheld: int | None
    """How many impersonal tenant pages this run may not see, or ``None`` when the
    deployment does not say. It does not depend on the query. If it did, asking about
    one word at a time would reveal what the hidden documents contain."""
    purpose: str
    retrieved_at: datetime

    @property
    def citations(self) -> tuple[str, ...]:
        """Citations for everything returned."""
        return tuple(chunk.citation() for chunk in self.chunks)

    def labelled_state(self) -> tuple[dict[str, Any], dict[str, frozenset[str]]]:
        """State in clear, with the labels of each text, for ``ModelGateway``.

        The gateway decides what the particular model may see. Use this when a model is
        cleared for the data; use ``as_state`` for everything else.

        The query is not in it. It is the agent's own words, and the gateway would read it as
        text from a record: a right guess in it would come back as a token.
        """
        state: dict[str, Any] = {
            "sources": [
                {
                    "citation": chunk.citation(),
                    "owner": chunk.owner,
                    "classification": chunk.classification.value,
                    "updated_at": chunk.updated_at.isoformat(),
                    "text": chunk.text,
                }
                for chunk in self.chunks
            ],
        }
        if self.withheld is not None:
            state["withheld_count"] = self.withheld
        labels = {
            f"sources.{index}.text": frozenset({chunk.label})
            for index, chunk in enumerate(self.chunks)
            if chunk.label is not None
        }
        return state, labels

    def as_state(self, vault: TokenVault | None = None) -> dict[str, Any]:
        """The result as an uncleared model may see it, with provenance attached.

        Labelled text becomes a token. Without a vault there is nothing to issue one,
        so labelled text is left out. The query is the agent's own words, so a value in it
        that the agent was never shown stays as it is. A token would confirm the guess.
        """
        found, labels = self.labelled_state()
        state = {"query": self.query, **found}
        if vault is not None:
            shown: dict[str, Any] = vault.view(state, labels, written=is_query).data
            return shown
        for source, chunk in zip(state["sources"], self.chunks, strict=True):
            if chunk.label is not None:
                source["text"] = WITHHELD
        return state


def is_query(path: Path) -> bool:
    """Which part of ``as_state`` the agent wrote. For ``TokenVault.view``."""
    return path == ("query",)


class RetrievalGateway:
    """In-memory reference implementation.

    Matching is deliberately simple: the point of this module is the boundary, not the
    ranking. A deployment swaps the matcher for a real index and keeps the filter in
    front of it, as part of the index query.
    """

    def __init__(
        self,
        chunks: Iterable[Chunk] | None = None,
        *,
        labels: LabelScheme | None = None,
        purposes: PurposeRegistry | None = None,
        check: EnvelopeCheck | None = None,
        page_rule: Callable[[str, str, str | None], PageRule] | None = None,
        report_withheld: bool = True,
        store: Store | None = None,
        tag: Callable[[str, str], str] | None = None,
        authorize: Callable[[Principal], None] | None = None,
    ) -> None:
        """``report_withheld=False`` hides the count of chunks the run may not see.
        Chunks whose label is withheld from models are never counted either way."""
        self._labels = labels or LabelScheme()
        self._purposes = purposes
        self._check = check
        self._report_withheld = strict.boolean(report_withheld, "report_withheld")
        self._store = store
        self._tag = tag
        self._authorize = authorize
        self._rule = page_rule
        self._reads: dict[str, dict[str, PageRule]] = {}
        self._chunks: list[Chunk] = []
        self._pages: dict[str, dict[str, Chunk]] = {}
        self._lock = Lock()
        for chunk in chunks or ():
            self.ingest(chunk)

    def ingest(self, chunk: Chunk) -> None:
        """Add a chunk from a trusted source.

        A labelled or personal chunk must say whose it is. Refusing it here is better
        than discovering at query time that nobody can tell who may read it.
        """
        problems: list[str] = []
        if chunk.label is not None:
            minimum = self._labels.get(chunk.label).min_class
            if chunk.classification.rank < minimum.rank:
                chunk = replace(chunk, classification=minimum)
            if chunk.subject is None and chunk.resource is None:
                problems.append("a labelled chunk needs a subject or a resource")
            if not chunk.purposes:
                problems.append("a labelled chunk needs the purposes it may be used for")
        if chunk.tenant == SHARED and (chunk.label or chunk.subject or chunk.resource):
            problems.append("only unlabelled reference material may be shared by all tenants")
        if self._purposes is not None:
            for purpose in chunk.purposes:
                self._purposes.require(purpose)
        # What pasted text brings along is dropped. Anything else that nobody can see is not.
        text = re.sub("[\u00ad\u200b\u2060\ufeff]", "", one_break(chunk.text))
        if text != chunk.text:
            chunk = replace(chunk, text=text)
        problems += filter(None, map(format_problem, (text, chunk.citation())))
        if problems:
            raise ConfigurationError(f"chunk {chunk.id!r}: " + "; ".join(problems))
        rule = None
        if chunk.subject is not None:
            if self._rule is None or chunk.read_via is None:
                raise ConfigurationError(
                    "chunk.subject: no read policy: set read_via to a registered subject read"
                )
            rule = self._rule(chunk.read_via, chunk.subject, chunk.label)
        elif chunk.read_via is not None:
            raise ConfigurationError("chunk.read_via: missing subject: name the person")
        citation = chunk.citation()
        with self._lock:
            pages = self._pages.setdefault(citation, {})
            if chunk.tenant in pages or SHARED in pages or (chunk.tenant == SHARED and pages):
                raise ConfigurationError(
                    f"citation {citation!r}: two pages for one tenant: "
                    "give each page a different id or source_version and use "
                    "retrieval.withdraw to retire an old page"
                )
            if rule is not None and chunk.read_via is not None:
                self._reads.setdefault(chunk.tenant, {})[chunk.read_via] = rule
            pages[chunk.tenant] = chunk
            self._chunks.append(chunk)

    def withdraw(self, citation: str, *, person: Principal, reason: str) -> None:
        """Retire this citation for the person's tenant, including on other workers."""
        if self._store is None or self._tag is None or self._authorize is None:
            raise ContractViolation("withdraw: no operator record: use platform.retrieval")
        self._authorize(person)
        if not isinstance(reason, str) or not _enough_reason(reason):
            raise ContractViolation("withdraw: short reason: write at least four words")
        pages = self._pages.get(citation, {})
        if person.tenant not in pages and SHARED not in pages:
            raise ContractViolation("withdraw: unknown page: use its exact citation in this tenant")
        self._store.append(EventDraft(
            domain=EventDomain.RETRIEVAL, event_type=events.RETRIEVAL_WITHDRAWN,
            run_id=events.RETRIEVAL_WITHDRAWN, tenant=person.tenant, actor=person.id,
            payload={"page": events.page_tag(self._tag, person.tenant, citation)},
            protected={"citation": citation, "reason": reason},
        ))

    def _names(self, tenant: str, tags: Iterable[str]) -> dict[str, str]:
        """The citations behind the tags of a record, for the pages loaded here."""
        if self._tag is None or not (wanted := set(tags)):
            return {}
        known = {events.page_tag(self._tag, tenant, name): name for name in list(self._pages)}
        return {tag: known.get(tag, "a page that is no longer loaded") for tag in wanted}

    def _withdrawn(self, tenant: str) -> set[str]:
        if self._store is None or self._tag is None:
            return set()
        return {
            event.payload["page"]
            for event in self._store.events(run_id=events.RETRIEVAL_WITHDRAWN)
            if event.event_type == events.RETRIEVAL_WITHDRAWN and event.tenant == tenant
        }

    def reviewed(self, citation: str, *, tenant: str, purpose: str, now: datetime) -> str:
        return self.reviewed_page(citation, tenant=tenant, purpose=purpose, now=now).text

    def _current(self, chunk: Chunk, tenant: str, withdrawn: set[str]) -> bool:
        return (not withdrawn or not self._tag
                or events.page_tag(self._tag, tenant, chunk.citation()) not in withdrawn)

    def reviewed_page(self, citation: str, *, tenant: str, purpose: str, now: datetime) -> Chunk:
        """A reply channel has no clearance. Quote public reference material only."""
        pages = self._pages.get(citation, {})
        page = pages.get(tenant) or pages.get(SHARED)
        if page is None or page.subject is not None:
            raise PolicyDenied(
                "quotation: no such source: cite a page returned by run.retrieve",
                reason_code="no_such_source",
            )
        if (
            page.reviewed_until is not None
            and self._current(page, tenant, self._withdrawn(tenant))
            and page.reviewed_until >= now.astimezone(UTC).date()
            and page.classification is DataClass.PUBLIC and page.label is None
            and page.resource is None and not page.entitlements
            and (not page.purposes or any(self._covers(p, purpose) for p in page.purposes))
        ):
            return page
        raise PolicyDenied(
            "quotation: no current public review: cite one public page with reviewed_until set",
            reason_code="source_not_reviewed",
        )

    def _prepare(
        self,
        text: str,
        *,
        delegation: SignedDelegation,
        allowed_labels: frozenset[str] = frozenset(),
        limit: int = 5,
        now: datetime | None = None,
        reader: ModelCard | None = None,
        declared: frozenset[str] | None = None,
    ) -> RetrievalResult:
        """Select candidate pages for trusted code. No charge, marks or delivery yet."""
        try:
            limit = strict.integer(1)(limit, "limit")
        except ConfigurationError:
            raise ContractViolation("limit: invalid count: use a positive integer") from None
        terms = set(re.findall(r"[^\W_]+", _search_text(text)))
        if not terms:
            raise ContractViolation("query: no words: include a letter or number")
        for label in allowed_labels:
            self._labels.get(label)
        moment = now or datetime.now(UTC)
        body = open_envelope(delegation, self._check, moment)
        if self._purposes is not None:
            self._purposes.require(body.purpose)

        visible: list[Chunk] = []
        withheld = 0
        withdrawn = self._withdrawn(body.tenant)
        # Ask once per source for the signed subject, even on a miss. Neither the
        # number of pages nor their order determines which facts we ask for.
        with self._lock:
            rules = sorted(self._reads.get(body.tenant, {}).items())
            chunks_here = tuple(self._chunks)
        permitted = {name for name, rule in rules
                     if (declared is None or name in declared) and rule(delegation, moment)}
        for chunk in chunks_here:
            if chunk.subject is not None and chunk.read_via not in permitted:
                continue
            # Another tenant's chunk is not "withheld". It does not exist for this run.
            if chunk.tenant not in (SHARED, body.tenant):
                continue
            if not self._current(chunk, body.tenant, withdrawn):
                continue
            if self._permitted(chunk, body, allowed_labels) and self._may_read(reader, chunk):
                visible.append(chunk)
            elif self._countable(chunk):
                withheld += 1

        scored = [
            (sum(term in folded for term in terms), chunk)
            for chunk in visible if (folded := _search_text(chunk.text))
        ]
        matched = sorted(
            (pair for pair in scored if pair[0]), key=lambda pair: (-pair[0], pair[1].id)
        )
        chunks = tuple(chunk for _, chunk in matched[:limit])
        return RetrievalResult(
            query=text,
            chunks=chunks,
            withheld=withheld if self._report_withheld else None,
            purpose=body.purpose,
            retrieved_at=moment,
        )

    def _independent(self, chunk: Chunk) -> bool:
        """Only a label's own minimum is already covered by its clearance."""
        return (chunk.label is None
                or chunk.classification != self._labels.get(chunk.label).min_class)

    def _read_class(self, chunks: Iterable[Chunk]) -> DataClass:
        return max((c.classification for c in chunks if self._independent(c)),
                   key=lambda level: level.rank, default=DataClass.PUBLIC)

    def _may_read(self, reader: ModelCard | None, chunk: Chunk) -> bool:
        if reader is None:
            return True
        labels = (frozenset({chunk.label}) if chunk.label and not self._independent(chunk)
                  else frozenset[str]())
        return reader.allows_class(chunk.classification, labels) or (
            chunk.classification is DataClass.PUBLIC
            and reader.allows_class(DataClass.INTERNAL, labels)
        )

    def _permitted(
        self, chunk: Chunk, body: Delegation, allowed_labels: frozenset[str]
    ) -> bool:
        """Every condition must hold. None of them looks at the text or the query."""
        if chunk.label is not None and chunk.label not in allowed_labels:
            return False
        if not class_within(body, chunk.classification, default=self._ceiling(chunk)):
            return False
        if not chunk.entitlements <= body.principal.entitlements:
            return False
        if chunk.purposes and not any(
            self._covers(purpose, body.purpose) for purpose in chunk.purposes
        ):
            return False
        # A run about nobody in particular gets nobody's records.
        if chunk.subject is not None and not same_subject(body.subject, chunk.subject):
            return False
        resources = body.constraints.resources
        if chunk.resource is not None:
            # The same for a case or an account: a run that names none gets none.
            return resources is not None and chunk.resource in resources
        # Reference material belongs to no resource. A record without one is a gap.
        return resources is None or (chunk.label is None and chunk.subject is None)

    def _ceiling(self, chunk: Chunk) -> DataClass:
        """The class an envelope that names none may reach.

        An allowed label is a more exact statement than a class, so it lifts the cap.
        """
        return DataClass.REGULATED if chunk.label is not None else DataClass.CONFIDENTIAL

    def _covers(self, permitted: str, wanted: str) -> bool:
        if self._purposes is None:
            return permitted == wanted
        return self._purposes.may_narrow(permitted, wanted)

    def _countable(self, chunk: Chunk) -> bool:
        """Only this tenant's own chunks, and none whose existence is the secret."""
        if chunk.tenant == SHARED or chunk.subject is not None:
            return False
        return (
            chunk.label is None or self._labels.get(chunk.label).fallback is not Fallback.WITHHOLD
        )


def _search_text(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()
