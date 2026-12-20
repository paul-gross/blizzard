"""The operational analytics query seam — durations, spend, and outcomes
derived at query time (``bzh:facts-not-status``) over facts the hub already holds
(``bzh:controller-read-only``). The folds below are pure functions over
already-loaded facts (``bzh:domain-core``) — the adapter fetches and maps, this module
decides."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.chunk.model import UsageTotal
from winter_fleet.hub.domain.graph.model import RESERVED_TERMINAL
from winter_fleet.hub.domain.observability.analytics.naming import group_by_name


@domain_model
@dataclass(frozen=True)
class OperationalCriteria:
    """Every filter the operational datasets owe: the scope's four fields plus the
    usage-recorded provenance. A provenance filter keeps the rows whose lease attempt
    ``(chunk_id, epoch)`` has a usage fact matching every dimension given; see
    ``docs/deployment/analytics.md`` for the rule."""

    graph_id: str | None = None
    source: str | None = None
    # A project id: the facts of that project's chunks alone. ``None`` reads the whole tenant.
    project: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    model: str | None = None
    harness_id: str | None = None
    harness_version: str | None = None
    effort: str | None = None


@domain_model
@dataclass(frozen=True)
class DurationStats:
    """One grouping key's step-duration rollup — ``key`` is a node id or a graph
    id. Runner-executed steps only (a hub-executed exit carries no real duration); the
    wall-clock semantics are :class:`~winter_fleet.wire.analytics.AnalyticsDurationView`'s
    own (``bzh:one-prose-home``)."""

    key: str
    completed_steps: int
    total_seconds: float
    avg_seconds: float
    graph_name: str | None = None
    node_name: str | None = None


def fold_durations_by_name(rows: list[DurationStats]) -> list[DurationStats]:
    """Fold id-keyed duration rows minted apart into one row per name, under
    :func:`~winter_fleet.hub.domain.observability.analytics.naming.name_key`'s rule. Steps and seconds sum,
    and the average is the summed seconds over the summed steps, never an average of averages. Key ascending."""
    groups = group_by_name(rows, lambda r: (r.key, r.graph_name, r.node_name))
    out: list[DurationStats] = []
    for (g, n, key), members in groups.items():
        steps = sum(r.completed_steps for r in members)
        seconds = sum(r.total_seconds for r in members)
        out.append(
            DurationStats(
                key=key,
                completed_steps=steps,
                total_seconds=seconds,
                avg_seconds=seconds / steps,
                graph_name=g,
                node_name=n,
            )
        )
    return sorted(out, key=lambda r: r.key)


@domain_model
@dataclass(frozen=True)
class SpendStats:
    """One grouping key's usage/cost rollup — ``key`` is a node, graph, or chunk
    id, or a model name (one shape for all four). Holds a
    :class:`~winter_fleet.hub.domain.chunk.model.UsageTotal`, not its fields flattened apart, so the
    lower-bound + PARTIAL contract keeps its one owner (``canon:one-owner``)."""

    key: str
    total: UsageTotal
    graph_name: str | None = None
    node_name: str | None = None


def _sum_totals(totals: list[UsageTotal]) -> UsageTotal:
    estimated = [t.estimated_cost_usd for t in totals if t.estimated_cost_usd is not None]
    billed = [t.billed_cost_usd for t in totals if t.billed_cost_usd is not None]
    return UsageTotal(
        input_tokens=sum(t.input_tokens for t in totals),
        output_tokens=sum(t.output_tokens for t in totals),
        cache_read_tokens=sum(t.cache_read_tokens for t in totals),
        cache_create_tokens=sum(t.cache_create_tokens for t in totals),
        cost_usd=sum(t.cost_usd for t in totals),
        cost_partial=any(t.cost_partial for t in totals),
        estimated_cost_usd=sum(estimated) if estimated else None,
        billed_partial=any(t.billed_partial for t in totals),
        billed_cost_usd=sum(billed) if billed else None,
    )


def fold_spend_by_name(rows: list[SpendStats]) -> list[SpendStats]:
    """Fold id-keyed spend rows minted apart into one row per name: a node row per
    ``(graph_name, node_name)`` keyed ``<graph_name>/<node_name>``, a graph row (no
    ``node_name``) per ``graph_name`` keyed by it. Measures sum under :class:`UsageTotal`'s
    contract. A row whose names are unresolved passes through under its id key. Key ascending."""
    groups = group_by_name(rows, lambda r: (r.key, r.graph_name, r.node_name))
    out = [
        SpendStats(key=key, total=_sum_totals([r.total for r in members]), graph_name=g, node_name=n)
        for (g, n, key), members in groups.items()
    ]
    return sorted(out, key=lambda r: r.key)


@domain_model
@dataclass(frozen=True)
class ChunkSpendPage:
    """A bounded, keyset-paginated page of :class:`SpendStats` keyed by chunk id —
    ``next_cursor`` is ``None`` exactly when this page is the last one, the same
    convention :class:`~winter_fleet.hub.domain.observability.analytics.queries.EventPage` uses."""

    records: list[SpendStats]
    next_cursor: str | None


@domain_model
@dataclass(frozen=True)
class OutcomeStats:
    """One node's judged-choice distribution and attempt-failure count — two distinct
    quantities, never blended; which consumes the retry budget is owned by
    ``blizzard-context:/domain/graphs/nodes.md``'s ``retries`` facet, and a delivery
    kick-back, counted as neither, by :class:`~winter_fleet.hub.domain.chunk.model.BounceFact`."""

    node_id: str
    choice_counts: dict[str, int]
    attempt_failures: int
    graph_name: str | None = None
    node_name: str | None = None


def fold_outcomes_by_name(rows: list[OutcomeStats]) -> list[OutcomeStats]:
    """Fold node-keyed outcome rows minted apart into one row per name, under
    :func:`~winter_fleet.hub.domain.observability.analytics.naming.name_key`'s rule — ``node_id`` becomes
    ``<graph_name>/<node_name>``. Each choice's count and the attempt failures sum. Node id ascending."""
    groups = group_by_name(rows, lambda r: (r.node_id, r.graph_name, r.node_name))
    out: list[OutcomeStats] = []
    for (g, n, key), members in groups.items():
        choices: dict[str, int] = {}
        for member in members:
            for choice, count in member.choice_counts.items():
                choices[choice] = choices.get(choice, 0) + count
        failures = sum(r.attempt_failures for r in members)
        out.append(
            OutcomeStats(node_id=key, choice_counts=choices, attempt_failures=failures, graph_name=g, node_name=n)
        )
    return sorted(out, key=lambda r: r.node_id)


# --- pure folds — typed facts in, decided rows out ------------------------------------


@domain_model
@dataclass(frozen=True)
class TransitionMovement:
    """One ``transitions`` row narrowed to the fields the folds below read."""

    chunk_id: str
    epoch: int
    transition_id: str
    from_node_id: str | None
    to_node_id: str
    graph_id: str
    recorded_at: datetime


@domain_model
@dataclass(frozen=True)
class MigrationMovement:
    """One ``chunk_migrations`` row narrowed the same way as :class:`TransitionMovement`.
    ``from_graph_id`` is the only record of what graph an *earlier* attempt ran in once a
    later migration re-pins the chunk elsewhere."""

    chunk_id: str
    epoch: int
    migration_id: str
    landed_node_id: str | None
    from_graph_id: str
    to_graph_id: str
    recorded_at: datetime


@domain_model
@dataclass(frozen=True)
class LeaseEpoch:
    """One deduped ``(chunk_id, epoch)``'s earliest mint (A7) — a candidate attempt
    :func:`resolve_attempt_failures` resolves a node for, or a duration fold's own interval start."""

    chunk_id: str
    epoch: int
    minted_at: datetime


@domain_model
@dataclass(frozen=True)
class StepDuration:
    """One measured step interval: the exited node (``None`` for the first
    movement out of entry), the graph, its seconds, and the exiting transition's own
    ``recorded_at`` — the last carried through so :func:`steps_in_window` can filter the
    fold's output by it."""

    from_node_id: str | None
    graph_id: str
    seconds: float
    recorded_at: datetime


def fold_step_durations(
    transitions: Sequence[TransitionMovement], lease_min_by_epoch: Mapping[tuple[str, int], datetime]
) -> list[StepDuration]:
    """One interval per transition, chained within its own ``(chunk_id, epoch)``
    group (two+ can share one, e.g. a gate's entry and later resolution) — the first
    measures from the lease mint, each later one from its predecessor. Needs each
    group's WHOLE history: window by narrowing which groups are fetched, or by filtering
    the output with :func:`steps_in_window` — never by narrowing ``transitions`` itself."""
    by_group: dict[tuple[str, int], list[TransitionMovement]] = {}
    for t in transitions:
        by_group.setdefault((t.chunk_id, t.epoch), []).append(t)
    out: list[StepDuration] = []
    for (chunk_id, epoch), rows in by_group.items():
        start = lease_min_by_epoch.get((chunk_id, epoch))
        if start is None:  # pragma: no cover - a transition never accepts without a live lease
            continue
        for t in sorted(rows, key=lambda t: (t.recorded_at, t.transition_id)):
            seconds = (t.recorded_at - start).total_seconds()
            out.append(
                StepDuration(
                    from_node_id=t.from_node_id, graph_id=t.graph_id, seconds=seconds, recorded_at=t.recorded_at
                )
            )
            start = t.recorded_at
    return out


def steps_in_window(
    rows: Sequence[StepDuration], *, since: datetime | None, until: datetime | None, graph_id: str | None = None
) -> list[StepDuration]:
    """Keep only :func:`fold_step_durations`' rows in ``[since, until)`` and, when
    given, matching ``graph_id`` — applied AFTER the fold, so a window edge mid-epoch
    drops only the excluded row's *output*. ``graph_id`` re-checks what the fetch only
    narrows by *group*, so one group spanning two graphs can't leak past it."""
    return [
        row
        for row in rows
        if (since is None or row.recorded_at >= since)
        and (until is None or row.recorded_at < until)
        and (graph_id is None or row.graph_id == graph_id)
    ]


def summarize_durations(rows: Sequence[StepDuration], *, key: str) -> list[DurationStats]:
    """Roll :func:`fold_step_durations`' rows up by ``"node"`` or ``"graph"``. A row with
    no node (the first movement out of entry, ``from_node_id`` is ``None``) is skipped
    from the node rollup but still counted in the graph one — it happened in a graph even
    though it has no exiting node to attribute to."""
    totals: dict[str, float] = {}
    counts: dict[str, int] = {}
    for row in rows:
        group_key = row.from_node_id if key == "node" else row.graph_id
        if group_key is None:
            continue
        totals[group_key] = totals.get(group_key, 0.0) + row.seconds
        counts[group_key] = counts.get(group_key, 0) + 1
    return [
        DurationStats(key=k, completed_steps=counts[k], total_seconds=totals[k], avg_seconds=totals[k] / counts[k])
        for k in sorted(counts)
    ]


class MissingGraphFact(RuntimeError):
    """A graph id :func:`resolve_attempt_failures` needed had no preloaded entry-node
    or chunk-pin row — the adapter's candidate query and this fold's own indexing have
    drifted apart, or a referenced ``graphs`` row is gone (no FK enforces it)."""


def _require(mapping: Mapping[str, str], key: str, what: str) -> str:
    try:
        return mapping[key]
    except KeyError:
        raise MissingGraphFact(f"no {what} preloaded for graph {key!r}") from None


def resolve_attempt_failures(
    *,
    lease_epochs: Sequence[LeaseEpoch],
    transitions: Sequence[TransitionMovement],
    migrations: Sequence[MigrationMovement],
    bounced: Sequence[tuple[str, int]],
    chunk_graph: Mapping[str, str],
    chunk_max_lease_epoch: Mapping[str, int],
    graph_entry_node: Mapping[str, str],
    graph_id_filter: str | None,
) -> dict[str, int]:
    """Count a node for every candidate lease epoch NOT bounced, NOT resolved
    by a transition/migration of its own, and superseded by a strictly newer lease. The
    node is the chunk's latest movement below that epoch (a tie favors the migration),
    or with no movement at all, the graph the chunk ran in AT that epoch — not its
    current pin, which a later migration can have moved on from."""
    bounced_set = set(bounced)
    resolved: set[tuple[str, int]] = {(t.chunk_id, t.epoch) for t in transitions} | {
        (m.chunk_id, m.epoch) for m in migrations
    }
    transitions_by_chunk: dict[str, list[TransitionMovement]] = {}
    for t in transitions:
        transitions_by_chunk.setdefault(t.chunk_id, []).append(t)
    migrations_by_chunk: dict[str, list[MigrationMovement]] = {}
    for m in migrations:
        migrations_by_chunk.setdefault(m.chunk_id, []).append(m)

    failures: dict[str, int] = {}
    for lease in lease_epochs:
        chunk_id, epoch = lease.chunk_id, lease.epoch
        if (chunk_id, epoch) in bounced_set:
            continue
        if (chunk_id, epoch) in resolved:
            continue
        if epoch == chunk_max_lease_epoch.get(chunk_id):
            continue

        # kind_rank breaks a same-instant tie toward the migration (mirrors
        # ChunkFacts._latest_movement_is_migration); RESERVED_TERMINAL is excluded below.
        candidates: list[tuple[datetime, int, int, str, str]] = [
            (t.recorded_at, t.epoch, 0, t.to_node_id, t.graph_id)
            for t in transitions_by_chunk.get(chunk_id, ())
            if t.epoch < epoch and t.to_node_id != RESERVED_TERMINAL
        ]
        candidates += [
            (
                m.recorded_at,
                m.epoch,
                1,
                m.landed_node_id
                if m.landed_node_id is not None
                else _require(graph_entry_node, m.to_graph_id, "entry node"),
                m.to_graph_id,
            )
            for m in migrations_by_chunk.get(chunk_id, ())
            if m.epoch < epoch
        ]
        if candidates:
            *_, node_id, graph_id = max(candidates)
        else:
            # No movement: use a later migration's own `from_graph_id` (never the
            # current, already-migrated-to pin); `migration_id` breaks a same-instant tie.
            later_migrations = [m for m in migrations_by_chunk.get(chunk_id, ()) if m.epoch >= epoch]
            if later_migrations:
                earliest_later = min(later_migrations, key=lambda m: (m.epoch, m.recorded_at, m.migration_id))
                graph_id = earliest_later.from_graph_id
            else:
                graph_id = _require(chunk_graph, chunk_id, "chunk graph pin")
            node_id = _require(graph_entry_node, graph_id, "entry node")

        if graph_id_filter is not None and graph_id != graph_id_filter:
            continue
        failures[node_id] = failures.get(node_id, 0) + 1
    return failures


@domain_model
@dataclass(frozen=True)
class JudgedChoiceCount:
    """One ``(from_node_id, choice_name)`` occurrence count from the judged-distribution
    query — ungrouped, as the adapter fetches it."""

    from_node_id: str
    choice_name: str
    occurrences: int


def group_judged_choices(rows: Sequence[JudgedChoiceCount]) -> dict[str, dict[str, int]]:
    """The judged half of outcome tracking: each node's choice-name distribution, grouped from the
    ungrouped per-``(node, choice)`` rows the adapter fetches."""
    judged: dict[str, dict[str, int]] = {}
    for row in rows:
        judged.setdefault(row.from_node_id, {})[row.choice_name] = row.occurrences
    return judged


def summarize_outcomes(judged: Mapping[str, dict[str, int]], failures: Mapping[str, int]) -> list[OutcomeStats]:
    """The two-half merge: a node appears if it has a judged choice, an attempt
    failure, or both — never neither — node id ascending, the total order every
    ``/api/analytics/*`` response shares."""
    nodes = set(judged) | set(failures)
    return [
        OutcomeStats(node_id=n, choice_counts=judged.get(n, {}), attempt_failures=failures.get(n, 0))
        for n in sorted(nodes)
    ]


class IReadOperationalAnalytics(Protocol):
    """Read-only operational-datasets query Protocol (``bzh:controller-read-only``,
    ``bzh:repository-split``): every dataset is derived at read time, with no write
    repository of its own."""

    def durations_by_node(self, criteria: OperationalCriteria) -> list[DurationStats]:
        """Completed-step duration rollups grouped by the step's node — one entry
        per node id that had at least one completed step matching ``criteria``, ordered
        by ``key`` ascending."""
        ...

    def durations_by_graph(self, criteria: OperationalCriteria) -> list[DurationStats]:
        """The same rollup grouped by the step's graph instead of its node — the
        graph the transition itself happened in, never the chunk's current pin."""
        ...

    def spend_by_node(self, criteria: OperationalCriteria) -> list[SpendStats]:
        """Usage/cost rollups grouped by ``usage_facts.node_id``, ordered by
        ``key`` ascending."""
        ...

    def spend_by_graph(self, criteria: OperationalCriteria) -> list[SpendStats]:
        """The same rollup grouped by each usage fact's chunk's *current* graph pin — a
        chunk that migrated attributes every usage fact it ever recorded to where it
        lives today, not to the graph it was in when the cost was incurred
        (``tests/component/hub/api/test_analytics_spend.py::test_spend_by_graph_attributes_usage_from_before_a_migration_to_the_current_graph``;
        ``docs/deployment/analytics.md`` §Interpreting the numbers)."""
        ...

    def spend_by_chunk(self, criteria: OperationalCriteria, *, cursor: str | None = None, limit: int) -> ChunkSpendPage:
        """At most ``limit`` (at least 1, else ``ValueError``) chunks' usage/cost
        rollups matching ``criteria``, ordered by ``chunk_id`` ascending — a total order
        two identical calls agree on. ``cursor`` is a prior
        :attr:`ChunkSpendPage.next_cursor`: any other value raises
        :class:`~winter_fleet.hub.domain.kernel.pagination.MalformedCursor`."""
        ...

    def spend_by_model(self, criteria: OperationalCriteria) -> list[SpendStats]:
        """The same rollup grouped by ``usage_facts.model``, ordered by ``key`` ascending —
        the key is the model name, both names ``None``."""
        ...

    def outcomes_by_node(self, criteria: OperationalCriteria) -> list[OutcomeStats]:
        """Judged-choice distribution and attempt-failure counts grouped by node,
        ordered by ``node_id`` ascending — a node with neither a judged choice nor an
        attempt failure matching ``criteria`` never appears."""
        ...
