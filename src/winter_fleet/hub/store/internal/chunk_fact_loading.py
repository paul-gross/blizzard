"""Chunk-fact loading on a caller's connection — the shared helper every adapter that folds chunk facts reads
through (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Facts only (``bzh:facts-not-status``): each
load folds already-recorded rows on the connection it is handed, under that connection's scope, and derives no status
column. Free functions rather than an adapter's own methods, so a sibling adapter loads facts on its own connection
without reaching into another adapter (``bzh:sibling-adapter-independence``)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Column, Connection, Row, Table

from winter_fleet.foundation.migration_source import MigrationSource
from winter_fleet.foundation.node_steps import Executor
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.chunk.model import (
    BounceFact,
    ChunkFacts,
    DecisionFact,
    EpochOwnerFact,
    EscalationFact,
    HubNodePollFact,
    LeaseFact,
    MigrationFact,
    PauseFact,
    QuestionFact,
    RequeueFact,
    RestartFact,
    RouteCreatedFact,
    RouteReleasedFact,
    RouteTokenMintedFact,
    TransitionFact,
    UsageFact,
)
from winter_fleet.hub.store import schema as s

# Reads decision closure ids from the decisions adapter.
# ast-grep-ignore: bzh:hub-store-adapter-imports
from winter_fleet.hub.store.internal.chunk_decisions_store import decision_closure_ids
from winter_fleet.hub.store.internal.chunk_rows import currently_promoted_ats, graph_id_of_batch
from winter_fleet.hub.store.internal.fact_families import Projection, families
from winter_fleet.hub.store.scoped import ScopedStatements, statements_of

#: Every fact family `ChunkFacts` carries — the default selection for `load_facts` and kin.
ALL_FAMILIES: frozenset[str] = families(Projection.FACTS)

#: Exactly the families `ChunkFacts.status()` reaches — pinned by a mechanical equivalence test.
STATUS_FAMILIES: frozenset[str] = families(Projection.STATUS)

#: The families `_load_batch` has a mapper for — equal to :data:`ALL_FAMILIES`, which
#: `tests/unit/hub/store/internal/test_fact_families.py` checks.
LOADED_FAMILIES: frozenset[str] = frozenset(
    {
        "promoted",
        "stopped",
        "operator_completed",
        "delivery_landed",
        "landed_repos",
        "escalations",
        "leases",
        "epoch_owners",
        "transitions",
        "routes_created",
        "routes_released",
        "route_tokens_minted",
        "questions",
        "decisions",
        "requeues",
        "migrations",
        "restarts",
        "pauses",
        "usage",
        "bounces",
        "hub_node_polls",
    }
)

MOVEMENT_FAMILIES: frozenset[str] = frozenset({"transitions", "migrations", "restarts"})

#: The families a :class:`~winter_fleet.wire.chunk.ChunkStatusView` reaches — :attr:`STATUS_FAMILIES`
#: plus ``usage`` (for :meth:`~winter_fleet.hub.domain.chunk.model.ChunkFacts.usage_total`) and
#: ``epoch_owners`` (for :meth:`~winter_fleet.hub.domain.chunk.model.ChunkFacts.latest_epoch`), the
#: reaches ``status()`` itself doesn't make. :meth:`ChunkFactsStore.status_facts_for`'s narrowing.
TICK_STATUS_FAMILIES: frozenset[str] = STATUS_FAMILIES | frozenset({"usage", "epoch_owners"})


def _rows(
    stmts: ScopedStatements,
    conn: Connection,
    table: Table,
    batch: Sequence[str] | None,
    *columns: Column[Any],
    order_by: Sequence[Column[Any]] = (),
) -> Sequence[Row[Any]]:
    """``table``'s rows (or just ``columns`` of them) for the chunks in ``batch`` — every chunk's
    when ``batch`` is ``None`` — confined to ``stmts``'s tenant."""
    stmt = stmts.select(table, *columns)
    if batch is not None:
        stmt = stmt.where(table.c.chunk_id.in_(batch))
    return conn.execute(stmt.order_by(*order_by)).all()


def load_chunk_facts(
    conn: Connection,
    chunk_ids: Sequence[str] | None,
    *,
    families: frozenset[str] | None = None,
) -> dict[str, ChunkFacts]:
    """The facts of ``chunk_ids`` (every chunk's when ``None``) in ``families`` (every family when ``None``) on
    ``conn``, keyed by chunk id, an id that does not exist dropped; each ``IN`` runs batch by batch."""
    selected = families if families is not None else ALL_FAMILIES
    if chunk_ids is None:
        return _load_batch(conn, None, selected)
    result: dict[str, ChunkFacts] = {}
    for batch in id_batches(chunk_ids):
        result.update(_load_batch(conn, batch, selected))
    return result


def load_pinned_chunk_facts(conn: Connection, pins: Mapping[str, str]) -> dict[str, ChunkFacts]:
    """:func:`load_chunk_facts` over every family for chunks already read live: ``pins`` maps each chunk id to its
    graph pin, read with the chunk, so the chunk row and its ephemeral probes are not read again."""
    result: dict[str, ChunkFacts] = {}
    for batch in id_batches(sorted(pins)):
        result.update(_load_batch(conn, batch, ALL_FAMILIES, pins={chunk_id: pins[chunk_id] for chunk_id in batch}))
    return result


def _load_batch(
    conn: Connection, batch: Sequence[str] | None, families: frozenset[str], *, pins: Mapping[str, str] | None = None
) -> dict[str, ChunkFacts]:
    graph_id_of = dict(pins) if pins is not None else graph_id_of_batch(conn, batch)
    if not graph_id_of:
        return {}
    # The connection's scope governs every read on it — a ``*_conn`` sibling's connection is
    # the caller's, opened through the caller's own scoped seam.
    stmts = statements_of(conn)

    # Ordered: readers take each chunk's transitions as recorded, and left to the planner they arrive in whichever
    # index's order it picks.
    recorded = (s.transitions.c.chunk_id, s.transitions.c.recorded_at)
    transition_rows: Sequence[Row[Any]] = (
        _rows(stmts, conn, s.transitions, batch, order_by=recorded) if "transitions" in families else []
    )
    migration_rows: Sequence[Row[Any]] = (
        _rows(stmts, conn, s.chunk_migrations, batch) if "migrations" in families else []
    )
    restart_rows: Sequence[Row[Any]] = _rows(stmts, conn, s.chunk_restarts, batch) if "restarts" in families else []

    # The executor map spans every graph any fetched movement fact touched, keyed by
    # (graph_id, node_id) so a node id shared by two graphs never collides — built
    # only when a movement family was actually requested.
    executors: dict[tuple[str, str], Executor] = {}
    if {"transitions", "migrations", "restarts"} & families:
        graph_ids = (
            set(graph_id_of.values())
            | {t.graph_id for t in transition_rows}
            | {m.to_graph_id for m in migration_rows}
            | {r.graph_id for r in restart_rows}
            | {r.from_graph_id for r in restart_rows if r.from_graph_id is not None}
        )
        executors = {
            (r.graph_id, r.node_id): Executor(r.executor)
            for graph_batch in id_batches(sorted(graph_ids))
            for r in conn.execute(
                stmts.select(
                    s.graph_nodes, s.graph_nodes.c.graph_id, s.graph_nodes.c.node_id, s.graph_nodes.c.executor
                ).where(s.graph_nodes.c.graph_id.in_(graph_batch))
            ).all()
        }

    transitions: dict[str, list[TransitionFact]] = defaultdict(list)
    for t in transition_rows:
        transitions[t.chunk_id].append(
            TransitionFact(
                to_node_id=t.to_node_id,
                to_node_executor=executors.get((t.graph_id, t.to_node_id), Executor.RUNNER),
                epoch=t.epoch,
                recorded_at=t.recorded_at,
                from_node_id=t.from_node_id,
                choice_name=t.choice_name,
                graph_id=t.graph_id,
                transition_id=t.transition_id,
                reason=t.reason,
            )
        )

    leases: dict[str, list[LeaseFact]] = defaultdict(list)
    if "leases" in families:
        for lease in _rows(stmts, conn, s.lease_facts, batch):
            leases[lease.chunk_id].append(LeaseFact(epoch=lease.epoch, minted_at=lease.minted_at))

    epoch_owners: dict[str, list[EpochOwnerFact]] = defaultdict(list)
    if "epoch_owners" in families:
        for owner in _rows(stmts, conn, s.epoch_owners, batch):
            epoch_owners[owner.chunk_id].append(EpochOwnerFact(epoch=owner.epoch, runner_id=owner.runner_id))

    escalations: dict[str, list[EscalationFact]] = defaultdict(list)
    escalated_decision_ids: set[str] = set()
    if "escalations" in families:
        for e in _rows(stmts, conn, s.escalations, batch):
            if e.decision_id is not None:
                escalated_decision_ids.add(e.decision_id)
            escalations[e.chunk_id].append(
                EscalationFact(
                    epoch=e.epoch,
                    recorded_at=e.recorded_at,
                    takeover_command=e.takeover_command or "",
                    wrapped_takeover_command=e.wrapped_takeover_command or "",
                    cause=e.cause,
                    detail=e.detail,
                    source_node_id=e.source_node_id,
                    choice=e.choice,
                    id=e.id,
                )
            )

    routes_created: dict[str, list[RouteCreatedFact]] = defaultdict(list)
    if "routes_created" in families:
        for r in _rows(stmts, conn, s.route_created, batch):
            routes_created[r.chunk_id].append(RouteCreatedFact(created_at=r.created_at, seq=r.seq))

    routes_released: dict[str, list[RouteReleasedFact]] = defaultdict(list)
    if "routes_released" in families:
        for r in _rows(stmts, conn, s.route_released, batch):
            routes_released[r.chunk_id].append(RouteReleasedFact(released_at=r.released_at, seq=r.seq))

    route_tokens_minted: dict[str, list[RouteTokenMintedFact]] = defaultdict(list)
    if "route_tokens_minted" in families:
        for t in _rows(stmts, conn, s.route_token_minted, batch):
            route_tokens_minted[t.chunk_id].append(
                RouteTokenMintedFact(token_hash=t.token_hash, minted_at=t.minted_at, seq=t.seq)
            )

    questions: dict[str, list[QuestionFact]] = defaultdict(list)
    if "questions" in families:
        # Scoped to the requested batch's own questions; the whole-fleet
        # call leaves this unfiltered, building the answered set for every chunk at once.
        answered_stmt = stmts.select(
            stmts.scope_join(
                s.question_answers,
                s.questions,
                (s.questions.c.tenant_id == s.question_answers.c.tenant_id)
                & (s.questions.c.question_id == s.question_answers.c.question_id),
            ),
            s.question_answers.c.question_id,
        )
        if batch is not None:
            answered_stmt = answered_stmt.where(s.questions.c.chunk_id.in_(batch))
        answered = {a.question_id for a in conn.execute(answered_stmt).all()}
        for q in _rows(stmts, conn, s.questions, batch):
            questions[q.chunk_id].append(
                QuestionFact(
                    question_id=q.question_id,
                    asked_at=q.asked_at,
                    answered=q.question_id in answered,
                    epoch=q.epoch,
                )
            )

    decisions: dict[str, list[DecisionFact]] = defaultdict(list)
    if "decisions" in families:
        decision_rows = _rows(stmts, conn, s.decisions, batch)
        # A decision can also resolve via an operator restart superseding it — only signaled
        # when `restarts` is itself among the requested families, true of every current caller.
        if batch is None:
            resolved_ids = {
                r.decision_id
                for r in conn.execute(stmts.select(s.decision_resolutions, s.decision_resolutions.c.decision_id)).all()
            } | {r.decision_id for r in restart_rows if r.decision_id is not None}
        else:
            decision_ids = [d.decision_id for d in decision_rows]
            resolved_ids = _resolved_ids(conn, decision_ids) | {
                r.decision_id for r in restart_rows if r.decision_id is not None
            }
        closed_ids = decision_closure_ids(conn, None if batch is None else [d.decision_id for d in decision_rows])
        for d in decision_rows:
            decisions[d.chunk_id].append(
                DecisionFact(
                    decision_id=d.decision_id,
                    submitted_at=d.submitted_at,
                    resolved=d.decision_id in resolved_ids,
                    closed=d.decision_id in closed_ids,
                    node_id=d.node_id,
                    epoch=d.epoch,
                    escalated=d.decision_id in escalated_decision_ids,
                )
            )

    requeues: dict[str, list[RequeueFact]] = defaultdict(list)
    if "requeues" in families:
        for r in _rows(stmts, conn, s.requeues, batch):
            requeues[r.chunk_id].append(RequeueFact(requeued_at=r.requeued_at, requeued_by=r.requeued_by, note=r.note))

    migrations: dict[str, list[MigrationFact]] = defaultdict(list)
    for m in migration_rows:
        migrations[m.chunk_id].append(
            MigrationFact(
                from_node_id=m.from_node_id,
                from_graph_id=m.from_graph_id,
                to_graph_id=m.to_graph_id,
                landed_node_id=m.landed_node_id,
                choice_name=m.choice_name,
                model=m.model_after,
                epoch=m.epoch,
                recorded_at=m.recorded_at,
                landed_node_executor=executors.get((m.to_graph_id, m.landed_node_id), Executor.RUNNER),
                # Null for a row predating the discriminator — read as unrecorded, never
                # guessed at.
                source=MigrationSource(m.source) if m.source else None,
                migration_id=m.migration_id,
            )
        )

    restarts: dict[str, list[RestartFact]] = defaultdict(list)
    for r in restart_rows:
        restarts[r.chunk_id].append(
            RestartFact(
                to_node_id=r.to_node_id,
                from_node_id=r.from_node_id,
                graph_id=r.graph_id,
                epoch=r.epoch,
                recorded_at=r.recorded_at,
                from_graph_id=r.from_graph_id,
                to_node_executor=executors.get((r.graph_id, r.to_node_id), Executor.RUNNER),
                restarted_by=r.restarted_by,
                note=r.note,
                decision_id=r.decision_id,
            )
        )

    pauses: dict[str, list[PauseFact]] = defaultdict(list)
    if "pauses" in families:
        stmt = stmts.select(s.chunk_pause_facts).order_by(s.chunk_pause_facts.c.id)
        if batch is not None:
            stmt = stmt.where(s.chunk_pause_facts.c.chunk_id.in_(batch))
        for p in conn.execute(stmt).all():
            pauses[p.chunk_id].append(PauseFact(paused=p.paused, set_at=p.set_at, set_by=p.set_by))

    usage: dict[str, list[UsageFact]] = defaultdict(list)
    if "usage" in families:
        for u in _rows(stmts, conn, s.usage_facts, batch):
            usage[u.chunk_id].append(
                UsageFact(
                    node_id=u.node_id,
                    epoch=u.epoch,
                    kind=u.kind,
                    model=u.model,
                    input_tokens=u.input_tokens,
                    output_tokens=u.output_tokens,
                    cache_read_tokens=u.cache_read_tokens,
                    cache_create_tokens=u.cache_create_tokens,
                    cost_usd=u.cost_usd,
                    recorded_at=u.recorded_at,
                    harness_id=u.harness_id,
                    harness_version=u.harness_version,
                    estimated_cost_usd=u.estimated_cost_usd,
                    runner_id=u.runner_id,
                    effort=u.effort,
                )
            )

    landed_repos: dict[str, set[str]] = defaultdict(set)
    if "landed_repos" in families:
        for r in _rows(stmts, conn, s.delivery_repo_landed, batch):
            landed_repos[r.chunk_id].add(r.repo)

    bounces: dict[str, list[BounceFact]] = defaultdict(list)
    if "bounces" in families:
        for b in _rows(stmts, conn, s.chunk_bounces, batch):
            bounces[b.chunk_id].append(
                BounceFact(epoch=b.epoch, cause=b.cause, envelope=b.envelope, recorded_at=b.recorded_at)
            )

    hub_node_polls: dict[str, list[HubNodePollFact]] = defaultdict(list)
    if "hub_node_polls" in families:
        for p in _rows(stmts, conn, s.hub_node_poll, batch):
            hub_node_polls[p.chunk_id].append(
                HubNodePollFact(
                    node_id=p.node_id,
                    epoch=p.epoch,
                    polled_at=p.polled_at,
                    next_poll_at=p.next_poll_at,
                    kind=p.kind,
                    last_polled_at=p.last_polled_at,
                )
            )

    stopped_ats: dict[str, list[datetime]] = defaultdict(list)
    if "stopped" in families:
        for r in _rows(stmts, conn, s.chunk_stopped, batch, s.chunk_stopped.c.chunk_id, s.chunk_stopped.c.stopped_at):
            stopped_ats[r.chunk_id].append(r.stopped_at)

    completed_ats: dict[str, list[datetime]] = defaultdict(list)
    if "operator_completed" in families:
        for r in _rows(
            stmts, conn, s.chunk_completed, batch, s.chunk_completed.c.chunk_id, s.chunk_completed.c.completed_at
        ):
            completed_ats[r.chunk_id].append(r.completed_at)

    promoted_ids: set[str] = set()
    if "promoted" in families:
        promoted_ids = set(currently_promoted_ats(conn, batch))

    delivery_landed_ids: set[str] = set()
    if "delivery_landed" in families:
        delivery_landed_ids = {
            r.chunk_id for r in _rows(stmts, conn, s.delivery_landed, batch, s.delivery_landed.c.chunk_id)
        }

    return {
        chunk_id: ChunkFacts(
            minted=True,
            promoted=chunk_id in promoted_ids,
            stopped=bool(stopped_ats[chunk_id]),
            stopped_at=max(stopped_ats[chunk_id], default=None),
            operator_completed=bool(completed_ats[chunk_id]),
            operator_completed_at=max(completed_ats[chunk_id], default=None),
            delivery_landed=chunk_id in delivery_landed_ids,
            landed_repos=frozenset(landed_repos[chunk_id]),
            escalations=escalations[chunk_id],
            leases=leases[chunk_id],
            epoch_owners=epoch_owners[chunk_id],
            transitions=transitions[chunk_id],
            routes_created=routes_created[chunk_id],
            routes_released=routes_released[chunk_id],
            route_tokens_minted=route_tokens_minted[chunk_id],
            questions=questions[chunk_id],
            decisions=decisions[chunk_id],
            requeues=requeues[chunk_id],
            migrations=migrations[chunk_id],
            restarts=restarts[chunk_id],
            pauses=pauses[chunk_id],
            usage=usage[chunk_id],
            bounces=bounces[chunk_id],
            hub_node_polls=hub_node_polls[chunk_id],
        )
        for chunk_id in graph_id_of
    }


def _resolved_ids(conn: Connection, decision_ids: list[str]) -> set[str]:
    """The decisions among ``decision_ids`` that carry a resolution row, or that an
    operator restart superseded (#370) — the two ways one stops deriving open.
    ``decision_ids`` can outgrow one chunk-id batch's worth of decisions, so each
    ``IN`` runs through :func:`id_batches` rather than a single unbounded clause."""
    resolved: set[str] = set()
    for batch in id_batches(decision_ids):
        resolved |= {
            r.decision_id
            for r in conn.execute(
                statements_of(conn)
                .select(s.decision_resolutions, s.decision_resolutions.c.decision_id)
                .where(s.decision_resolutions.c.decision_id.in_(batch))
            ).all()
        }
    for batch in id_batches(decision_ids):
        resolved |= {
            r.decision_id
            for r in conn.execute(
                statements_of(conn)
                .select(s.chunk_restarts, s.chunk_restarts.c.decision_id)
                .where(s.chunk_restarts.c.decision_id.in_(batch))
            ).all()
        }
    return resolved


def status_facts_on(conn: Connection, chunk_ids: Sequence[str]) -> dict[str, ChunkFacts]:
    """The status families' facts of ``chunk_ids`` on ``conn``, the caller's connection, keyed by chunk id, an id
    that does not exist or is ephemeral dropped."""
    if not chunk_ids:
        return {}
    return load_chunk_facts(conn, chunk_ids, families=TICK_STATUS_FAMILIES)
