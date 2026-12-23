"""``blizzard hub chunk get`` and ``chunk list`` name a chunk some but not all of whose repos have landed: the count on
both, and on ``get`` the repos that landed."""

from __future__ import annotations

from typing import Any

from winter_fleet.hub.cli.chunk import ChunkDetailLines, ChunkListing
from winter_fleet.wire.chunk import ChunkDetail, ChunkSummary

_BODY: dict[str, Any] = {
    "chunk_id": "ch_1",
    "status": "delivering",
    "graph_id": "gr_1",
    "current_node_id": "n_park",
    "latest_epoch": 2,
}
_LANDED = [
    {"repo": "acme/one", "commit_hash": "sha-1", "url": None},
    {"repo": "acme/two", "commit_hash": "sha-2", "url": None},
]


def _detail(**fields: Any) -> list[str]:
    return list(ChunkDetailLines(ChunkDetail.model_validate(_BODY | fields)).lines())


def _row(**fields: Any) -> str:
    return ChunkListing([]).line(ChunkSummary.model_validate(_BODY | {"terminal": False, "promotable": False} | fields))


def test_get_counts_the_landed_repos_and_names_them() -> None:
    lines = _detail(landed=True, landed_count=2, landing_total=3, landed_repos=_LANDED)

    assert lines[1] == "  landed 2 of 3: acme/one, acme/two"


def test_get_prints_no_landing_line_before_any_repo_lands() -> None:
    assert not any("landed" in line for line in _detail(landed_count=0, landing_total=3))


def test_list_marks_a_partly_landed_chunk_with_its_count() -> None:
    assert _row(landed=True, landed_count=2, landing_total=3).endswith("  [landed 2 of 3]")


def test_list_leaves_a_chunk_with_none_or_all_landed_unmarked() -> None:
    assert "landed" not in _row(landed_count=0, landing_total=3)
    assert "landed" not in _row(landed=True, landed_count=3, landing_total=3)


def test_list_marks_a_chunk_that_ended_partly_landed_as_ended() -> None:
    row = _row(status="stopped", terminal=True, landed=True, landed_count=1, landing_total=2)

    assert row.endswith("  [landed 1 of 2, ended]")
