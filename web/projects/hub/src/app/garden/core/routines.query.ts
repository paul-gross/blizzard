import { inject } from '@angular/core';
import { injectQuery } from '@tanstack/angular-query-experimental';
import { FLEET_CLOCK } from 'fleet/core';

import {
  listProjectRoutinesApiProjectsProjectRoutinesGet,
  listRoutinesApiRoutinesGet,
  listRoutineScopesApiRoutinesRoutineIdScopesGet,
  routineProposalCountsApiRoutinesProposalCountsGet,
  routineSweepsApiRoutinesRoutineIdSweepsGet,
  routineTrendApiRoutinesTrendGet,
  type GardenProposalCountsView,
  type GardenSweepsView,
  type RoutineView,
  type TrendView,
} from 'fleet/hub-api';
import type { ScopeRoutine } from './scope.domain';
import { fromRoutineView as toScopeRoutine } from './scope.translate';
import type { GardenRecordRef } from './garden-record.domain';
import { type GardenProjectSelection, injectSelectedProject } from './project-selection';
import {
  lensedKey,
  hubRoutineProposalCountsKey,
  hubRoutineScopesKey,
  hubRoutineSweepsKey,
  hubRoutineTrendKey,
  hubRoutinesKey,
} from '../../core/query-keys';
import type { Routine } from './routine.domain';
import type { RoutineProposalCounts, RoutineSweeps, RoutineTrend } from './routine-read.domain';
import { fromRoutineView as toRoutine } from './routine.translate';
import { fromGardenProposalCountsView, fromGardenSweepsView, fromTrendView } from './routine-read.translate';
import { type RoutineWindow, windowSince } from './routine-window';

async function fetchRoutines(lens: string | null): Promise<RoutineView[]> {
  const { data, error } =
    lens === null
      ? await listRoutinesApiRoutinesGet({ query: { include_retired: true }, throwOnError: false })
      : await listProjectRoutinesApiProjectsProjectRoutinesGet({
          path: { project: lens },
          query: { include_retired: true },
          throwOnError: false,
        });
  if (error) throw error;
  return data ?? [];
}

function routinesQueryOptions(selection: () => GardenProjectSelection) {
  const project = injectSelectedProject(selection);
  return () => {
    const lens = project();
    return {
      queryKey: lensedKey(hubRoutinesKey, lens),
      queryFn: () => fetchRoutines(lens),
    };
  };
}

/**
 * The routine list as {@link Routine}s — every routine, newest first, including a retired one marked as such. Under a
 * project lens it is that project's routines (`GET /api/projects/{project}/routines`); on All it is the tenant's (`GET
 * /api/routines`): every consumer of this one query renders a routine's full history regardless of its lifecycle
 * state. `selection` names the project read, as {@link injectHubScopesQuery}'s does. A `garden-changed` frame re-reads it.
 */
export function injectHubRoutinesQuery(selection: () => GardenProjectSelection = () => 'lens') {
  const read = routinesQueryOptions(selection);
  return injectQuery(() => ({ ...read(), select: (wire: RoutineView[]): readonly Routine[] => wire.map(toRoutine) }));
}

/** The routine list as {@link ScopeRoutine}s — the same read and cache entry as {@link injectHubRoutinesQuery}. */
export function injectHubRoutinesAsScopeRoutinesQuery(selection: () => GardenProjectSelection = () => 'lens') {
  const read = routinesQueryOptions(selection);
  return injectQuery(() => ({ ...read(), select: (wire: RoutineView[]): readonly ScopeRoutine[] => wire.map(toScopeRoutine) }));
}

/**
 * Hub `GET /api/routines/trend` read — one routine's finding inflow against outflow over its reporting window, as a
 * {@link RoutineTrend}. The window slides: its start (and the age cut) is `window().days` before the moment of each
 * fetch, read off `FLEET_CLOCK` then, and its end is left to the hub's own now — so a re-read a live frame triggers
 * counts what landed since the page opened, and only the window's width rides the key. A routine's slug is unique only
 * inside its project, so the read names the routine's own project (`?project=`), which rides the key; disabled while
 * `routine()` is `null` — the panel's own "nothing selected" rest state.
 */
export function injectHubRoutineTrendQuery(routine: () => GardenRecordRef | null, window: () => RoutineWindow) {
  const clock = inject(FLEET_CLOCK);
  return injectQuery(() => {
    const ref = routine();
    const slug = ref?.slug ?? null;
    const project = ref?.project ?? null;
    const { days, periodDays } = window();
    return {
      queryKey: lensedKey(hubRoutineTrendKey(slug, days, periodDays), project),
      enabled: slug !== null,
      queryFn: async (): Promise<TrendView> => {
        const since = windowSince(clock(), days);
        const { data, error } = await routineTrendApiRoutinesTrendGet({
          query: {
            routine: slug!,
            since,
            introduced_boundary: since,
            period_days: periodDays,
            ...(project !== null ? { project } : {}),
          },
          throwOnError: false,
        });
        if (error) throw error;
        return data as TrendView;
      },
      select: (wire: TrendView): RoutineTrend => fromTrendView(wire),
    };
  });
}

/**
 * Hub `GET /api/routines/{routine_id}/sweeps` read — one routine's per-scope last-swept table (unwindowed) and its
 * measurement series over its sliding reporting window, as {@link RoutineSweeps} — the window read at each fetch, as
 * {@link injectHubRoutineTrendQuery}'s is. Disabled while `routineId()` is `null`.
 */
export function injectHubRoutineSweepsQuery(routineId: () => string | null, window: () => RoutineWindow) {
  const clock = inject(FLEET_CLOCK);
  return injectQuery(() => {
    const id = routineId();
    const { days } = window();
    return {
      queryKey: hubRoutineSweepsKey(id, days),
      enabled: id !== null,
      queryFn: async (): Promise<GardenSweepsView> => {
        const { data, error } = await routineSweepsApiRoutinesRoutineIdSweepsGet({
          path: { routine_id: id! },
          query: { since: windowSince(clock(), days) },
          throwOnError: false,
        });
        if (error) throw error;
        return data as GardenSweepsView;
      },
      select: (wire: GardenSweepsView): RoutineSweeps => fromGardenSweepsView(wire),
    };
  });
}

/**
 * Hub `GET /api/routines/proposal-counts` read — one routine's garden-proposal counts, per class, over its sliding
 * reporting window, as {@link RoutineProposalCounts} — the window read at each fetch and the read naming the routine's
 * own project, as {@link injectHubRoutineTrendQuery}'s are; disabled while `routine()` is `null`.
 */
export function injectHubRoutineProposalCountsQuery(routine: () => GardenRecordRef | null, window: () => RoutineWindow) {
  const clock = inject(FLEET_CLOCK);
  return injectQuery(() => {
    const ref = routine();
    const slug = ref?.slug ?? null;
    const project = ref?.project ?? null;
    const { days } = window();
    return {
      queryKey: lensedKey(hubRoutineProposalCountsKey(slug, days), project),
      enabled: slug !== null,
      queryFn: async (): Promise<GardenProposalCountsView> => {
        const since = windowSince(clock(), days);
        const { data, error } = await routineProposalCountsApiRoutinesProposalCountsGet({
          query: { routine: slug!, since, ...(project !== null ? { project } : {}) },
          throwOnError: false,
        });
        if (error) throw error;
        return data as GardenProposalCountsView;
      },
      select: (wire: GardenProposalCountsView): RoutineProposalCounts => fromGardenProposalCountsView(wire),
    };
  });
}

/**
 * Hub `GET /api/routines/{routine_id}/scopes` read — every scope slug linked to a
 * routine's own set, its own default always among them. Disabled while `routineId()`
 * is `null`, the same rest state {@link injectHubRoutineSweepsQuery} carries.
 */
export function injectHubRoutineScopesQuery(routineId: () => string | null) {
  return injectQuery(() => {
    const id = routineId();
    return {
      queryKey: hubRoutineScopesKey(id),
      enabled: id !== null,
      queryFn: async (): Promise<string[]> => {
        const { data, error } = await listRoutineScopesApiRoutinesRoutineIdScopesGet({
          path: { routine_id: id! },
          throwOnError: false,
        });
        if (error) throw error;
        return data ?? [];
      },
    };
  });
}
