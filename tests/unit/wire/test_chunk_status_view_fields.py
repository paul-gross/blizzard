"""``ChunkStatusView``/``ChunkDecisionStatusView`` are narrowed projections of
``ChunkDetail``/``DecisionView`` (unit tier) — shared fields carry the same
type annotation except where the status projection has a different contract."""

from __future__ import annotations

from winter_fleet.wire.chunk import ChunkDecisionStatusView, ChunkDetail, ChunkStatusView
from winter_fleet.wire.decision import DecisionView


def test_chunk_status_view_fields_match_chunk_detail_annotations() -> None:
    # `decision` is deliberately excluded: both carry a field by that name, but
    # `ChunkStatusView.decision` is the lean `ChunkDecisionStatusView` pinned against
    # `DecisionView` separately below, not against `ChunkDetail.decision` itself.
    # Status can lack the record during a deletion race; detail requires it.
    assert ChunkStatusView.model_fields["environments_wanted"].annotation == int | None
    assert ChunkDetail.model_fields["environments_wanted"].annotation is int
    shared = (set(ChunkStatusView.model_fields) & set(ChunkDetail.model_fields)) - {
        "decision",
        "environments_wanted",
    }
    assert "status" in shared and "latest_epoch" in shared and "cost" in shared  # sanity: not vacuous
    for name in shared:
        assert ChunkStatusView.model_fields[name].annotation == ChunkDetail.model_fields[name].annotation, name


def test_chunk_decision_status_view_fields_match_decision_view_annotations() -> None:
    shared = set(ChunkDecisionStatusView.model_fields) & set(DecisionView.model_fields)
    assert "decision_id" in shared and "resolved_choice" in shared and "transitioned" in shared  # sanity
    for name in shared:
        assert ChunkDecisionStatusView.model_fields[name].annotation == DecisionView.model_fields[name].annotation, name
