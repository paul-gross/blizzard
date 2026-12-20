"""The sweep corpus reads (``SweepCorpusReads``) over a real, migrated store holding three tenants —
the carried-over one, a second open one, and a closed one: every corpus read returns the open
tenants' rows only, each tagged with its tenant, and never a row naming no tenant; the probes count
every tenant; and every statement the group issues carries the hub-scoped marker."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import event

from tests.support.hub_event_rows import hub_events_of
from tests.support.scaffolding import (
    close_tenant,
    count_queries,
    default_project,
    default_tenant,
    hub_level_connections,
    hub_scoped,
    migrated_hub_at,
)
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.hub.domain.chunk.model import WorkRef, WorkRefLabel
from winter_fleet.hub.domain.observability.egress.events_window import EventsItem, position_of
from winter_fleet.hub.domain.observability.egress.repository import (
    EgressCheckpoint,
    EpochKey,
    EventsPosition,
    UsagePosition,
)
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.egress_store import EgressStore
from winter_fleet.hub.store.internal.fact_families import Projection, tables
from winter_fleet.hub.store.internal.hub_scoped_reads import build_hub_scoped_reads
from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION, TenantId

_AT = datetime(2026, 10, 8, tzinfo=UTC)
_BEFORE = _AT - timedelta(seconds=1)
_AFTER = _AT + timedelta(seconds=1)
_EXTRACTOR = "x1"
_OPEN = TenantId("ten_open")
_CLOSED = TenantId("ten_closed")


class _World:
    def __init__(self, tmp_path: Path) -> None:
        db_url = f"sqlite:///{tmp_path / 'hub.db'}"
        migrated_hub_at(db_url)
        self.engine = create_engine_from_url(db_url)
        self.carried = default_tenant(self.engine)
        self.corpus = build_hub_scoped_reads(hub_level_connections(self.engine)).corpus
        for tenant in (_OPEN, _CLOSED):
            self.insert(s.tenants, tenant_id=tenant, name=tenant, created_at=_AT, created_by="test")
            self.insert(
                s.projects,
                project_id=f"proj_{tenant}",
                tenant_id=tenant,
                slug="default",
                name="Default",
                description="",
                color="slate",
                revision=1,
                created_at=_AT,
            )
        for tenant in (self.carried, _OPEN, _CLOSED):
            self._seed_tenant(tenant)

    def insert(self, table: sa.Table, **values: Any) -> None:
        with self.engine.begin() as conn:
            conn.execute(hub_scoped(sa.insert(table).values(**values)))

    def _seed_tenant(self, tenant: TenantId) -> None:
        """A live chunk and a deleted one, each holding a work ref and a pending close intent, and
        a visible, derived transcript segment of the live chunk — every row in ``tenant``."""
        self.insert(
            s.graphs,
            tenant_id=tenant,
            graph_id=f"gr_{tenant}",
            name="g",
            entry_node_id="nd_1",
            definition_yaml="",
            created_at=_AT,
        )
        for chunk_id in (_live(tenant), _gone(tenant)):
            self.insert(
                s.chunks,
                tenant_id=tenant,
                project_id=default_project(self.engine, tenant),
                chunk_id=chunk_id,
                graph_id=f"gr_{tenant}",
                minted_at=_AT,
                model="",
            )
            self.insert(s.chunk_work_refs, tenant_id=tenant, chunk_id=chunk_id, source="src", ref=chunk_id)
            self.insert(
                s.close_intents, tenant_id=tenant, chunk_id=chunk_id, source="src", ref=chunk_id, enqueued_at=_AT
            )
        self.insert(s.chunk_deleted, tenant_id=tenant, chunk_id=_gone(tenant), deleted_at=_AT, deleted_by="test")
        self._seed_export_facts(tenant)
        self.insert(
            s.transcript_segments,
            tenant_id=tenant,
            segment_id=_segment(tenant),
            chunk_id=_live(tenant),
            node_id="nd_1",
            epoch=1,
            spawn_generation=0,
            runner_id="r1",
            turn_range_start=0,
            turn_range_end=1,
            final=True,
            rejected=False,
            byte_count=0,
            normalizer_version="n1",
            received_at=_AT,
            content_digest="d",
        )
        self.insert(
            s.transcript_event_derivations,
            tenant_id=tenant,
            segment_id=_segment(tenant),
            extractor_version=_EXTRACTOR,
            content_fingerprint="stale",
            derived_at=_AT,
            event_count=0,
            complete=True,
        )

    def _seed_export_facts(self, tenant: TenantId) -> None:
        """The live chunk's closing transition, lease, usage and a dropped segment — what the trace and
        egress sweeps read."""
        live = _live(tenant)
        self.insert(
            s.transitions,
            tenant_id=tenant,
            transition_id=f"tr_{tenant}",
            chunk_id=live,
            graph_id=f"gr_{tenant}",
            to_node_id="nd_2",
            epoch=1,
            runner_id="r1",
            recorded_at=_AT,
        )
        self.insert(s.lease_facts, tenant_id=tenant, chunk_id=live, epoch=1, runner_id="r1", minted_at=_AT)
        self.insert(
            s.usage_facts,
            tenant_id=tenant,
            chunk_id=live,
            node_id="nd_1",
            epoch=1,
            runner_id="r1",
            kind="spawn",
            model="m",
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cache_create_tokens=0,
            recorded_at=_AT,
        )
        self.insert(
            s.transcript_event_drops,
            tenant_id=tenant,
            segment_id=f"sg_dropped_{tenant}",
            chunk_id=live,
            epoch=1,
            spawn_generation=0,
            dropped_at=_AT,
        )


def _live(tenant: str) -> str:
    return f"ch_live_{tenant}"


def _gone(tenant: str) -> str:
    return f"ch_gone_{tenant}"


def _segment(tenant: str) -> str:
    return f"sg_{tenant}"


@pytest.fixture
def world(tmp_path: Path) -> _World:
    built = _World(tmp_path)
    close_tenant(built.engine, _CLOSED)
    return built


def test_live_work_refs_are_the_open_tenants_rows_each_with_its_tenant(world: _World) -> None:
    rows = {(row.tenant, row.chunk_id, row.ref) for row in world.corpus.live_work_refs()}
    assert rows == {
        (tenant, _live(tenant), WorkRef(source="src", ref=_live(tenant))) for tenant in (world.carried, _OPEN)
    }


def test_pending_close_intents_are_the_open_tenants_rows_each_with_its_tenant(world: _World) -> None:
    rows = {(row.tenant, row.intent.chunk_id) for row in world.corpus.pending_close_intents()}
    assert rows == {(world.carried, _live(world.carried)), (_OPEN, _live(_OPEN))}


_Read = Callable[[_World, Collection[TenantId] | None], Sequence[tuple[TenantId, object]]]

#: Each corpus read a sweep narrows, answered as its rows keyed by tenant.
_NARROWED_READS: dict[str, _Read] = {
    "live_work_refs": lambda w, tenants: [(row.tenant, row) for row in w.corpus.live_work_refs(tenants)],
    "pending_close_intents": lambda w, tenants: [(row.tenant, row) for row in w.corpus.pending_close_intents(tenants)],
    "candidacy": lambda w, tenants: list(w.corpus.candidacy(_EXTRACTOR, tenants).items()),
    "derived_segment_ids": lambda w, tenants: list(w.corpus.derived_segment_ids(tenants).items()),
}


@pytest.mark.parametrize("read", _NARROWED_READS.values(), ids=_NARROWED_READS.keys())
def test_a_corpus_read_of_some_tenants_returns_exactly_their_share_of_the_whole_read(
    world: _World, read: _Read
) -> None:
    every = read(world, None)
    assert {tenant for tenant, _ in every} == {world.carried, _OPEN}

    for tenant in (world.carried, _OPEN):
        assert read(world, [tenant]) == [row for row in every if row[0] == tenant]
    assert read(world, {world.carried, _OPEN, _CLOSED}) == every
    assert read(world, [_CLOSED]) == []
    assert read(world, []) == []


def _cadence(world: _World, tenant: TenantId, cadence_id: str, *retired: bool) -> None:
    """A cadence of ``tenant`` whose lifecycle facts read ``retired`` in order, newest last."""
    world.insert(
        s.cadences,
        tenant_id=tenant,
        project_id=f"proj_{tenant}" if tenant != world.carried else default_project(world.engine, tenant),
        cadence_id=cadence_id,
        slug=cadence_id,
        name=cadence_id,
        spacing_minutes=60,
        created_at=_AT,
    )
    for fact in retired:
        world.insert(
            s.cadence_lifecycle_facts, tenant_id=tenant, cadence_id=cadence_id, retired=fact, set_at=_AT, set_by="t"
        )


def test_tenants_with_live_cadences_are_the_open_tenants_holding_one_not_retired(world: _World) -> None:
    _cadence(world, world.carried, "cad_retired", True)
    _cadence(world, world.carried, "cad_enabled_again", True, False)
    _cadence(world, _OPEN, "cad_retired_open", False, True)
    _cadence(world, _CLOSED, "cad_closed", False)

    assert world.corpus.tenants_with_live_cadences() == [world.carried]

    _cadence(world, _OPEN, "cad_never_braked")
    assert world.corpus.tenants_with_live_cadences() == sorted([world.carried, _OPEN])


def test_pending_close_intents_count_no_deferred_attempt_and_carry_its_resume_at(world: _World) -> None:
    [intent] = [row.intent for row in world.corpus.pending_close_intents() if row.tenant == _OPEN]
    resume_at = _AT + timedelta(minutes=5)
    for outcome, at, resume in (
        ("failed", _AT, None),
        ("deferred", _AT + timedelta(seconds=1), _AT + timedelta(hours=1)),
        ("deferred", _AT + timedelta(seconds=2), resume_at),
    ):
        world.insert(
            s.close_intent_attempts,
            tenant_id=_OPEN,
            intent_id=intent.intent_id,
            attempted_at=at,
            outcome=outcome,
            resume_at=resume,
        )

    [read] = [row.intent for row in world.corpus.pending_close_intents() if row.tenant == _OPEN]
    assert (read.attempt_count, read.last_attempt_at, read.resume_at) == (1, _AT, resume_at)


def test_candidacy_is_keyed_by_open_tenant(world: _World) -> None:
    read = world.corpus.candidacy(_EXTRACTOR)
    assert set(read) == {world.carried, _OPEN}
    for tenant in (world.carried, _OPEN):
        assert read[tenant].visible_segment_ids == frozenset({_segment(tenant)})
        assert read[tenant].candidate_segment_ids == [_segment(tenant)]


def test_derived_segment_ids_are_keyed_by_open_tenant(world: _World) -> None:
    assert world.corpus.derived_segment_ids() == {
        world.carried: frozenset({_segment(world.carried)}),
        _OPEN: frozenset({_segment(_OPEN)}),
    }


def test_closing_candidates_are_the_open_tenants_chunks(world: _World) -> None:
    candidates = world.corpus.closing_candidates(_BEFORE, _AFTER, 50)
    assert set(candidates.chunk_ids) == {_live(world.carried), _live(_OPEN)}


def _tenant_label(tenant: TenantId, sources: Collection[str]) -> WorkRefLabel:
    """A label that names the tenant it was asked for beside the ref, so a test sees whose rendered it; a ref whose
    source was not asked for raises ``KeyError``."""
    bound = dict.fromkeys(sources, tenant)
    return lambda ref: f"{bound[ref.source]}:{ref.ref}"


def test_step_facts_are_the_open_tenants_chunks_each_tagged_and_labelled_in_its_tenant(world: _World) -> None:
    facts = world.corpus.step_facts_for([_live(t) for t in (world.carried, _OPEN, _CLOSED)], _tenant_label)
    assert {chunk_id: f.tenant for chunk_id, f in facts.items()} == {
        _live(world.carried): world.carried,
        _live(_OPEN): _OPEN,
    }
    assert {chunk_id: f.work_refs for chunk_id, f in facts.items()} == {
        _live(world.carried): (f"{world.carried}:{_live(world.carried)}",),
        _live(_OPEN): (f"{_OPEN}:{_live(_OPEN)}",),
    }


def test_step_facts_bind_each_open_tenant_once_over_the_sources_its_own_chunks_name(world: _World) -> None:
    second = "ch_second"
    world.insert(
        s.chunks,
        tenant_id=_OPEN,
        project_id=default_project(world.engine, _OPEN),
        chunk_id=second,
        graph_id=f"gr_{_OPEN}",
        minted_at=_AT,
        model="",
    )
    for tenant, chunk_id, source in (
        (world.carried, _live(world.carried), "src_carried"),
        (_OPEN, second, "src_open"),
    ):
        world.insert(s.chunk_work_refs, tenant_id=tenant, chunk_id=chunk_id, source=source, ref="2")
    asked: list[tuple[TenantId, frozenset[str]]] = []

    def bind(tenant: TenantId, sources: Collection[str]) -> WorkRefLabel:
        asked.append((tenant, frozenset(sources)))
        return _tenant_label(tenant, sources)

    world.corpus.step_facts_for([*(_live(t) for t in (world.carried, _OPEN, _CLOSED)), second], bind)

    assert sorted(asked) == sorted(
        [(world.carried, frozenset({"src", "src_carried"})), (_OPEN, frozenset({"src", "src_open"}))]
    )


def test_step_facts_statement_count_is_constant_within_one_batch(world: _World) -> None:
    one = [_live(world.carried)]
    two = [*one, _live(_OPEN)]
    assert set(world.corpus.step_facts_for(two, _tenant_label)) == set(two)
    small = count_queries(world.engine, lambda: world.corpus.step_facts_for(one, _tenant_label))
    large = count_queries(world.engine, lambda: world.corpus.step_facts_for(two, _tenant_label))
    assert small > 0
    assert large == small


def test_step_facts_leave_out_a_closed_tenants_row_in_every_table_they_read(world: _World) -> None:
    """The closed tenant holds a row beside its chunk in each table the trace reads (``_seed_tenant`` seeds the
    rest): none comes back."""
    chunk = _live(_CLOSED)
    project = default_project(world.engine, _CLOSED)
    tenant = {"tenant_id": _CLOSED, "chunk_id": chunk}
    seeded = {
        s.chunk_pause_facts: {"paused": True, "set_at": _AT, "set_by": "test"},
        s.requeues: {"requeued_at": _AT},
        s.chunk_promoted: {"promoted_at": _AT},
        s.chunk_demoted: {"demoted_at": _AT},
        s.chunk_stopped: {"stopped_at": _AT},
        s.chunk_completed: {"completed_at": _AT, "completed_by": "test"},
        s.route_released: {"released_at": _AT, "seq": 1},
        s.epoch_owners: {"epoch": 1, "runner_id": "r1", "recorded_at": _AT},
        s.chunk_bounces: {"epoch": 1, "cause": "c", "envelope": "{}", "recorded_at": _AT},
        s.hub_node_poll: {"node_id": "nd_1", "epoch": 1, "polled_at": _AT, "kind": "k"},
        s.decisions: {
            "decision_id": "dc_closed",
            "node_id": "nd_1",
            "node_name": "n",
            "epoch": 1,
            "choices": "[]",
            "submitted_at": _AT,
            "project_id": project,
        },
        s.questions: {
            "question_id": "qn_closed",
            "runner_id": "r1",
            "epoch": 1,
            "question": "q",
            "options": "[]",
            "asked_at": _AT,
            "project_id": project,
        },
        s.chunk_migrations: {
            "migration_id": "mg_closed",
            "from_graph_id": f"gr_{_CLOSED}",
            "to_graph_id": f"gr_{_CLOSED}",
            "epoch": 1,
            "recorded_at": _AT,
        },
        s.escalations: {"epoch": 1, "recorded_at": _AT, "takeover_command": "", "wrapped_takeover_command": ""},
        s.chunk_restarts: {
            "graph_id": f"gr_{_CLOSED}",
            "to_node_id": "nd_1",
            "epoch": 1,
            "restarted_by": "test",
            "recorded_at": _AT,
        },
        s.route_created: {
            "route_id": "rt_closed",
            "runner_id": "r1",
            "workspace_id": "ws",
            "created_at": _AT,
            "seq": 1,
        },
        s.flow_submissions: {
            "submission_id": "sb_closed",
            "node_id": "nd_1",
            "epoch": 1,
            "generation": 0,
            "arrival": 0,
            "submitted_at": _AT,
        },
    }
    for table, values in seeded.items():
        world.insert(table, **tenant, **values)
    world.insert(
        s.decision_resolutions,
        tenant_id=_CLOSED,
        decision_id="dc_closed",
        choice="c",
        resolved_by="test",
        resolved_at=_AT,
    )
    world.insert(
        s.chunk_dependencies,
        tenant_id=_CLOSED,
        dependency_id="dp_closed",
        dependent_chunk_id=chunk,
        prerequisite_chunk_id=_gone(_CLOSED),
        declared_at=_AT,
        declared_by="test",
    )
    held = {*seeded, s.decision_resolutions, s.chunk_dependencies}
    from_seed = {s.transitions, s.lease_facts, s.usage_facts, s.chunk_work_refs}
    assert set(tables(Projection.TRACE)) <= held | from_seed
    assert world.corpus.step_facts_for([chunk], _tenant_label) == {}


def test_usage_pages_are_the_open_tenants_rows_each_with_its_tenant(world: _World) -> None:
    rows = {(row.tenant, row.chunk_id) for row in world.corpus.usage_after(UsagePosition(_BEFORE), _AFTER, 50)}
    assert rows == {(world.carried, _live(world.carried)), (_OPEN, _live(_OPEN))}


def test_marker_and_drop_pages_are_the_open_tenants_rows_each_with_its_tenant(world: _World) -> None:
    markers = world.corpus.markers_after(EventsPosition(_BEFORE), _AFTER, 50, extractor_version=None)
    drops = world.corpus.drops_after(EventsPosition(_BEFORE), _AFTER, 50)
    assert {(m.tenant, m.segment_id) for m in markers} == {(t, _segment(t)) for t in (world.carried, _OPEN)}
    assert {(d.tenant, d.segment_id) for d in drops} == {(t, f"sg_dropped_{t}") for t in (world.carried, _OPEN)}
    derived = world.corpus.derivations(markers)
    assert {(d.marker.tenant, d.chunk_id) for d in derived} == {(t, _live(t)) for t in (world.carried, _OPEN)}


def _tie(world: _World) -> None:
    """A marker and a drop of one segment id at one instant in each open tenant — a runner-minted id two tenants
    may each hold."""
    for tenant in (world.carried, _OPEN):
        world.insert(
            s.transcript_event_derivations,
            tenant_id=tenant,
            segment_id="sg_tied",
            extractor_version=_EXTRACTOR,
            content_fingerprint="fp",
            derived_at=_AT,
            event_count=0,
            complete=True,
        )
        world.insert(
            s.transcript_event_drops,
            tenant_id=tenant,
            segment_id="sg_tied",
            chunk_id=_live(tenant),
            epoch=1,
            spawn_generation=0,
            dropped_at=_AT,
        )


def test_a_page_ending_between_two_tenants_at_one_position_resumes_at_the_other(world: _World) -> None:
    _tie(world)
    reads: dict[str, Callable[[EventsPosition, int], Sequence[EventsItem]]] = {
        "markers": lambda at, limit: world.corpus.markers_after(at, _AFTER, limit, extractor_version=None),
        "drops": lambda at, limit: world.corpus.drops_after(at, _AFTER, limit),
    }
    for name, read in reads.items():
        paged: list[EventsItem] = []
        position = EventsPosition(_BEFORE)
        while page := read(position, 1):
            paged += page
            position = position_of(page[-1])
        assert paged == list(read(EventsPosition(_BEFORE), 50)), name
        assert sorted(item.tenant or "" for item in paged if item.segment_id == "sg_tied") == sorted(
            [world.carried, _OPEN]
        ), name


def test_the_recorded_events_cursor_keeps_its_tenant_so_a_tie_split_by_a_pass_resumes_at_the_other(
    world: _World,
) -> None:
    _tie(world)
    cursor = EgressStore(
        hub_level_connections(world.engine), hub_events=hub_events_of(world.engine), usage=world.corpus
    )
    exported: list[EventsItem] = []
    position = EventsPosition(_BEFORE)
    after: int | None = None
    while page := world.corpus.markers_after(position, _AFTER, 1, extractor_version=None):
        exported += page
        assert cursor.append_cursor(
            EgressCheckpoint("events", None, UsagePosition(_BEFORE), 1, (), _AT, position_of(page[-1])), after=after
        )
        recorded = cursor.newest_cursor("events")
        assert recorded is not None and recorded.events is not None
        after = recorded.cursor_id
        position = recorded.events
    assert exported == list(world.corpus.markers_after(EventsPosition(_BEFORE), _AFTER, 50, extractor_version=None))
    assert sorted(m.tenant or "" for m in exported if m.segment_id == "sg_tied") == sorted([world.carried, _OPEN])


def test_a_position_recorded_without_its_tenant_resumes_past_every_tenant_at_it(world: _World) -> None:
    _tie(world)
    world.insert(
        s.transcript_event_derivations,
        tenant_id=_OPEN,
        segment_id="sg_zz",
        extractor_version=_EXTRACTOR,
        content_fingerprint="fp",
        derived_at=_AT,
        event_count=0,
        complete=True,
    )
    recorded = EventsPosition(_AT, "sg_tied", _EXTRACTOR)
    every = world.corpus.markers_after(EventsPosition(_BEFORE), _AFTER, 50, extractor_version=None)
    resumed = world.corpus.markers_after(recorded, _AFTER, 50, extractor_version=None)
    assert [position_of(m) for m in resumed] == [position_of(m) for m in every if position_of(m) > recorded]
    assert "sg_zz" in {m.segment_id for m in resumed}
    assert all(m.segment_id != "sg_tied" for m in resumed)
    drops = world.corpus.drops_after(EventsPosition(_AT, "sg_tied"), _AFTER, 50)
    assert all(d.segment_id != "sg_tied" for d in drops)


def test_backfill_epochs_are_the_open_tenants_each_with_its_tenant(world: _World) -> None:
    epochs = world.corpus.epochs_minted_between(_BEFORE, _AFTER, None, 50)
    assert {(e.tenant, e.chunk_id) for e in epochs} == {(t, _live(t)) for t in (world.carried, _OPEN)}
    every = [EpochKey(_live(t), 1) for t in (world.carried, _OPEN, _CLOSED)]
    markers = world.corpus.epoch_markers(every, extractor_version=_EXTRACTOR)
    drops = world.corpus.epoch_drops(every)
    assert {(m.tenant, m.segment_id) for m in markers} == {(t, _segment(t)) for t in (world.carried, _OPEN)}
    assert {(d.tenant, d.segment_id) for d in drops} == {(t, f"sg_dropped_{t}") for t in (world.carried, _OPEN)}


def test_the_probes_answer_per_tenant_in_one_statement_and_count_a_closed_tenant(tmp_path: Path) -> None:
    world = _World(tmp_path)
    tenants = {world.carried, _OPEN, _CLOSED}
    assert count_queries(world.engine, world.corpus.live_work_refs_signature) == 1
    assert count_queries(world.engine, world.corpus.derivation_signature) == 1
    work_refs, derivation = world.corpus.live_work_refs_signature(), world.corpus.derivation_signature()
    assert set(work_refs) == set(derivation) == tenants
    assert sum(signature.segment_count for signature in derivation.values()) == 3
    close_tenant(world.engine, _CLOSED)
    assert world.corpus.live_work_refs_signature() == work_refs
    assert world.corpus.derivation_signature() == derivation


def test_a_row_in_one_tenant_moves_only_that_tenants_work_refs_probe(tmp_path: Path) -> None:
    world = _World(tmp_path)
    before = world.corpus.live_work_refs_signature()
    world.insert(s.chunk_work_refs, tenant_id=_OPEN, chunk_id=_live(_OPEN), source="src", ref="another")
    after = world.corpus.live_work_refs_signature()
    assert after[_OPEN] != before[_OPEN]
    assert {t: sig for t, sig in after.items() if t != _OPEN} == {t: sig for t, sig in before.items() if t != _OPEN}


def test_work_source_changes_alone_move_only_their_tenants_probe_not_the_flow_probe(tmp_path: Path) -> None:
    world = _World(tmp_path)
    source_only = TenantId("ten_source_only")
    world.insert(s.tenants, tenant_id=source_only, name=source_only, created_at=_AT, created_by="test")
    close_tenant(world.engine, _CLOSED)

    def change(tenant: TenantId, kind: str) -> None:
        world.insert(
            s.config_changes,
            tenant_id=tenant,
            recorded_at=_AT,
            actor="test",
            door="api",
            record_kind=kind,
            record_key="key",
            revision=1,
            op="edit",
            diff="[]",
        )

    before = world.corpus.live_work_refs_signature()
    flow = world.corpus.flow_lines_signature()
    change(_OPEN, "secret")
    assert world.corpus.live_work_refs_signature() == before
    change(source_only, "work_source")
    after = world.corpus.live_work_refs_signature()
    assert source_only in after
    assert {t: sig for t, sig in after.items() if t != source_only} == before
    change(_CLOSED, "work_source")
    closed = world.corpus.live_work_refs_signature()
    assert closed[_CLOSED] != after[_CLOSED]
    assert {t: sig for t, sig in closed.items() if t != _CLOSED} == {t: sig for t, sig in after.items() if t != _CLOSED}
    assert world.corpus.flow_lines_signature() == flow
    assert count_queries(world.engine, world.corpus.live_work_refs_signature) == 1


def test_every_corpus_statement_carries_the_hub_scoped_marker(world: _World) -> None:
    marked: list[bool] = []

    def record(conn: sa.Connection, *_: object) -> None:
        marked.append(bool(conn.get_execution_options().get(HUB_SCOPED_OPTION)))

    event.listen(world.engine, "before_execute", record)
    try:
        world.corpus.live_work_refs()
        world.corpus.live_work_refs_signature()
        world.corpus.pending_close_intents()
        world.corpus.tenants_with_live_cadences()
        world.corpus.derivation_signature()
        world.corpus.candidacy(_EXTRACTOR)
        world.corpus.derived_segment_ids()
        world.corpus.closing_candidates(_BEFORE, _AFTER, 50)
        world.corpus.step_facts_for([_live(_OPEN)], _tenant_label)
        world.corpus.usage_after(UsagePosition(_BEFORE), _AFTER, 50)
        markers = world.corpus.markers_after(EventsPosition(_BEFORE), _AFTER, 50, extractor_version=None)
        world.corpus.drops_after(EventsPosition(_BEFORE), _AFTER, 50)
        world.corpus.derivations(markers)
        epochs = world.corpus.epochs_minted_between(_BEFORE, _AFTER, None, 50)
        world.corpus.epoch_markers(epochs, extractor_version=None)
        world.corpus.epoch_drops(epochs)
    finally:
        event.remove(world.engine, "before_execute", record)
    assert marked
    assert all(marked)
