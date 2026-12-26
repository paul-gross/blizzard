"""Package-private SQL helpers for the flow record, shared by every store transaction that ends a turn, closes a
submission, or records a landing — the way ``chunk_rows`` serves the chunk stores.

Each helper takes the writer's own ``Connection`` and recovers its builders with :func:`statements_of`, so the
connection must come from a scoped ``write`` or a locked transaction over one. Facts only (``bzh:facts-not-status``): a
submission is open while it has no closure, a turn while it has no ``ended_at``."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Row, or_

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.event_log import EVENT_LOG_SEVERITY
from winter_fleet.foundation.hub_event_types import FlowChangeKind
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.flow_writes import FlowFactWritten
from winter_fleet.hub.domain.chunk.no_code import current_no_code
from winter_fleet.hub.domain.delivery.flows import Flow, FlowFact, FlowLanding, TurnEvent, Withdrawal
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.scoped import statements_of

_sub = s.flow_submissions
_held = s.flow_submission_flows
_closures = s.flow_submission_closures
_turns = s.hub_turns


def flow_of(row: Row[Any]) -> Flow:
    return Flow(flow_id=row.flow_id, repository_id=row.repository_id, branch=row.branch, created_at=row.created_at)


def fact_of(row: Row[Any], *, closure: str | None, place: int | None = None) -> FlowFact:
    """A flow fact row as the domain reads it; ``closure`` is the outcome its submission was closed under, ``None``
    while open — a read that did not join the closure has no verdict to give, and says so by passing ``None``.
    ``place`` names the fact by its place in the record its reader sees, in place of its row's id."""
    return FlowFact(
        id=row.id if place is None else place,
        flow_id=row.flow_id,
        submission_id=row.submission_id,
        chunk_id=row.chunk_id,
        kind=FlowChangeKind(row.kind),
        at=row.at,
        outcome=row.outcome,
        revision=row.revision,
        closure=closure,
    )


def flows_held(conn: Connection, submission_ids: Sequence[str]) -> dict[str, tuple[Flow, ...]]:
    """The flows each submission holds, by submission id, each in resource order."""
    stmts = statements_of(conn)
    held: dict[str, list[Flow]] = {}
    joined = stmts.scope_join(_held, s.flows, _held.c.flow_id == s.flows.c.flow_id)
    for batch in id_batches(list(submission_ids)):
        rows = conn.execute(
            stmts.select(joined, _held.c.submission_id, *s.flows.c)
            .where(_held.c.submission_id.in_(batch))
            .order_by(_held.c.submission_id, s.flows.c.resource)
        ).all()
        for row in rows:
            held.setdefault(row.submission_id, []).append(flow_of(row))
    return {submission_id: tuple(flows) for submission_id, flows in held.items()}


def flows_landed(conn: Connection, submission_ids: Sequence[str]) -> dict[str, frozenset[str]]:
    """The flows each submission has a ``landed`` fact on, by submission id; a submission that landed on none has no
    entry."""
    stmts = statements_of(conn)
    facts = s.flow_facts
    landed: dict[str, set[str]] = {}
    for batch in id_batches(list(submission_ids)):
        rows = conn.execute(
            stmts.select(facts, facts.c.submission_id, facts.c.flow_id).where(
                facts.c.submission_id.in_(batch), facts.c.kind == "landed"
            )
        ).all()
        for row in rows:
            landed.setdefault(row.submission_id, set()).add(row.flow_id)
    return {submission_id: frozenset(flows) for submission_id, flows in landed.items()}


def no_code_records(conn: Connection, chunk_ids: Sequence[str]) -> dict[str, frozenset[str]]:
    """The repository records each chunk's current ``no-code/`` markers resolved as needing no code, by chunk id — a
    marker for a commit the chunk has since redeclared resolves nothing; a chunk with none has no entry."""
    stmts = statements_of(conn)
    artifacts = s.artifacts
    markers: dict[str, list[StoredArtifact]] = {}
    commits: dict[str, list[StoredArtifact]] = {}
    for batch in id_batches(sorted(set(chunk_ids))):
        rows = conn.execute(
            stmts.select(artifacts).where(
                artifacts.c.chunk_id.in_(batch),
                or_(artifacts.c.name.like("no-code/%"), artifacts.c.kind == ArtifactKind.GIT_COMMIT.value),
            )
        ).all()
        for row in rows:
            artifact = StoredArtifact(
                kind=ArtifactKind(row.kind),
                name=row.name,
                data=row.data,
                repo=row.repo,
                forge=row.forge,
                artifact_id=row.artifact_id,
                chunk_id=row.chunk_id,
                node_id=row.node_id,
                node_name=row.node_name,
                epoch=row.epoch,
                produced_at=row.produced_at,
            )
            target = commits if artifact.kind is ArtifactKind.GIT_COMMIT else markers
            target.setdefault(row.chunk_id, []).append(artifact)
    found: dict[str, frozenset[str]] = {}
    for chunk_id, chunk_markers in markers.items():
        records = frozenset(
            record
            for _, marker in current_no_code(chunk_markers, commits.get(chunk_id, []))
            if isinstance(record := json.loads(marker.data).get("record"), str) and record
        )
        if records:
            found[chunk_id] = records
    return found


def held_by(conn: Connection, submission_id: str) -> tuple[str, tuple[Flow, ...]]:
    """The submission's chunk and the flows it holds."""
    chunk_id = conn.execute(
        statements_of(conn).select(_sub, _sub.c.chunk_id).where(_sub.c.submission_id == submission_id)
    ).scalar_one()
    return chunk_id, flows_held(conn, [submission_id]).get(submission_id, ())


def write_facts(
    conn: Connection,
    flows: Sequence[Flow],
    submission_id: str,
    chunk_id: str,
    *,
    kind: FlowChangeKind,
    outcome: str | None,
    at: datetime,
    revision: str | None = None,
) -> tuple[FlowFactWritten, ...]:
    """One fact per flow, so each flow's record stands alone; answers the facts it wrote."""
    stmts = statements_of(conn)
    if flows:
        conn.execute(
            stmts.insert(s.flow_facts),
            [
                {
                    "flow_id": flow.flow_id,
                    "submission_id": submission_id,
                    "chunk_id": chunk_id,
                    "kind": kind,
                    "outcome": outcome,
                    "revision": revision,
                    "at": at,
                }
                for flow in flows
            ],
        )
    return FlowFactWritten.each(
        (flow.flow_id for flow in flows), kind=kind, submission_id=submission_id, chunk_id=chunk_id, outcome=outcome
    )


def write_event(conn: Connection, event: TurnEvent, *, at: datetime) -> int:
    """``event`` as one row of the tenant's event log, in the writer's transaction; answers the row's id."""
    result = conn.execute(
        statements_of(conn)
        .insert(s.event_log)
        .values(
            severity=EVENT_LOG_SEVERITY[event.kind],
            kind=event.kind,
            runner_id=None,
            chunk_id=event.chunk_id,
            lease_id=None,
            node_name=event.node_name,
            message=event.message,
            detail=json.dumps(dict(event.detail)),
            recorded_at=at,
        )
    )
    key = result.inserted_primary_key
    assert key is not None
    return int(key[0])


def close_submission(
    conn: Connection, submission_id: str, *, outcome: str, at: datetime
) -> tuple[FlowFactWritten, ...] | None:
    """Insert the closure and its ``withdrawn`` facts only when no closure exists — the first writer wins — answering
    the facts it wrote, or ``None`` when a closure already stood. ``outcome`` is a verdict's choice or a
    :data:`Withdrawal`."""
    stmts = statements_of(conn)
    closed = conn.execute(
        stmts.select(_closures, _closures.c.submission_id).where(_closures.c.submission_id == submission_id)
    ).first()
    if closed is not None:
        return None
    conn.execute(stmts.insert(_closures).values(submission_id=submission_id, outcome=outcome, closed_at=at))
    chunk_id, flows = held_by(conn, submission_id)
    return write_facts(conn, flows, submission_id, chunk_id, kind=FlowChangeKind.WITHDRAWN, outcome=outcome, at=at)


def has_open_turn(conn: Connection, submission_id: str) -> bool:
    stmts = statements_of(conn)
    return (
        conn.execute(
            stmts.select(_turns, _turns.c.turn_id).where(
                _turns.c.submission_id == submission_id, _turns.c.ended_at.is_(None)
            )
        ).first()
        is not None
    )


def end_turn(
    conn: Connection, turn_id: str, *, outcome: str, at: datetime
) -> tuple[str, tuple[FlowFactWritten, ...]] | None:
    """End the open turn ``outcome`` with a ``turn-ended`` fact per flow its submission holds, answering the
    submission's id and the facts it wrote — or ``None``, writing nothing, when the turn has already ended."""
    stmts = statements_of(conn)
    turn = conn.execute(
        stmts.select(_turns, _turns.c.submission_id).where(_turns.c.turn_id == turn_id, _turns.c.ended_at.is_(None))
    ).first()
    if turn is None:
        return None
    conn.execute(stmts.update(_turns).where(_turns.c.turn_id == turn_id).values(ended_at=at, outcome=outcome))
    chunk_id, flows = held_by(conn, turn.submission_id)
    written = write_facts(
        conn, flows, turn.submission_id, chunk_id, kind=FlowChangeKind.TURN_ENDED, outcome=outcome, at=at
    )
    return str(turn.submission_id), written


def withdraw_waiting(
    conn: Connection, submission_ids: Sequence[str], *, outcome: Withdrawal, at: datetime
) -> tuple[FlowFactWritten, ...]:
    """Close ``outcome`` each of ``submission_ids``, in the order given — a lever's withdrawal of the submissions its
    caller named waiting. Answers the ``withdrawn`` facts it wrote."""
    stmts = statements_of(conn)
    ids = list(dict.fromkeys(submission_ids))
    closed: set[str] = set()
    chunks: dict[str, str] = {}
    for batch in id_batches(ids):
        closed.update(
            conn.execute(
                stmts.select(_closures, _closures.c.submission_id).where(_closures.c.submission_id.in_(batch))
            ).scalars()
        )
        chunks.update(
            (row.submission_id, row.chunk_id)
            for row in conn.execute(
                stmts.select(_sub, _sub.c.submission_id, _sub.c.chunk_id).where(_sub.c.submission_id.in_(batch))
            )
        )
    pending = [submission_id for submission_id in ids if submission_id not in closed]
    if not pending:
        return ()
    # Preserve the singular helper's refusal of a nonexistent submission.
    for submission_id in pending:
        if submission_id not in chunks:
            conn.execute(stmts.select(_sub, _sub.c.chunk_id).where(_sub.c.submission_id == submission_id)).scalar_one()
    held = flows_held(conn, pending)
    conn.execute(
        stmts.insert(_closures),
        [{"submission_id": submission_id, "outcome": outcome, "closed_at": at} for submission_id in pending],
    )
    rows = [
        {
            "flow_id": flow.flow_id,
            "submission_id": submission_id,
            "chunk_id": chunks[submission_id],
            "kind": FlowChangeKind.WITHDRAWN,
            "outcome": outcome,
            "revision": None,
            "at": at,
        }
        for submission_id in pending
        for flow in held.get(submission_id, ())
    ]
    if rows:
        conn.execute(stmts.insert(s.flow_facts), rows)
    return tuple(
        fact
        for submission_id in pending
        for fact in FlowFactWritten.each(
            (flow.flow_id for flow in held.get(submission_id, ())),
            kind=FlowChangeKind.WITHDRAWN,
            submission_id=submission_id,
            chunk_id=chunks[submission_id],
            outcome=outcome,
        )
    )


def write_landing(
    conn: Connection, landing: FlowLanding, *, revision: str, at: datetime
) -> tuple[int, tuple[FlowFactWritten, ...]]:
    """The ``landed`` fact on the landing's flow at ``revision``, and its ``flow-landed`` event row; answers the row's
    id and the fact it wrote."""
    written = write_facts(
        conn,
        [landing.flow],
        landing.submission_id,
        landing.chunk_id,
        kind=FlowChangeKind.LANDED,
        outcome=None,
        revision=revision,
        at=at,
    )
    return write_event(conn, landing.event, at=at), written
