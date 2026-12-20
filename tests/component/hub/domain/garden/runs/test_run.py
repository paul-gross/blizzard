"""``RunService`` against a real store — ``build_hub``'s
own full wiring, exercised through the tenant's ``RunService`` directly (no HTTP route
yet; adds one). Covers full, delta with a baseline, delta downgraded, an
override against a related scope, the routine's defaults reaching the chunk, the graph
pin, and the promote — the acceptance list the plan owes."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa

from tests.support.garden_delivery_world import add_op, garden_delivery_recorder, garden_delta
from tests.support.hub_node_artifacts import record_hub_asset
from tests.support.packaged_graphs import packaged_default_yaml
from tests.support.scaffolding import (
    HubHarness,
    build_hub,
    default_project,
    default_tenant,
    hub_scoped,
    hub_store_connections,
    project_record,
    stamp,
)
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.run_mode import RunMode
from winter_fleet.hub.documents import YAML_CODEC
from winter_fleet.hub.domain.chunk.model import WorkItemAuthor
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.hub.domain.garden.delivery.materialize import DeliveryOutcome
from winter_fleet.hub.domain.garden.routines import (
    Routine,
    RoutineAuthoring,
    RoutineGraphUnresolvedError,
    RoutineLifecycle,
    RoutineScopeMembership,
)
from winter_fleet.hub.domain.garden.run_context import IReadRunContextRepository
from winter_fleet.hub.domain.garden.runs.run import (
    RoutineRetiredError,
    RunService,
    ScopeNotRelatedError,
    ScopeRetiredError,
)
from winter_fleet.hub.domain.garden.scopes import IReadScopeRepository, Scope, ScopeLifecycle, ScopeRegistry, ScopeSlug
from winter_fleet.hub.domain.graph.authoring import DefaultGraphService
from winter_fleet.hub.domain.graph.lifecycle import GraphLifecycleService
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository
from winter_fleet.hub.graphs import PACKAGED
from winter_fleet.hub.graphs import PACKAGED as PACKAGED_GRAPHS
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.finding_store import FindingSetStore

_CTX = ChangeContext(actor="operator", door=Door.API)

_AUTHOR = WorkItemAuthor.user("usr_1")


def _default_graph(hub: HubHarness) -> Graph:
    return hub.default_adapter(DefaultGraphService).ensure_default(
        PACKAGED_GRAPHS.default.doc, definition_yaml=packaged_default_yaml()
    )


def _routine(
    hub: HubHarness,
    *,
    name: str = "gardening",
    slug: str | None = None,
    scope: str = "blizzard",
    model: list[str] | None = None,
    effort: str | None = None,
    harnesses: list[str] | None = None,
) -> tuple[Routine, Graph]:
    graph = _default_graph(hub)
    routine = hub.default_adapter(RoutineAuthoring).create(
        ctx=_CTX,
        slug=slug,
        name=name,
        graph_name=graph.name,
        default_scope_slug=ScopeSlug.parse(scope),
        default_model=model,
        default_effort=effort,
        default_harnesses=harnesses,
        project=project_record(hub, default_project(hub.engine)),
    )
    return routine, graph


def _default_scope(hub: HubHarness, routine: Routine) -> Scope:
    scope = hub.default_adapter(IReadScopeRepository).get(routine.project_id, routine.default_scope_slug)
    assert scope is not None
    return scope


def _work_item_count(hub: HubHarness) -> int:
    with hub.engine.connect() as conn:
        return conn.execute(hub_scoped(sa.select(sa.func.count()).select_from(s.work_items))).scalar_one()


def test_full_mode_mints_and_ingests_leaving_the_chunk_not_ready(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, _graph = _routine(hub)

    result = hub.default_adapter(RunService).run(
        routine,
        scope=_default_scope(hub, routine),
        mode=RunMode.FULL,
        note=None,
        author=_AUTHOR,
    )

    assert result.effective_mode is RunMode.FULL
    assert result.downgraded is False
    assert result.item.routine_name == "gardening"
    assert result.item.scope_slug == "blizzard"
    assert result.item.run_mode == "full"
    facts = hub.default_adapter(IReadChunkFactsRepository).load_facts(result.chunk_id)
    assert facts is not None
    assert facts.status() == ChunkStatus.NOT_READY
    assert not facts.promoted


def test_the_minted_chunk_carries_a_resolvable_run_context(tmp_path: Path) -> None:
    """The run's own identity row (``work_item_runs``) lands in the same
    act, so garden delivery's own read of the chunk it will later deliver against
    resolves rather than reading `None`."""
    hub = build_hub(tmp_path)
    routine, _graph = _routine(hub)

    result = hub.default_adapter(RunService).run(
        routine,
        scope=_default_scope(hub, routine),
        mode=RunMode.FULL,
        note=None,
        author=_AUTHOR,
    )

    minted = hub.default_adapter(IReadChunkRecordRepository).get(result.chunk_id)
    assert minted is not None
    run = hub.default_adapter(IReadRunContextRepository).for_chunk(minted)
    assert run is not None
    assert run.routine_name == "gardening"
    assert run.scope_slug == "blizzard"
    assert run.mode == "full"


def test_chunk_is_pinned_to_the_routines_graph(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, graph = _routine(hub)

    result = hub.default_adapter(RunService).run(
        routine,
        scope=_default_scope(hub, routine),
        mode=RunMode.FULL,
        note=None,
        author=_AUTHOR,
    )

    minted = hub.default_adapter(IReadChunkRecordRepository).get(result.chunk_id)
    assert minted is not None
    assert minted.graph_id == graph.graph_id


def test_the_routines_model_and_effort_defaults_reach_the_minted_chunk(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, _graph = _routine(hub, model=["opus"], effort="high")

    result = hub.default_adapter(RunService).run(
        routine,
        scope=_default_scope(hub, routine),
        mode=RunMode.FULL,
        note=None,
        author=_AUTHOR,
    )

    minted = hub.default_adapter(IReadChunkRecordRepository).get(result.chunk_id)
    assert minted is not None
    assert minted.default_model == ["opus"]
    assert minted.default_effort == "high"


def test_the_routines_harnesses_default_reaches_the_minted_chunk(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, _graph = _routine(hub, harnesses=["claude_code", "codex"])

    result = hub.default_adapter(RunService).run(
        routine,
        scope=_default_scope(hub, routine),
        mode=RunMode.FULL,
        note=None,
        author=_AUTHOR,
    )

    minted = hub.default_adapter(IReadChunkRecordRepository).get(result.chunk_id)
    assert minted is not None
    assert minted.default_harnesses == ["claude_code", "codex"]


def test_a_scope_override_outside_the_routines_related_set_is_refused_never_minted(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, _graph = _routine(hub)
    unrelated = hub.default_adapter(ScopeRegistry).ensure(
        project_record(hub, routine.project_id), ScopeSlug.parse("unrelated"), _CTX
    )

    with pytest.raises(ScopeNotRelatedError):
        hub.default_adapter(RunService).run(
            routine,
            scope=unrelated,
            mode=RunMode.FULL,
            note=None,
            author=_AUTHOR,
        )


def test_a_scope_override_naming_a_related_scope_runs_against_it(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, _graph = _routine(hub)
    related = hub.default_adapter(ScopeRegistry).ensure(
        project_record(hub, routine.project_id), ScopeSlug.parse("related"), _CTX
    )
    hub.default_adapter(RoutineScopeMembership).link(routine, related, _CTX)

    result = hub.default_adapter(RunService).run(
        routine,
        scope=related,
        mode=RunMode.FULL,
        note=None,
        author=_AUTHOR,
    )

    assert result.item.scope_slug == "related"


def test_delta_against_a_never_swept_pair_downgrades_to_full(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, _graph = _routine(hub)

    result = hub.default_adapter(RunService).run(
        routine,
        scope=_default_scope(hub, routine),
        mode=RunMode.DELTA,
        note=None,
        author=_AUTHOR,
    )

    assert result.effective_mode is RunMode.FULL
    assert result.downgraded is True
    assert result.item.run_mode == "full"
    assert "downgraded from delta" in result.item.body


def test_delta_with_a_recorded_baseline_stays_delta_and_names_its_revisions(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, graph = _routine(hub, slug="gardening", name="Garden Sweep")
    _seed_baseline(hub, graph_id=graph.graph_id, routine_name="gardening", scope_slug="blizzard")

    result = hub.default_adapter(RunService).run(
        routine,
        scope=_default_scope(hub, routine),
        mode=RunMode.DELTA,
        note=None,
        author=_AUTHOR,
    )

    assert result.effective_mode is RunMode.DELTA
    assert result.downgraded is False
    assert result.baseline is not None
    assert result.baseline.revisions == {"blizzard": "a1b2c3d"}
    assert "a1b2c3d" in result.item.body


def test_a_note_lands_in_the_charge_as_a_this_run_section(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, _graph = _routine(hub)

    result = hub.default_adapter(RunService).run(
        routine,
        scope=_default_scope(hub, routine),
        mode=RunMode.FULL,
        note="focus on the auth module",
        author=_AUTHOR,
    )

    assert "This run" in result.item.body
    assert "focus on the auth module" in result.item.body


def test_a_retired_scope_is_refused_rather_than_defaulted(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, _graph = _routine(hub)
    scope = hub.default_adapter(IReadScopeRepository).get(routine.project_id, "blizzard")
    assert scope is not None
    hub.default_adapter(ScopeLifecycle).retire(scope, _CTX, by="operator")

    with pytest.raises(ScopeRetiredError):
        hub.default_adapter(RunService).run(
            routine,
            scope=_default_scope(hub, routine),
            mode=RunMode.FULL,
            note=None,
            author=_AUTHOR,
        )


def test_a_retired_routine_is_refused_and_enabling_it_lets_the_run_succeed(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, _graph = _routine(hub)
    retired = hub.default_adapter(RoutineLifecycle).retire(routine, _CTX, by="operator")

    with pytest.raises(RoutineRetiredError):
        hub.default_adapter(RunService).run(
            routine,
            scope=_default_scope(hub, routine),
            mode=RunMode.FULL,
            note=None,
            author=_AUTHOR,
        )
    assert _work_item_count(hub) == 0

    hub.default_adapter(RoutineLifecycle).enable(retired, _CTX, by="operator")
    result = hub.default_adapter(RunService).run(
        routine,
        scope=_default_scope(hub, routine),
        mode=RunMode.FULL,
        note=None,
        author=_AUTHOR,
    )
    assert result.effective_mode is RunMode.FULL
    assert _work_item_count(hub) == 1


def test_a_routine_whose_graph_has_no_enabled_mint_is_refused(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    routine, graph = _routine(hub)
    hub.resolve(default_tenant(hub.engine), GraphLifecycleService).retire(graph, by="operator")

    with pytest.raises(RoutineGraphUnresolvedError):
        hub.default_adapter(RunService).run(
            routine,
            scope=_default_scope(hub, routine),
            mode=RunMode.FULL,
            note=None,
            author=_AUTHOR,
        )


def _seed_baseline(hub: HubHarness, *, graph_id: str, routine_name: str, scope_slug: str) -> None:
    """A prior run's own delivered finding set — a chunk + artifact row plus the
    ``finding_sets`` row itself, seeded directly rather than through its real writer
    (``write_delivery_plan``), which this test has no delivery plan to drive."""
    now = datetime(2026, 7, 1, tzinfo=UTC)
    with hub.engine.begin() as conn:
        conn.execute(s.chunks.insert().values(stamp(s.chunks, chunk_id="ch_prior", graph_id=graph_id, minted_at=now)))
        conn.execute(
            s.artifacts.insert().values(
                stamp(
                    s.artifacts,
                    artifact_id="art_prior",
                    chunk_id="ch_prior",
                    node_id="nd_1",
                    node_name="survey",
                    epoch=1,
                    name="findings",
                    kind="asset",
                    data="[]",
                    produced_at=now,
                    seq=1,
                )
            )
        )
    FindingSetStore(hub_store_connections(hub.engine)).create(
        "fins_prior",
        project_id=default_project(hub.engine),
        artifact_id="art_prior",
        chunk_id="ch_prior",
        scope_slug=scope_slug,
        routine_name=routine_name,
        revisions={"blizzard": "a1b2c3d"},
        measurement=None,
    )


def test_a_routine_whose_name_differs_from_its_slug_records_the_slug_as_lineage(tmp_path: Path) -> None:
    """The display name never reaches lineage: the work item, the run context, and the findings the run's
    delivery mints all hold the routine's slug."""
    hub = build_hub(tmp_path)
    minted_graph = hub.client.post(
        "/api/graphs", json={"definition_yaml": PACKAGED.named("garden-routine").inlined_yaml(YAML_CODEC)}
    )
    assert minted_graph.status_code == 201, minted_graph.text
    graph = hub.default_adapter(IReadGraphRepository).get(minted_graph.json()["graph_id"])
    assert graph is not None
    routine = hub.default_adapter(RoutineAuthoring).create(
        ctx=_CTX,
        slug="gardening",
        name="Garden Sweep",
        graph_name=graph.name,
        default_scope_slug=ScopeSlug.parse("blizzard"),
        project=project_record(hub, default_project(hub.engine)),
    )

    result = hub.default_adapter(RunService).run(
        routine, scope=_default_scope(hub, routine), mode=RunMode.FULL, note=None, author=_AUTHOR
    )

    assert result.item.routine_name == "gardening"
    minted = hub.default_adapter(IReadChunkRecordRepository).get(result.chunk_id)
    assert minted is not None
    run = hub.default_adapter(IReadRunContextRepository).for_chunk(minted)
    assert run is not None and run.routine_name == "gardening"
    deliver = next(node for node in graph.nodes if node.name == "deliver")
    assert record_hub_asset(
        hub,
        result.chunk_id,
        node_id=deliver.node_id,
        node_name="deliver",
        epoch=1,
        name="delta",
        content=garden_delta(findings=[add_op()]),
    )
    outcome = garden_delivery_recorder(hub).record(
        chunk=minted, node=deliver, epoch=1, run=run, delta_names=["delta"], proposal_names=[]
    )
    assert outcome is DeliveryOutcome.RECORDED
    with hub.engine.connect() as conn:
        lineage = conn.execute(hub_scoped(sa.select(s.findings.c.routine_name))).scalars().all()
    assert lineage == ["gardening"]
