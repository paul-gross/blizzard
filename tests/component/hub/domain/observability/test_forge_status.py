"""The forge-status projection — ``live_work_refs()`` and ``AnnotationReconciler.sweep()``.

Both are exercised against a real, migrated chunk store with a :class:`FakeAnnotator` standing in for the forge, not the
HTTP shaping ``tests/component/hub/work_sources/internal/test_github_work_source.py`` already covers."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support.acts import person
from tests.support.config_inputs import build_hosted_hub_app, hosted_engine, init_hub
from tests.support.registry_statements import registry_statements, stored_registry
from tests.support.scaffolding import (
    FakeAnnotator,
    FakeWorkSource,
    ForgeDouble,
    HubHarness,
    TenantHarness,
    WorkSourceRegistry,
    build_hub,
    count_queries,
    default_tenant,
    forge_state,
    hub_level_connections,
    hub_store_connections,
    ingest,
    retire_credential,
    scoped_connections,
)
from tests.support.work_source_registry_ops import create, forge, promote
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.hub.domain.chunk.event_log import EventLogService
from winter_fleet.hub.domain.chunk.live_reads import LiveHolderReads
from winter_fleet.hub.domain.chunk.model import OperationalEvent, WorkRef
from winter_fleet.hub.domain.chunk.ports.events import IReadChunkEventsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.chunk.ports.work_refs import IReadChunkWorkRefsRepository
from winter_fleet.hub.domain.chunk.ports.work_sources import IWorkAnnotator, WorkAnnotateError, WorkAnnotateRefusal
from winter_fleet.hub.domain.chunk.status_marker import WorkStatusMarker
from winter_fleet.hub.domain.config.work_sources import ConfiguredWorkSource
from winter_fleet.hub.domain.kernel.forge_refusals import AuthRefusal, ClassifiedRefusal, ForgeDiagnostic
from winter_fleet.hub.domain.observability.forge_status import AnnotationReconciler, AnnotationTally, TenantAnnotation
from winter_fleet.hub.domain.operations.queue import GroupService
from winter_fleet.hub.domain.operations.stop import StopService
from winter_fleet.hub.store.internal.forge_annotation_store import ForgeAnnotationStore
from winter_fleet.hub.store.internal.hub_scoped_reads import build_hub_scoped_reads
from winter_fleet.hub.tenancy import TenantId
from winter_fleet.hub.work_sources.registry import BuiltWorkSource
from winter_fleet.hub.work_sources.source import IWorkSourceRegistry

# Re-exported so pytest resolves the registry suite's `forge` fixture here; the tests request it by name.
_FIXTURES = (forge,)

# --- LiveHolderReads.live_work_refs() — real store, real migrations ---


def test_live_work_refs_includes_not_ready_and_ready_chunks(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=False)
    ingest(hub, [{"source": "default", "ref": "2"}], promote=True)

    refs = hub.default_adapter(LiveHolderReads).live_work_refs()

    assert refs[WorkRef(source="default", ref="1")] is ChunkStatus.NOT_READY
    assert refs[WorkRef(source="default", ref="2")] is ChunkStatus.READY


def test_live_work_refs_excludes_a_terminal_chunk(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    hub.default_adapter(StopService).stop(chunk, by=person("test"))

    refs = hub.default_adapter(LiveHolderReads).live_work_refs()

    assert WorkRef(source="default", ref="1") not in refs


def test_live_work_refs_excludes_a_grouped_chunk_but_carries_its_ref_via_the_survivor(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    survivor_id = ingest(hub, [{"source": "default", "ref": "1"}], promote=False)
    merged_id = ingest(hub, [{"source": "default", "ref": "2"}], promote=False)

    hub.default_adapter(GroupService).group(survivor_id, [merged_id], by=person())
    refs = hub.default_adapter(LiveHolderReads).live_work_refs()

    assert refs[WorkRef(source="default", ref="1")] is ChunkStatus.NOT_READY
    assert refs[WorkRef(source="default", ref="2")] is ChunkStatus.NOT_READY  # via the survivor now


def test_live_work_refs_statement_count_does_not_grow_with_work_ref_count(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    for ref in ("1", "2", "3"):
        ingest(hub, [{"source": "default", "ref": ref}], promote=True)
    few_count = count_queries(hub.engine, lambda: hub.default_adapter(LiveHolderReads).live_work_refs())

    for ref in ("4", "5", "6", "7", "8", "9", "10", "11", "12"):
        ingest(hub, [{"source": "default", "ref": ref}], promote=True)
    many_count = count_queries(hub.engine, lambda: hub.default_adapter(LiveHolderReads).live_work_refs())

    assert few_count == many_count


# --- AnnotationReconciler.sweep() over one tenant — real store, FakeAnnotator standing in for the forge ---


_FLOOR = timedelta(minutes=10)


def _reconciler(
    hub: HubHarness, work_sources: WorkSourceRegistry, *, tenants: Callable[[], list[TenantId]] | None = None
) -> AnnotationReconciler:
    """A reconciler over ``hub``'s own store — a fresh one per call, as a restart builds. ``tenants`` varies the
    probe set, which is the default tenant alone without it."""
    tenant = TenantAnnotation(
        facts=hub.default_adapter(IReadChunkFactsRepository),
        work_sources=work_sources,
        memory=ForgeAnnotationStore(hub_store_connections(hub.engine)),
        events=hub.default_adapter(EventLogService),
        clock=hub.clock,
    )
    return AnnotationReconciler(
        corpus=build_hub_scoped_reads(hub_level_connections(hub.engine)).corpus,
        tenants=tenants or (lambda: [default_tenant(hub.engine)]),
        tenant=lambda _tenant: tenant,
        clock=hub.clock,
        full_pass_floor=_FLOOR,
    )


def test_sweep_makes_zero_write_calls_for_an_already_correct_ref(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)  # ready -> ingested
    annotator = FakeAnnotator(initial={WorkRef(source="default", ref="1"): {WorkStatusMarker.INGESTED}})
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": annotator}))

    reconciler.sweep()

    assert annotator.set_calls == []
    assert annotator.clear_calls == []


def test_sweep_corrects_a_doubly_marked_ref_to_the_one_desired_marker(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)  # ready -> ingested
    annotator = FakeAnnotator(
        initial={WorkRef(source="default", ref="1"): {WorkStatusMarker.INGESTED, WorkStatusMarker.IN_PROGRESS}}
    )
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": annotator}))

    reconciler.sweep()

    assert annotator.set_calls == [(WorkRef(source="default", ref="1"), WorkStatusMarker.INGESTED)]


def test_sweep_clears_a_ref_the_hub_no_longer_holds(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    annotator = FakeAnnotator(initial={WorkRef(source="default", ref="999"): {WorkStatusMarker.INGESTED}})
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": annotator}))

    reconciler.sweep()

    assert annotator.clear_calls == [WorkRef(source="default", ref="999")]


def test_sweep_clears_a_stopped_chunk(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    hub.default_adapter(StopService).stop(chunk, by=person("test"))
    annotator = FakeAnnotator(initial={WorkRef(source="default", ref="1"): {WorkStatusMarker.INGESTED}})
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": annotator}))

    reconciler.sweep()

    assert annotator.clear_calls == [WorkRef(source="default", ref="1")]


def test_sweep_scopes_each_annotator_to_its_own_source(tmp_path: Path) -> None:
    """A ref belonging to another source is never passed to this annotator."""
    hub = build_hub(
        tmp_path,
        work_sources={"default": FakeWorkSource(name="default"), "other": FakeWorkSource(name="other")},
    )
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    ingest(hub, [{"source": "other", "ref": "2"}], promote=True)
    default_annotator = FakeAnnotator()
    other_annotator = FakeAnnotator()
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": default_annotator, "other": other_annotator}))

    reconciler.sweep()

    assert default_annotator.set_calls == [(WorkRef(source="default", ref="1"), WorkStatusMarker.INGESTED)]
    assert other_annotator.set_calls == [(WorkRef(source="other", ref="2"), WorkStatusMarker.INGESTED)]


def test_sweep_continues_past_a_failing_ref(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    ingest(hub, [{"source": "default", "ref": "2"}], promote=True)
    annotator = FakeAnnotator(fail_refs={"1"})
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": annotator}))

    reconciler.sweep()  # must not raise

    assert (WorkRef(source="default", ref="2"), WorkStatusMarker.INGESTED) in annotator.set_calls
    assert all(ref.ref != "1" for ref, _ in annotator.set_calls)


def test_sweep_reconverges_after_a_simulated_mid_sweep_crash(tmp_path: Path) -> None:
    """No hub-side record of a label write exists, so a fresh sweep re-diffs from
    scratch — a prior sweep truncated after writing only one of two refs still
    reaches the fully converged state on the next call."""
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    ingest(hub, [{"source": "default", "ref": "2"}], promote=True)
    annotator = FakeAnnotator()
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": annotator}))

    # Simulate a sweep truncated right after ref 1 landed on the forge.
    annotator.set_status(WorkRef(source="default", ref="1"), WorkStatusMarker.INGESTED)
    annotator.set_calls.clear()

    reconciler.sweep()

    assert annotator.marked_refs() == {
        WorkRef(source="default", ref="1"): frozenset({WorkStatusMarker.INGESTED}),
        WorkRef(source="default", ref="2"): frozenset({WorkStatusMarker.INGESTED}),
    }


# --- A source leaving annotation across a restart ---


def test_a_source_that_stops_annotating_across_a_restart_has_its_labels_cleared_once(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    ref = WorkRef(source="default", ref="1")
    annotator = FakeAnnotator()
    _reconciler(hub, WorkSourceRegistry({}, {"default": annotator})).sweep()
    assert annotator.set_calls == [(ref, WorkStatusMarker.INGESTED)]

    # The restart: a fresh reconciler, `annotate` now off — the binding stays configured.
    restarted = _reconciler(hub, WorkSourceRegistry({}, {}, label_clearers={"default": annotator}))
    restarted.sweep()
    assert annotator.clear_calls == [ref]

    restarted.sweep()
    _reconciler(hub, WorkSourceRegistry({}, {}, label_clearers={"default": annotator})).sweep()
    assert annotator.clear_calls == [ref]


def test_a_departed_source_whose_clear_failed_is_cleared_after_another_restart(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    ref = WorkRef(source="default", ref="1")
    annotator = FakeAnnotator()
    _reconciler(hub, WorkSourceRegistry({}, {"default": annotator})).sweep()

    annotator.fail_refs = {"1"}
    _reconciler(hub, WorkSourceRegistry({}, {}, label_clearers={"default": annotator})).sweep()
    assert annotator.clear_calls == []

    annotator.fail_refs = set()
    _reconciler(hub, WorkSourceRegistry({}, {}, label_clearers={"default": annotator})).sweep()
    assert annotator.clear_calls == [ref]


def test_a_hub_that_never_annotated_clears_nothing(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    labelled = FakeAnnotator(initial={WorkRef(source="default", ref="1"): {WorkStatusMarker.INGESTED}})

    _reconciler(hub, WorkSourceRegistry({}, {}, label_clearers={"default": labelled})).sweep()

    assert labelled.clear_calls == []
    assert labelled.set_calls == []


def _annotation(client: TestClient) -> AnnotationReconciler:
    """The hosted hub's forge-status annotation sweep, resolved from its process container."""
    return cast(FastAPI, client.app).state.hub_process.resolver.get(AnnotationReconciler)


@pytest.fixture
def hosted(
    tmp_path: Path, request: pytest.FixtureRequest
) -> Iterator[tuple[TestClient, FastAPI, ForgeAnnotationStore, ForgeDouble, str]]:
    """A hosted hub whose work sources are store records the registry reads on use, so retiring a
    source or its secret through the hub's own routes reaches the very next sweep — beside the
    served forge double its sources talk HTTP to."""
    double, forge_url = request.getfixturevalue("forge")
    config = init_hub(tmp_path / "hub")
    app = build_hosted_hub_app(config)
    # Never entered as a context manager: no lifespan, so no background sweep races the test's own passes.
    client = TestClient(app)
    yield client, app, ForgeAnnotationStore(hub_store_connections(hosted_engine(app))), double, forge_url
    hosted_engine(app).dispose()


def test_a_retired_source_has_its_labels_cleared_once(
    hosted: tuple[TestClient, FastAPI, ForgeAnnotationStore, ForgeDouble, str],
) -> None:
    client, app, memory, double, forge_url = hosted
    source_id = create(client, app, forge_url, annotate=True)
    promote(client, "widget:1")
    _annotation(client).sweep()
    assert forge_state(double)["issue_labels"]["acme/widget#1"] == {"blizzard:ingested"}
    assert memory.annotated_sources() == {source_id}

    assert client.post(f"/api/work-sources/{source_id}/retire").status_code == 200
    _annotation(client).sweep()

    assert forge_state(double)["issue_labels"]["acme/widget#1"] == set()
    assert memory.annotated_sources() == frozenset()

    # Once: a label put back by hand after the departure is never cleared again.
    forge_state(double)["issue_labels"]["acme/widget#1"] = {"blizzard:ingested"}
    _annotation(client).sweep()
    assert forge_state(double)["issue_labels"]["acme/widget#1"] == {"blizzard:ingested"}


def test_a_retired_source_whose_secret_is_also_retired_keeps_its_labels(
    hosted: tuple[TestClient, FastAPI, ForgeAnnotationStore, ForgeDouble, str],
) -> None:
    """With no credential left there is no clearer to reach the forge: the departure is
    forgotten rather than retried forever, and the labels stay as they were."""
    client, app, memory, double, forge_url = hosted
    source_id = create(client, app, forge_url, annotate=True)
    promote(client, "widget:1")
    _annotation(client).sweep()
    assert memory.annotated_sources() == {source_id}

    assert client.post(f"/api/work-sources/{source_id}/retire").status_code == 200
    retire_credential(client, client.get(f"/api/work-sources/{source_id}").json()["credential_slug"])
    assert client.post("/api/secrets/gh/retire").status_code == 200
    _annotation(client).sweep()

    assert forge_state(double)["issue_labels"]["acme/widget#1"] == {"blizzard:ingested"}
    assert memory.annotated_sources() == frozenset()


# --- The probe gate ---


def _gated(tmp_path: Path) -> tuple[HubHarness, FakeAnnotator, AnnotationReconciler]:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    annotator = FakeAnnotator()
    return hub, annotator, _reconciler(hub, WorkSourceRegistry({}, {"default": annotator}))


def test_a_sweep_with_unchanged_facts_before_the_floor_reads_neither_the_forge_nor_the_work_refs(
    tmp_path: Path,
) -> None:
    hub, annotator, reconciler = _gated(tmp_path)
    reconciler.sweep()
    assert annotator.read_calls == 1

    hub.clock.advance(_FLOOR - timedelta(seconds=1))
    live_reads = count_queries(hub.engine, reconciler.sweep)

    assert annotator.read_calls == 1
    assert live_reads == 1  # combined signature, no tenant reads


def test_a_new_work_ref_or_status_fact_runs_a_full_pass(tmp_path: Path) -> None:
    hub, annotator, reconciler = _gated(tmp_path)
    reconciler.sweep()

    ingest(hub, [{"source": "default", "ref": "2"}], promote=True)
    reconciler.sweep()
    assert annotator.read_calls == 2

    chunk_id = ingest(hub, [{"source": "default", "ref": "3"}], promote=False)
    reconciler.sweep()
    assert annotator.read_calls == 3

    hub.client.post(f"/api/chunks/{chunk_id}/promote")
    reconciler.sweep()
    assert annotator.read_calls == 4


def test_a_change_to_the_annotating_set_runs_a_full_pass(tmp_path: Path) -> None:
    hub, annotator, _ = _gated(tmp_path)
    other = FakeAnnotator()
    registry = _GrowingRegistry({"default": annotator}, joiner=("other", other))
    reconciler = _reconciler(hub, registry)
    reconciler.sweep()

    registry.joined = True
    changed = hub.client.patch("/api/work-sources/default", json={"annotate": True})
    assert changed.status_code == 200, changed.text
    reconciler.sweep()

    assert other.read_calls == 1
    assert annotator.read_calls == 2


def test_work_source_config_probe_tracks_edits_without_tenant_scoped_listing(tmp_path: Path) -> None:
    hub, _annotator, reconciler = _gated(tmp_path)
    corpus = build_hub_scoped_reads(hub_level_connections(hub.engine)).corpus
    tenant = default_tenant(hub.engine)
    before = corpus.live_work_refs_signature()
    assert count_queries(hub.engine, corpus.live_work_refs_signature) == 1
    reconciler.sweep()

    edited = hub.client.patch("/api/work-sources/default", json={"annotate": True})
    assert edited.status_code == 200, edited.text
    after = corpus.live_work_refs_signature()
    assert after[tenant] != before[tenant]
    assert count_queries(hub.engine, reconciler.sweep) > 1  # selected for reconciliation
    assert count_queries(hub.engine, reconciler.sweep) == 1  # converged, now probe-only


def test_unchanged_annotation_pass_has_one_hub_read_and_no_tenant_opens_as_tenants_grow(tmp_path: Path) -> None:
    hub = build_hub(tmp_path)
    tenants = [default_tenant(hub.engine)]
    opened: list[TenantId] = []

    def open_tenant(tenant: TenantId) -> TenantAnnotation:
        opened.append(tenant)
        return TenantAnnotation(
            facts=hub.resolve(tenant, IReadChunkFactsRepository),
            work_sources=hub.resolve(tenant, IWorkSourceRegistry),
            memory=ForgeAnnotationStore(scoped_connections(hub.engine, tenant)),
            events=hub.resolve(tenant, EventLogService),
            clock=hub.clock,
        )

    reconciler = AnnotationReconciler(
        corpus=build_hub_scoped_reads(hub_level_connections(hub.engine)).corpus,
        tenants=lambda: tenants,
        tenant=open_tenant,
        clock=hub.clock,
        full_pass_floor=_FLOOR,
    )
    for count in (1, 8):
        for index in range(len(tenants), count):
            tenants.append(hub.add_tenant(f"tenant-{index}").tenant)
        reconciler.sweep()  # first pass for newly added tenants
        opened.clear()
        assert count_queries(hub.engine, reconciler.sweep) == 1
        assert opened == []
        assert count_queries(hub.engine, lambda: reconciler.sweep_tenant(tenants[0])) == 1
        assert opened == []


def test_the_floor_elapsing_runs_a_full_pass_and_restarts_the_floor(tmp_path: Path) -> None:
    hub, annotator, reconciler = _gated(tmp_path)
    reconciler.sweep()
    hub.clock.advance(_FLOOR)
    reconciler.sweep()
    assert annotator.read_calls == 2

    hub.clock.advance(_FLOOR - timedelta(seconds=1))
    reconciler.sweep()
    assert annotator.read_calls == 2


def test_a_hand_removed_label_is_re_asserted_by_the_floor_pass_not_a_skipped_one(tmp_path: Path) -> None:
    hub, annotator, reconciler = _gated(tmp_path)
    ref = WorkRef(source="default", ref="1")
    reconciler.sweep()
    annotator.clear_status(ref)

    reconciler.sweep()
    assert annotator.marked_refs() == {}
    hub.clock.advance(_FLOOR)
    reconciler.sweep()

    assert annotator.marked_refs() == {ref: frozenset({WorkStatusMarker.INGESTED})}


def test_a_failed_write_is_retried_on_the_next_sweep_not_deferred_for_a_floor(tmp_path: Path) -> None:
    _, annotator, reconciler = _gated(tmp_path)
    annotator.fail_refs = {"1"}
    reconciler.sweep()

    annotator.fail_refs = set()
    reconciler.sweep()

    assert annotator.set_calls == [(WorkRef(source="default", ref="1"), WorkStatusMarker.INGESTED)]


def test_an_unreadable_source_is_retried_on_the_next_sweep(tmp_path: Path) -> None:
    hub, _, _ = _gated(tmp_path)
    annotator = _FlakyRead()
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": annotator}))
    reconciler.sweep()

    annotator.unreadable = False
    reconciler.sweep()

    assert annotator.set_calls == [(WorkRef(source="default", ref="1"), WorkStatusMarker.INGESTED)]


def test_an_unfinished_departure_is_retried_on_the_next_sweep(tmp_path: Path) -> None:
    hub, annotator, _ = _gated(tmp_path)
    _reconciler(hub, WorkSourceRegistry({}, {"default": annotator})).sweep()
    annotator.fail_refs = {"1"}
    restarted = _reconciler(hub, WorkSourceRegistry({}, {}, label_clearers={"default": annotator}))
    restarted.sweep()

    annotator.fail_refs = set()
    restarted.sweep()

    assert annotator.clear_calls == [WorkRef(source="default", ref="1")]


def _skip_events(target: HubHarness | TenantHarness) -> list[OperationalEvent]:
    return [
        e
        for e in target.default_adapter(IReadChunkEventsRepository).list_events()
        if e.kind == "forge-status-source-skipped"
    ]


def test_an_unreadable_source_is_announced_once_across_repeated_passes(tmp_path: Path) -> None:
    hub, _, _ = _gated(tmp_path)
    annotator = _FlakyRead()
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": annotator}))

    reconciler.sweep()
    reconciler.sweep()
    reconciler.sweep_tenant(default_tenant(hub.engine))

    (event,) = _skip_events(hub)
    assert event.severity == "warning"
    assert event.detail == {"source": "default", "work_source_id": "default"}


def test_a_successful_read_re_arms_the_skip_announcement(tmp_path: Path) -> None:
    hub, _, _ = _gated(tmp_path)
    annotator = _FlakyRead()
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": annotator}))
    reconciler.sweep()

    annotator.unreadable = False
    reconciler.sweep()
    annotator.unreadable = True
    hub.clock.advance(_FLOOR)
    reconciler.sweep()

    assert len(_skip_events(hub)) == 2


class _TogglingRegistry(WorkSourceRegistry):
    """A registry whose source stops annotating while ``active`` is unset, staying clearable."""

    active = True

    def annotator(self, source: str) -> IWorkAnnotator | None:
        return super().annotator(source) if self.active else None

    def annotating_ids(self) -> list[str]:
        return super().annotating_ids() if self.active else []


def test_a_source_that_stops_annotating_mid_outage_is_not_announced_again_on_return(tmp_path: Path) -> None:
    hub, _, _ = _gated(tmp_path)
    registry = _TogglingRegistry({}, {"default": _FlakyRead()})
    reconciler = _reconciler(hub, registry)
    reconciler.sweep()

    registry.active = False
    reconciler.sweep()
    reconciler.sweep()
    registry.active = True
    hub.clock.advance(_FLOOR)
    reconciler.sweep()

    assert len(_skip_events(hub)) == 1


def test_a_tenant_that_leaves_the_probe_set_mid_outage_is_announced_again_on_return(tmp_path: Path) -> None:
    hub, _, _ = _gated(tmp_path)
    tenants = [default_tenant(hub.engine)]
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": _FlakyRead()}), tenants=lambda: list(tenants))
    reconciler.sweep()

    departed = tenants.pop()
    reconciler.sweep()
    tenants.append(departed)
    reconciler.sweep()

    assert len(_skip_events(hub)) == 2


def test_a_restart_during_an_outage_announces_the_skip_again(tmp_path: Path) -> None:
    hub, _, _ = _gated(tmp_path)
    registry = WorkSourceRegistry({}, {"default": _FlakyRead()})
    _reconciler(hub, registry).sweep()

    _reconciler(hub, registry).sweep()

    assert len(_skip_events(hub)) == 2


def test_a_departed_sources_unreadable_clear_is_announced_once(tmp_path: Path) -> None:
    hub, annotator, _ = _gated(tmp_path)
    _reconciler(hub, WorkSourceRegistry({}, {"default": annotator})).sweep()
    flaky = _FlakyRead()
    restarted = _reconciler(hub, WorkSourceRegistry({}, {}, label_clearers={"default": flaky}))

    restarted.sweep()
    restarted.sweep()

    assert len(_skip_events(hub)) == 1


def test_a_skip_is_recorded_in_its_own_tenants_event_log_only(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    other = hub.add_tenant("other")
    home = default_tenant(hub.engine)
    halves = {
        home: TenantAnnotation(
            facts=hub.default_adapter(IReadChunkFactsRepository),
            work_sources=WorkSourceRegistry({}, {"default": _FlakyRead()}),
            memory=ForgeAnnotationStore(hub_store_connections(hub.engine)),
            events=hub.default_adapter(EventLogService),
            clock=hub.clock,
        ),
        other.tenant: TenantAnnotation(
            facts=other.default_adapter(IReadChunkFactsRepository),
            work_sources=WorkSourceRegistry({}, {"default": FakeAnnotator()}),
            memory=ForgeAnnotationStore(scoped_connections(hub.engine, other.tenant)),
            events=other.default_adapter(EventLogService),
            clock=hub.clock,
        ),
    }
    reconciler = AnnotationReconciler(
        corpus=build_hub_scoped_reads(hub_level_connections(hub.engine)).corpus,
        tenants=lambda: list(halves),
        tenant=halves.__getitem__,
        clock=hub.clock,
        full_pass_floor=_FLOOR,
    )

    reconciler.sweep()

    assert len(_skip_events(hub)) == 1
    assert _skip_events(other) == []


class _GrowingRegistry(WorkSourceRegistry):
    """A registry whose annotating set gains ``joiner`` once ``joined`` is set."""

    def __init__(self, annotators: dict[str, FakeAnnotator], *, joiner: tuple[str, FakeAnnotator]) -> None:
        super().__init__({}, annotators)
        self._joiner = joiner
        self.joined = False

    def annotating_ids(self) -> list[str]:
        return [*super().annotating_ids(), *([self._joiner[0]] if self.joined else [])]

    def annotator(self, source: str) -> FakeAnnotator | IWorkAnnotator | None:
        return self._joiner[1] if self.joined and source == self._joiner[0] else super().annotator(source)


class _FlakyRead(FakeAnnotator):
    unreadable = True

    def marked_refs(self) -> dict[WorkRef, frozenset[WorkStatusMarker]]:
        if self.unreadable:
            raise WorkAnnotateError("forge unreachable")
        return super().marked_refs()


class _RememberedAtWrite(FakeAnnotator):
    """Records what the memory held at each label write."""

    def __init__(self, memory: ForgeAnnotationStore) -> None:
        super().__init__()
        self._memory = memory
        self.remembered_at_write: list[frozenset[str]] = []
        self.remembered_at_clear: list[frozenset[str]] = []

    def set_status(self, pointer: WorkRef, marker: WorkStatusMarker) -> None:
        self.remembered_at_write.append(self._memory.annotated_sources())
        super().set_status(pointer, marker)

    def clear_status(self, pointer: WorkRef) -> None:
        self.remembered_at_clear.append(self._memory.annotated_sources())
        super().clear_status(pointer)


def test_an_entering_source_is_remembered_before_its_first_label_write_and_forgotten_only_after_its_clear(
    tmp_path: Path,
) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    memory = ForgeAnnotationStore(hub_store_connections(hub.engine))
    annotator = _RememberedAtWrite(memory)

    _reconciler(hub, WorkSourceRegistry({}, {"default": annotator})).sweep()
    assert annotator.remembered_at_write == [frozenset({"default"})]

    _reconciler(hub, WorkSourceRegistry({}, {}, label_clearers={"default": annotator})).sweep()
    assert annotator.remembered_at_clear == [frozenset({"default"})]
    assert memory.annotated_sources() == frozenset()


# --- IReadChunkWorkRefsRepository.live_work_refs_signature() ---


def test_the_work_refs_signature_moves_on_every_input_and_answers_in_one_statement(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    work_refs = hub.default_adapter(IReadChunkWorkRefsRepository)
    empty = work_refs.live_work_refs_signature()
    assert count_queries(hub.engine, work_refs.live_work_refs_signature) == 1

    chunk_id = ingest(hub, [{"source": "default", "ref": "1"}], promote=False)
    minted = work_refs.live_work_refs_signature()
    hub.client.post(f"/api/chunks/{chunk_id}/promote")
    promoted = work_refs.live_work_refs_signature()
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None
    hub.default_adapter(StopService).stop(chunk, by=person("test"))
    stopped = work_refs.live_work_refs_signature()

    assert len({empty, minted, promoted, stopped}) == 4
    assert work_refs.live_work_refs_signature() == stopped


_REFUSAL = WorkAnnotateRefusal(
    ClassifiedRefusal(
        AuthRefusal.CREDENTIAL_INVALID,
        ForgeDiagnostic(
            status=401,
            operation="set_status",
            endpoint="POST /repos/{owner}/{repo}/issues/{number}/labels",
            repository="acme/default",
            message="Bad credentials",
            documentation_url=None,
            request_id="AB12:34",
            accepted_permissions=None,
        ),
    ),
    forge_id="frg_example",
)


class _RefusedWrites(FakeAnnotator):
    """Reads its markers, then has every write refused for its credential."""

    def set_status(self, pointer: WorkRef, marker: WorkStatusMarker) -> None:
        raise WorkAnnotateError("refused", refusal=_REFUSAL)


def _refused_events(target: HubHarness | TenantHarness) -> list[OperationalEvent]:
    return [
        e for e in target.default_adapter(IReadChunkEventsRepository).list_events() if e.kind == "forge-auth-refused"
    ]


def test_a_refused_source_records_one_event_per_pass_naming_the_source_and_its_forge(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    ingest(hub, [{"source": "default", "ref": "2"}], promote=True)
    reconciler = _reconciler(hub, WorkSourceRegistry({}, {"default": _RefusedWrites()}))

    reconciler.sweep()
    (event,) = _refused_events(hub)
    reconciler.sweep()

    assert len(_refused_events(hub)) == 2
    assert event.severity == "warning"
    assert event.chunk_id is None
    assert event.detail is not None
    assert event.detail["work_source_id"] == "default"
    assert event.detail["forge_id"] == "frg_example"
    assert event.detail["chunk_id"] is None
    assert event.detail["refusal"] == "credential-invalid"
    assert event.detail["diagnostic"] == {
        "status": 401,
        "operation": "set_status",
        "endpoint": "POST /repos/{owner}/{repo}/issues/{number}/labels",
        "repository": "acme/default",
        "message": "Bad credentials",
        "documentation_url": None,
        "request_id": "AB12:34",
        "accepted_permissions": None,
        "credential": None,
        "binding": None,
        "variant": None,
    }


def test_a_refused_read_records_the_event_beside_the_skip(tmp_path: Path) -> None:
    hub, _, _ = _gated(tmp_path)

    class _RefusedRead(FakeAnnotator):
        def marked_refs(self) -> dict[WorkRef, frozenset[WorkStatusMarker]]:
            raise WorkAnnotateError("refused", refusal=_REFUSAL)

    _reconciler(hub, WorkSourceRegistry({}, {"default": _RefusedRead()})).sweep()

    assert len(_refused_events(hub)) == 1
    assert len(_skip_events(hub)) == 1


def test_an_unrefused_failure_records_no_refusal_event(tmp_path: Path) -> None:
    hub = build_hub(tmp_path, work_sources={"default": FakeWorkSource(name="default")})
    ingest(hub, [{"source": "default", "ref": "1"}], promote=True)
    _reconciler(hub, WorkSourceRegistry({}, {"default": FakeAnnotator(fail_refs={"1"})})).sweep()
    _reconciler(hub, WorkSourceRegistry({}, {"default": _FlakyRead()})).sweep()

    assert _refused_events(hub) == []


class _RefusedBuild(WorkSourceRegistry):
    """A registry whose source's binding cannot be built: the forge refuses the credential it is built on."""

    def annotator(self, source: str) -> IWorkAnnotator | None:
        raise WorkAnnotateError("refused", refusal=_REFUSAL)


def test_a_source_whose_build_is_refused_records_the_refusal_beside_the_skip(tmp_path: Path) -> None:
    hub, _, _ = _gated(tmp_path)

    _reconciler(hub, _RefusedBuild({}, {"default": FakeAnnotator()})).sweep()

    (event,) = _refused_events(hub)
    assert event.detail is not None
    assert event.detail["work_source_id"] == "default"
    assert event.detail["forge_id"] == "frg_example"
    assert event.detail["refusal"] == "credential-invalid"
    assert len(_skip_events(hub)) == 1


class _AnnotatingSource(FakeWorkSource):
    def set_status(self, pointer: WorkRef, marker: WorkStatusMarker) -> None:
        return None

    def clear_status(self, pointer: WorkRef) -> None:
        return None

    def marked_refs(self) -> dict[WorkRef, frozenset[WorkStatusMarker]]:
        return {}


def test_a_reconcile_s_registry_statements_are_flat_across_annotating_sources(tmp_path: Path) -> None:
    def annotating(record: ConfiguredWorkSource) -> BuiltWorkSource:
        opted_in = replace(record, fields=replace(record.fields, annotate=True))
        return BuiltWorkSource(opted_in, _AnnotatingSource())

    counts: list[int] = []
    for n in (1, 3):
        (tmp_path / str(n)).mkdir()
        names = [f"src{i}" for i in range(n)]
        hub = build_hub(tmp_path / str(n), work_sources={name: FakeWorkSource(name=name) for name in names})
        tenant = TenantAnnotation(
            facts=hub.default_adapter(IReadChunkFactsRepository),
            work_sources=stored_registry(hub, annotating),
            memory=ForgeAnnotationStore(hub_store_connections(hub.engine)),
            events=hub.default_adapter(EventLogService),
            clock=hub.clock,
        )

        def reconcile(tenant: TenantAnnotation = tenant, names: list[str] = names, hub: HubHarness = hub) -> None:
            assert tenant.reconcile(default_tenant(hub.engine), names, lambda: [], AnnotationTally(), set())

        reconcile()  # Builds every source, so the measured pass only reads revisions and records.
        counts.append(registry_statements(hub, reconcile))

    assert counts[0] == counts[1] > 0
