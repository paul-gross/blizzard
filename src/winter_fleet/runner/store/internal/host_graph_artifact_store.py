"""SQLAlchemy adapter for the graph-artifact repository seam (package-private)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.logging import get_logger
from winter_fleet.runner.lifecycle.artifacts import IWriteGraphArtifactRepository, PinnedGraphArtifact
from winter_fleet.runner.store.schema import graph_artifacts
from winter_fleet.runner.store.scoped import RunnerStoreConnections

#: The area whose tables this module writes, matched against each table's ``info["owner"]``.
AREA = "graph_artifacts"

_log = get_logger("winter_fleet.runner.store")


class GraphArtifactStore:
    """Read-write graph-artifact adapter over the runner store engine."""

    def __init__(self, store: RunnerStoreConnections) -> None:
        self._store = store

    def graph_artifacts_for_graph(self, graph_id: str) -> list[PinnedGraphArtifact]:
        # Explicit order_by (`bzh:sql-portable`) — authored `artifacts:` position, not insert order.
        rows = self._store.all(
            select(graph_artifacts).where(graph_artifacts.c.graph_id == graph_id).order_by(graph_artifacts.c.ordinal)
        )
        return [
            PinnedGraphArtifact(
                name=str(r.name), ordinal=int(r.ordinal), kind=ArtifactKind(str(r.kind)), content=str(r.content)
            )
            for r in rows
        ]

    def record_graph_artifacts(
        self, *, graph_id: str, artifacts: list[PinnedGraphArtifact], recorded_at: datetime
    ) -> None:
        # A mint declaring nothing writes no row, so the presence check below would never
        # find one and every later lease off that mint would redo the check and re-log it.
        if not artifacts:
            return
        # An immutable mint's declarations never change, so a second call for the same graph_id is a no-op. A writer
        # that misses the check and then loses the insert to a competing mint reads the key as present; a conflict
        # with no competing row is the mint's own and still raises, landing no partial pin.
        present = select(graph_artifacts.c.graph_id).where(graph_artifacts.c.graph_id == graph_id)
        with self._store.begin() as conn:
            if conn.execute(present).first() is not None:
                return
            try:
                with conn.begin_nested():
                    conn.execute(
                        graph_artifacts.insert(),
                        [
                            {
                                "graph_id": graph_id,
                                "name": artifact.name,
                                "ordinal": artifact.ordinal,
                                "kind": artifact.kind.value,
                                "content": artifact.content,
                                "recorded_at": recorded_at,
                            }
                            for artifact in artifacts
                        ],
                    )
            except IntegrityError:
                if conn.execute(present).first() is None:
                    raise
                return
        _log.info("graph artifacts pinned", graph_id=graph_id, count=len(artifacts))


_graph_artifact_store_conforms: type[IWriteGraphArtifactRepository] = GraphArtifactStore
