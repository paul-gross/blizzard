"""Graph routes — mint, sync, list, read, patch, retire, and enable a workflow graph.

The controller stays read-only over the store (``bzh:controller-read-only``), resolving a
YAML body or a ``graph_id`` into an object before delegating to the domain
(``bzh:domain-takes-objects``). The actor recorded on a lifecycle or policy fact is the
authenticated identity, never a request field."""

from __future__ import annotations

from functools import partial
from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject_sync
from fastapi import APIRouter, Depends, status

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.instants import iso_utc
from winter_fleet.hub.api import problems, problems_admin
from winter_fleet.hub.api.access import anywhere, gate
from winter_fleet.hub.api.auth import reject_runner_principal
from winter_fleet.hub.api.auth_session import tenant_bound
from winter_fleet.hub.api.mark_view import mark_view, optional_mark_view
from winter_fleet.hub.api.narrowed import Viewed
from winter_fleet.hub.api.problem_exceptions import ProblemHTTPException
from winter_fleet.hub.auth.models import ResolvedIdentity
from winter_fleet.hub.documents.codec import ConfigDecodeError, IConfigCodec
from winter_fleet.hub.domain.graph.authoring import GraphMintService
from winter_fleet.hub.domain.graph.lifecycle import GraphLifecycleService
from winter_fleet.hub.domain.graph.model import (
    ChoiceTarget,
    Graph,
    GraphDoc,
    GraphParseError,
    IReadGraphBodies,
    IReadGraphRepository,
    Mints,
    Node,
)
from winter_fleet.hub.domain.graph.validation import GraphValidationError
from winter_fleet.hub.graph_sync import GraphReconciliation, GraphSyncStatus
from winter_fleet.hub.scopes.narrowed import NarrowedGraphReads
from winter_fleet.wire.graph import (
    GraphCheckView,
    GraphChoiceView,
    GraphEdgeView,
    GraphFlagsPatchRequest,
    GraphMintRequest,
    GraphNodeView,
    GraphPolicyRequest,
    GraphSessionView,
    GraphSummaryView,
    GraphSyncEntry,
    GraphSyncResponse,
    GraphView,
    ProducesEntry,
    RotatePolicyView,
)

router = APIRouter(
    prefix="/api", tags=["graphs"], dependencies=[Depends(reject_runner_principal), Depends(tenant_bound)]
)
#: The tenant's graph reads, stored bodies, mint and lifecycle verbs and the codec a definition is decoded
#: through, each resolved through the request's scope.
Graphs = FromDishka[IReadGraphRepository]
Bodies = FromDishka[IReadGraphBodies]
Minting = FromDishka[GraphMintService]
Lifecycle = FromDishka[GraphLifecycleService]
Codec = FromDishka[IConfigCodec]
Reconciliation = FromDishka[GraphReconciliation]


def _node_view(node: Node) -> GraphNodeView:
    return GraphNodeView(
        node_id=node.node_id,
        mode=node.mode,
        name=node.name,
        executor=node.executor,
        session=node.session,
        session_source=node.session_source,
        judged_by=node.judged_by,
        retries_max=node.retries_max,
        retries_exhausted=node.retries_exhausted,
        prompt=node.prompt,
        checks=node.check_names(),
        check_specs=[GraphCheckView(slug=c.slug, timeout=c.timeout) for c in node.shell_checks()],
        checks_cwd=node.checks_cwd,
        checks_timeout=node.checks_timeout,
        time_limit_seconds=node.time_limit_seconds,
        produces=[ProducesEntry(name=p.name, kind=p.kind) for p in node.produces],
        judgement_prompt=node.judgement_prompt,
        choices=[
            GraphChoiceView(
                choice_id=c.choice_id, name=c.name, description=c.description, requires_checks=c.requires_checks
            )
            for c in node.choices
        ],
        action=node.action,
        action_args={name: list(values) for name, values in node.action_args.items()},
        bounce_cap=node.bounce_cap,
        poll_interval_seconds=node.poll_interval_seconds,
        poll_timeout_seconds=node.poll_timeout_seconds,
        stuck_after=node.stuck_after,
        park_poll_floor_seconds=node.park_poll_floor_seconds,
        action_timeout_seconds=node.action_timeout_seconds,
        ci_reruns=node.ci_reruns,
        nudges=node.nudges,
        acts_on_hub=node.acts_on_hub,
        mark=optional_mark_view(node.mark),
    )


def _graph_view(
    graph: Graph,
    *,
    definition_yaml: str,
    retired: bool,
    follow_latest: bool | None = None,
    warnings: list[str] | None = None,
) -> GraphView:
    return GraphView(
        graph_id=graph.graph_id,
        name=graph.name,
        entry_node_id=graph.entry_node_id,
        enabled=not retired,
        retired=retired,
        follow_latest=follow_latest,
        sessions=[
            GraphSessionView(
                name=s.name,
                model=list(s.model),
                effort=s.effort,
                rotate=RotatePolicyView(
                    max_context_tokens=s.rotate.max_context_tokens,
                    max_transcript_bytes=s.rotate.max_transcript_bytes,
                    max_invocations=s.rotate.max_invocations,
                )
                if s.rotate is not None
                else None,
                compaction_window=s.compaction_window,
                harnesses=list(s.harnesses),
            )
            for s in graph.sessions
        ],
        artifacts=[a.name for a in graph.artifacts],
        nodes=[_node_view(n) for n in graph.nodes],
        edges=[
            GraphEdgeView(
                from_node_id=e.from_node_id,
                choice_id=e.choice_id,
                to_node_name=e.to_node_name,
                prompt_addendum=e.prompt_addendum,
                target_kind=(target := ChoiceTarget.of(e.to_node_name)).kind(),
                target_graph=target.graph,
            )
            for e in graph.edges
        ],
        warnings=warnings or [],
        definition_yaml=definition_yaml,
        mark=optional_mark_view(graph.mark),
        ends={end: mark_view(mark) for end, mark in graph.ends.items()},
    )


def _body(bodies: IReadGraphBodies | NarrowedGraphReads, graph_id: str) -> str:
    """The graph's stored authoring body; a graph the route already read always has one."""
    body = bodies.definition_yaml(graph_id)
    assert body is not None
    return body


@router.post(
    "/graphs",
    response_model=GraphView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(gate(Permission.GRAPH_EDIT))],
)
@inject_sync
def mint_graph(request: GraphMintRequest, codec: Codec, minting: Minting, bodies: Bodies) -> object:
    """Validate and mint an immutable graph; 422 on validation errors."""
    try:
        doc = GraphDoc.of(codec.decode(request.definition_yaml.encode("utf-8")))
    except (GraphParseError, ConfigDecodeError) as exc:
        raise ProblemHTTPException(partial(problems.graph_definition_invalid_problem, [str(exc)], [])) from exc

    try:
        graph, warnings = minting.mint(doc, definition_yaml=request.definition_yaml)
    except GraphValidationError as exc:
        raise ProblemHTTPException(
            partial(problems.graph_definition_invalid_problem, exc.result.errors, exc.result.warnings)
        ) from exc

    # A freshly minted graph carries no lifecycle fact yet — it starts enabled.
    return _graph_view(graph, definition_yaml=_body(bodies, graph.graph_id), retired=False, warnings=warnings)


@router.post(
    "/graphs/sync",
    response_model=GraphSyncResponse,
    dependencies=[Depends(gate(Permission.GRAPH_EDIT))],
    deprecated=True,
)
@inject_sync
def sync_graphs(reconciliation: Reconciliation) -> GraphSyncResponse:
    """Reconcile the packaged graph set against the request's tenant, minting only what changed — superseded by
    ``POST /api/admin/graphs/sync``, which reconciles every open tenant.

    Idempotent, so it is safe to run unconditionally. Registered above
    ``/graphs/{graph_id}`` so ``sync`` is not matched as a graph id. Always ``200``: a
    graph that fails to load is a ``failed`` report row, and ``ok`` carries the verdict."""
    outcomes = reconciliation.outcomes()
    return GraphSyncResponse(
        ok=all(o.status is not GraphSyncStatus.FAILED for o in outcomes),
        entries=[
            GraphSyncEntry(name=o.name, status=o.status.value, graph_id=o.graph_id, detail=o.detail) for o in outcomes
        ],
    )


@router.get(
    "/graphs",
    response_model=list[GraphSummaryView],
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
def list_graphs(reads: Viewed) -> list[GraphSummaryView]:
    """Every minted graph, unpaged, newest first, newest non-retired per name marked ``effective``.

    Reads the listing-shape projection — nothing here touches nodes,
    edges, sessions or artifacts."""
    # Unpaged:
    # tests/component/hub/api/test_graphs_read.py::test_list_graphs_returns_every_mint_past_the_default_page_limit
    summaries = reads.graphs.list_summaries()
    retired_ids = reads.graphs.retired_graph_ids()
    mints = Mints.of(summaries, retired_ids=retired_ids)
    effective_by_id = mints.effective
    lifecycle_by_id = mints.lifecycle
    return [
        GraphSummaryView(
            graph_id=g.graph_id,
            name=g.name,
            entry_node_id=g.entry_node_id,
            created_at=iso_utc(g.created_at),
            effective=effective_by_id[g.graph_id],
            retired=g.graph_id in retired_ids,
            lifecycle=lifecycle_by_id[g.graph_id],
            mark=optional_mark_view(g.mark),
            ends={end: mark_view(mark) for end, mark in g.ends.items()},
        )
        for g in summaries
    ]


@router.get(
    "/graphs/{graph_id}",
    response_model=GraphView,
    dependencies=[Depends(gate(Permission.FLEET_VIEW, at=anywhere))],
)
def get_graph(graph_id: str, reads: Viewed) -> GraphView:
    """One graph's full reified definition; 404 on unknown id."""
    graphs = reads.graphs
    graph = graphs.get(graph_id)
    if graph is None:
        raise ProblemHTTPException(partial(problems_admin.graph_not_found_problem, f"unknown graph {graph_id}"))
    return _graph_view(
        graph,
        definition_yaml=_body(graphs, graph_id),
        retired=graphs.is_retired(graph_id),
        follow_latest=graphs.follow_latest(graph_id),
    )


@router.post(
    "/graphs/{graph_id}/retire",
    response_model=GraphView,
    status_code=status.HTTP_202_ACCEPTED,
)
@inject_sync
def retire_graph(
    graph_id: str,
    graphs: Graphs,
    bodies: Bodies,
    lifecycle: Lifecycle,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.GRAPH_EDIT))],
) -> GraphView:
    """Retire a graph — excludes it from name resolution; the claim on any chunk
    already pinned to it runs on untouched. 404 on an unknown id."""
    graph = graphs.get(graph_id)
    if graph is None:
        raise ProblemHTTPException(partial(problems_admin.graph_not_found_problem, f"unknown graph {graph_id}"))
    lifecycle.retire(graph, by=identity.user_id)
    return _graph_view(
        graph,
        definition_yaml=_body(bodies, graph_id),
        retired=True,
        follow_latest=graphs.follow_latest(graph_id),
    )


@router.post(
    "/graphs/{graph_id}/enable",
    response_model=GraphView,
    status_code=status.HTTP_202_ACCEPTED,
)
@inject_sync
def enable_graph(
    graph_id: str,
    graphs: Graphs,
    bodies: Bodies,
    lifecycle: Lifecycle,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.GRAPH_EDIT))],
) -> GraphView:
    """Re-enable a retired graph — restores normal newest-per-name derivation.
    Idempotent on an already-enabled graph; 404 on an unknown id."""
    graph = graphs.get(graph_id)
    if graph is None:
        raise ProblemHTTPException(partial(problems_admin.graph_not_found_problem, f"unknown graph {graph_id}"))
    lifecycle.enable(graph, by=identity.user_id)
    return _graph_view(
        graph,
        definition_yaml=_body(bodies, graph_id),
        retired=False,
        follow_latest=graphs.follow_latest(graph_id),
    )


@router.patch("/graphs/{graph_id}", response_model=GraphView)
@inject_sync
def patch_graph(
    graph_id: str,
    request: GraphFlagsPatchRequest,
    graphs: Graphs,
    bodies: Bodies,
    lifecycle: Lifecycle,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.GRAPH_EDIT))],
) -> GraphView:
    """Sparse-edit this graph's mutable flags; 404 on an unknown id.

    An absent ``follow_latest`` writes nothing; a present one, ``null`` included, appends
    a policy fact scoped to this mint. A graph is not a configured record: no revision,
    no change row."""
    graph = graphs.get(graph_id)
    if graph is None:
        raise ProblemHTTPException(partial(problems_admin.graph_not_found_problem, f"unknown graph {graph_id}"))
    if "follow_latest" in request.model_fields_set:
        lifecycle.set_follow_latest(graph, follow_latest=request.follow_latest, by=identity.user_id)
    return _graph_view(
        graph,
        definition_yaml=_body(bodies, graph_id),
        retired=graphs.is_retired(graph_id),
        follow_latest=graphs.follow_latest(graph_id),
    )


@router.post(
    "/graphs/{graph_id}/follow-latest",
    response_model=GraphView,
    status_code=status.HTTP_202_ACCEPTED,
    deprecated=True,
    summary="Deprecated alias for PATCH /graphs/{graph_id} with follow_latest",
)
@inject_sync
def set_graph_follow_latest(
    graph_id: str,
    request: GraphPolicyRequest,
    graphs: Graphs,
    bodies: Bodies,
    lifecycle: Lifecycle,
    identity: Annotated[ResolvedIdentity, Depends(gate(Permission.GRAPH_EDIT))],
) -> GraphView:
    """Deprecated: use ``PATCH /graphs/{graph_id}`` with ``follow_latest``.

    Kept for clients that cannot be redeployed: the same domain verb, answering ``202``.
    Idempotent, and 404 on an unknown id."""
    graph = graphs.get(graph_id)
    if graph is None:
        raise ProblemHTTPException(partial(problems_admin.graph_not_found_problem, f"unknown graph {graph_id}"))
    lifecycle.set_follow_latest(graph, follow_latest=request.follow_latest, by=identity.user_id)
    return _graph_view(
        graph,
        definition_yaml=_body(bodies, graph_id),
        retired=graphs.is_retired(graph_id),
        follow_latest=graphs.follow_latest(graph_id),
    )
