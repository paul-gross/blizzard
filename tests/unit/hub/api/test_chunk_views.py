"""A chunk read's branch links and repository targets over a hand-built repository config (unit tier)."""

from __future__ import annotations

from datetime import timedelta

from tests.support.repo_configs import AT, PROJECT, config, forge, link, repository
from winter_fleet.hub.api.chunk_views import branch_links, repository_target_views
from winter_fleet.hub.domain.artifact.model import GitCommitArtifact, Provenance, StoredArtifact
from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.projects.targets import BranchTarget
from winter_fleet.hub.forge.commit_links import LandedCommitLinks
from winter_fleet.wire.chunk import ChunkRepositoryTargetView

_WIDGET = repository("widget", retired_at=AT + timedelta(days=1))
_GIZMO = repository("gizmo", base_branch="develop")


def _chunk() -> Chunk:
    return Chunk(chunk_id="ch_1", graph_id="gr_1", work_refs=[], minted_at=AT, project_id=PROJECT.project_id)


def _commit(repo: str) -> tuple[StoredArtifact, GitCommitArtifact]:
    commit = GitCommitArtifact("art_1", repo, Provenance("ch_1", "build", 1), f"acme/{repo}", "feat/x", "abc")
    return StoredArtifact.of(commit, node_name="build"), commit


def test_a_retired_linked_record_standing_at_mint_links_its_branch_and_an_unlinked_one_does_not() -> None:
    link_of = branch_links(_chunk(), config({PROJECT.project_id: [link(_WIDGET)]}, [_WIDGET, _GIZMO], [forge()]))

    assert link_of(*_commit("widget")) == "http://forge.fixture/acme/widget/tree/feat/x"
    assert link_of(*_commit("gizmo")) is None


def test_repository_targets_render_a_captured_unlinked_repository_beside_the_live_ones() -> None:
    live = repository("gadget")
    captured = BranchTarget(_GIZMO.repository_id, "release", inherited=True, captured_at=AT)
    read = config({PROJECT.project_id: [link(live), link(_WIDGET)]}, [live, _WIDGET, _GIZMO])

    views = repository_target_views(_chunk(), {_GIZMO.repository_id: captured}, read)

    assert views == [
        ChunkRepositoryTargetView(
            repository_id=live.repository_id, repository_slug="gadget", base_branch="main", inherited=True
        ),
        ChunkRepositoryTargetView(
            repository_id=_GIZMO.repository_id,
            repository_slug="gizmo",
            base_branch="release",
            inherited=True,
            captured_at="2026-11-11T09:00:00+00:00",
        ),
    ]


def test_the_branch_link_and_the_landed_commit_link_resolve_a_record_through_one_forge() -> None:
    read = config({PROJECT.project_id: [link(_WIDGET)]}, [_WIDGET, _GIZMO], [forge()])

    branch = branch_links(_chunk(), read)(*_commit("widget"))
    commit = LandedCommitLinks().for_chunks([_chunk()], read)["ch_1"]("acme/widget", "abc")

    assert branch is not None and commit is not None
    assert branch.removesuffix("/tree/feat/x") == commit.removesuffix("/commit/abc")
