"""Landed-commit links over a hand-built repository config: linked records only, retired ones standing until their
retirement (unit tier)."""

from __future__ import annotations

from datetime import timedelta

from tests.support.repo_configs import AT, PROJECT, config, forge, link, repository
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.forge.commit_links import LandedCommitLinks

_WIDGET = repository("widget")
_GADGET = repository("gadget", retired_at=AT + timedelta(days=1))
_GIZMO = repository("gizmo")


def _chunk(chunk_id: str, *, minted_days: int = 0, project: bool = True) -> Chunk:
    return Chunk(
        chunk_id=chunk_id,
        graph_id="gr_1",
        work_refs=[],
        minted_at=AT + timedelta(days=minted_days),
        project_id=PROJECT.project_id if project else None,
    )


def test_a_linked_record_links_its_commit_and_an_unlinked_one_does_not() -> None:
    read = config({PROJECT.project_id: [link(_WIDGET)]}, [_WIDGET, _GIZMO], [forge()])

    links = LandedCommitLinks().for_chunks([_chunk("ch_1"), _chunk("ch_none", project=False)], read)

    assert links["ch_1"]("acme/widget", "abc") == "http://forge.fixture/acme/widget/commit/abc"
    assert links["ch_1"]("acme/gizmo", "abc") is None
    assert links["ch_none"]("acme/widget", "abc") is None


def test_a_retired_record_links_a_chunk_minted_before_its_retirement_only() -> None:
    read = config({PROJECT.project_id: [link(_GADGET)]}, [_GADGET], [forge()])

    links = LandedCommitLinks().for_chunks([_chunk("ch_old"), _chunk("ch_new", minted_days=2)], read)

    assert links["ch_old"]("acme/gadget", "abc") == "http://forge.fixture/acme/gadget/commit/abc"
    assert links["ch_new"]("acme/gadget", "abc") is None
