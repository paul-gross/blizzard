"""``DependencyService`` over the real hub store (component tier).

The unit tier (``tests/unit/hub/domain/chunk/test_dependencies_service.py``) proves the service consults nothing
about the prerequisite beyond its id, against a fake. This file drives the same verb over
a wired hub with a genuinely ``done`` prerequisite, so the acceptance case rests on the
production path rather than on the fake's silence."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from tests.support.acts import person
from tests.support.scaffolding import HubHarness, build_hub, claim_route, hub_scoped, ingest
from winter_fleet.hub.domain.chunk.dependencies import (
    DependencyService,
    NoStandingDependencyToRelease,
    PrerequisiteIsEphemeral,
    PrerequisiteScope,
)
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.chunk.model import DependencyEdge
from winter_fleet.hub.domain.chunk.ports.dependencies import IReadChunkDependenciesRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.operations.complete import CompleteService
from winter_fleet.hub.domain.operations.delete import DeleteService
from winter_fleet.hub.domain.operations.queue import GroupService
from winter_fleet.hub.domain.operations.stop import StopService
from winter_fleet.hub.store import schema as s


def _resolve(hub: HubHarness, chunk_id: str):
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    return chunk


def test_an_edge_onto_a_done_prerequisite_is_accepted_with_no_satisfaction_state_written(tmp_path: Path) -> None:
    """Satisfaction is never a column: a prerequisite that has actually reached
    ``done`` is an ordinary accepted edge, and the stored row records only the
    declaration and its release pair — nothing about whether the edge is met."""
    hub = build_hub(tmp_path)
    dependent_id = ingest(hub, [{"source": "default", "ref": "dependent"}], promote=False)
    prerequisite_id = ingest(hub, [{"source": "default", "ref": "prereq"}], promote=False)
    hub.default_adapter(CompleteService).complete(_resolve(hub, prerequisite_id), by=person("user:alice"))
    prerequisite_facts = hub.default_adapter(IReadChunkFactsRepository).load_facts(prerequisite_id)
    assert prerequisite_facts is not None
    assert prerequisite_facts.status().value == "done"

    edge = hub.default_adapter(DependencyService).declare(
        _resolve(hub, dependent_id), PrerequisiteScope(_resolve(hub, prerequisite_id).chunk_id), by=person("user:alice")
    )

    assert edge.prerequisite_chunk_id == prerequisite_id
    assert edge.standing is True
    with hub.engine.connect() as conn:
        rows = conn.execute(hub_scoped(select(s.chunk_dependencies))).mappings().all()
    assert len(rows) == 1
    # The tenant key is the store seam's, carried by every tenant-owned row; it is no satisfaction state.
    assert set(rows[0]) - {"tenant_id"} == {
        "dependency_id",
        "dependent_chunk_id",
        "prerequisite_chunk_id",
        "declared_at",
        "declared_by",
        "released_at",
        "released_by",
    }


def test_declaring_against_a_stopped_prerequisite_is_accepted(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    dependent_id = ingest(hub, [{"source": "default", "ref": "dependent"}], promote=False)
    prerequisite_id = ingest(hub, [{"source": "default", "ref": "prereq"}], promote=False)
    hub.default_adapter(StopService).stop(_resolve(hub, prerequisite_id), by=person("operator"))
    prerequisite_facts = hub.default_adapter(IReadChunkFactsRepository).load_facts(prerequisite_id)
    assert prerequisite_facts is not None
    assert prerequisite_facts.status().value == "stopped"

    edge = hub.default_adapter(DependencyService).declare(
        _resolve(hub, dependent_id), PrerequisiteScope(_resolve(hub, prerequisite_id).chunk_id), by=person("user:alice")
    )

    assert edge.standing is True
    assert [e.dependency_id for e in hub.default_adapter(IReadChunkDependenciesRepository).list_standing_edges()] == [
        edge.dependency_id
    ]


def _claimed_dependent_with_a_standing_edge(hub: HubHarness) -> tuple[str, DependencyEdge]:
    """A dependent claimed past a declared (met) edge onto a done prerequisite — running, edge standing."""
    dependent_id = ingest(hub, [{"source": "default", "ref": "dependent"}], promote=False)
    prerequisite_id = ingest(hub, [{"source": "default", "ref": "prereq"}], promote=False)
    hub.default_adapter(CompleteService).complete(_resolve(hub, prerequisite_id), by=person("operator"))
    edge = hub.default_adapter(DependencyService).declare(
        _resolve(hub, dependent_id), PrerequisiteScope(_resolve(hub, prerequisite_id).chunk_id), by=person("operator")
    )
    claim_route(hub, dependent_id)
    return dependent_id, edge


@pytest.mark.parametrize("paused", [False, True], ids=["running", "paused"])
def test_releasing_an_edge_has_no_status_window_on_the_dependent(tmp_path: Path, paused: bool) -> None:
    hub = build_hub(tmp_path)
    dependent_id, edge = _claimed_dependent_with_a_standing_edge(hub)
    if paused:
        assert hub.client.post(f"/api/fleet/chunks/{dependent_id}/pause").status_code == 202
    facts = hub.default_adapter(IReadChunkFactsRepository).load_facts(dependent_id)
    assert facts is not None
    assert facts.status().value == ("paused" if paused else "running")

    released = hub.default_adapter(DependencyService).release(
        edge, dependent=_resolve(hub, dependent_id), by=person("operator")
    )

    assert released.released_by == "operator"
    assert hub.default_adapter(IReadChunkDependenciesRepository).list_standing_edges() == []


def test_a_second_release_of_the_same_pair_is_refused_and_the_first_release_stands(tmp_path: Path) -> None:
    """``released_at``/``released_by`` are set together, once: the standing edge is
    marked released one time, and a second release names no standing edge — the released
    row keeps the first release's stamp rather than taking a second."""
    hub = build_hub(tmp_path)
    dependent_id = ingest(hub, [{"source": "default", "ref": "dependent"}], promote=False)
    prerequisite_id = ingest(hub, [{"source": "default", "ref": "prereq"}], promote=False)
    dependent = _resolve(hub, dependent_id)
    prerequisite = _resolve(hub, prerequisite_id)
    edge = hub.default_adapter(DependencyService).declare(
        dependent, PrerequisiteScope(prerequisite.chunk_id), by=person("user:alice")
    )
    released = hub.default_adapter(DependencyService).release(edge, dependent=dependent, by=person("user:bob"))

    with pytest.raises(NoStandingDependencyToRelease):
        hub.default_adapter(DependencyService).release(edge, dependent=dependent, by=person("user:carol"))

    with hub.engine.connect() as conn:
        rows = conn.execute(hub_scoped(select(s.chunk_dependencies))).mappings().all()
    assert len(rows) == 1
    assert rows[0]["released_by"] == "user:bob"
    assert rows[0]["released_at"] == released.released_at


def test_declaring_against_a_dependent_deleted_after_resolution_is_refused(tmp_path: Path) -> None:
    """The interleaving the shared claim lock produces: a delete lands between the
    caller's resolve and this declare's hold of the lock, so ``load_facts`` reads ``None``
    — refuse, rather than fall back to a synthetic status."""
    hub = build_hub(tmp_path)
    dependent_id = ingest(hub, [{"source": "default", "ref": "dependent"}], promote=False)
    prerequisite_id = ingest(hub, [{"source": "default", "ref": "prereq"}], promote=False)
    dependent = _resolve(hub, dependent_id)
    prerequisite = _resolve(hub, prerequisite_id)

    hub.default_adapter(DeleteService).delete(dependent, by=person("operator"))

    with pytest.raises(ChunkNotFound):
        hub.default_adapter(DependencyService).declare(
            dependent, PrerequisiteScope(prerequisite.chunk_id), by=person("user:alice")
        )

    assert hub.default_adapter(IReadChunkDependenciesRepository).list_standing_edges() == []


def test_declaring_against_a_prerequisite_deleted_after_resolution_is_refused(tmp_path: Path) -> None:
    """The prerequisite's own half of the round-2 window: a resolved-live ``Chunk``
    goes stale when a delete lands before this declare's hold of the lock, so the
    service must re-derive its ephemerality itself, under the lock."""
    hub = build_hub(tmp_path)
    dependent_id = ingest(hub, [{"source": "default", "ref": "dependent"}], promote=False)
    prerequisite_id = ingest(hub, [{"source": "default", "ref": "prereq"}], promote=False)
    dependent = _resolve(hub, dependent_id)
    prerequisite = _resolve(hub, prerequisite_id)

    hub.default_adapter(DeleteService).delete(prerequisite, by=person("operator"))

    with pytest.raises(PrerequisiteIsEphemeral) as exc_info:
        hub.default_adapter(DependencyService).declare(
            dependent, PrerequisiteScope(prerequisite.chunk_id), by=person("user:alice")
        )

    assert exc_info.value.chunk_id == prerequisite_id
    assert hub.default_adapter(IReadChunkDependenciesRepository).list_standing_edges() == []


def test_declaring_against_a_prerequisite_grouped_away_after_resolution_is_refused(tmp_path: Path) -> None:
    """``GroupService`` takes no claim lock at all, so this window is wider than the
    deleted-prerequisite case above, not narrower — the same re-derived read must
    still catch a resolved-live prerequisite grouped away underneath it."""
    hub = build_hub(tmp_path)
    dependent_id = ingest(hub, [{"source": "default", "ref": "dependent"}], promote=False)
    prerequisite_id = ingest(hub, [{"source": "default", "ref": "prereq"}], promote=False)
    survivor_id = ingest(hub, [{"source": "default", "ref": "survivor"}], promote=False)
    dependent = _resolve(hub, dependent_id)
    prerequisite = _resolve(hub, prerequisite_id)

    hub.default_adapter(GroupService).group(survivor_id, [prerequisite_id], by=person())

    with pytest.raises(PrerequisiteIsEphemeral) as exc_info:
        hub.default_adapter(DependencyService).declare(
            dependent, PrerequisiteScope(prerequisite.chunk_id), by=person("user:alice")
        )

    assert exc_info.value.chunk_id == prerequisite_id
    assert hub.default_adapter(IReadChunkDependenciesRepository).list_standing_edges() == []
