"""``blizzard runner analytics`` — a worker's own routine-run read of the fleet-wide file,
skill, agent-type, and node usage counts, and the per-node and per-graph spend summaries,
over a window it names."""

from __future__ import annotations

from datetime import datetime

import click

from winter_fleet.cli.window import since_option, until_option, utc_query_value
from winter_fleet.runner.cli.container_command import ContainerWorkerCommand
from winter_fleet.runner.cli.worker_call import WorkerCall, WorkerPolicy


@click.group("analytics")
def analytics_group() -> None:
    """Worker: read fleet-wide usage-counts and spend summaries over a window. Only a
    routine-run chunk's worker may read; the rows returned are fleet-wide rollups, not
    scoped to that run."""


@analytics_group.group("counts")
def counts_group() -> None:
    """Worker: read one of the usage-counts summaries."""


@analytics_group.group("spend")
def spend_group() -> None:
    """Worker: read one of the spend summaries."""


def _window_params(since: datetime, until: datetime | None, by_name: bool = False) -> dict[str, str]:
    since_value = utc_query_value(since)
    assert since_value is not None  # --since is a required option
    params = {"since": since_value}
    until_value = utc_query_value(until)
    if until_value is not None:
        params["until"] = until_value
    if by_name:
        params["by_name"] = "true"
    return params


_by_name_option = click.option(
    "--by-name",
    is_flag=True,
    help="Fold each node's or graph's per-mint rows into one row per name; a node's key is <graph>/<node>.",
)


def _read(
    worker: WorkerCall,
    path: str,
    since: datetime,
    until: datetime | None,
    by_name: bool = False,
    limit: int | None = None,
) -> None:
    params = _window_params(since, until, by_name)
    if limit is not None:
        params["limit"] = str(limit)
    resp = worker.get(worker.leased(f"analytics/{path}"), failure=f"could not read {path}", params=params)
    click.echo(resp.text)


@counts_group.command(
    "files",
    cls=ContainerWorkerCommand,
    collaborators={"worker": WorkerCall},
    policy=WorkerPolicy("analytics counts files"),
)
@since_option(required=True)
@until_option()
@click.option("--limit", type=click.IntRange(min=1), help="Return only the N paths with the highest counts.")
def counts_files(worker: WorkerCall, since: datetime, until: datetime | None, limit: int | None) -> None:
    """Worker: file-read occurrence counts over the window, as JSON."""
    _read(worker, "counts/files", since, until, limit=limit)


@counts_group.command(
    "skills",
    cls=ContainerWorkerCommand,
    collaborators={"worker": WorkerCall},
    policy=WorkerPolicy("analytics counts skills"),
)
@since_option(required=True)
@until_option()
def counts_skills(worker: WorkerCall, since: datetime, until: datetime | None) -> None:
    """Worker: skill-invocation occurrence counts over the window, as JSON."""
    _read(worker, "counts/skills", since, until)


@counts_group.command(
    "agent-types",
    cls=ContainerWorkerCommand,
    collaborators={"worker": WorkerCall},
    policy=WorkerPolicy("analytics counts agent-types"),
)
@since_option(required=True)
@until_option()
def counts_agent_types(worker: WorkerCall, since: datetime, until: datetime | None) -> None:
    """Worker: occurrence counts by agent type over the window, as JSON."""
    _read(worker, "counts/agent-types", since, until)


@counts_group.command(
    "nodes",
    cls=ContainerWorkerCommand,
    collaborators={"worker": WorkerCall},
    policy=WorkerPolicy("analytics counts nodes"),
)
@since_option(required=True)
@until_option()
@_by_name_option
def counts_nodes(worker: WorkerCall, since: datetime, until: datetime | None, by_name: bool) -> None:
    """Worker: occurrence counts by node over the window, as JSON."""
    _read(worker, "counts/nodes", since, until, by_name)


@spend_group.command(
    "nodes",
    cls=ContainerWorkerCommand,
    collaborators={"worker": WorkerCall},
    policy=WorkerPolicy("analytics spend nodes"),
)
@since_option(required=True)
@until_option()
@_by_name_option
def spend_nodes(worker: WorkerCall, since: datetime, until: datetime | None, by_name: bool) -> None:
    """Worker: usage/cost rollups by node over the window, as JSON."""
    _read(worker, "spend/nodes", since, until, by_name)


@spend_group.command(
    "graphs",
    cls=ContainerWorkerCommand,
    collaborators={"worker": WorkerCall},
    policy=WorkerPolicy("analytics spend graphs"),
)
@since_option(required=True)
@until_option()
@_by_name_option
def spend_graphs(worker: WorkerCall, since: datetime, until: datetime | None, by_name: bool) -> None:
    """Worker: usage/cost rollups by graph over the window, as JSON."""
    _read(worker, "spend/graphs", since, until, by_name)
