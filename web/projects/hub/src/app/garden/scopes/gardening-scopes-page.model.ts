import type { Scope, ScopeSweep } from '../core/scope.domain';
import { type GardenRecordRef, recordKey, recordRef, rowKeyOf } from '../core/garden-record';
import type { RoutineWindow } from '../core/routine-window';
import type { ScopeRowVm, ScopeSweptVm } from './scope-list';
import type { ProjectMarkerOf } from '../core/project-marker';

/** The effective selection: the routed row key while it still names a loaded scope, else
 * `null` — so a stale or mistyped route param highlights no row. */
export function presentScopeKey(key: string | null, scopes: readonly Scope[], qualified: boolean): string | null {
  if (key === null) return null;
  return scopes.some((s) => rowKeyOf(s, qualified) === key) ? key : null;
}

/** When each scope a run in `runs` names was last swept, by the scope's project and slug: the newest `minted_at` among
 * the runs naming it. Two projects' same-slug scopes stay apart. */
function lastSweptByScope(runs: readonly ScopeSweep[]): ReadonlyMap<string, string> {
  const lastSwept = new Map<string, string>();
  for (const run of runs) {
    const key = recordKey({ project: run.project, slug: run.scopeSlug });
    const seen = lastSwept.get(key);
    if (seen === undefined || Date.parse(run.mintedAt) > Date.parse(seen)) lastSwept.set(key, run.mintedAt);
  }
  return lastSwept;
}

/**
 * What a scope shows for a window holding no sweep of it. The window bounds the runs read, so an older sweep may exist:
 * the text says only that none fell inside it, never that the scope was never swept.
 */
export function notSweptLabel(window: RoutineWindow): string {
  return `not in ${window.days} days`;
}

/**
 * When a run last swept the scope `scope` names (`null` with none selected), as the runs read over `window` can tell it — `null` until that read
 * answers, so the "not swept" text never shows for a read still in flight.
 */
export function scopeSwept(scope: GardenRecordRef | null, runs: readonly ScopeSweep[] | undefined, window: RoutineWindow): ScopeSweptVm | null {
  if (scope === null) return null;
  return sweptFrom(runs === undefined ? null : lastSweptByScope(runs), scope, window);
}

function sweptFrom(lastSwept: ReadonlyMap<string, string> | null, scope: GardenRecordRef, window: RoutineWindow): ScopeSweptVm | null {
  return lastSwept === null ? null : { at: lastSwept.get(recordKey(scope)) ?? null, notSwept: notSweptLabel(window) };
}

/**
 * The scope list's rows: each scope's slug, description and when a run in the window last swept it ({@link scopeSwept}).
 */
export function scopeRows(
  scopes: readonly Scope[],
  runs: readonly ScopeSweep[] | undefined,
  window: RoutineWindow,
  qualified: boolean,
  markerOf: ProjectMarkerOf,
): readonly ScopeRowVm[] {
  const lastSwept = runs === undefined ? null : lastSweptByScope(runs);
  return scopes.map((s) => ({
    key: rowKeyOf(s, qualified),
    slug: s.slug,
    description: s.description,
    retired: s.retired,
    swept: sweptFrom(lastSwept, recordRef(s, s.slug), window),
    project: markerOf(s.projectId),
  }));
}
