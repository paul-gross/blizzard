"""SQLAlchemy adapter for a project's landing order (package-private).

A repository link's place in its project's landing order is its newest fact in ``project_repository_positions``
(``bzh:facts-not-status``). A fact names a link, so an unlinked link's facts stay in place, ignored, and a relink reads
them again. A position write is not a revision of the link and appends no change row; it lands only on the landing-order
sequence it was planned on."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, tuple_
from sqlalchemy.engine import Connection

from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.config.repositories import RepositoryId
from winter_fleet.hub.domain.projects.links import IReadProjectLinks
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.domain.projects.order import (
    IWriteProjectPositions,
    LandingOrder,
    LandingOrderConflict,
    PositionFact,
    RankedLink,
    in_landing_order,
)
from winter_fleet.hub.store.internal.landing_seqs import landing_seqs, require_landing_seq
from winter_fleet.hub.store.schema import project_repository_positions, repositories
from winter_fleet.hub.store.scoped import ScopedConnections, statements_of


def newest_positions(conn: Connection, pairs: set[tuple[str, str]]) -> dict[tuple[str, str], float | None]:
    """The newest position of each ``(project_id, repository_id)`` link of ``pairs`` that has a fact, read on the
    caller's connection. One group-by-max join per batch of the requested pairs, matched by a row-value ``IN``
    (``bzh:newest-per-key-read``)."""
    stmts = statements_of(conn)
    facts = project_repository_positions
    found: dict[tuple[str, str], float | None] = {}
    for batch in id_batches(sorted(pairs)):
        newest = (
            stmts.select(facts, facts.c.project_id, facts.c.repository_id, func.max(facts.c.id).label("id"))
            .where(tuple_(facts.c.project_id, facts.c.repository_id).in_(batch))
            .group_by(facts.c.project_id, facts.c.repository_id)
            .subquery()
        )
        rows = conn.execute(
            stmts.select(facts, facts.c.project_id, facts.c.repository_id, facts.c.position).join(
                newest, facts.c.id == newest.c.id
            )
        ).all()
        found.update(((row[0], row[1]), row[2]) for row in rows)
    return found


def _slugs(conn: Connection, repository_ids: Sequence[str]) -> dict[str, str]:
    stmts = statements_of(conn)
    found: dict[str, str] = {}
    for batch in id_batches(list(repository_ids)):
        rows = conn.execute(
            stmts.select(repositories, repositories.c.repository_id, repositories.c.slug).where(
                repositories.c.repository_id.in_(batch)
            )
        ).all()
        found.update((row[0], row[1]) for row in rows)
    return found


class ProjectPositionStore:
    """Read-write landing-order adapter over the hub store; a project's standing repository links, each carrying its
    position, are read through ``links``."""

    def __init__(self, store: ScopedConnections, *, links: IReadProjectLinks) -> None:
        self._store = store
        self._links = links

    def landing_links(self, project_id: ProjectId) -> LandingOrder:
        """The sequence is read before the links: a fact landing between the two leaves it stale, so a write planned on
        the links is refused rather than landing on positions it never read."""
        seq = self.landing_seqs([project_id])[project_id]
        standing = self._links.repositories_of(project_id)
        if not standing:
            return LandingOrder((), seq)
        with self._store.read("landing_links") as conn:
            slugs = _slugs(conn, [link.repository_id for link in standing])
        ranked = [
            RankedLink(RepositoryId(link.repository_id), slugs[link.repository_id], link.position) for link in standing
        ]
        return LandingOrder(tuple(in_landing_order(ranked)), seq)

    def landing_seqs(self, project_ids: Sequence[ProjectId]) -> dict[ProjectId, int]:
        with self._store.read("landing_seqs") as conn:
            return landing_seqs(conn, project_ids)

    def record_positions(
        self, project_id: ProjectId, facts: Sequence[PositionFact], *, from_seq: int, at: datetime, by: str
    ) -> None:
        if not facts:
            return
        with self._store.write("record_positions", expect=(LandingOrderConflict,)) as conn:
            require_landing_seq(conn, project_id, from_seq)
            conn.execute(
                statements_of(conn).insert_rows(
                    project_repository_positions,
                    [
                        {
                            "project_id": project_id,
                            "repository_id": fact.repository_id,
                            "position": fact.position,
                            "set_at": at,
                            "set_by": by,
                        }
                        for fact in facts
                    ],
                )
            )


_position_store_conforms: type[IWriteProjectPositions] = ProjectPositionStore
