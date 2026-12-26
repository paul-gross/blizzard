"""A chunk's detail rendered from hand-built inputs alone (unit tier)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from tests.support.repo_configs import AT, PROJECT, config, forge, link, repository
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.node_steps import Executor
from winter_fleet.hub.api.chunk_detail import ChunkDetailInputs, render_chunk_detail
from winter_fleet.hub.config import NodeDefaultsConfig
from winter_fleet.hub.domain.artifact.model import GitCommitArtifact, Provenance, StoredArtifact
from winter_fleet.hub.domain.chunk.delivery_read import DeliveryRead
from winter_fleet.hub.domain.chunk.model import Chunk, ChunkFacts, TransitionFact, WorkRef
from winter_fleet.hub.domain.chunk.ports.runner_requeues import RunnerRequeueNote
from winter_fleet.hub.domain.graph.model import GraphSummary
from winter_fleet.hub.domain.runners.route import Route
from winter_fleet.wire.chunk import ChunkNeighborhoodView, ChunkNeighborView, RunnerRequeueView, WorkRefView

_WIDGET = repository("widget")
_POINTER = WorkRef("default", "7")


def _inputs() -> ChunkDetailInputs:
    chunk = Chunk(chunk_id="ch_1", graph_id="gr_1", work_refs=[_POINTER], minted_at=AT, project_id=PROJECT.project_id)
    facts = ChunkFacts(
        minted=True,
        transitions=[
            TransitionFact(
                to_node_id="nd_review",
                to_node_executor=Executor.RUNNER,
                epoch=1,
                recorded_at=AT + timedelta(minutes=1),
                from_node_id="nd_build",
                choice_name="pass",
                graph_id="gr_1",
            )
        ],
    )
    commit = GitCommitArtifact("art_1", "widget", Provenance("ch_1", "build", 1), "acme/widget", "feat/x", "abc")
    return ChunkDetailInputs(
        chunk=chunk,
        facts=facts,
        graph_summaries={
            "gr_1": GraphSummary(graph_id="gr_1", name="delivery", entry_node_id="nd_build", created_at=AT)
        },
        node_names={"gr_1": {"nd_build": "build", "nd_review": "review"}},
        pending_graph=None,
        node_defaults=NodeDefaultsConfig().node_defaults(action_pass_seconds=300),
        names_runners=True,
        blocked=None,
        blocked_elsewhere=False,
        neighborhood=ChunkNeighborhoodView(
            prerequisites=[ChunkNeighborView(chunk_id="ch_0", status=ChunkStatus.DONE, satisfied=True)], dependents=[]
        ),
        delete_refusal=None,
        work_refs=(WorkRefView(source="default", ref="7", label="default#7", web_url=None),),
        route=Route(chunk_id="ch_1", runner_id="r1", workspace_id="w1", environment_ids=["e1"], created_at=AT),
        runner_names={"r1": "builder"},
        decision=None,
        resolutions=(),
        runner_requeues=(RunnerRequeueNote(runner_id="r1", requeued_at=AT, note="use the v2 schema"),),
        questions=(),
        artifacts=(StoredArtifact.of(commit, node_name="build"),),
        project=PROJECT,
        urgencies={},
        delivery=DeliveryRead(open_prs=[], closed_prs=[], awaiting_external_merge=False, landed_repos=[], landed=False),
        captured={},
        repo_config=config({PROJECT.project_id: [link(_WIDGET)]}, [_WIDGET], [forge()]),
        submissions=(),
        flow_places=(),
        flow_record=(),
        people={},
    )


def test_the_detail_renders_from_its_inputs_alone() -> None:
    detail = render_chunk_detail(_inputs())

    assert detail.chunk_id == "ch_1"
    assert detail.graph_name == "delivery"
    assert detail.graph_created_at == "2026-11-11T09:00:00+00:00"
    assert (detail.current_node_id, detail.current_node_name) == ("nd_review", "review")
    assert [(t.from_node_name, t.to_node_name, t.graph_name) for t in detail.history] == [
        ("build", "review", "delivery")
    ]
    assert detail.work_refs == [WorkRefView(source="default", ref="7", label="default#7", web_url=None)]
    assert detail.route is not None
    assert detail.route.runner_name == "builder"
    assert [n.chunk_id for n in detail.neighborhood.prerequisites] == ["ch_0"]
    assert [a.branch_url for a in detail.artifacts] == ["http://forge.fixture/acme/widget/tree/feat/x"]
    assert [t.repository_slug for t in detail.repository_targets] == ["widget"]
    assert detail.project_slug == "winter"
    assert detail.pending is None
    assert detail.bounces == []
    assert detail.escalation is None
    assert detail.runner_requeues == [
        RunnerRequeueView(requeued_at="2026-11-11T09:00:00+00:00", runner_name="builder", note="use the v2 schema")
    ]
    assert detail.requeues == []


def test_a_graph_the_inputs_do_not_name_renders_no_name() -> None:
    detail = render_chunk_detail(replace(_inputs(), graph_summaries={}, node_names={}))

    assert detail.graph_name is None
    assert detail.current_node_name is None
    assert [t.to_node_name for t in detail.history] == [None]
