"""``decide_ingest`` and its parts (unit tier) — what an ingest decides, pinned by value: no
repository, no clock."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tests.support.scaffolding import make_graph
from winter_fleet.hub.domain.chunk.ingest import (
    EmptyIngest,
    IngestConflict,
    IngestSourceNotLinked,
    decide_ingest,
    ingest_work_refs,
    require_unheld,
)
from winter_fleet.hub.domain.chunk.model import WorkRef
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.urgency.model import UrgencyId

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_A = WorkRef(source="forge", ref="1")
_B = WorkRef(source="forge", ref="2")
_A_ELSEWHERE = WorkRef(source="tracker", ref="1")
_GRAPH = make_graph("gr_1", "default")
_PROJECT = ProjectId("proj_one")
_URGENCY = UrgencyId("urg_one")


def test_an_empty_batch_is_refused() -> None:
    with pytest.raises(EmptyIngest):
        ingest_work_refs([])


def test_a_ref_named_twice_is_wrapped_once_in_first_seen_order() -> None:
    assert ingest_work_refs([_B, _A, _B, _A]) == [_B, _A]


def test_the_same_ref_under_another_source_is_a_distinct_item() -> None:
    assert ingest_work_refs([_A, _A_ELSEWHERE]) == [_A, _A_ELSEWHERE]


def test_unheld_pointers_pass() -> None:
    require_unheld([_A, _B], {})


def test_the_first_held_pointer_in_submitted_order_is_the_conflict() -> None:
    with pytest.raises(IngestConflict) as exc_info:
        require_unheld([_A, _B], {_B: "chk_holder_b", _A: "chk_holder_a"})
    assert (exc_info.value.pointer, exc_info.value.existing_chunk_id) == (_A, "chk_holder_a")


def test_decide_ingest_mints_one_chunk_over_the_collapsed_refs_at_the_given_instant() -> None:
    chunk = decide_ingest([_A, _B, _A], live_holders={}, graph=_GRAPH, project_id=_PROJECT, urgency_id=_URGENCY, at=_T0)

    assert chunk.work_refs == [_A, _B]
    assert chunk.graph_id == "gr_1"
    assert chunk.minted_at == _T0
    assert chunk.project_id == _PROJECT
    assert chunk.urgency_id == _URGENCY


def test_decide_ingest_refuses_an_empty_batch_before_any_holder() -> None:
    with pytest.raises(EmptyIngest):
        decide_ingest(
            [], live_holders={_A: "chk_holder"}, graph=_GRAPH, project_id=_PROJECT, urgency_id=_URGENCY, at=_T0
        )


def test_decide_ingest_refuses_a_batch_naming_a_held_pointer() -> None:
    with pytest.raises(IngestConflict) as exc_info:
        decide_ingest(
            [_A, _B], live_holders={_B: "chk_holder"}, graph=_GRAPH, project_id=_PROJECT, urgency_id=_URGENCY, at=_T0
        )
    assert exc_info.value.pointer == _B


class _Labels:
    """Renders a source key under a slug, as the work-source registry does once a source is renamed."""

    def source_label(self, source: str) -> str:
        return {"forge": "forge-core"}.get(source, source)

    def label(self, pointer: WorkRef) -> str:
        return f"{self.source_label(pointer.source)}#{pointer.ref}"


def test_a_labelled_conflict_names_the_pointer_by_its_current_label() -> None:
    with pytest.raises(IngestConflict) as exc_info:
        require_unheld([_A], {_A: "chk_holder"})

    labelled = exc_info.value.labelled(_Labels())

    assert str(labelled) == "pointer forge-core#1 already held by live chunk chk_holder"
    assert (labelled.pointer, labelled.existing_chunk_id) == (_A, "chk_holder")


def test_a_labelled_not_linked_refusal_names_the_source_by_its_current_label() -> None:
    refused = IngestSourceNotLinked("forge", _PROJECT).labelled(_Labels())

    assert str(refused) == f"source forge-core is not linked to project {_PROJECT}"
    assert refused.source == "forge"
