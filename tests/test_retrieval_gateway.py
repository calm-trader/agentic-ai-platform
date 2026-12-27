"""Retrieval decides who may see a chunk before it looks at the words."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from tests.protect_support import LABELS, NOW, PURPOSES, envelope, principal, vault

from causeway.contracts.delegation import Constraints, SignedDelegation
from causeway.contracts.identity import DataClass
from causeway.errors import ConfigurationError, DelegationExpired, SignatureInvalid
from causeway.knowledge import SHARED, Chunk, RetrievalGateway

PHI = frozenset({"phi"})


def chunk(name: str = "c", **changes: Any) -> Chunk:
    settings: dict[str, Any] = {
        "id": name,
        "text": "asthma inhaler guidance",
        "source_id": "S",
        "source_version": "1",
        "owner": "care",
        "classification": DataClass.INTERNAL,
        "updated_at": NOW,
        "tenant": "north",
    }
    return Chunk(**{**settings, **changes})


def chart(name: str = "chart", **changes: Any) -> Chunk:
    base = {"label": "phi", "subject": "pat-1", "purposes": frozenset({"treatment"})}
    return chunk(name, **{**base, **changes})


def gateway(*chunks: Chunk, **options: Any) -> RetrievalGateway:
    return RetrievalGateway(chunks, labels=LABELS, purposes=PURPOSES, **options)


def found(plane: RetrievalGateway, delegation: SignedDelegation, *labels: str) -> list[str]:
    result = plane._query(
        "asthma", delegation=delegation, allowed_labels=frozenset(labels), now=NOW
    )
    return [item.id for item in result.chunks]


def scoped(**bounds: Any) -> Constraints:
    return Constraints(**bounds)


CLAIM = scoped(resources=frozenset({"claim-1"}))


def test_plain_material_is_found() -> None:
    assert found(gateway(chunk(), chunk("ref", tenant=SHARED)), envelope()) == ["c", "ref"]
    assert found(gateway(chunk()), envelope(constraints=CLAIM)) == ["c"]


def test_another_tenant_is_neither_returned_nor_counted() -> None:
    plane = gateway(chunk(tenant="south"), chart(tenant="south"))
    result = plane._query("asthma", delegation=envelope(), now=NOW)
    assert result.chunks == () and result.withheld == 0


@pytest.mark.parametrize(
    ("hidden", "delegation"),
    [
        (chunk(entitlements=frozenset({"a", "b"})), envelope(principal("dana", "north", "a"))),
        (chunk(classification=DataClass.REGULATED), envelope()),
        (chunk(), envelope(constraints=scoped(data_classes=frozenset({"public"})))),
        (chunk(purposes=frozenset({"payment"})), envelope(purpose="treatment")),
        (chunk(purposes=frozenset({"referral"})), envelope(purpose="treatment")),
        (chunk(subject="pat-2"), envelope(subject="pat-1")),
        (chunk(subject="pat-1"), envelope()),
        (chunk(resource="claim-2"), envelope(constraints=CLAIM)),
        (chunk(subject="pat-1"), envelope(subject="pat-1", constraints=CLAIM)),
        (chart(), envelope(subject="pat-1")),  # labelled, and no label was allowed
    ],
)
def test_each_condition_alone_hides_a_chunk(hidden: Chunk, delegation: SignedDelegation) -> None:
    result = gateway(hidden)._query("asthma", delegation=delegation, now=NOW)
    assert result.chunks == ()
    assert result.withheld == 1


def test_a_labelled_chunk_needs_label_subject_and_purpose_together() -> None:
    plane = gateway(chart())
    assert found(plane, envelope(subject="pat-1"), "phi") == ["chart"]
    assert found(plane, envelope(subject="pat-1", purpose="referral"), "phi") == ["chart"]
    assert found(plane, envelope(subject="pat-1", purpose="payment"), "phi") == []
    assert found(plane, envelope(subject="pat-2"), "phi") == []
    assert found(plane, envelope(subject="pat-1"), "mrn") == []


def test_the_withheld_count_does_not_answer_questions() -> None:
    """If it moved with the query, a caller could probe hidden text word by word."""
    plane = gateway(chunk(text="melanoma confirmed", subject="pat-9"), chunk("open"))
    counts = {
        plane._query(word, delegation=envelope(), now=NOW).withheld
        for word in ("melanoma", "asthma", "nothing")
    }
    assert counts == {1}


def test_a_label_whose_existence_is_secret_is_never_counted() -> None:
    plane = gateway(chart(label="notes"), chart("other"))
    assert plane._query("asthma", delegation=envelope(), now=NOW).withheld == 1


def test_the_count_can_be_turned_off() -> None:
    result = gateway(chart(), report_withheld=False)._query("x", delegation=envelope(), now=NOW)
    assert result.withheld is None
    assert "withheld_count" not in result.as_state()


@pytest.mark.parametrize(
    "changes",
    [
        {"subject": None},
        {"purposes": frozenset()},
        {"tenant": "*"},
        {"label": "nonsense"},
        {"purposes": frozenset({"curiosity"})},
    ],
)
def test_a_badly_described_record_is_refused_at_ingest(changes: dict[str, Any]) -> None:
    with pytest.raises(ConfigurationError):
        gateway(chart(**changes))


def test_a_labelled_chunk_cannot_understate_its_class() -> None:
    result = gateway(chart(classification=DataClass.PUBLIC))._query(
        "asthma", delegation=envelope(subject="pat-1"), allowed_labels=PHI, now=NOW
    )
    assert result.chunks[0].classification is DataClass.REGULATED


def test_what_a_model_sees_is_masked() -> None:
    plane = gateway(chart(text="asthma, Dana Whitfield"), chunk(text="asthma leaflet 219-09-9999"))
    result = plane._query(
        "asthma", delegation=envelope(subject="pat-1"), allowed_labels=PHI, now=NOW
    )
    assert len(result.chunks) == 2
    masked = str(result.as_state(vault()))
    assert "Whitfield" not in masked and "219-09" not in masked
    assert "leaflet" in masked
    assert "Whitfield" not in str(result.as_state()) and "Whitfield" not in repr(result)


def test_an_envelope_must_be_live_and_authentic() -> None:
    late = NOW + timedelta(hours=1)
    with pytest.raises(DelegationExpired):
        gateway(chunk())._query("asthma", delegation=envelope(), now=late)

    def reject(_: SignedDelegation) -> None:
        raise SignatureInvalid("forged")

    with pytest.raises(SignatureInvalid):
        gateway(chunk(), check=reject)._query("asthma", delegation=envelope(), now=NOW)


def test_no_tenant_no_chunk() -> None:
    with pytest.raises(ConfigurationError, match="say whose document this is: tenant="):
        Chunk("c", "words", "s", "1", "care", DataClass.INTERNAL, NOW)
    with pytest.raises(ConfigurationError, match="tenant=SHARED"):
        chunk(tenant=" ")


def test_review_has_a_calendar_date() -> None:
    with pytest.raises(ConfigurationError, match="write reviewed_until=date"):
        chunk(reviewed_until=NOW)


def test_review_covers_one_public_source_for_this_tenant_and_purpose() -> None:
    from dataclasses import replace

    from causeway.errors import PolicyDenied

    page = chunk(classification=DataClass.PUBLIC, reviewed_until=NOW.date())
    request = {"tenant": "north", "purpose": "treatment", "now": NOW}
    assert gateway(page).reviewed(page.citation(), **request) == page.text
    for other in (
        replace(page, subject="pat-1"),
        replace(page, reviewed_until=None), replace(page, classification=DataClass.INTERNAL),
        replace(page, reviewed_until=NOW.date() - timedelta(days=1)),
        replace(page, entitlements=frozenset({"staff"})),
        replace(page, purposes=frozenset({"payment"})),
    ):
        with pytest.raises(PolicyDenied, match="cite one public page") as denied:
            gateway(other).reviewed(page.citation(), **request)
        assert denied.value.reason_code == "source_not_reviewed"
    with pytest.raises(PolicyDenied, match=r"cite a page returned by run.retrieve") as absent:
        gateway(replace(page, tenant="south")).reviewed(page.citation(), **request)
    assert absent.value.reason_code == "no_such_source"
    with pytest.raises(ConfigurationError, match="give each page a different id"):
        gateway(page, replace(page, text="Different terms"))


@pytest.mark.parametrize(("first", "second"), [
    ("north", "north"), (SHARED, "north"), ("north", SHARED), (SHARED, SHARED),
])
def test_one_citation_per_tenant(first: str, second: str) -> None:
    plane = gateway(chunk(tenant=first))
    with pytest.raises(ConfigurationError, match=r"S@1#c.*give each page a different id"):
        plane.ingest(chunk(tenant=second, text="Different terms"))
    assert found(plane, envelope()) == ["c"]


def test_disjoint_handbooks() -> None:
    plane = gateway(*(chunk(tenant=t, text=t, classification=DataClass.PUBLIC,
                            reviewed_until=NOW.date()) for t in ("north", "south")))
    for tenant in ("north", "south"):
        assert plane.reviewed("S@1#c", tenant=tenant, purpose="treatment", now=NOW) == tenant


def test_direct_query_marks_a_case_note(store: Any) -> None:
    from causeway.knowledge import MemoryScope
    from test_memory_plane import NOTES, approved, notes_desk

    desk = notes_desk(store)
    scope = MemoryScope.CASE
    run = desk.run(capabilities=NOTES, constraints=CLAIM)
    pages = desk.platform.retrieval
    pages.ingest(chunk(tenant=run.tenant, resource="claim-1"))
    assert pages._query("asthma", delegation=run.delegation, now=desk.now).chunks
    approved(desk, lambda: run.remember("review", "Check dose", scope=scope, case_id="claim-1"))
    other = desk.run(subject="M-1002", constraints=CLAIM)
    assert other.recall("review", scope=scope, case_id="claim-1") is None
