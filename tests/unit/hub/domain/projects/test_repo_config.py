"""A project's repository config in isolation — what it links, its live targets, and a chunk's effective targets over
it, captured-but-unlinked and retired records included (unit tier)."""

from __future__ import annotations

from datetime import timedelta

from tests.support.repo_configs import AT, PROJECT, config, link, repository
from winter_fleet.hub.domain.projects.repo_config import chunk_repository_targets
from winter_fleet.hub.domain.projects.targets import BranchTarget, TargetChunk

_WIDGET = repository("widget")
_RETIRED = repository("gadget", retired_at=AT + timedelta(days=1))
_UNLINKED = repository("gizmo", base_branch="develop")


def test_linked_records_are_those_a_project_links_not_the_extra_ones_read() -> None:
    read = config({PROJECT.project_id: [link(_WIDGET), link(_RETIRED)]}, [_WIDGET, _RETIRED, _UNLINKED])

    assert read.linked(PROJECT.project_id) == {_WIDGET.repository_id, _RETIRED.repository_id}
    assert read.linked(None) == frozenset()
    assert read.linked_records() == [_WIDGET, _RETIRED]


def test_a_retired_linked_record_has_no_live_target() -> None:
    read = config({PROJECT.project_id: [link(_WIDGET, base_branch="next"), link(_RETIRED)]}, [_WIDGET, _RETIRED])

    assert read.live(PROJECT.project_id) == {
        _WIDGET.repository_id: BranchTarget(_WIDGET.repository_id, "next", inherited=False)
    }
    assert read.live(None) == {}


def test_a_captured_target_on_an_unlinked_repository_is_rendered_with_its_record() -> None:
    captured = BranchTarget(_UNLINKED.repository_id, "release", inherited=True, captured_at=AT)
    read = config({PROJECT.project_id: [link(_WIDGET)]}, [_WIDGET, _UNLINKED])

    targets = chunk_repository_targets(
        TargetChunk("ch_1", PROJECT.project_id), {_UNLINKED.repository_id: captured}, read
    )

    assert targets == [
        (captured, _UNLINKED),
        (BranchTarget(_WIDGET.repository_id, "main", inherited=True), _WIDGET),
    ]


def test_a_chunk_with_no_project_has_only_its_captured_targets() -> None:
    captured = BranchTarget(_UNLINKED.repository_id, "release", inherited=True, captured_at=AT)

    targets = chunk_repository_targets(
        TargetChunk("ch_1", None), {_UNLINKED.repository_id: captured}, config({}, [_UNLINKED])
    )

    assert targets == [(captured, _UNLINKED)]
