"""A no-code chunk's delivery declarations over a hand-built repository config: resolved among linked records, on the
captured branch before the live one (unit tier)."""

from __future__ import annotations

from datetime import timedelta

from tests.support.repo_configs import AT, PROJECT, config, forge, link, repository
from winter_fleet.hub.domain.artifact.model import AssetArtifact, GitCommitArtifact, Provenance, StoredArtifact
from winter_fleet.hub.domain.chunk.delivery_read import DeliverySources
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.delivery.declarations import declaring_chunks, delivery_declarations_for
from winter_fleet.hub.domain.projects.targets import BranchTarget

_WIDGET = repository("widget", retired_at=AT + timedelta(days=1))
_GIZMO = repository("gizmo")
_PROVENANCE = Provenance(chunk_id="ch_1", node_id="build", epoch=1)


def _chunk() -> Chunk:
    return Chunk(chunk_id="ch_1", graph_id="gr_1", work_refs=[], minted_at=AT, project_id=PROJECT.project_id)


def _sources(repo: str) -> dict[str, DeliverySources]:
    commit = GitCommitArtifact("art_1", repo, _PROVENANCE, f"acme/{repo}", "feat/x", "abc")
    marker = AssetArtifact("art_2", "no-code/done", _PROVENANCE, "")
    return {
        "ch_1": DeliverySources(
            markers=[StoredArtifact.of(marker, node_name="build")],
            commits=[StoredArtifact.of(commit, node_name="build")],
        )
    }


def test_a_chunk_with_no_no_code_marker_declares_nothing() -> None:
    sources = {"ch_1": DeliverySources(commits=_sources("widget")["ch_1"].commits)}

    assert declaring_chunks([_chunk()], sources) == []
    assert delivery_declarations_for([_chunk()], sources, config=config({}, []), captured={}) == {}


def test_a_retired_linked_record_declares_on_the_captured_branch() -> None:
    read = config({PROJECT.project_id: [link(_WIDGET, base_branch="next")]}, [_WIDGET], [forge()])
    captured = {"ch_1": {_WIDGET.repository_id: BranchTarget(_WIDGET.repository_id, "release", inherited=False)}}

    declared = delivery_declarations_for([_chunk()], _sources("widget"), config=read, captured=captured)

    assert [(entry["repo"], entry["base_branch"], entry["record"]) for entry in declared["ch_1"]] == [
        ("acme/widget", "release", _WIDGET.repository_id)
    ]


def test_a_captured_but_unlinked_record_declares_nothing() -> None:
    read = config({PROJECT.project_id: [link(_WIDGET)]}, [_WIDGET, _GIZMO], [forge()])
    captured = {"ch_1": {_GIZMO.repository_id: BranchTarget(_GIZMO.repository_id, "release", inherited=True)}}

    assert delivery_declarations_for([_chunk()], _sources("gizmo"), config=read, captured=captured) == {}
