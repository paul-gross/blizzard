import { asyncState, type AsyncStateQuery } from 'fleet/core';
import type { GraphSummary } from '../../graphs/graph.domain';
import { rowKeyOf } from '../core/garden-record.domain';
import type { Routine } from '../core/routine.domain';
import { isRoutineBlocked } from './gardening-effective-graph';
import type { RoutineListRowVm } from './routine-list';
import type { ProjectMarkerOf } from '../core/project-marker';

/** The effective selection: the routed row key while it still names a loaded routine,
 * else `null` — so a stale or mistyped route param highlights no row. */
export function presentRoutineKey(key: string | null, routines: readonly Routine[], qualified: boolean): string | null {
  if (key === null) return null;
  return routines.some((r) => rowKeyOf(r, qualified) === key) ? key : null;
}

/** The routine list's rows, each flagged blocked when its graph has no effective mint, and kept when a cadence chore
 * keeps it — the routine's own `kept_by` says so. A graphs read that is pending or failed asserts nothing — no row is
 * blocked until it has resolved. */
export function routineListRows(
  routines: readonly Routine[],
  graphs: readonly GraphSummary[],
  graphsQuery: AsyncStateQuery,
  qualified: boolean,
  markerOf: ProjectMarkerOf,
): readonly RoutineListRowVm[] {
  const graphsUnread = asyncState(graphsQuery, false) !== 'ready';
  return routines.map((r) => ({
    key: rowKeyOf(r, qualified),
    routineId: r.id,
    slug: r.slug,
    name: r.name,
    graphName: r.graph,
    blocked: isRoutineBlocked(graphs, graphsUnread, r.graph),
    retired: r.retired,
    kept: r.keptBy.length > 0,
    project: markerOf(r.projectId),
  }));
}
