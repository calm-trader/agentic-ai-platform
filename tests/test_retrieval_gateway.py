"""Retrieval decides who may see a chunk before it looks at the words."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from tests.protect_support import LABELS, NOW, PURPOSES, envelope, principal, vault

from causeway.contracts.delegation import Constraints, SignedDelegation
from causeway.contracts.identity import DataClass
from causeway.errors import ConfigurationError, DelegationExpired, SignatureInvalid
from causeway.knowledge import Chunk, RetrievalGateway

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
    result = plane.query(
        "asthma", delegation=delegation, allowed_labels=frozenset(labels), now=NOW
    )
    return [item.id for item in result.chunks]


def scoped(**bounds: Any) -> Constraints:
    return Constraints(**bounds)


CLAIM = scoped(resources=frozenset({"claim-1"}))


def test_plain_material_is_found() -> None:
    assert found(gateway(chunk(), chunk("ref", tenant="*")), envelope()) == ["c", "ref"]
    assert found(gateway(chunk()), envelope(constraints=CLAIM)) == ["c"]


def test_another_tenant_is_neither_returned_nor_counted() -> None:
    plane = gateway(chunk(tenant="south"), chart(tenant="south"))
    result = plane.query("asthma", delegation=envelope(), now=NOW)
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
    result = gateway(hidden).query("asthma", delegation=delegation, now=NOW)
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
        plane.query(word, delegation=envelope(), now=NOW).withheld
        for word in ("melanoma", "asthma", "nothing")
    }
    assert counts == {1}


def test_a_label_whose_existence_is_secret_is_never_counted() -> None:
    plane = gateway(chart(label="notes"), chart("other"))
    assert plane.query("asthma", delegation=envelope(), now=NOW).withheld == 1


def test_the_count_can_be_turned_off() -> None:
    result = gateway(chart(), report_withheld=False).query("x", delegation=envelope(), now=NOW)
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
    result = gateway(chart(classification=DataClass.PUBLIC)).query(
        "asthma", delegation=envelope(subject="pat-1"), allowed_labels=PHI, now=NOW
    )
    assert result.chunks[0].classification is DataClass.REGULATED


def test_what_a_model_sees_is_masked() -> None:
    plane = gateway(chart(text="asthma, Dana Whitfield"), chunk(text="asthma leaflet 219-09-9999"))
    result = plane.query(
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
        gateway(chunk()).query("asthma", delegation=envelope(), now=late)

    def reject(_: SignedDelegation) -> None:
        raise SignatureInvalid("forged")

    with pytest.raises(SignatureInvalid):
        gateway(chunk(), check=reject).query("asthma", delegation=envelope(), now=NOW)
