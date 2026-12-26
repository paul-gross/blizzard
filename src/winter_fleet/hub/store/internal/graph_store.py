"""SQLAlchemy adapter for the graph repository seam (package-private).

All ``sqlalchemy`` usage is confined here (``bzh:dependency-inversion``). Graphs are
immutable: :meth:`mint` is insert-only, with no update path. ``enabled``/``retired`` is
not a column but is derived from the append-only ``graph_lifecycle_facts`` table,
newest-fact-wins per ``graph_id``."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Column, Connection, Row, Select

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.marks import Mark
from winter_fleet.foundation.node_steps import Executor, JudgedBy, SessionMode
from winter_fleet.foundation.roles import adapter_model
from winter_fleet.foundation.store.batching import id_batches
from winter_fleet.hub.domain.graph.model import (
    DEFAULT_SHELL_TIMEOUT,
    GRAPH_ENDS,
    CheckSpec,
    Choice,
    ChoiceTarget,
    Edge,
    Graph,
    GraphArtifact,
    GraphSummary,
    IReadGraphBodies,
    IReadGraphMarks,
    IWriteGraphRepository,
    MarkedGraphs,
    Node,
    NodeExecution,
    ProducesSpec,
    RotatePolicy,
    SessionDecl,
)
from winter_fleet.hub.domain.kernel.transactions import LockedTransaction, ReadTransaction, Transaction
from winter_fleet.hub.store.internal.mark_columns import mark_columns
from winter_fleet.hub.store.internal.newest_fact import newer_row_exists, newest_retired_select
from winter_fleet.hub.store.schema import (
    graph_artifacts,
    graph_choices,
    graph_edges,
    graph_lifecycle_facts,
    graph_nodes,
    graph_policy_facts,
    graph_sessions,
    graphs,
)
from winter_fleet.hub.store.scoped import ScopedConnections
from winter_fleet.hub.store.transactions import connection_for, connection_in


@adapter_model
@dataclass(frozen=True)
class ListColumn[T]:
    """One JSON ``TEXT`` column holding a list — the shell each entry codec below fills in.

    ``None`` — a fresh column default — reads as the empty list."""

    def encode(self, items: list[T]) -> str:
        return json.dumps([self.entry(item) for item in items])

    def decode(self, value: str | None) -> list[T]:
        return [self.of(raw) for raw in json.loads(value)] if value else []

    def entry(self, item: T) -> Any:
        raise NotImplementedError

    def of(self, raw: Any) -> T:
        raise NotImplementedError


@adapter_model
@dataclass(frozen=True)
class TextColumn(ListColumn[str]):
    """A ``list[str]`` column — a node's ``checks``, a session's ``model``."""

    def entry(self, item: str) -> Any:
        return item

    def of(self, raw: Any) -> str:
        return str(raw)


@adapter_model
@dataclass(frozen=True)
class ProducesColumn(ListColumn[ProducesSpec]):
    """The ``graph_nodes.produces`` column.

    Two encodings share it: the ``{name, kind}`` mapping this writes, and a bare string
    normalized to an ``ASSET`` entry — read-side back-compat, so no migration is owed."""

    def entry(self, item: ProducesSpec) -> Any:
        return {"name": item.name, "kind": item.kind.value}

    def of(self, raw: Any) -> ProducesSpec:
        if isinstance(raw, str):
            return ProducesSpec(name=str(raw), kind=ArtifactKind.ASSET)
        return ProducesSpec(name=str(raw["name"]), kind=ArtifactKind(str(raw["kind"])))


TEXTS = TextColumn()
PRODUCES = ProducesColumn()


@adapter_model
@dataclass(frozen=True)
class SessionRow:
    def values(self, decl: SessionDecl, *, graph_id: str, ordinal: int) -> dict[str, Any]:
        return {
            "graph_id": graph_id,
            "name": decl.name,
            "ordinal": ordinal,
            "model": TEXTS.encode(list(decl.model)),
            "effort": decl.effort,
            "rotate_max_context_tokens": decl.rotate.max_context_tokens if decl.rotate else None,
            "rotate_max_transcript_bytes": decl.rotate.max_transcript_bytes if decl.rotate else None,
            "rotate_max_invocations": decl.rotate.max_invocations if decl.rotate else None,
            "compaction_window": decl.compaction_window,
            "harnesses": TEXTS.encode(list(decl.harnesses)),
        }

    def of(self, row: Row[Any]) -> SessionDecl:
        """Three null ``rotate_*`` columns hydrate ``rotate=None``, not an all-null
        :class:`RotatePolicy`, so a round-tripped graph compares equal to the reified one."""
        bounds = (row.rotate_max_context_tokens, row.rotate_max_transcript_bytes, row.rotate_max_invocations)
        return SessionDecl(
            name=row.name,
            model=TEXTS.decode(row.model),
            effort=row.effort,
            rotate=RotatePolicy(*bounds) if any(b is not None for b in bounds) else None,
            compaction_window=row.compaction_window,
            harnesses=TEXTS.decode(row.harnesses),
        )


@adapter_model
@dataclass(frozen=True)
class GraphArtifactRow:
    def values(self, artifact: GraphArtifact, *, graph_id: str) -> dict[str, Any]:
        return {
            "graph_id": graph_id,
            "name": artifact.name,
            "ordinal": artifact.ordinal,
            "content": artifact.content,
        }

    def of(self, row: Row[Any]) -> GraphArtifact:
        return GraphArtifact(name=row.name, content=row.content, ordinal=row.ordinal)


@adapter_model
@dataclass(frozen=True)
class ChoiceRow:
    def values(self, choice: Choice, *, node_id: str) -> dict[str, Any]:
        return {
            "choice_id": choice.choice_id,
            "node_id": node_id,
            "name": choice.name,
            "description": choice.description,
            "requires_checks": choice.requires_checks,
        }

    def of(self, row: Row[Any]) -> Choice:
        return Choice(
            choice_id=row.choice_id,
            name=row.name,
            description=row.description,
            requires_checks=bool(row.requires_checks),
        )


@adapter_model
@dataclass(frozen=True)
class EdgeRow:
    def values(self, edge: Edge) -> dict[str, Any]:
        return {
            "edge_id": f"{edge.from_node_id}:{edge.choice_id}",
            "from_node_id": edge.from_node_id,
            "choice_id": edge.choice_id,
            "to_node_name": edge.to_node_name,
            "prompt_addendum": edge.prompt_addendum,
            "to_graph_model": edge.model,
        }

    def of(self, row: Row[Any]) -> Edge:
        return Edge(
            from_node_id=row.from_node_id,
            choice_id=row.choice_id,
            to_node_name=row.to_node_name,
            prompt_addendum=row.prompt_addendum,
            # The cross-graph target is re-derived from the raw ``to_node_name`` (#90),
            # not a stored column; the per-choice model override is its own column.
            target_graph=ChoiceTarget.of(row.to_node_name).graph,
            model=row.to_graph_model,
        )


@adapter_model
@dataclass(frozen=True)
class NodeRow:
    """Empty ``action_args`` stores NULL rather than ``{}``, and reads back empty either way.
    ``legacy_run`` is read, never written: only the carry-over migration sets it."""

    def values(self, node: Node, *, graph_id: str) -> dict[str, Any]:
        return {
            "node_id": node.node_id,
            "graph_id": graph_id,
            "name": node.name,
            "executor": node.executor.value,
            "mode": node.mode if node.mode == "shell" else None,
            "prompt": node.prompt,
            "judgement_prompt": node.judgement_prompt,
            "session": node.session.value,
            "session_source": node.session_source,
            "judged_by": node.judged_by.value,
            "retries_max": node.retries_max,
            "retries_exhausted": node.retries_exhausted,
            "produces": PRODUCES.encode(node.produces),
            "checks": json.dumps(
                [
                    {"slug": item.slug, "timeout": item.timeout} if isinstance(item, CheckSpec) else item
                    for item in node.checks
                ]
            ),
            "checks_cwd": node.checks_cwd,
            "checks_timeout": node.checks_timeout,
            "time_limit_seconds": node.time_limit_seconds,
            "bounce_cap": node.bounce_cap,
            "poll_interval_seconds": node.poll_interval_seconds,
            "poll_timeout_seconds": node.poll_timeout_seconds,
            "stuck_after": node.stuck_after,
            "park_poll_floor_seconds": node.park_poll_floor_seconds,
            "action_timeout_seconds": node.action_timeout_seconds,
            "ci_reruns": node.ci_reruns,
            "nudges": node.nudges,
            "acts_on_hub": node.acts_on_hub,
            "action": node.action,
            "action_args": json.dumps({k: list(v) for k, v in node.action_args.items()}) if node.action_args else None,
            **mark_columns(node.mark),
        }

    def of(self, row: Row[Any], *, choices: list[Choice]) -> Node:
        return Node(
            node_id=row.node_id,
            graph_id=row.graph_id,
            name=row.name,
            executor=Executor(row.executor),
            mode=row.mode,
            prompt=row.prompt,
            checks=[
                CheckSpec.of(item, row.checks_timeout or DEFAULT_SHELL_TIMEOUT, "stored shell checks")
                for item in json.loads(row.checks or "[]")
            ]
            if row.mode == "shell"
            else TEXTS.decode(row.checks),
            checks_cwd=row.checks_cwd,
            checks_timeout=row.checks_timeout,
            time_limit_seconds=row.time_limit_seconds,
            produces=PRODUCES.decode(row.produces),
            session=SessionMode(row.session),
            session_source=row.session_source,
            judged_by=JudgedBy(row.judged_by),
            retries_max=row.retries_max,
            retries_exhausted=row.retries_exhausted,
            judgement_prompt=row.judgement_prompt,
            bounce_cap=row.bounce_cap,
            poll_interval_seconds=row.poll_interval_seconds,
            poll_timeout_seconds=row.poll_timeout_seconds,
            stuck_after=row.stuck_after,
            park_poll_floor_seconds=row.park_poll_floor_seconds,
            action_timeout_seconds=row.action_timeout_seconds,
            ci_reruns=row.ci_reruns,
            nudges=row.nudges,
            acts_on_hub=row.acts_on_hub,
            action=row.action,
            action_args={k: tuple(v) for k, v in json.loads(row.action_args).items()} if row.action_args else {},
            legacy_run=row.legacy_run,
            choices=choices,
            mark=Mark.of(row.emoji, row.icon_digest),
        )


SESSIONS = SessionRow()
GRAPH_ARTIFACTS = GraphArtifactRow()
CHOICES = ChoiceRow()
EDGES = EdgeRow()
NODES = NodeRow()


_END_COLUMNS = tuple(graphs.c[f"{end}_{key}"] for end in GRAPH_ENDS for key in ("emoji", "icon_digest"))


def _end_marks(row: Row[Any]) -> dict[str, Mark]:
    result: dict[str, Mark] = {}
    for end in GRAPH_ENDS:
        mark = Mark.of(getattr(row, f"{end}_emoji"), getattr(row, f"{end}_icon_digest"))
        if mark is not None:
            result[end] = mark
    return result


class GraphStore:
    """Read-write graph adapter over the hub store engine."""

    def __init__(self, store: ScopedConnections) -> None:
        self._store = store

    def mint(self, graph: Graph, *, definition_yaml: str, at: datetime, transaction: Transaction | None = None) -> None:
        with connection_in(self._store, transaction, "mint", write=True) as conn:
            self._mint_conn(conn, graph, definition_yaml=definition_yaml, at=at)

    def _mint_conn(self, conn: Connection, graph: Graph, *, definition_yaml: str, at: datetime) -> None:
        conn.execute(
            self._store.insert(graphs).values(
                graph_id=graph.graph_id,
                name=graph.name,
                entry_node_id=graph.entry_node_id,
                definition_yaml=definition_yaml,
                created_at=at,
                **mark_columns(graph.mark),
                **{
                    f"{end}_{key}": value
                    for end, mark in graph.ends.items()
                    for key, value in mark_columns(mark).items()
                },
            )
        )
        for ordinal, decl in enumerate(graph.sessions):
            values = SESSIONS.values(decl, graph_id=graph.graph_id, ordinal=ordinal)
            conn.execute(self._store.insert(graph_sessions).values(values))
        for artifact in graph.artifacts:
            conn.execute(
                self._store.insert(graph_artifacts).values(GRAPH_ARTIFACTS.values(artifact, graph_id=graph.graph_id))
            )
        for node in graph.nodes:
            conn.execute(self._store.insert(graph_nodes).values(NODES.values(node, graph_id=graph.graph_id)))
            for choice in node.choices:
                conn.execute(self._store.insert(graph_choices).values(CHOICES.values(choice, node_id=node.node_id)))
        for edge in graph.edges:
            conn.execute(self._store.insert(graph_edges).values(EDGES.values(edge)))

    def get(self, graph_id: str) -> Graph | None:
        with self._store.read("get") as conn:
            row = conn.execute(self._store.select(graphs).where(graphs.c.graph_id == graph_id)).one_or_none()
            if row is None:
                return None
            return self._reify(conn, row)

    def get_enabled_by_name(self, name: str, *, transaction: Transaction | None = None) -> Graph | None:
        with connection_in(self._store, transaction, "get_enabled_by_name") as conn:
            row = conn.execute(self._enabled_by_name_select(name)).first()
            return self._reify(conn, row) if row is not None else None

    def get_enabled_by_names(self, names: Sequence[str]) -> dict[str, Graph]:
        """:meth:`get_enabled_by_name` for each of ``names``, keyed by name: per name batch one select resolves each
        name's newest non-retired graph id (the anti-join form, ``bzh:newest-per-key-read``), then the winners are
        reified together. A name with no enabled mint is dropped."""
        if not names:
            return {}
        result: dict[str, Graph] = {}
        rival = graphs.alias("rival_graphs")
        with self._store.read("get_enabled_by_names") as conn:
            for batch in id_batches(list(dict.fromkeys(names))):
                retired = newest_retired_select(
                    self._store,
                    graph_lifecycle_facts,
                    graph_lifecycle_facts.c.graph_id,
                    self._store.select(graphs, graphs.c.graph_id).where(graphs.c.name.in_(batch)),
                )
                beaten = newer_row_exists(
                    self._store,
                    rival,
                    partition=[(graphs.c.name, rival.c.name)],
                    order=[(graphs.c.created_at, rival.c.created_at), (graphs.c.graph_id, rival.c.graph_id)],
                    where=rival.c.graph_id.not_in(retired),
                )
                rows = conn.execute(
                    self._store.select(graphs, graphs.c.name, graphs.c.graph_id).where(
                        graphs.c.name.in_(batch), graphs.c.graph_id.not_in(retired), ~beaten
                    )
                ).all()
                reified = self._reify_many(conn, [row.graph_id for row in rows])
                result.update((row.name, reified[row.graph_id]) for row in rows)
        return result

    def enabled_names(self, names: Sequence[str]) -> set[str]:
        """One select per batch: the names with a graph outside :func:`newest_retired_select`'s retired set."""
        if not names:
            return set()
        found: set[str] = set()
        with self._store.read("enabled_names") as conn:
            for batch in id_batches(list(dict.fromkeys(names))):
                retired = newest_retired_select(
                    self._store,
                    graph_lifecycle_facts,
                    graph_lifecycle_facts.c.graph_id,
                    self._store.select(graphs, graphs.c.graph_id).where(graphs.c.name.in_(batch)),
                )
                found.update(
                    conn.execute(
                        self._store.select(graphs, graphs.c.name)
                        .where(graphs.c.name.in_(batch), graphs.c.graph_id.not_in(retired))
                        .distinct()
                    ).scalars()
                )
        return found

    def executors_by_node_name(self) -> dict[str, frozenset[NodeExecution]]:
        """One select over every node of a graph outside :func:`newest_retired_select`'s retired set."""
        retired = newest_retired_select(self._store, graph_lifecycle_facts, graph_lifecycle_facts.c.graph_id)
        found: defaultdict[str, set[NodeExecution]] = defaultdict(set)
        with self._store.read("executors_by_node_name") as conn:
            for name, executor, mode in conn.execute(
                self._store.select(graph_nodes, graph_nodes.c.name, graph_nodes.c.executor, graph_nodes.c.mode)
                .where(graph_nodes.c.graph_id.not_in(retired))
                .distinct()
            ):
                found[str(name)].add(NodeExecution(Executor(executor), mode))
        return {name: frozenset(executors) for name, executors in found.items()}

    def graph_id_of_enabled_name(self, name: str, *, transaction: ReadTransaction | None = None) -> str | None:
        """``get_enabled_by_name``'s narrow sibling — the same select, naming only ``graph_id`` and
        never reifying a row."""
        with connection_in(self._store, transaction, "graph_id_of_enabled_name") as conn:
            return conn.execute(self._enabled_by_name_select(name, graphs.c.graph_id)).scalar_one_or_none()

    def _enabled_by_name_select(self, name: str, *columns: Column[Any]) -> Select[Any]:
        """The one statement behind both enabled-by-name reads: ``name``'s newest mint that is not
        retired — ``(created_at, graph_id)`` descending, ULIDs sorting lexically by creation — as
        ``LIMIT 1``, so only the winning row is read. Retired is :func:`newest_retired_select`'s
        rule over this name's graph ids."""
        retired = newest_retired_select(
            self._store,
            graph_lifecycle_facts,
            graph_lifecycle_facts.c.graph_id,
            self._store.select(graphs, graphs.c.graph_id).where(graphs.c.name == name),
        )
        return (
            self._store.select(graphs, *columns)
            .where(graphs.c.name == name, graphs.c.graph_id.not_in(retired))
            .order_by(graphs.c.created_at.desc(), graphs.c.graph_id.desc())
            .limit(1)
        )

    def get_many(self, graph_ids: Sequence[str], *, transaction: ReadTransaction | None = None) -> dict[str, Graph]:
        """``get``'s batched sibling — every requested id's
        whole :class:`Graph`, keyed by graph id, read as one batched-``IN`` query per
        table rather than :meth:`_reify`'s own five-query fan-out repeated per graph."""
        if not graph_ids:
            return {}
        result: dict[str, Graph] = {}
        with connection_in(self._store, transaction, "get_many") as conn:
            for batch in id_batches(graph_ids):
                result.update(self._reify_many(conn, batch))
        return result

    def _reify_many(self, conn: Connection, graph_ids: Sequence[str]) -> dict[str, Graph]:
        graph_rows = conn.execute(self._store.select(graphs).where(graphs.c.graph_id.in_(graph_ids))).all()
        if not graph_rows:
            return {}
        batch_ids = [row.graph_id for row in graph_rows]
        node_rows = conn.execute(self._store.select(graph_nodes).where(graph_nodes.c.graph_id.in_(batch_ids))).all()
        node_ids = {nr.node_id for nr in node_rows}
        node_graph_of = {nr.node_id: nr.graph_id for nr in node_rows}
        choice_rows = [
            cr
            for node_batch in id_batches(sorted(node_ids))
            for cr in conn.execute(
                self._store.select(graph_choices).where(graph_choices.c.node_id.in_(node_batch))
            ).all()
        ]
        choices_by_node: dict[str, list[Choice]] = defaultdict(list)
        for cr in choice_rows:
            choices_by_node[cr.node_id].append(CHOICES.of(cr))
        nodes_by_graph: dict[str, list[Node]] = defaultdict(list)
        for nr in node_rows:
            nodes_by_graph[nr.graph_id].append(NODES.of(nr, choices=choices_by_node[nr.node_id]))
        edge_rows = [
            er
            for node_batch in id_batches(sorted(node_ids))
            for er in conn.execute(
                self._store.select(graph_edges).where(graph_edges.c.from_node_id.in_(node_batch))
            ).all()
        ]
        edges_by_graph: dict[str, list[Edge]] = defaultdict(list)
        for er in edge_rows:
            edges_by_graph[node_graph_of[er.from_node_id]].append(EDGES.of(er))
        session_rows = conn.execute(
            self._store.select(graph_sessions)
            .where(graph_sessions.c.graph_id.in_(batch_ids))
            .order_by(graph_sessions.c.ordinal)
        ).all()
        sessions_by_graph: dict[str, list[SessionDecl]] = defaultdict(list)
        for sr in session_rows:
            sessions_by_graph[sr.graph_id].append(SESSIONS.of(sr))
        artifact_rows = conn.execute(
            self._store.select(graph_artifacts)
            .where(graph_artifacts.c.graph_id.in_(batch_ids))
            .order_by(graph_artifacts.c.ordinal)
        ).all()
        artifacts_by_graph: dict[str, list[GraphArtifact]] = defaultdict(list)
        for ar in artifact_rows:
            artifacts_by_graph[ar.graph_id].append(GRAPH_ARTIFACTS.of(ar))
        return {
            row.graph_id: Graph(
                graph_id=row.graph_id,
                name=row.name,
                entry_node_id=row.entry_node_id,
                nodes=nodes_by_graph.get(row.graph_id, []),
                edges=edges_by_graph.get(row.graph_id, []),
                created_at=row.created_at,
                sessions=sessions_by_graph.get(row.graph_id, []),
                artifacts=artifacts_by_graph.get(row.graph_id, []),
                mark=Mark.of(row.emoji, row.icon_digest),
                ends=_end_marks(row),
            )
            for row in graph_rows
        }

    def load_graph_summaries(
        self, graph_ids: Sequence[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, GraphSummary]:
        """``{graph_id: GraphSummary}`` for every requested id that exists. Graphs are
        immutable/insert-only — no ephemeral concept to exclude, just "exists or
        doesn't"."""
        if not graph_ids:
            return {}
        result: dict[str, GraphSummary] = {}
        with connection_in(self._store, transaction, "load_graph_summaries") as conn:
            for batch in id_batches(graph_ids):
                rows = conn.execute(
                    self._store.select(
                        graphs,
                        graphs.c.graph_id,
                        graphs.c.name,
                        graphs.c.entry_node_id,
                        graphs.c.created_at,
                        graphs.c.emoji,
                        graphs.c.icon_digest,
                        *_END_COLUMNS,
                    ).where(graphs.c.graph_id.in_(batch))
                ).all()
                result.update(
                    {
                        row.graph_id: GraphSummary(
                            graph_id=row.graph_id,
                            name=row.name,
                            entry_node_id=row.entry_node_id,
                            created_at=row.created_at,
                            mark=Mark.of(row.emoji, row.icon_digest),
                            ends=_end_marks(row),
                        )
                        for row in rows
                    }
                )
        return result

    def load_node_names(
        self, graph_ids: Sequence[str], *, transaction: ReadTransaction | None = None
    ) -> dict[str, dict[str, str]]:
        """``{graph_id: {node_id: name}}`` for every node belonging to any of
        ``graph_ids`` — keyed per graph so a node id is never resolved against the wrong
        one (a node id is a freshly-minted, globally-unique ULID, but the caller may hold
        several graphs whose node sets it must not cross)."""
        if not graph_ids:
            return {}
        result: dict[str, dict[str, str]] = {}
        with connection_in(self._store, transaction, "load_node_names") as conn:
            for batch in id_batches(graph_ids):
                rows = conn.execute(
                    self._store.select(
                        graph_nodes, graph_nodes.c.graph_id, graph_nodes.c.node_id, graph_nodes.c.name
                    ).where(graph_nodes.c.graph_id.in_(batch))
                ).all()
                for row in rows:
                    result.setdefault(row.graph_id, {})[row.node_id] = row.name
        return result

    def newest_definition_yaml(self, name: str, *, transaction: ReadTransaction | None = None) -> str | None:
        # Same ordering as get_enabled_by_name, minus the retired filter — see the
        # protocol docstring for why reconciliation compares against the newest *minted*.
        with connection_in(self._store, transaction, "newest_definition_yaml") as conn:
            row = conn.execute(
                self._store.select(graphs, graphs.c.definition_yaml)
                .where(graphs.c.name == name)
                .order_by(graphs.c.created_at.desc(), graphs.c.graph_id.desc())
                .limit(1)
            ).first()
        return str(row.definition_yaml) if row is not None else None

    def definition_yaml(self, graph_id: str) -> str | None:
        with self._store.read("definition_yaml") as conn:
            body = conn.execute(
                self._store.select(graphs, graphs.c.definition_yaml).where(graphs.c.graph_id == graph_id)
            ).scalar_one_or_none()
        return None if body is None else str(body)

    def marked(self) -> MarkedGraphs:
        """One range seek per table and mark column: a set mark sorts after the empty string, a null matches nothing."""
        found: dict[str, dict[str, Mark]] = {"graphs": {}, "nodes": {}}
        with self._store.read("marked") as conn:
            for kind, table, key in (
                ("graphs", graphs, graphs.c.graph_id),
                ("nodes", graph_nodes, graph_nodes.c.node_id),
            ):
                for column in (table.c.emoji, table.c.icon_digest):
                    rows = conn.execute(
                        self._store.select(table, key, table.c.emoji, table.c.icon_digest).where(column > "")
                    )
                    found[kind].update({row[0]: Mark(row.emoji, row.icon_digest) for row in rows})
            ends: dict[tuple[str, str], Mark] = {}
            for column in _END_COLUMNS:
                rows = conn.execute(self._store.select(graphs, graphs.c.graph_id, *_END_COLUMNS).where(column > ""))
                for row in rows:
                    ends.update({(row.graph_id, end): mark for end, mark in _end_marks(row).items()})
        return MarkedGraphs(graphs=found["graphs"], nodes=found["nodes"], ends=ends)

    def list_summaries(self) -> list[GraphSummary]:
        """Every minted graph's listing-shape fields, newest first, with no per-graph
        fan-out into nodes/edges/sessions/artifacts."""
        with self._store.read("list_summaries") as conn:
            rows = conn.execute(
                self._store.select(
                    graphs,
                    graphs.c.graph_id,
                    graphs.c.name,
                    graphs.c.entry_node_id,
                    graphs.c.created_at,
                    graphs.c.emoji,
                    graphs.c.icon_digest,
                    *_END_COLUMNS,
                ).order_by(graphs.c.created_at.desc())
            ).all()
            return [
                GraphSummary(
                    graph_id=row.graph_id,
                    name=row.name,
                    entry_node_id=row.entry_node_id,
                    created_at=row.created_at,
                    mark=Mark.of(row.emoji, row.icon_digest),
                    ends=_end_marks(row),
                )
                for row in rows
            ]

    def any_minted(self, name: str, *, transaction: Transaction | None = None) -> bool:
        with connection_in(self._store, transaction, "any_minted") as conn:
            return (
                conn.execute(
                    self._store.select(graphs, graphs.c.graph_id).where(graphs.c.name == name).limit(1)
                ).first()
                is not None
            )

    def is_retired(self, graph_id: str, *, transaction: Transaction | None = None) -> bool:
        with connection_in(self._store, transaction, "is_retired") as conn:
            return self._is_retired(conn, graph_id)

    def _is_retired(self, conn: Connection, graph_id: str) -> bool:
        """Newest ``graph_lifecycle_facts`` row for ``graph_id`` wins; no row reads
        not-retired (a freshly minted graph starts enabled)."""
        row = conn.execute(
            self._store.select(graph_lifecycle_facts, graph_lifecycle_facts.c.retired)
            .where(graph_lifecycle_facts.c.graph_id == graph_id)
            .order_by(graph_lifecycle_facts.c.id.desc())
            .limit(1)
        ).first()
        return bool(row.retired) if row is not None else False

    def retired_graph_ids(self) -> set[str]:
        """Every ``graph_id`` whose newest lifecycle fact reads retired."""
        with self._store.read("retired_graph_ids") as conn:
            return set(
                conn.execute(
                    newest_retired_select(self._store, graph_lifecycle_facts, graph_lifecycle_facts.c.graph_id)
                ).scalars()
            )

    def record_lifecycle(
        self, graph_id: str, *, retired: bool, at: datetime, by: str, transaction: LockedTransaction
    ) -> None:
        """Append a ``graph.retired``/``graph.enabled`` fact — newest-fact-wins."""
        connection_for(self._store, transaction).execute(
            self._store.insert(graph_lifecycle_facts).values(graph_id=graph_id, retired=retired, set_at=at, set_by=by)
        )

    def follow_latest(self, graph_id: str) -> bool | None:
        """Newest ``graph_policy_facts`` row for ``graph_id`` wins; no row reads ``None``
        (inherit the hub setting).

        Ordered by ``id``, not ``set_at``: two facts inside one clock tick must still
        resolve newest-write-wins. A present ``None`` is a deliberate revert-to-inherit."""
        with self._store.read("follow_latest") as conn:
            row = conn.execute(
                self._store.select(graph_policy_facts, graph_policy_facts.c.follow_latest)
                .where(graph_policy_facts.c.graph_id == graph_id)
                .order_by(graph_policy_facts.c.id.desc())
                .limit(1)
            ).first()
        if row is None or row.follow_latest is None:
            return None
        return bool(row.follow_latest)

    def record_policy(self, graph_id: str, *, follow_latest: bool | None, at: datetime, by: str) -> None:
        """Append a follow-latest policy fact — newest-fact-wins."""
        with self._store.write("record_policy") as conn:
            conn.execute(
                self._store.insert(graph_policy_facts).values(
                    graph_id=graph_id, follow_latest=follow_latest, set_at=at, set_by=by
                )
            )

    def _reify(self, conn: Connection, graph_row: Row[Any]) -> Graph:
        node_rows = conn.execute(
            self._store.select(graph_nodes).where(graph_nodes.c.graph_id == graph_row.graph_id)
        ).all()
        node_ids = {nr.node_id for nr in node_rows}
        # One `graph_choices` select over every node id, grouped in Python — matching
        # the `graph_edges` read just below's own shape.
        choice_rows = conn.execute(self._store.select(graph_choices).where(graph_choices.c.node_id.in_(node_ids))).all()
        choices_by_node: dict[str, list[Choice]] = defaultdict(list)
        for cr in choice_rows:
            choices_by_node[cr.node_id].append(CHOICES.of(cr))
        nodes = [NODES.of(nr, choices=choices_by_node[nr.node_id]) for nr in node_rows]
        edge_rows = conn.execute(self._store.select(graph_edges).where(graph_edges.c.from_node_id.in_(node_ids))).all()
        edges = [EDGES.of(er) for er in edge_rows]
        session_rows = conn.execute(
            self._store.select(graph_sessions)
            .where(graph_sessions.c.graph_id == graph_row.graph_id)
            .order_by(graph_sessions.c.ordinal)
        ).all()
        artifact_rows = conn.execute(
            self._store.select(graph_artifacts)
            .where(graph_artifacts.c.graph_id == graph_row.graph_id)
            .order_by(graph_artifacts.c.ordinal)
        ).all()
        return Graph(
            graph_id=graph_row.graph_id,
            name=graph_row.name,
            entry_node_id=graph_row.entry_node_id,
            nodes=nodes,
            edges=edges,
            created_at=graph_row.created_at,
            sessions=[SESSIONS.of(sr) for sr in session_rows],
            artifacts=[GRAPH_ARTIFACTS.of(ar) for ar in artifact_rows],
            mark=Mark.of(graph_row.emoji, graph_row.icon_digest),
            ends=_end_marks(graph_row),
        )


_graph_store_conforms: type[IWriteGraphRepository] = GraphStore
_graph_bodies_conforms: type[IReadGraphBodies] = GraphStore
_graph_marks_conforms: type[IReadGraphMarks] = GraphStore
