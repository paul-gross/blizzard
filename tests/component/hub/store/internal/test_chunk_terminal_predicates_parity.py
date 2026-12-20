"""Every SQL form of "the chunk is terminal" agrees with :meth:`ChunkFacts.status` (component tier).

Over a world seeded across every terminal branch, the open-question list, open-decision list and live prefilter
read each chunk as the derivation does, and ``chunk_is_terminal`` agrees with
:meth:`ChunkFacts.terminal_verdict`. The prefilter may keep extra residue, never drop a live chunk."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import (
    Column,
    ColumnElement,
    Connection,
    DateTime,
    Engine,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    insert,
    literal,
    select,
)
from structlog import get_logger

from tests.support.chunk_world import (
    OLD,
    complete,
    done_by_transition,
    every_branch,
    hub_with_graph,
    migration,
    mint,
    restart,
    stop,
    transition,
)
from tests.support.scaffolding import (
    HubHarness,
    chunk_stores,
    hub_store_connections,
    seed_chunk_record,
    seed_project,
    stamp,
)
from winter_fleet.foundation.chunk_status import TERMINAL_STATUSES, ChunkStatus
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts
from winter_fleet.hub.domain.chunk.ports.decisions import IReadChunkDecisionsRepository
from winter_fleet.hub.domain.chunk.ports.facts import IReadChunkFactsRepository
from winter_fleet.hub.domain.chunk.ports.fence import EpochAdmission
from winter_fleet.hub.domain.chunk.ports.questions import IReadChunkQuestionsRepository
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.errors import HubStoreErrorFactory
from winter_fleet.hub.store.internal import chunk_rows
from winter_fleet.hub.store.internal.chunk_rows import QUESTIONS, ephemeral_ids_select, fence
from winter_fleet.hub.store.internal.chunk_terminal_predicates import (
    chunk_is_terminal,
    maybe_live,
    settled_done,
    settled_stopped,
)
from winter_fleet.hub.store.locking import lock_chunk_row
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.tenancy import StoreScope, TenantId

_EPOCH = 99


def _park_a_question_and_a_decision_on_every_chunk(hub: HubHarness, chunk_ids: list[str]) -> None:
    at = hub.clock.now()
    with hub.engine.begin() as conn:
        for chunk_id in chunk_ids:
            conn.execute(
                insert(s.questions).values(
                    stamp(
                        s.questions,
                        question_id=f"qn_{chunk_id}",
                        chunk_id=chunk_id,
                        node_id="nd_1",
                        runner_id="r",
                        epoch=_EPOCH,
                        question="continue?",
                        options="[]",
                        asked_at=at,
                    )
                )
            )
            conn.execute(
                insert(s.decisions).values(
                    stamp(
                        s.decisions,
                        decision_id=f"dec_{chunk_id}",
                        chunk_id=chunk_id,
                        node_id="nd_1",
                        node_name="gate",
                        epoch=_EPOCH,
                        choices=json.dumps([{"name": "ok", "description": "go"}]),
                        submitted_at=at,
                    )
                )
            )


def _sql_terminal(connections: ScopedConnections, chunk_id: str) -> bool:
    with connections.read("chunk_is_terminal") as conn:
        return bool(conn.execute(select(chunk_is_terminal(connections, literal(chunk_id)))).scalar())


def _fence_refuses_as_terminal(hub: HubHarness, chunk_id: str, *, terminal: bool) -> bool:
    with hub_store_connections(hub.engine).write("seed") as conn:
        lock_chunk_row(conn, chunk_id)
        refusal = fence(conn, chunk_id, epoch=_EPOCH, admission=EpochAdmission.AT_OR_ABOVE, terminal=terminal)
    return refusal is not None and refusal.latest is None


def test_every_terminal_form_agrees_with_the_derived_status(tmp_path: Path) -> None:
    hub = hub_with_graph(tmp_path)
    every_branch(hub)
    facts = hub.default_adapter(IReadChunkFactsRepository).load_all_facts()
    # A terminal and a non-terminal transition at an identical instant and epoch derive by fact order
    # and no write path records it, so the predicate leaves it live — the one residue.
    residue = {chunk_id for chunk_id in facts if chunk_id.startswith("ch_mixed_tie_")}
    decided = {chunk_id: f.status() for chunk_id, f in facts.items() if chunk_id not in residue}
    live_ids = {chunk_id for chunk_id, status in decided.items() if status not in TERMINAL_STATUSES}
    terminal_ids = set(decided) - live_ids
    assert "ch_migrated_old" in live_ids  # a migration wins its tie with a terminal transition by kind rank
    assert {"ch_tie_old", "ch_done_transition_old", "ch_stopped_old"} <= terminal_ids
    _park_a_question_and_a_decision_on_every_chunk(hub, sorted(facts))

    open_question_chunks = {
        q.chunk_id for q in hub.default_adapter(IReadChunkQuestionsRepository).list_open_questions()
    } - residue
    open_decision_chunks = {
        d.chunk_id for d in hub.default_adapter(IReadChunkDecisionsRepository).list_open_decisions()
    } - residue
    connections = hub_store_connections(hub.engine)
    with connections.read("maybe_live") as conn:
        kept = set(
            conn.execute(connections.select(s.chunks, s.chunks.c.chunk_id).where(maybe_live(connections))).scalars()
        )

    assert open_question_chunks == live_ids
    assert open_decision_chunks == live_ids
    assert live_ids | residue <= kept
    for chunk_id in sorted(decided):
        verdict = ChunkFacts.terminal_verdict(facts[chunk_id])
        assert verdict is (chunk_id in terminal_ids), chunk_id
        assert _sql_terminal(connections, chunk_id) is verdict, chunk_id
        assert _fence_refuses_as_terminal(hub, chunk_id, terminal=verdict) is verdict, chunk_id


def _derived_newest_done(hub: HubHarness, project: ProjectId | None = None) -> list[str]:
    """Every ``done`` chunk of the scope newest first, ranked the way :class:`ChunkFacts` derives it."""
    visible = {
        c.chunk_id
        for c in hub.default_adapter(IReadChunkRecordRepository).list_all()
        if project is None or c.project_id == project
    }
    ranked: list[tuple[datetime, str]] = []
    for chunk_id, facts in hub.default_adapter(IReadChunkFactsRepository).load_all_facts().items():
        completed_at = facts.completed_at()
        # The tie residue the SQL form leaves live is not ranked.
        if chunk_id not in visible or chunk_id.startswith("ch_mixed_tie_"):
            continue
        if facts.status() is ChunkStatus.DONE and completed_at is not None:
            ranked.append((completed_at, chunk_id))
    return [chunk_id for _, chunk_id in sorted(ranked, reverse=True)]


def _assert_newest_done_is_derived(hub: HubHarness, project: ProjectId | None = None) -> list[str]:
    expected = _derived_newest_done(hub, project)
    record = hub.default_adapter(IReadChunkRecordRepository)
    for limit in range(1, len(expected) + 3):
        assert record.newest_done(limit=limit, project=project) == expected[:limit], limit
    return expected


def test_newest_done_ranks_by_the_derived_completion_instant(tmp_path: Path) -> None:
    hub = hub_with_graph(tmp_path)
    every_branch(hub)
    assert len(_assert_newest_done_is_derived(hub)) > 2


def test_newest_done_ranks_a_chunk_once_by_the_fact_that_finished_it(tmp_path: Path) -> None:
    hub = hub_with_graph(tmp_path)
    hour = timedelta(hours=1)

    # Completed before its terminal transition: it ranks by the completion, never the newer transition.
    done_by_transition(hub, "ch_both", ago=1 * hour)
    complete(hub, "ch_both", ago=6 * hour)

    mint(hub, "ch_recompleted", ago=OLD)
    for ago in (9 * hour, 2 * hour, 7 * hour):
        complete(hub, "ch_recompleted", ago=ago)

    mint(hub, "ch_stopped_then_completed", ago=OLD)
    stop(hub, "ch_stopped_then_completed", ago=8 * hour)
    complete(hub, "ch_stopped_then_completed", ago=3 * hour)

    done_by_transition(hub, "ch_superseded", ago=1 * hour)
    restart(hub, "ch_superseded", epoch=3, ago=timedelta(minutes=30))

    mint(hub, "ch_finished_twice", ago=OLD)
    transition(hub, "ch_finished_twice", RESERVED_TERMINAL, epoch=1, ago=10 * hour)
    transition(hub, "ch_finished_twice", RESERVED_TERMINAL, epoch=2, ago=4 * hour)

    # Terminal transitions tied on an instant, a migration there superseding the lower epoch only: the chunk is
    # still done. The ids run against the epochs, so the transition id alone would keep the superseded row.
    mint(hub, "ch_epoch_tie", ago=OLD)
    for epoch, transition_id in ((1, "tr_epoch_tie_b"), (2, "tr_epoch_tie_a")):
        transition(hub, "ch_epoch_tie", RESERVED_TERMINAL, epoch=epoch, ago=5 * hour, transition_id=transition_id)
    migration(hub, "ch_epoch_tie", epoch=1, ago=5 * hour)

    # One instant across both sides: ``chunk_id`` breaks the tie, whichever side holds it.
    done_by_transition(hub, "ch_same_instant_a", ago=11 * hour)
    mint(hub, "ch_same_instant_b", ago=OLD)
    complete(hub, "ch_same_instant_b", ago=11 * hour)
    done_by_transition(hub, "ch_same_instant_c", ago=11 * hour)

    assert _assert_newest_done_is_derived(hub) == [
        "ch_recompleted",
        "ch_stopped_then_completed",
        "ch_finished_twice",
        "ch_epoch_tie",
        "ch_both",
        "ch_same_instant_c",
        "ch_same_instant_b",
        "ch_same_instant_a",
    ]


@pytest.mark.parametrize("by", ["transition", "completion"])
def test_newest_done_breaks_a_tie_at_the_limit_by_chunk_id_within_one_side(tmp_path: Path, by: str) -> None:
    hub = hub_with_graph(tmp_path)
    # Written in descending id order, so a read left in index order meets the lowest id first.
    for chunk_id in ("ch_tied_c", "ch_tied_b", "ch_tied_a"):
        mint(hub, chunk_id, ago=OLD)
        if by == "transition":
            transition(hub, chunk_id, RESERVED_TERMINAL, epoch=1, ago=timedelta(hours=1))
        else:
            complete(hub, chunk_id, ago=timedelta(hours=1))

    assert _assert_newest_done_is_derived(hub) == ["ch_tied_c", "ch_tied_b", "ch_tied_a"]


def test_newest_done_fills_the_limit_past_excluded_candidates(tmp_path: Path) -> None:
    hub = hub_with_graph(tmp_path)
    hour = timedelta(hours=1)
    for n in range(2):
        done_by_transition(hub, f"ch_kept_transition_{n}", ago=(20 + n) * hour)
        mint(hub, f"ch_kept_completion_{n}", ago=OLD)
        complete(hub, f"ch_kept_completion_{n}", ago=(30 + n) * hour)

    # Newer than every kept chunk, more of each kind on each side than the limits below.
    gone: dict[Table, list[str]] = {s.chunk_deleted: [], s.chunk_grouped: []}
    for n in range(3):
        for table, chunk_ids in gone.items():
            done_by_transition(hub, f"ch_{table.name}_transition_{n}", ago=(1 + n) * hour)
            mint(hub, f"ch_{table.name}_completion_{n}", ago=OLD)
            complete(hub, f"ch_{table.name}_completion_{n}", ago=(1 + n) * hour)
            chunk_ids += [f"ch_{table.name}_transition_{n}", f"ch_{table.name}_completion_{n}"]
        done_by_transition(hub, f"ch_restarted_{n}", ago=(1 + n) * hour)
        restart(hub, f"ch_restarted_{n}", epoch=3, ago=timedelta(minutes=1))
        mint(hub, f"ch_completion_then_stopped_{n}", ago=OLD)
        complete(hub, f"ch_completion_then_stopped_{n}", ago=(1 + n) * hour)
        stop(hub, f"ch_completion_then_stopped_{n}", ago=timedelta(minutes=1))
        done_by_transition(hub, f"ch_transition_then_stopped_{n}", ago=(1 + n) * hour)
        stop(hub, f"ch_transition_then_stopped_{n}", ago=timedelta(minutes=1))
    with hub.engine.begin() as conn:
        for chunk_id in gone[s.chunk_deleted]:
            conn.execute(
                insert(s.chunk_deleted).values(
                    stamp(s.chunk_deleted, chunk_id=chunk_id, deleted_at=hub.clock.now(), deleted_by="op")
                )
            )
        for chunk_id in gone[s.chunk_grouped]:
            conn.execute(
                insert(s.chunk_grouped).values(
                    stamp(
                        s.chunk_grouped,
                        chunk_id=chunk_id,
                        grouped_into="ch_kept_transition_0",
                        grouped_at=hub.clock.now(),
                    )
                )
            )

    assert _assert_newest_done_is_derived(hub) == [
        "ch_kept_transition_0",
        "ch_kept_transition_1",
        "ch_kept_completion_0",
        "ch_kept_completion_1",
    ]


def test_newest_done_narrows_both_sides_to_the_project(tmp_path: Path) -> None:
    hub = hub_with_graph(tmp_path)
    every_branch(hub)
    other = seed_project(hub.engine, "other")
    hour = timedelta(hours=1)
    stores = chunk_stores(hub.engine, hub.clock)
    for chunk_id in ("ch_other_transition", "ch_other_completion"):
        chunk = Chunk(
            chunk_id=chunk_id,
            graph_id="gr_1",
            work_refs=[],
            minted_at=hub.clock.now() - OLD,
            default_model=[],
            project_id=other,
        )
        seed_chunk_record(stores, chunk)
    transition(hub, "ch_other_transition", RESERVED_TERMINAL, epoch=1, ago=100 * hour)
    complete(hub, "ch_other_completion", ago=101 * hour)

    assert _assert_newest_done_is_derived(hub, other) == ["ch_other_transition", "ch_other_completion"]
    projects = {c.project_id for c in hub.default_adapter(IReadChunkRecordRepository).list_all()} - {other}
    (first,) = projects
    assert "ch_other_transition" not in _assert_newest_done_is_derived(hub, first)


# --- every nested statement is confined to the scope's tenant ------------------------------------
#
# The live schema carries no tenant key yet, so these run the shared builders over stand-in tables
# that do. Two tenants hold the same chunk and question ids with opposite facts: a predicate, a
# ``UNION`` arm or an outer join that read the other tenant's rows would answer for the wrong chunk.

TEN_A = TenantId("ten_A")
TEN_B = TenantId("ten_B")
_T1 = datetime(2026, 1, 1, tzinfo=UTC)
_T2 = datetime(2026, 1, 2, tzinfo=UTC)

_md = MetaData()


def _tenant_table(name: str, *columns: Column[Any]) -> Table:
    return Table(
        name,
        _md,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("tenant_id", String, nullable=False),
        Column("chunk_id", String, nullable=False),
        *columns,
    )


def _movement(name: str) -> Table:
    return _tenant_table(
        name, Column("recorded_at", DateTime, nullable=False), Column("epoch", Integer, nullable=False)
    )


_STAND_INS = {
    "chunks": _tenant_table("chunks"),
    "chunk_stopped": _tenant_table("chunk_stopped", Column("stopped_at", DateTime, nullable=False)),
    "chunk_completed": _tenant_table("chunk_completed", Column("completed_at", DateTime, nullable=False)),
    "transitions": _tenant_table(
        "transitions",
        Column("transition_id", String, nullable=False),
        Column("to_node_id", String, nullable=False),
        Column("recorded_at", DateTime, nullable=False),
        Column("epoch", Integer, nullable=False),
    ),
    "chunk_migrations": _movement("chunk_migrations"),
    "chunk_restarts": _movement("chunk_restarts"),
    "chunk_grouped": _tenant_table("chunk_grouped"),
    "chunk_deleted": _tenant_table("chunk_deleted"),
    "questions": _tenant_table("questions", Column("question_id", String, nullable=False)),
    "question_answers": _tenant_table(
        "question_answers",
        Column("question_id", String, nullable=False),
        Column("answer", String, nullable=False),
        Column("answered_by", String, nullable=False),
        Column("answered_at", DateTime, nullable=False),
    ),
    "answer_deliveries": _tenant_table(
        "answer_deliveries",
        Column("question_id", String, nullable=False),
        Column("delivered_at", DateTime, nullable=False),
    ),
}


def _seed(conn: Connection) -> None:
    t = _STAND_INS

    def add(table: str, tenant: TenantId, chunk_id: str, **values: Any) -> None:
        conn.execute(insert(t[table]).values(tenant_id=tenant, chunk_id=chunk_id, **values))

    for tenant in (TEN_A, TEN_B):
        for chunk_id in ("ch_live", "ch_stopped", "ch_done", "ch_fresh"):
            add("chunks", tenant, chunk_id)
    # Tenant A: ch_stopped is stopped, ch_done moved into the terminal, ch_fresh was completed by an
    # operator; ch_live is untouched.
    add("chunk_stopped", TEN_A, "ch_stopped", stopped_at=_T1)
    add("chunk_completed", TEN_A, "ch_fresh", completed_at=_T1)
    add("transitions", TEN_A, "ch_done", transition_id="tr_a", to_node_id=RESERVED_TERMINAL, recorded_at=_T1, epoch=1)
    # Tenant B, the same ids: ch_live is stopped, ch_stopped completed after A's stop, and ch_done's
    # terminal transition is superseded by a newer movement and a migration; ch_fresh is untouched.
    add("chunk_stopped", TEN_B, "ch_live", stopped_at=_T1)
    add("chunk_completed", TEN_B, "ch_stopped", completed_at=_T2)
    add("transitions", TEN_B, "ch_done", transition_id="tr_b1", to_node_id=RESERVED_TERMINAL, recorded_at=_T1, epoch=1)
    add("transitions", TEN_B, "ch_done", transition_id="tr_b2", to_node_id="nd_work", recorded_at=_T2, epoch=1)
    add("chunk_migrations", TEN_B, "ch_done", recorded_at=_T2, epoch=1)
    add("chunk_restarts", TEN_B, "ch_done", recorded_at=_T2, epoch=1)
    add("transitions", TEN_B, "ch_live", transition_id="tr_b3", to_node_id=RESERVED_TERMINAL, recorded_at=_T1, epoch=1)
    # Ephemeral: A grouped one chunk away, B deleted another.
    add("chunk_grouped", TEN_A, "ch_gone_a")
    add("chunk_deleted", TEN_B, "ch_gone_b")
    # One question id in both tenants: only B's is answered and delivered.
    add("questions", TEN_A, "ch_live", question_id="qn_1")
    add("questions", TEN_B, "ch_live", question_id="qn_1")
    add("question_answers", TEN_B, "ch_live", question_id="qn_1", answer="yes", answered_by="op", answered_at=_T1)
    add("answer_deliveries", TEN_B, "ch_live", question_id="qn_1", delivered_at=_T2)


@pytest.fixture
def stand_in_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """A store of the stand-in tables, seeded for two tenants, with the shared builders reading them
    in place of the live schema's."""
    for name, table in _STAND_INS.items():
        monkeypatch.setattr(s, name, table)
    monkeypatch.setattr(chunk_rows, "_EPHEMERAL_TABLES", (_STAND_INS["chunk_grouped"], _STAND_INS["chunk_deleted"]))
    engine = create_engine(f"sqlite:///{tmp_path / 'stand_in.db'}")
    _md.create_all(engine)
    with engine.begin() as conn:
        _seed(conn)
    yield engine
    engine.dispose()


def _scoped(engine: Engine, tenant: TenantId) -> ScopedConnections:
    return ScopedConnections(engine, HubStoreErrorFactory(get_logger("test")), StoreScope(tenant))


def _chunk_ids(connections: ScopedConnections, predicate: ColumnElement[bool]) -> set[str]:
    chunks = _STAND_INS["chunks"]
    with connections.read("test") as conn:
        return set(conn.execute(connections.select(chunks, chunks.c.chunk_id).where(predicate)).scalars())


@pytest.mark.parametrize(
    ("tenant", "live", "stopped", "done"),
    [
        (TEN_A, {"ch_live"}, {"ch_stopped"}, {"ch_done", "ch_fresh"}),
        (TEN_B, {"ch_done", "ch_fresh"}, {"ch_live"}, {"ch_stopped"}),
    ],
    ids=["tenant_a", "tenant_b"],
)
def test_each_terminal_predicate_reads_only_its_scope_facts(
    stand_in_engine: Engine, tenant: TenantId, live: set[str], stopped: set[str], done: set[str]
) -> None:
    connections = _scoped(stand_in_engine, tenant)
    assert _chunk_ids(connections, maybe_live(connections)) == live
    assert _chunk_ids(connections, settled_stopped(connections)) == stopped
    assert _chunk_ids(connections, settled_done(connections)) == done
    assert _chunk_ids(connections, settled_done(connections, finished_before=_T2 + timedelta(days=1))) == done


def test_the_bound_terminal_read_without_a_from_reads_only_its_scope(stand_in_engine: Engine) -> None:
    tenant_a, tenant_b = _scoped(stand_in_engine, TEN_A), _scoped(stand_in_engine, TEN_B)
    assert _sql_terminal(tenant_a, "ch_stopped") is True
    assert _sql_terminal(tenant_a, "ch_live") is False
    assert _sql_terminal(tenant_b, "ch_live") is True
    assert _sql_terminal(tenant_b, "ch_done") is False
    assert _sql_terminal(tenant_b, "ch_fresh") is False


def test_each_ephemeral_union_arm_is_scoped(stand_in_engine: Engine) -> None:
    chunks = _STAND_INS["chunks"]
    for tenant, gone in ((TEN_A, "ch_gone_a"), (TEN_B, "ch_gone_b")):
        connections = _scoped(stand_in_engine, tenant)
        with connections.read("test") as conn:
            assert set(conn.execute(ephemeral_ids_select(connections)).scalars()) == {gone}
            assert chunk_rows.ephemeral_ids(conn) == {gone}
        assert _chunk_ids(connections, chunks.c.chunk_id.not_in(ephemeral_ids_select(connections))) == {
            "ch_live",
            "ch_stopped",
            "ch_done",
            "ch_fresh",
        }


def test_the_question_read_keeps_its_outer_joins_outer_within_the_scope(stand_in_engine: Engine) -> None:
    a, b = _scoped(stand_in_engine, TEN_A), _scoped(stand_in_engine, TEN_B)
    with a.read("test") as conn:
        (row_a,) = conn.execute(QUESTIONS.select(a)).all()
    with b.read("test") as conn:
        (row_b,) = conn.execute(QUESTIONS.select(b)).all()
    assert (row_a.tenant_id, row_a.answered_by, row_a.delivered_at) == (TEN_A, None, None)
    assert (row_b.tenant_id, row_b.answered_by) == (TEN_B, "op")
    assert row_b.delivered_at is not None
