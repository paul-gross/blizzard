"""A worker's artifact read and write rules, pinned by value — no hub, no store, no client.

Which scopes a worker may write, which carry a producing node, which kinds carry content,
and resolving a read by name across node, graph, and system scope.
"""

from __future__ import annotations

import pytest

from winter_fleet.foundation.artifacts import ArtifactKind, ArtifactScope
from winter_fleet.runner.lifecycle.artifacts import (
    ArtifactAmbiguous,
    ArtifactEpochNotHeld,
    ArtifactNotFound,
    ArtifactRead,
    ArtifactReadContradiction,
    carries_content,
    has_producing_node,
    read_only_reason,
    refuse_epochs_outside_node,
    series_newest_first,
)
from winter_fleet.wire.chunk import ArtifactView
from winter_fleet.wire.envelope import WorkerArtifact


def _node(node_name: str, name: str = "plan", epoch: int = 1) -> WorkerArtifact:
    return WorkerArtifact(
        scope=ArtifactScope.NODE, name=name, kind=ArtifactKind.ASSET, node_name=node_name, epoch=epoch
    )


_GRAPH = WorkerArtifact(scope=ArtifactScope.GRAPH, name="plan", kind=ArtifactKind.ASSET, content="g")
_SYSTEM = WorkerArtifact(scope=ArtifactScope.SYSTEM, name="plan", kind=ArtifactKind.ASSET, content="s")


def test_graph_and_system_scopes_read_only() -> None:
    assert read_only_reason(ArtifactScope.NODE) is None
    assert read_only_reason(ArtifactScope.GRAPH) == "a graph's declarations are baked at mint"
    assert read_only_reason(ArtifactScope.SYSTEM) == "a system artifact is published by Winter Fleet itself"


def test_only_node_scope_has_a_producing_node() -> None:
    assert [s for s in ArtifactScope if has_producing_node(s)] == [ArtifactScope.NODE]


def test_git_commit_kind_carries_no_content() -> None:
    assert carries_content(ArtifactKind.ASSET)
    assert not carries_content(ArtifactKind.GIT_COMMIT)


@pytest.mark.parametrize("scope", [ArtifactScope.GRAPH, ArtifactScope.SYSTEM])
def test_node_with_nodeless_scope_contradicts(scope: ArtifactScope) -> None:
    with pytest.raises(ArtifactReadContradiction) as refused:
        ArtifactRead(name="plan", graph_id="gr_1", node="build", scope=scope).validate()
    assert str(refused.value) == (
        f"--node 'build' cannot narrow {scope.value} scope — only node scope has a producing node; "
        f"drop one of --node / --scope {scope.value}"
    )


def test_node_with_node_scope_or_no_scope_is_no_contradiction() -> None:
    ArtifactRead(name="plan", graph_id="gr_1", node="build", scope=ArtifactScope.NODE).validate()
    ArtifactRead(name="plan", graph_id="gr_1", node="build").validate()


@pytest.mark.parametrize(
    ("node", "scope", "searched"),
    [
        (None, None, (True, True, True)),
        ("build", None, (True, False, False)),
        (None, ArtifactScope.NODE, (True, False, False)),
        (None, ArtifactScope.GRAPH, (False, True, False)),
        (None, ArtifactScope.SYSTEM, (False, False, True)),
    ],
)
def test_read_flags_exclude_graph_system(
    node: str | None, scope: ArtifactScope | None, searched: tuple[bool, bool, bool]
) -> None:
    read = ArtifactRead(name="plan", graph_id="gr_1", node=node, scope=scope)
    assert (read.searches_node(), read.searches_graph(), read.searches_system()) == searched


def test_read_one_candidate_resolves() -> None:
    assert ArtifactRead(name="plan", graph_id="gr_1").resolve([_GRAPH]) == _GRAPH


@pytest.mark.parametrize(
    ("node", "scope", "detail"),
    [
        (
            None,
            None,
            "no artifact 'plan' for this node-step, nor pinned for its mint 'gr_1', nor a published system artifact",
        ),
        ("build", None, "no artifact 'plan' from node 'build' for this node-step"),
        (None, ArtifactScope.NODE, "no artifact 'plan' for this node-step"),
        (None, ArtifactScope.GRAPH, "no graph-scoped artifact 'plan' pinned for this lease's mint 'gr_1'"),
        (None, ArtifactScope.SYSTEM, "no system artifact 'plan'"),
    ],
)
def test_read_none_not_found(node: str | None, scope: ArtifactScope | None, detail: str) -> None:
    with pytest.raises(ArtifactNotFound) as refused:
        ArtifactRead(name="plan", graph_id="gr_1", node=node, scope=scope).resolve([])
    assert str(refused.value) == detail


@pytest.mark.parametrize("older_first", [True, False])
def test_read_several_nodes_resolves_to_the_newest_epoch(older_first: bool) -> None:
    older, newer = _node("a", epoch=3), _node("b", epoch=7)
    candidates = [older, newer] if older_first else [newer, older]
    assert ArtifactRead(name="plan", graph_id="gr_1").resolve(candidates) == newer


def test_read_with_node_given_resolves_that_nodes_entry() -> None:
    assert ArtifactRead(name="plan", graph_id="gr_1", node="a").resolve([_node("a", epoch=3)]).node_name == "a"


def test_read_node_epoch_tie_keeps_the_first_candidate() -> None:
    first, second = _node("a", epoch=4), _node("b", epoch=4)
    assert ArtifactRead(name="plan", graph_id="gr_1").resolve([first, second]) == first


def test_read_across_scopes_names_the_newest_producer_and_offers_only_scope() -> None:
    with pytest.raises(ArtifactAmbiguous) as refused:
        ArtifactRead(name="plan", graph_id="gr_1").resolve([_node("a", epoch=3), _node("b", epoch=7), _SYSTEM])
    assert refused.value.labels == ("node b", "system")
    assert refused.value.levers == ("--scope",)
    assert str(refused.value) == (
        "artifact 'plan' is ambiguous — found for: node b, system (pass --scope to disambiguate)"
    )


def test_read_graph_and_system_collision_offers_only_scope() -> None:
    with pytest.raises(ArtifactAmbiguous) as refused:
        ArtifactRead(name="plan", graph_id="gr_1").resolve([_GRAPH, _SYSTEM])
    assert refused.value.levers == ("--scope",)


def test_epoch_picks_that_entry_of_the_series() -> None:
    series = [_node("verify", epoch=9), _node("verify", epoch=5)]
    assert ArtifactRead(name="plan", graph_id="gr_1", epoch=5).resolve(series) == series[1]


def test_epoch_narrows_to_node_scope() -> None:
    read = ArtifactRead(name="plan", graph_id="gr_1", epoch=5)
    assert (read.searches_node(), read.searches_graph(), read.searches_system()) == (True, False, False)


def test_a_same_epoch_two_node_tie_keeps_the_first() -> None:
    series = [_node("build", epoch=5), _node("verify", epoch=5)]
    assert ArtifactRead(name="plan", graph_id="gr_1", epoch=5).resolve(series) == series[0]


@pytest.mark.parametrize(
    ("node", "epochs", "detail"),
    [
        ("verify", (5, 9, 5), "artifact 'plan' from node 'verify' holds no epoch 7 — it holds epochs 9, 5"),
        (None, (5,), "artifact 'plan' holds no epoch 7 — it holds epoch 5"),
    ],
)
def test_an_unheld_epoch_names_the_held_ones_newest_first(
    node: str | None, epochs: tuple[int, ...], detail: str
) -> None:
    with pytest.raises(ArtifactEpochNotHeld) as refused:
        ArtifactRead(name="plan", graph_id="gr_1", node=node, epoch=7).resolve(
            [_node("verify", epoch=e) for e in epochs]
        )
    assert str(refused.value) == detail


def test_an_epoch_read_of_an_empty_series_is_not_found() -> None:
    with pytest.raises(ArtifactNotFound) as refused:
        ArtifactRead(name="plan", graph_id="gr_1", epoch=7).resolve([])
    assert str(refused.value) == "no artifact 'plan' for this node-step"


@pytest.mark.parametrize("scope", [ArtifactScope.GRAPH, ArtifactScope.SYSTEM])
def test_epoch_with_a_scope_without_epochs_contradicts(scope: ArtifactScope) -> None:
    with pytest.raises(ArtifactReadContradiction) as refused:
        ArtifactRead(name="plan", graph_id="gr_1", scope=scope, epoch=5).validate()
    assert str(refused.value) == (
        f"--epoch 5 cannot narrow {scope.value} scope — only node scope has epochs; "
        f"drop one of --epoch / --scope {scope.value}"
    )


@pytest.mark.parametrize("scope", [None, ArtifactScope.NODE])
def test_listing_every_epoch_is_allowed_where_node_scope_is_read(scope: ArtifactScope | None) -> None:
    refuse_epochs_outside_node(scope)


@pytest.mark.parametrize("scope", [ArtifactScope.GRAPH, ArtifactScope.SYSTEM])
def test_listing_every_epoch_of_a_scope_without_epochs_is_refused(scope: ArtifactScope) -> None:
    with pytest.raises(ArtifactReadContradiction) as refused:
        refuse_epochs_outside_node(scope)
    assert str(refused.value) == (
        f"--all-epochs cannot include {scope.value} scope — only node scope has epochs; "
        f"drop one of --all-epochs / --scope {scope.value}"
    )


def _entry(content: str, *, node: str = "verify", epoch: int = 5, produced_at: str | None = None) -> ArtifactView:
    return ArtifactView(
        key=f"{node}.plan.{epoch}",
        kind=ArtifactKind.ASSET,
        name="plan",
        node_id=f"nd_{node}",
        node_name=node,
        epoch=epoch,
        produced_at=produced_at,
        content=content,
    )


def test_a_series_keeps_the_first_entry_of_a_repeated_key_newest_first() -> None:
    served = [_entry("round-1"), _entry("round-2", epoch=9), _entry("round-2 duplicate", epoch=9)]
    assert [e.content for e in series_newest_first(served)] == ["round-2", "round-1"]


def test_a_shared_epoch_orders_by_production_time_unstated_oldest() -> None:
    served = [_entry("unstated"), _entry("stated", node="build", produced_at="2026-07-21T12:00:00+00:00")]
    assert [e.content for e in series_newest_first(served)] == ["stated", "unstated"]
