"""The shared, persistence-free delivery projection."""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.delivery_read import DeliveryRead, DeliverySources
from winter_fleet.hub.domain.chunk.model import ChunkFacts, LandedRepos
from winter_fleet.hub.domain.chunk.no_code import current_no_code, no_code_marker
from winter_fleet.hub.domain.chunk.pr_markers import PrMarker


def marker(name: str, data: str, *, epoch: int = 1) -> StoredArtifact:
    return StoredArtifact(
        ArtifactKind.ASSET, name, data, None, None, f"art_{epoch}_{name}", "ch", "nd", "deliver", epoch
    )


def pr(name: str, data: str, *, epoch: int = 1) -> PrMarker:
    payload = json.loads(data)
    return PrMarker(name, epoch, payload["repo"], payload["number"], payload["url"])


def delivery_sources(
    markers: Sequence[StoredArtifact | PrMarker] = (), *, legacy_landed: dict[str, str] | None = None
) -> DeliverySources:
    """The sources the store would hand over: the PR markers parsed apart from the other markers."""
    return DeliverySources(
        markers=[m for m in markers if isinstance(m, StoredArtifact)],
        pr_markers=[m for m in markers if isinstance(m, PrMarker)],
        legacy_landed=legacy_landed or {},
    )


def test_partial_land_auto_prs_are_not_human_waits_and_use_each_repos_forge() -> None:
    view = DeliveryRead.of(
        ChunkFacts(minted=True),
        delivery_sources(
            markers=[
                pr("delivery-pr/acme/one", '{"repo":"acme/one","number":1,"url":"https://forge.one/acme/one/pull/1"}'),
                pr("delivery-pr/acme/two", '{"repo":"acme/two","number":2,"url":"https://forge.two/acme/two/pull/2"}'),
                marker("merged/acme/one", "merge-sha"),
            ]
        ),
    )
    assert [(p.repo, p.number) for p in view.open_prs] == [("acme/two", 2)]
    assert [p.repo for p in view.closed_prs] == ["acme/one"]
    assert view.awaiting_external_merge is False
    assert [(r.repo, r.commit_hash, r.url) for r in view.landed_repos] == [
        ("acme/one", "merge-sha", "https://forge.one/acme/one/commit/merge-sha")
    ]


def test_landed_repo_whose_pr_is_on_another_forge_origin_has_no_commit_link() -> None:
    sources = delivery_sources(
        markers=[
            pr("delivery-pr/acme/one", '{"repo":"acme/one","number":1,"url":"https://wrong/acme/other/pull/1"}'),
        ],
        legacy_landed={"acme/one": "merged-sha"},
    )
    view = DeliveryRead.of(ChunkFacts(minted=True), sources)
    assert view.open_prs == []
    assert [p.repo for p in view.closed_prs] == ["acme/one"]
    assert view.awaiting_external_merge is False
    assert view.landed_repos[0].url is None


def _forge_link(repo: str, sha: str) -> str | None:
    return f"https://code.acme.example/{repo}/commit/{sha}" if repo == "acme/one" else None


def test_a_landing_with_no_pr_links_through_the_commit_lookup() -> None:
    view = DeliveryRead.of(
        ChunkFacts(minted=True),
        delivery_sources(markers=[marker("merged/acme/one", "sha-1"), marker("merged/acme/two", "sha-2")]),
        commit_link=_forge_link,
    )
    assert [(r.repo, r.url) for r in view.landed_repos] == [
        ("acme/one", "https://code.acme.example/acme/one/commit/sha-1"),
        ("acme/two", None),
    ]


def test_a_pr_derived_commit_link_wins_over_the_lookup() -> None:
    view = DeliveryRead.of(
        ChunkFacts(minted=True),
        delivery_sources(
            markers=[
                pr("delivery-pr/acme/one", '{"repo":"acme/one","number":1,"url":"https://forge.one/acme/one/pull/1"}'),
                marker("merged/acme/one", "sha-1"),
            ]
        ),
        commit_link=_forge_link,
    )
    assert [r.url for r in view.landed_repos] == ["https://forge.one/acme/one/commit/sha-1"]


def test_authored_external_merge_marker_requires_a_still_open_pr() -> None:
    sources = delivery_sources(
        markers=[
            pr("delivery-pr/acme/one", '{"repo":"acme/one","number":3,"url":"http://forge/acme/one/pull/3"}'),
            marker("awaiting-external-merge", "human review"),
        ]
    )
    assert DeliveryRead.of(ChunkFacts(minted=True), sources).awaiting_external_merge
    landed = delivery_sources(sources.markers + sources.pr_markers, legacy_landed={"acme/one": "merge-sha"})
    assert not DeliveryRead.of(ChunkFacts(minted=True), landed).awaiting_external_merge


def test_external_wait_matches_open_pr_from_earlier_epoch() -> None:
    sources = delivery_sources(
        markers=[
            pr("delivery-pr/acme/one/3", '{"repo":"acme/one","number":3,"url":"http://forge/acme/one/pull/3"}'),
            marker("awaiting-external-merge/acme/one/3", "", epoch=2),
        ]
    )
    view = DeliveryRead.of(ChunkFacts(minted=True), sources)
    assert [p.number for p in view.open_prs] == [3]
    assert view.awaiting_external_merge


def test_landed_park_does_not_label_earlier_automatic_pr_as_a_human_wait() -> None:
    sources = delivery_sources(
        markers=[
            pr("delivery-pr/acme/auto/1", '{"repo":"acme/auto","number":1,"url":"http://forge/acme/auto/pull/1"}'),
            pr(
                "delivery-pr/acme/park/2",
                '{"repo":"acme/park","number":2,"url":"http://forge/acme/park/pull/2"}',
                epoch=2,
            ),
            marker("awaiting-external-merge", "", epoch=2),
            marker("awaiting-external-merge/acme/park/2", "", epoch=2),
            marker("merged/acme/park", "sha", epoch=2),
        ]
    )
    view = DeliveryRead.of(ChunkFacts(minted=True), sources)
    assert [p.repo for p in view.open_prs] == ["acme/auto"]
    assert not view.awaiting_external_merge


def test_legacy_wait_does_not_infer_an_earlier_epoch_pr() -> None:
    sources = delivery_sources(
        markers=[
            pr("delivery-pr/acme/one/3", '{"repo":"acme/one","number":3,"url":"http://forge/acme/one/pull/3"}'),
            marker("awaiting-external-merge", "", epoch=2),
        ]
    )
    assert not DeliveryRead.of(ChunkFacts(minted=True), sources).awaiting_external_merge


def test_replacement_pr_in_same_epoch_closes_first_reference_without_a_closure_fact() -> None:
    sources = delivery_sources(
        markers=[
            pr("delivery-pr/acme/one", '{"repo":"acme/one","number":3,"url":"http://forge/acme/one/pull/3"}'),
            pr("delivery-pr/acme/one/4", '{"repo":"acme/one","number":4,"url":"http://forge/acme/one/pull/4"}'),
        ]
    )
    view = DeliveryRead.of(ChunkFacts(minted=True), sources)
    assert [p.number for p in view.open_prs] == [4]
    assert [p.number for p in view.closed_prs] == [3]
    assert view.awaiting_external_merge is False


def test_old_external_merge_signal_does_not_label_a_later_auto_pr_as_human_wait() -> None:
    sources = delivery_sources(
        markers=[
            pr("delivery-pr/acme/one/3", '{"repo":"acme/one","number":3,"url":"http://forge/acme/one/pull/3"}'),
            marker("awaiting-external-merge", "human review"),
            pr(
                "delivery-pr/acme/one/4", '{"repo":"acme/one","number":4,"url":"http://forge/acme/one/pull/4"}', epoch=2
            ),
        ]
    )
    view = DeliveryRead.of(ChunkFacts(minted=True), sources)
    assert [p.number for p in view.open_prs] == [4]
    assert [p.number for p in view.closed_prs] == [3]
    assert view.awaiting_external_merge is False


def test_same_epoch_replacement_follows_write_order_not_artifact_id() -> None:
    """The later-written reference carries the lexically smaller id, as two ids minted in
    one millisecond can; the markers' given order is the write order and it decides."""
    earlier = pr("delivery-pr/acme/one/3", '{"repo":"acme/one","number":3,"url":"http://forge/acme/one/pull/3"}')
    later = pr("delivery-pr/acme/one/4", '{"repo":"acme/one","number":4,"url":"http://forge/acme/one/pull/4"}')
    view = DeliveryRead.of(ChunkFacts(minted=True), delivery_sources(markers=[earlier, later]))
    assert [p.number for p in view.open_prs] == [4]
    assert [p.number for p in view.closed_prs] == [3]


def test_landed_repos_keeps_the_newest_written_sha_per_repo() -> None:
    landed = LandedRepos.of(
        [
            marker("merged/acme/one", "old-sha"),
            marker("delivery-pr/acme/one", "{}"),
            marker("merged/acme/two", " two-sha\n"),
            marker("merged/acme/one", "new-sha", epoch=2),
        ]
    )
    assert landed.shas == {"acme/one": "new-sha", "acme/two": "two-sha"}
    assert landed.names == {"acme/one", "acme/two"}


def test_blank_marker_alone_is_no_landing_and_leaves_the_pr_open() -> None:
    view = DeliveryRead.of(
        ChunkFacts(minted=True),
        delivery_sources(
            markers=[
                pr("delivery-pr/acme/one/1", '{"repo":"acme/one","number":1,"url":"http://forge/acme/one/pull/1"}'),
                marker("merged/acme/one", ""),
                marker("merged/acme/two", "abc123"),
            ]
        ),
    )
    assert [r.repo for r in view.landed_repos] == ["acme/two"]
    assert [p.number for p in view.open_prs] == [1]
    assert view.closed_prs == []


def test_blank_marker_written_after_a_sha_leaves_the_earlier_sha_standing() -> None:
    landed = LandedRepos.of([marker("merged/acme/one", "sha-1"), marker("merged/acme/one", " \n", epoch=2)])
    assert landed.shas == {"acme/one": "sha-1"}
    assert landed.names == {"acme/one"}
    assert LandedRepos.of([marker("merged/acme/one", "")]).names == frozenset()


def test_blank_legacy_landed_entry_is_dropped() -> None:
    view = DeliveryRead.of(
        ChunkFacts(minted=True), delivery_sources(legacy_landed={"acme/one": "", "acme/two": "sha-2"})
    )
    assert [r.repo for r in view.landed_repos] == ["acme/two"]


def test_no_code_resolution_relegates_earlier_pr_to_history_without_inventing_a_landing() -> None:
    declaration = {
        "repo": "acme/one",
        "record": "re_one",
        "base_branch": "main",
        "branch": "feat/x",
        "commit": "submitted",
    }
    name, data = no_code_marker(declaration)
    view = DeliveryRead.of(
        ChunkFacts(minted=True),
        delivery_sources(
            markers=[
                pr("delivery-pr/acme/one/1", '{"repo":"acme/one","number":1,"url":"http://forge/acme/one/pull/1"}'),
                marker(name, data),
            ]
        ),
        [declaration],
    )
    assert view.open_prs == []
    assert [p.number for p in view.closed_prs] == [1]
    assert view.landed_repos == []
    assert not view.awaiting_external_merge


def test_a_later_pr_is_not_hidden_by_an_old_no_code_resolution() -> None:
    declaration = {
        "repo": "acme/one",
        "record": "re_one",
        "base_branch": "main",
        "branch": "feat/x",
        "commit": "submitted",
    }
    name, data = no_code_marker(declaration)
    view = DeliveryRead.of(
        ChunkFacts(minted=True),
        delivery_sources(
            markers=[
                marker(name, data),
                pr(
                    "delivery-pr/acme/one/2",
                    '{"repo":"acme/one","number":2,"url":"http://forge/acme/one/pull/2"}',
                    epoch=2,
                ),
            ]
        ),
        [declaration],
    )
    assert [p.number for p in view.open_prs] == [2]


@pytest.mark.parametrize("key", ["record", "base_branch", "branch", "commit", "repo"])
def test_obsolete_no_code_does_not_hide_pr(key: str) -> None:
    declaration = {
        "repo": "acme/one",
        "record": "re_one",
        "base_branch": "main",
        "branch": "feat/x",
        "commit": "submitted",
    }
    name, data = no_code_marker(declaration)
    sources = delivery_sources(
        markers=[
            pr("delivery-pr/acme/one/1", '{"repo":"acme/one","number":1,"url":"http://forge/acme/one/pull/1"}'),
            marker(name, data),
            marker("awaiting-external-merge", "wait"),
        ]
    )
    view = DeliveryRead.of(ChunkFacts(minted=True), sources, [{**declaration, key: "changed"}])
    assert [p.number for p in view.open_prs] == [1]
    assert view.awaiting_external_merge
    assert not view.landed_repos


def commit(repo: str, *, epoch: int = 1, branch: str = "feat/x") -> StoredArtifact:
    """A current ``git_commit`` declaration for ``repo``, named by the forge origin it was committed against."""
    return StoredArtifact(
        ArtifactKind.GIT_COMMIT,
        repo.rpartition("/")[2],
        f"{branch}:abc123",
        repo,
        f"https://forge.example/{repo}.git",
        f"art_{epoch}_{repo}_{branch}",
        "ch",
        "nd",
        "build",
        epoch,
    )


def _declared(*repos: str, markers: Sequence[StoredArtifact | PrMarker] = ()) -> DeliverySources:
    sources = delivery_sources(markers)
    return DeliverySources(
        markers=sources.markers, pr_markers=sources.pr_markers, commits=[commit(repo) for repo in repos]
    )


def _count(view: DeliveryRead) -> tuple[int, int]:
    return view.landing.landed, view.landing.total


def test_a_chunk_with_no_repo_landed_counts_none_of_its_declared_repos() -> None:
    view = DeliveryRead.of(ChunkFacts(minted=True), _declared("acme/one", "acme/two", "acme/three"))
    assert _count(view) == (0, 3)
    assert not view.landed


def test_a_chunk_with_some_repos_landed_counts_them_of_every_declared_repo_and_still_reads_landed() -> None:
    view = DeliveryRead.of(
        ChunkFacts(minted=True),
        _declared(
            "acme/one",
            "acme/two",
            "acme/three",
            markers=[
                marker("merged/acme/one", "sha-1"),
                marker("merged/acme/two", "sha-2"),
                pr(
                    "delivery-pr/acme/three", '{"repo":"acme/three","number":3,"url":"https://forge/acme/three/pull/3"}'
                ),
            ],
        ),
    )
    assert _count(view) == (2, 3)
    assert view.landed, "the wire's landed keeps meaning any repo landed"
    assert [p.repo for p in view.open_prs] == ["acme/three"]


def test_a_chunk_with_every_repo_landed_has_none_remaining() -> None:
    view = DeliveryRead.of(
        ChunkFacts(minted=True),
        _declared("acme/one", "acme/two", markers=[marker("merged/acme/one", "a"), marker("merged/acme/two", "b")]),
    )
    assert _count(view) == (2, 2)


def test_a_repo_resolved_as_needing_no_code_leaves_the_total_and_is_no_landing() -> None:
    declaration = {
        "repo": "acme/three",
        "record": "re_three",
        "base_branch": "main",
        "branch": "feat/x",
        "commit": "abc123",
    }
    name, data = no_code_marker(declaration)
    declarations = [
        {"repo": "acme/one", "record": "re_one", "base_branch": "main", "branch": "feat/x", "commit": "abc123"},
        {"repo": "acme/two", "record": "re_two", "base_branch": "main", "branch": "feat/x", "commit": "abc123"},
        declaration,
    ]
    landed_both = _declared(
        "acme/one",
        "acme/two",
        "acme/three",
        markers=[marker("merged/acme/one", "a"), marker("merged/acme/two", "b"), marker(name, data)],
    )
    view = DeliveryRead.of(ChunkFacts(minted=True), landed_both, declarations)
    assert _count(view) == (2, 2)

    landed_one = _declared(
        "acme/one", "acme/two", "acme/three", markers=[marker("merged/acme/one", "a"), marker(name, data)]
    )
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), landed_one, declarations)) == (1, 2)


def test_repos_compare_case_insensitively_and_a_landing_off_the_declaration_still_counts() -> None:
    view = DeliveryRead.of(
        ChunkFacts(minted=True),
        _declared("Acme/one", "acme/two", markers=[marker("merged/acme/one", "a"), marker("merged/acme/old", "c")]),
    )
    assert _count(view) == (2, 3)


def _with_legacy(sources: DeliverySources, legacy: dict[str, str]) -> DeliverySources:
    return DeliverySources(
        markers=sources.markers, pr_markers=sources.pr_markers, legacy_landed=legacy, commits=sources.commits
    )


def test_a_landing_recorded_only_as_a_fact_counts() -> None:
    view = DeliveryRead.of(
        ChunkFacts(minted=True, landed_repos=frozenset({"acme/one"})),
        _with_legacy(_declared("acme/one", "acme/two"), {"acme/one": "sha-1"}),
    )
    assert _count(view) == (1, 2)


def test_a_landing_fact_with_a_blank_revision_counts_as_no_landing() -> None:
    view = DeliveryRead.of(
        ChunkFacts(minted=True, landed_repos=frozenset({"acme/one"})),
        _with_legacy(_declared("acme/one", "acme/two"), {"acme/one": ""}),
    )
    assert _count(view) == (0, 2)


def _ownerless_commit(name: str, origin: str | None) -> StoredArtifact:
    return StoredArtifact(
        ArtifactKind.GIT_COMMIT, name, "feat/x:abc123", name, origin, f"art_1_{name}", "ch", "nd", "build", 1
    )


@pytest.mark.parametrize("origin", ["file:///srv/backend.git", None])
def test_a_repo_whose_origin_names_no_owner_is_the_landing_its_record_names(origin: str | None) -> None:
    sources = DeliverySources(
        markers=[marker("merged/acme/backend", "sha-1")], commits=[_ownerless_commit("backend", origin)]
    )
    view = DeliveryRead.of(ChunkFacts(minted=True), sources)
    assert _count(view) == (1, 1)


@pytest.mark.parametrize("origin", ["file:///srv/backend.git", None])
def test_an_ownerless_repo_not_yet_landed_still_counts_as_left(origin: str | None) -> None:
    sources = DeliverySources(
        markers=[marker("merged/acme/one", "sha-1")],
        commits=[commit("acme/one"), _ownerless_commit("backend", origin)],
    )
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), sources)) == (1, 2)


def test_a_no_code_marker_leaves_the_total_when_no_declaration_resolves() -> None:
    name, data = no_code_marker(
        {"repo": "acme/two", "record": "re_two", "base_branch": "main", "branch": "feat/x", "commit": "abc123"}
    )
    sources = _declared("acme/one", "acme/two", markers=[marker("merged/acme/one", "a"), marker(name, data)])
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), sources, [])) == (1, 1)


def test_a_no_code_marker_for_an_older_commit_does_not_leave_the_total() -> None:
    name, data = no_code_marker(
        {"repo": "acme/two", "record": "re_two", "base_branch": "main", "branch": "feat/x", "commit": "old"}
    )
    sources = _declared("acme/one", "acme/two", markers=[marker("merged/acme/one", "a"), marker(name, data)])
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), sources, [])) == (1, 2)


def test_a_repo_declared_on_two_branches_at_one_epoch_still_counts_as_left_to_land() -> None:
    sources = delivery_sources([marker("merged/acme/one", "sha-1")])
    view = DeliveryRead.of(
        ChunkFacts(minted=True),
        DeliverySources(
            markers=sources.markers,
            commits=[commit("acme/one"), commit("acme/two", branch="feat/a"), commit("acme/two", branch="feat/b")],
        ),
    )
    assert _count(view) == (1, 2)


def test_a_no_code_marker_for_a_branch_a_later_epoch_redeclared_does_not_leave_the_total() -> None:
    name, data = no_code_marker(
        {"repo": "acme/b", "record": "re_b", "base_branch": "main", "branch": "br", "commit": "1"}
    )
    first = StoredArtifact(
        ArtifactKind.GIT_COMMIT,
        "b",
        "br:1",
        "acme/b",
        "https://forge.example/acme/b.git",
        "art_b1",
        "ch",
        "nd",
        "build",
        1,
    )
    redeclared = StoredArtifact(
        ArtifactKind.GIT_COMMIT,
        "b",
        "br:2",
        "acme/b",
        "https://forge.example/acme/b.git",
        "art_b2",
        "ch",
        "nd",
        "build",
        2,
    )
    sources = DeliverySources(
        markers=[marker("merged/acme/a", "sha-a"), marker(name, data)],
        commits=[commit("acme/a"), first, redeclared],
    )
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), sources, [])) == (1, 2)


def test_a_landing_named_bare_is_the_one_declared_repo_sharing_its_name() -> None:
    sources = _declared("acme/one", "acme/two", markers=[marker("merged/one", "sha-1")])
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), sources)) == (1, 2)
    both = _declared("acme/one", markers=[marker("merged/one", "sha-1")])
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), both)) == (1, 1)


def test_a_bare_name_two_owners_share_stays_its_own_repo() -> None:
    sources = _declared("acme/one", "other/one", markers=[marker("merged/one", "sha-1")])
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), sources)) == (1, 3)


def test_an_ownerless_origin_keeps_the_owner_its_row_carries() -> None:
    commits = [
        StoredArtifact(
            ArtifactKind.GIT_COMMIT,
            "web",
            "feat/x:abc123",
            repo,
            f"file:///srv/{repo}.git",
            f"art_{i}",
            "ch",
            "nd",
            "build",
            1,
        )
        for i, repo in enumerate(("acme/web", "other/web"))
    ]
    sources = DeliverySources(markers=[marker("merged/acme/web", "sha-1")], commits=commits)
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), sources)) == (1, 2)


def test_a_no_code_marker_names_an_ownerless_commit_by_its_bare_name() -> None:
    name, data = no_code_marker(
        {"repo": "acme/backend", "record": "re_b", "base_branch": "main", "branch": "feat/x", "commit": "abc123"}
    )
    sources = DeliverySources(
        markers=[marker("merged/acme/one", "a"), marker(name, data)],
        commits=[commit("acme/one"), _ownerless_commit("backend", None)],
    )
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), sources, [])) == (1, 1)


def test_a_repo_both_landed_and_resolved_as_needing_no_code_is_no_landing() -> None:
    name, data = no_code_marker(
        {"repo": "acme/two", "record": "re_two", "base_branch": "main", "branch": "feat/x", "commit": "abc123"}
    )
    sources = _declared(
        "acme/one",
        "acme/two",
        markers=[marker("merged/acme/one", "a"), marker("merged/acme/two", "b"), marker(name, data)],
    )
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), sources, [])) == (1, 1)


def test_a_resolved_declaration_wins_over_a_marker_it_no_longer_matches() -> None:
    _, data = no_code_marker(
        {"repo": "acme/two", "record": "re_stale", "base_branch": "main", "branch": "feat/x", "commit": "abc123"}
    )
    declarations = [
        {"repo": repo, "record": f"re_{repo[-3:]}", "base_branch": "main", "branch": "feat/x", "commit": "abc123"}
        for repo in ("acme/one", "acme/two")
    ]
    sources = _declared("acme/one", "acme/two", markers=[marker("merged/acme/one", "a"), marker("no-code/stale", data)])
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), sources, declarations)) == (1, 2)


@pytest.mark.parametrize(
    "data",
    [
        "not json",
        '["acme/two", "feat/x", "abc123"]',
        '{"repo": 2, "branch": "feat/x", "commit": "abc123"}',
        '{"repo": "acme/two", "branch": null, "commit": "abc123"}',
        '{"repo": "", "branch": "feat/x", "commit": "abc123"}',
    ],
)
def test_a_no_code_marker_whose_payload_names_no_repo_branch_and_commit_holds_nothing(data: str) -> None:
    assert current_no_code([marker("no-code/bad", data)], [commit("acme/two")]) == []


def test_the_read_serves_the_repos_resolved_as_needing_no_code() -> None:
    name, data = no_code_marker(
        {"repo": "acme/two", "record": "re_two", "base_branch": "main", "branch": "feat/x", "commit": "abc123"}
    )
    sources = _declared("acme/one", "acme/two", markers=[marker(name, data)])
    assert DeliveryRead.of(ChunkFacts(minted=True), sources, []).no_code_repos == ("acme/two",)


def test_a_no_code_marker_whose_name_is_not_its_payloads_digest_holds_nothing() -> None:
    _, data = no_code_marker(
        {"repo": "acme/two", "record": "re_two", "base_branch": "main", "branch": "feat/x", "commit": "abc123"}
    )
    sources = _declared(
        "acme/one", "acme/two", markers=[marker("merged/acme/one", "a"), marker("no-code/tampered", data)]
    )
    view = DeliveryRead.of(ChunkFacts(minted=True), sources, [])
    assert (_count(view), view.no_code_repos) == ((1, 2), ())


def test_with_no_resolved_declaration_a_no_code_repo_leaves_its_earlier_pr_out_of_the_open_ones() -> None:
    name, data = no_code_marker(
        {"repo": "acme/two", "record": "re_two", "base_branch": "main", "branch": "feat/x", "commit": "abc123"}
    )
    sources = _declared(
        "acme/one",
        "acme/two",
        markers=[
            pr(
                "delivery-pr/acme/two/2",
                '{"repo":"acme/two","number":2,"url":"https://forge/acme/two/pull/2"}',
                epoch=1,
            ),
            marker(name, data, epoch=2),
        ],
    )
    view = DeliveryRead.of(ChunkFacts(minted=True), sources, [])
    assert view.open_prs == []
    assert [p.repo for p in view.closed_prs] == ["acme/two"]
    assert (view.no_code_repos, _count(view)) == (("acme/two",), (0, 1))


def test_a_bare_declared_name_is_the_one_qualified_declared_repo_sharing_it() -> None:
    sources = DeliverySources(
        markers=[marker("merged/acme/one", "sha-1")],
        commits=[commit("acme/one"), commit("acme/web"), _ownerless_commit("web", None)],
    )
    assert _count(DeliveryRead.of(ChunkFacts(minted=True), sources)) == (1, 2)
