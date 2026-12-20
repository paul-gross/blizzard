"""The review-findings recorder world (test support): a seeded ``record-findings`` chunk, its staged
``review-finding-delta`` asset, and a delivery through the recorder over the hub's store. Shared by the component
tests that deliver review findings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select

from tests.support.hub_node_artifacts import record_hub_asset
from tests.support.scaffolding import (
    HubHarness,
    hub_scoped,
    hub_store_connections,
    seed_work_item,
)
from winter_fleet.foundation.node_steps import Executor, JudgedBy, SessionMode
from winter_fleet.hub.domain.chunk.model import WorkItemAuthor
from winter_fleet.hub.domain.chunk.ports.record import IReadChunkRecordRepository
from winter_fleet.hub.domain.garden.review.materialize import ReviewFindingsOutcome
from winter_fleet.hub.domain.garden.review.service import ReviewFindingsRecorder
from winter_fleet.hub.domain.garden.review.validation import ReviewFindingsRejected
from winter_fleet.hub.domain.graph.model import Graph, IReadGraphRepository, Node
from winter_fleet.hub.domain.projects.model import ProjectId
from winter_fleet.hub.store import schema as s
from winter_fleet.hub.store.internal.graph_store import GraphStore

NODE_ID = "nd_record_findings"
EPOCH = 1
ARTIFACT_NAME = "review-finding-delta"


def _record_findings_node(node_id: str = NODE_ID, *, graph_id: str = "gr_record_findings") -> Node:
    return Node(
        node_id=node_id,
        graph_id=graph_id,
        name="record-findings",
        executor=Executor.HUB,
        prompt=None,
        checks=[],
        produces=[],
        session=SessionMode.FRESH,
        judged_by=JudgedBy.WORKER,
        retries_max=None,
        retries_exhausted=None,
    )


def seed_chunk(hub: HubHarness, *, project_id: ProjectId | None = None) -> str:
    """A chunk resting on the ``record-findings`` graph, in ``project_id`` — the tenant's only project when ``None``."""
    store_connections = hub_store_connections(hub.engine)
    node = _record_findings_node()
    graph = Graph(
        graph_id="gr_record_findings",
        name="g",
        entry_node_id=node.node_id,
        nodes=[node],
        edges=[],
        created_at=hub.clock.now(),
    )
    GraphStore(store_connections).mint(graph, definition_yaml="", at=hub.clock.now())
    item = seed_work_item(
        store_connections,
        graph_id="gr_record_findings",
        author=WorkItemAuthor.user("u_1"),
        at=hub.clock.now(),
        project_id=project_id,
    )
    return f"ch_{item.ref}"


def record_artifact(hub: HubHarness, chunk_id: str, *, content: str, epoch: int = EPOCH) -> None:
    assert record_hub_asset(
        hub,
        chunk_id,
        node_id=NODE_ID,
        node_name="record-findings",
        epoch=epoch,
        name=ARTIFACT_NAME,
        content=content,
    )


@dataclass(frozen=True)
class Delivered:
    outcome: Literal["recorded", "invalid", "fenced"]
    detail: str = ""


def deliver(hub: HubHarness, chunk_id: str, *, epoch: int = EPOCH) -> Delivered:
    """Deliver the chunk's newest review-finding delta from its record-findings node at ``epoch``."""
    chunk = hub.default_adapter(IReadChunkRecordRepository).get(chunk_id)
    assert chunk is not None, chunk_id
    graph = hub.default_adapter(IReadGraphRepository).get(chunk.graph_id)
    node = graph.node_by_id(NODE_ID) if graph is not None else None
    assert node is not None
    recorder = hub.default_adapter(ReviewFindingsRecorder)
    try:
        outcome = recorder.record(chunk=chunk, node=node, epoch=epoch)
    except ReviewFindingsRejected as exc:
        return Delivered("invalid", str(exc))
    return Delivered("fenced") if outcome is ReviewFindingsOutcome.FENCED else Delivered("recorded")


def finding_count(hub: HubHarness) -> int:
    with hub.engine.begin() as conn:
        return len(conn.execute(hub_scoped(select(s.findings))).all())
