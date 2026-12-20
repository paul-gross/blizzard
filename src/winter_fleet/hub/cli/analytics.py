"""``blizzard hub analytics`` — operator commands over derived transcript-event analytics."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import click
from pydantic import TypeAdapter

from winter_fleet.cli.window import since_option, until_option, utc_query_value
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.project_option import project_option, project_query
from winter_fleet.hub.cli.views import Cost, Listing
from winter_fleet.wire.analytics import (
    AnalyticsChunkSpendResponse,
    AnalyticsChunkSpendView,
    AnalyticsCountsResponse,
    AnalyticsCountView,
    AnalyticsDurationsResponse,
    AnalyticsDurationView,
    AnalyticsEventsResponse,
    AnalyticsEventView,
    AnalyticsOutcomesResponse,
    AnalyticsOutcomeView,
    AnalyticsSpendResponse,
    AnalyticsSpendView,
    ReDeriveResponse,
)

_RE_DERIVE = TypeAdapter(ReDeriveResponse)
_EVENTS = TypeAdapter(AnalyticsEventsResponse)


def named_key(row: AnalyticsCountView | AnalyticsSpendView | AnalyticsDurationView | AnalyticsOutcomeView) -> str:
    """The row's key, with ``graph/node`` or ``graph`` names beside it when the hub named it —
    unless the key already is the name path a ``by_name`` roll-up produced."""
    key = row.node_id if isinstance(row, AnalyticsOutcomeView) else row.key
    graph, node = row.graph_name, row.node_name
    name = f"{graph}/{node}" if graph and node else graph or node
    if not name or name == key:
        return key
    return f"{key} ({name})"


@dto
@dataclass(frozen=True)
class SpendLine:
    """One grouping key's spend rollup — a node, graph or model row keyed by its named key, a per-chunk row by its
    chunk id."""

    row: AnalyticsSpendView | AnalyticsChunkSpendView

    def line(self) -> str:
        row = self.row
        cost = Cost(row.cost_usd, row.estimated_cost_usd, row.cost_partial).rendered
        key = row.chunk_id if isinstance(row, AnalyticsChunkSpendView) else named_key(row)
        return (
            f"{key}  {cost}  in={row.input_tokens} out={row.output_tokens} "
            f"cache_read={row.cache_read_tokens} cache_create={row.cache_create_tokens}"
        )


class EventListing(Listing):
    empty = "no events"

    def line(self, row: AnalyticsEventView) -> str:
        occurred = row.occurred_at or "-"
        tool = f"  tool={row.tool}" if row.tool else ""
        subject = f"  {row.subject}" if row.subject else ""
        return f"{occurred}  {row.kind:<16} chunk={row.chunk_id} node={row.node_id}{tool}{subject}"


class CountsListing(Listing):
    empty = "no counts"

    def line(self, row: AnalyticsCountView) -> str:
        return f"{named_key(row)}: {row.count}"


class DurationsListing(Listing):
    empty = "no durations"

    def line(self, row: AnalyticsDurationView) -> str:
        return (
            f"{named_key(row)}  steps={row.completed_steps}  total={row.total_seconds:.1f}s  avg={row.avg_seconds:.1f}s"
        )


class SpendListing(Listing):
    empty = "no spend rollups"

    def line(self, row: AnalyticsSpendView | AnalyticsChunkSpendView) -> str:
        return SpendLine(row).line()


class ChunkSpendListing(SpendListing):
    empty = "no chunk spend rollups"


class OutcomesListing(Listing):
    empty = "no outcomes"

    def line(self, row: AnalyticsOutcomeView) -> str:
        choices = ", ".join(f"{name}={count}" for name, count in row.choice_counts.items())
        return f"{named_key(row)}  choices=[{choices}]  attempt_failures={row.attempt_failures}"


@click.group("analytics")
def analytics_group() -> None:
    """Read analytics derived from worker transcripts."""


@analytics_group.command("re-derive", cls=FleetCommand)
@click.option("--segment", "segment_id", default=None, help="Force one visible segment, regardless of its candidacy.")
@click.option("--chunk", "chunk_id", default=None, help="Every candidate segment of one chunk.")
@click.option("--limit", "limit", default=50, show_default=True, help="Cap on segments derived by one call.")
def analytics_re_derive(cli: CliContext, segment_id: str | None, chunk_id: str | None, limit: int) -> None:
    """Re-derive transcript analytics now for one segment, one chunk, or every candidate
    (neither option given), while the hub keeps serving. Prints how many segments were
    derived and how many remain; when some remain, running it again continues. A segment
    that is not visible derives nothing."""
    if segment_id is not None and chunk_id is not None:
        raise click.ClickException("--segment and --chunk are mutually exclusive")
    body: dict[str, object] = {"limit": limit}
    if segment_id is not None:
        body["segment_id"] = segment_id
    if chunk_id is not None:
        body["chunk_id"] = chunk_id
    resp = cli.post("/api/analytics/re-derive", "POST /analytics/re-derive", json_body=body)
    raw, result = cli.decode(resp, _RE_DERIVE, "POST /analytics/re-derive")
    if result.not_visible:
        cli.show_lines(raw, "segment is not visible; nothing derived")
        return
    cli.show_lines(raw, f"derived {result.derived}, {result.remaining} remaining in scope")


# `blizzard hub analytics events`/`summary` — shared filter options: one
# declaration per flag, so each verb's command stacks whichever of them its dataset(s) take.


def _graph_option(f: Any) -> Any:
    return click.option("--graph", "graph_id", default=None, help="Scope to one workflow graph.")(f)


def _source_option(f: Any) -> Any:
    return click.option("--source", default=None, help="Scope to one work source, by id or slug, or hub.")(f)


#: An unbounded window is legal here, so both flags stay optional.
_since_option = since_option()
_until_option = until_option()


def _extractor_version_option(f: Any) -> Any:
    return click.option(
        "--extractor-version",
        "extractor_version",
        default=None,
        help="The event-extraction version to read (defaults to the current version).",
    )(f)


def _kind_option(f: Any) -> Any:
    return click.option("--kind", default=None, help="Narrow to one event kind.")(f)


def _tool_option(f: Any) -> Any:
    return click.option("--tool", default=None, help="Narrow to one tool name.")(f)


def _subject_prefix_option(f: Any) -> Any:
    return click.option(
        "--subject-prefix", "subject_prefix", default=None, help="Narrow to subjects with this prefix."
    )(f)


def _node_option(f: Any) -> Any:
    return click.option("--node", "node_id", default=None, help="Narrow to one node id.")(f)


def _harness_id_option(f: Any) -> Any:
    return click.option("--harness-id", "harness_id", default=None, help="Narrow to one harness family.")(f)


def _harness_version_option(f: Any) -> Any:
    return click.option("--harness-version", "harness_version", default=None, help="Narrow to one harness version.")(f)


def _model_option(f: Any) -> Any:
    return click.option("--model", default=None, help="Narrow to one model.")(f)


def _effort_option(f: Any) -> Any:
    return click.option(
        "--effort",
        default=None,
        help="Narrow to one effort level, in the harness's own name; "
        "unrecorded effort matches no value. Hold --harness-id fixed when comparing levels.",
    )(f)


def _scope_params(
    *,
    graph_id: str | None,
    source: str | None,
    since: datetime | None,
    until: datetime | None,
    extractor_version: str | None = None,
    kind: str | None = None,
    tool: str | None = None,
    subject_prefix: str | None = None,
    node_id: str | None = None,
    harness_id: str | None = None,
    harness_version: str | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> dict[str, str]:
    """Every named filter as a query param, omitting whichever were left unset."""
    named = {
        "graph_id": graph_id,
        "source": source,
        "since": utc_query_value(since),
        "until": utc_query_value(until),
        "extractor_version": extractor_version,
        "kind": kind,
        "tool": tool,
        "subject_prefix": subject_prefix,
        "node_id": node_id,
        "harness_id": harness_id,
        "harness_version": harness_version,
        "model": model,
        "effort": effort,
    }
    return {k: v for k, v in named.items() if v is not None}


@analytics_group.command("events", cls=FleetCommand)
@_graph_option
@_source_option
@_since_option
@_until_option
@_extractor_version_option
@_kind_option
@_tool_option
@_subject_prefix_option
@_node_option
@_harness_id_option
@_harness_version_option
@_model_option
@_effort_option
@project_option(required_by_hub=False)
@click.option("--cursor", default=None, help="Resume from a prior page's next_cursor; one call reads one page.")
@click.option(
    "--limit", default=None, type=int, help="Max rows in one page (1-1000, default 200). Illegal with --ndjson."
)
@click.option(
    "--ndjson",
    is_flag=True,
    default=False,
    help="Stream every matching event as NDJSON to stdout, unpaged. Incompatible with --json/--cursor/--limit.",
)
def analytics_events(
    cli: CliContext,
    graph_id: str | None,
    source: str | None,
    since: datetime | None,
    until: datetime | None,
    extractor_version: str | None,
    kind: str | None,
    tool: str | None,
    subject_prefix: str | None,
    node_id: str | None,
    harness_id: str | None,
    harness_version: str | None,
    model: str | None,
    effort: str | None,
    project: str | None,
    cursor: str | None,
    limit: int | None,
    ndjson: bool,
) -> None:
    """List the transcript events matching the given filters: one page by default, or
    every match streamed as NDJSON to stdout under ``--ndjson``."""
    if ndjson:
        if cli.as_json:
            raise click.UsageError("--ndjson is incompatible with --json")
        if cursor is not None:
            raise click.UsageError("--ndjson is incompatible with --cursor")
        if limit is not None:
            raise click.UsageError("--ndjson is incompatible with --limit")
    params = _scope_params(
        graph_id=graph_id,
        source=source,
        since=since,
        until=until,
        extractor_version=extractor_version,
        kind=kind,
        tool=tool,
        subject_prefix=subject_prefix,
        node_id=node_id,
        harness_id=harness_id,
        harness_version=harness_version,
        model=model,
        effort=effort,
    ) | project_query(project)
    if ndjson:
        for line in cli.stream("/api/analytics/events/ndjson", "GET /analytics/events/ndjson", params=params):
            click.echo(line)
        return
    if cursor is not None:
        params["cursor"] = cursor
    params["limit"] = str(limit if limit is not None else 200)
    raw, page = cli.decode(
        cli.get("/api/analytics/events", "GET /analytics/events", params=params), _EVENTS, "GET /analytics/events"
    )
    cli.show(raw, EventListing(page.events))


# `blizzard hub analytics summary`'s dataset table. A filter a dataset does not take is
# refused, never dropped: test_a_filter_the_dataset_does_not_expose_is_refused.

#: The four scope filters every dataset takes — the common ground each
#: dataset's own applicable set builds on top of.
_SCOPE_FILTERS = frozenset({"graph_id", "source", "since", "until"})

#: The provenance filters a usage fact records.
_USAGE_PROVENANCE_FILTERS = frozenset({"harness_id", "harness_version", "model", "effort"})

#: What the operational datasets take.
_OPERATIONAL_FILTERS = _SCOPE_FILTERS | _USAGE_PROVENANCE_FILTERS

#: The flag each filter's dest name renders as, for a per-dataset applicability error.
_FLAG_NAMES = {
    "graph_id": "--graph",
    "source": "--source",
    "since": "--since",
    "until": "--until",
    "extractor_version": "--extractor-version",
    "kind": "--kind",
    "tool": "--tool",
    "subject_prefix": "--subject-prefix",
    "node_id": "--node",
    "harness_id": "--harness-id",
    "harness_version": "--harness-version",
    "model": "--model",
    "effort": "--effort",
}


@dto
@dataclass(frozen=True)
class Answer[R]:
    """A dataset route's served response model, and the rows its answer carries."""

    adapter: TypeAdapter[R]
    rows_of: Callable[[R], Sequence[Any]]


_COUNTS = Answer(TypeAdapter(AnalyticsCountsResponse), lambda a: a.counts)
_DURATIONS = Answer(TypeAdapter(AnalyticsDurationsResponse), lambda a: a.durations)
_SPEND = Answer(TypeAdapter(AnalyticsSpendResponse), lambda a: a.spend)
_CHUNK_SPEND = Answer(TypeAdapter(AnalyticsChunkSpendResponse), lambda a: a.spend)
_OUTCOMES = Answer(TypeAdapter(AnalyticsOutcomesResponse), lambda a: a.outcomes)


@dto
@dataclass(frozen=True)
class _Dataset:
    """One ``summary`` choice: its read path, the model its answer decodes against, the view that renders its rows,
    which shared filters it takes, and which paging it supports."""

    path: str
    answer: Answer[Any]
    view: type[Listing]
    filters: frozenset[str]
    paginated: bool = False
    streamable: bool = False
    top_n: bool = False
    by_name: bool = False


#: Each ``summary`` dataset name mapped to its read and the filters it takes.
DATASETS: dict[str, _Dataset] = {
    "counts-files": _Dataset(
        "/api/analytics/counts/files",
        _COUNTS,
        CountsListing,
        _SCOPE_FILTERS | _USAGE_PROVENANCE_FILTERS | {"extractor_version", "tool", "subject_prefix", "node_id"},
        top_n=True,
    ),
    "counts-skills": _Dataset(
        "/api/analytics/counts/skills",
        _COUNTS,
        CountsListing,
        _SCOPE_FILTERS | _USAGE_PROVENANCE_FILTERS | {"extractor_version", "node_id"},
    ),
    "counts-agent-types": _Dataset(
        "/api/analytics/counts/agent-types",
        _COUNTS,
        CountsListing,
        _SCOPE_FILTERS | _USAGE_PROVENANCE_FILTERS | {"extractor_version", "kind", "tool", "subject_prefix", "node_id"},
    ),
    "counts-nodes": _Dataset(
        "/api/analytics/counts/nodes",
        _COUNTS,
        CountsListing,
        _SCOPE_FILTERS | _USAGE_PROVENANCE_FILTERS | {"extractor_version", "kind", "tool", "subject_prefix"},
        by_name=True,
    ),
    "durations-nodes": _Dataset(
        "/api/analytics/durations/nodes", _DURATIONS, DurationsListing, _OPERATIONAL_FILTERS, by_name=True
    ),
    "durations-graphs": _Dataset(
        "/api/analytics/durations/graphs", _DURATIONS, DurationsListing, _OPERATIONAL_FILTERS, by_name=True
    ),
    "spend-nodes": _Dataset("/api/analytics/spend/nodes", _SPEND, SpendListing, _OPERATIONAL_FILTERS, by_name=True),
    "spend-graphs": _Dataset("/api/analytics/spend/graphs", _SPEND, SpendListing, _OPERATIONAL_FILTERS, by_name=True),
    "spend-models": _Dataset("/api/analytics/spend/models", _SPEND, SpendListing, _OPERATIONAL_FILTERS),
    "spend-chunks": _Dataset(
        "/api/analytics/spend/chunks",
        _CHUNK_SPEND,
        ChunkSpendListing,
        _OPERATIONAL_FILTERS,
        paginated=True,
        streamable=True,
    ),
    "outcomes-nodes": _Dataset(
        "/api/analytics/outcomes/nodes", _OUTCOMES, OutcomesListing, _OPERATIONAL_FILTERS, by_name=True
    ),
}

_SPEND_CHUNKS_NDJSON_PATH = "/api/analytics/spend/chunks/ndjson"


@analytics_group.command("summary", cls=FleetCommand)
@click.argument("dataset", type=click.Choice(sorted(DATASETS)))
@_graph_option
@_source_option
@_since_option
@_until_option
@_extractor_version_option
@_kind_option
@_tool_option
@_subject_prefix_option
@_node_option
@_harness_id_option
@_harness_version_option
@_model_option
@_effort_option
@project_option(required_by_hub=False)
@click.option(
    "--cursor",
    default=None,
    help="Resume from a prior page's next_cursor (spend-chunks only); one call reads one page.",
)
@click.option(
    "--limit",
    default=None,
    type=int,
    help="spend-chunks: max rows in one page (1-1000, default 200). counts-files: return only the top N "
    "paths by count, with complete counts (no default). Illegal with --ndjson.",
)
@click.option(
    "--ndjson",
    is_flag=True,
    default=False,
    help="Stream spend-chunks as NDJSON to stdout, unpaged (spend-chunks only). "
    "Incompatible with --json/--cursor/--limit.",
)
@click.option(
    "--by-name",
    "by_name",
    is_flag=True,
    default=False,
    help="Fold the rows of every version of a graph into one row per graph name, or per graph and node name "
    "(the node and graph datasets only).",
)
def analytics_summary(
    cli: CliContext,
    dataset: str,
    graph_id: str | None,
    source: str | None,
    since: datetime | None,
    until: datetime | None,
    extractor_version: str | None,
    kind: str | None,
    tool: str | None,
    subject_prefix: str | None,
    node_id: str | None,
    harness_id: str | None,
    harness_version: str | None,
    model: str | None,
    effort: str | None,
    project: str | None,
    cursor: str | None,
    limit: int | None,
    ndjson: bool,
    by_name: bool,
) -> None:
    """Read one of the canned counts or operational rollups.

    Only spend-chunks pages or streams; counts-files alone takes --limit as a top-N.
    A filter DATASET does not take is refused."""
    spec = DATASETS[dataset]
    given = {
        "graph_id": graph_id,
        "source": source,
        "since": since,
        "until": until,
        "extractor_version": extractor_version,
        "kind": kind,
        "tool": tool,
        "subject_prefix": subject_prefix,
        "node_id": node_id,
        "harness_id": harness_id,
        "harness_version": harness_version,
        "model": model,
        "effort": effort,
    }
    for name, value in given.items():
        if value is not None and name not in spec.filters:
            raise click.UsageError(f"{_FLAG_NAMES[name]} does not apply to dataset {dataset!r}")
    if cursor is not None and not spec.paginated:
        raise click.UsageError(f"--cursor does not apply to dataset {dataset!r}")
    if limit is not None and not (spec.paginated or spec.top_n):
        raise click.UsageError(f"--limit does not apply to dataset {dataset!r}")
    if ndjson and not spec.streamable:
        raise click.UsageError(f"--ndjson does not apply to dataset {dataset!r}")
    if by_name and not spec.by_name:
        raise click.UsageError(f"--by-name does not apply to dataset {dataset!r}")
    if ndjson:
        if cli.as_json:
            raise click.UsageError("--ndjson is incompatible with --json")
        if cursor is not None:
            raise click.UsageError("--ndjson is incompatible with --cursor")
        if limit is not None:
            raise click.UsageError("--ndjson is incompatible with --limit")
    params = _scope_params(
        graph_id=graph_id,
        source=source,
        since=since,
        until=until,
        extractor_version=extractor_version,
        kind=kind,
        tool=tool,
        subject_prefix=subject_prefix,
        node_id=node_id,
        harness_id=harness_id,
        harness_version=harness_version,
        model=model,
        effort=effort,
    ) | project_query(project)
    if ndjson:
        for line in cli.stream(_SPEND_CHUNKS_NDJSON_PATH, "GET /analytics/spend/chunks/ndjson", params=params):
            click.echo(line)
        return
    if cursor is not None:
        params["cursor"] = cursor
    if spec.paginated:
        params["limit"] = str(limit if limit is not None else 200)
    elif spec.top_n and limit is not None:
        params["limit"] = str(limit)
    if by_name:
        params["by_name"] = "true"
    operation = f"GET {spec.path.removeprefix('/api')}"
    raw, answer = cli.decode(cli.get(spec.path, operation, params=params), spec.answer.adapter, operation)
    cli.show(raw, spec.view(spec.answer.rows_of(answer)))
    if spec.top_n and limit is not None and not cli.as_json:
        click.echo(f"top at most {limit} paths; other paths may be omitted")
