import { injectQuery } from '@tanstack/angular-query-experimental';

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
 * Hub `GET /api/routines/trend` read — one routine's finding inflow against outflow
 * over `[since, until)`, as a {@link RoutineTrend}. Every argument is an accessor so the caller can recompute the
 * window without re-wiring the query (`injectHubFleetSpendDomainQuery`'s own shape); `until` is read at each fetch, not
 * into the key, so a re-read a live frame triggers reaches past what an earlier one saw. A routine's slug is unique only inside
 * its project, so the read names the routine's own project (`?project=`), which rides the key; disabled while
 * `routine()` is `null` — the panel's own "nothing selected" rest state.
 */
export function injectHubRoutineTrendQuery(
  routine: () => GardenRecordRef | null,
  since: () => string,
  until: () => string,
  introducedBoundary: () => string,
  periodDays: () => number,
) {
  return injectQuery(() => {
    const ref = routine();
    const slug = ref?.slug ?? null;
    const project = ref?.project ?? null;
    return {
      queryKey: lensedKey(hubRoutineTrendKey(slug, since(), introducedBoundary(), periodDays()), project),
      enabled: slug !== null,
      queryFn: async (): Promise<TrendView> => {
        const { data, error } = await routineTrendApiRoutinesTrendGet({
          query: {
            routine: slug!,
            since: since(),
            until: until(),
            introduced_boundary: introducedBoundary(),
            period_days: periodDays(),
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
 * Hub `GET /api/routines/{routine_id}/sweeps` read — one routine's per-scope
 * last-swept table (unwindowed) and its measurement series over `[since, until)`, as {@link RoutineSweeps}; `until` is
 * read at each fetch, as {@link injectHubRoutineTrendQuery}'s is.
 * Disabled while `routineId()` is `null`, the same rest state
 * {@link injectHubRoutineTrendQuery} carries.
 */
export function injectHubRoutineSweepsQuery(routineId: () => string | null, since: () => string, until: () => string) {
  return injectQuery(() => {
    const id = routineId();
    return {
      queryKey: hubRoutineSweepsKey(id, since()),
      enabled: id !== null,
      queryFn: async (): Promise<GardenSweepsView> => {
        const { data, error } = await routineSweepsApiRoutinesRoutineIdSweepsGet({
          path: { routine_id: id! },
          query: { since: since(), until: until() },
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
 * Hub `GET /api/routines/proposal-counts` read — one routine's
 * garden-proposal counts, per class, over `[since, until)`, as {@link RoutineProposalCounts}. Every window argument is
 * an accessor, read at each fetch, `injectHubRoutineTrendQuery`'s own shape, and like it the read names the routine's own project;
 * disabled while `routine()` is `null`, the same "nothing selected" rest state.
 */
export function injectHubRoutineProposalCountsQuery(
  routine: () => GardenRecordRef | null,
  since: () => string,
  until: () => string,
) {
  return injectQuery(() => {
    const ref = routine();
    const slug = ref?.slug ?? null;
    const project = ref?.project ?? null;
    return {
      queryKey: lensedKey(hubRoutineProposalCountsKey(slug, since()), project),
      enabled: slug !== null,
      queryFn: async (): Promise<GardenProposalCountsView> => {
        const { data, error } = await routineProposalCountsApiRoutinesProposalCountsGet({
          query: { routine: slug!, since: since(), until: until(), ...(project !== null ? { project } : {}) },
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
