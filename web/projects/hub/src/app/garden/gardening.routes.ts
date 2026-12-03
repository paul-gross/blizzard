import type { Route, Routes } from '@angular/router';

import { RECORD_PROJECT_PARAM } from './core/garden-record.route';
import { namedRecordGuard } from './garden-lens.guard';

/**
 * The gardening tab — a top-level peer of board/graphs/events, not a
 * panel inside any of them. Six deep-linkable children, one per noun the garden
 * machinery itself has: scopes, routines, cadences, runs, findings, proposals — every one of
 * them unrelated to its neighbors, so every one of them gets its own tab and its
 * own list.
 *
 * All six have one shape: the tab's list *is* the route, and its detail pane is a
 * child route under it — a bare child that selects nothing, and a `:param` child
 * naming the selection, both mounting the same detail component
 * (`gardening.routes.spec.ts` pins the list staying mounted across the pair).
 * Filter state rides the query string (`route-state.ts`).
 *
 * The tabs mount on All and under a lens alike; a bare `/gardening` opens Proposals. A named record (a scope, routine
 * or cadence) has a slug unique only inside its project, so its detail has two routes: `{slug}`, under a lens, and
 * `{project}/{slug}`, on All (`blizzard-context:/domain/projects.md` §The lens). {@link namedRecordGuard} sends an
 * unqualified link on All where it can open.
 */
function namedRecord(path: string, list: Route['loadComponent'], detail: Route['loadComponent'], slugParam: string): Route {
  return {
    path,
    loadComponent: list,
    children: [
      { path: '', loadComponent: detail },
      { path: `:${slugParam}`, canActivate: [namedRecordGuard], loadComponent: detail },
      { path: `:${RECORD_PROJECT_PARAM}/:${slugParam}`, loadComponent: detail },
    ],
  };
}

export const GARDENING_ROUTES: Routes = [
  {
    path: '',
    loadComponent: () => import('./gardening-page').then((m) => m.GardeningPage),
    children: [
      { path: '', pathMatch: 'full', redirectTo: 'proposals' },
      // A scope has no id of its own — its slug *is* the id.
      namedRecord(
        'scopes',
        () => import('./scopes/gardening-scopes-page').then((m) => m.GardeningScopesPage),
        () => import('./scopes/gardening-scope-detail').then((m) => m.GardeningScopeDetail),
        'scopeSlug',
      ),
      // A routine is keyed by its immutable slug, unique only inside its project.
      namedRecord(
        'routines',
        () => import('./routines/gardening-routines-page').then((m) => m.GardeningRoutinesPage),
        () => import('./routines/gardening-routine-detail').then((m) => m.GardeningRoutineDetail),
        'routineSlug',
      ),
      // A cadence is keyed by its slug, unique only inside its project.
      namedRecord(
        'cadences',
        () => import('./cadences/gardening-cadences-page').then((m) => m.GardeningCadencesPage),
        () => import('./cadences/gardening-cadence-detail').then((m) => m.GardeningCadenceDetail),
        'cadenceSlug',
      ),
      {
        path: 'runs',
        loadComponent: () => import('./runs/gardening-runs-page').then((m) => m.GardeningRunsPage),
        children: [
          {
            path: '',
            loadComponent: () => import('./runs/gardening-run-detail').then((m) => m.GardeningRunDetail),
          },
          {
            path: ':chunkId',
            loadComponent: () => import('./runs/gardening-run-detail').then((m) => m.GardeningRunDetail),
          },
        ],
      },
      // The tab the nesting above earns its keep on: this list holds four filters,
      // which the flat pair silently reset on every row click.
      {
        path: 'findings',
        loadComponent: () => import('./findings/gardening-findings-page').then((m) => m.GardeningFindingsPage),
        children: [
          {
            path: '',
            loadComponent: () => import('./findings/gardening-finding-detail').then((m) => m.GardeningFindingDetail),
          },
          {
            path: ':findingId',
            loadComponent: () => import('./findings/gardening-finding-detail').then((m) => m.GardeningFindingDetail),
          },
        ],
      },
      // A proposal is keyed by its own id (`gprop_…`, rendered compactly as `GP-…`).
      // The one place this tab diverges from its four siblings on desktop: on a
      // docket with anything in it the list route sends the bare path to the first
      // row of the filtered set. Mobile leaves the bare path on the list so it can
      // serve as the drill-down's first screen.
      {
        path: 'proposals',
        loadComponent: () => import('./proposals/gardening-proposals-page').then((m) => m.GardeningProposalsPage),
        children: [
          {
            path: '',
            loadComponent: () =>
              import('./proposals/gardening-proposal-detail').then((m) => m.GardeningProposalDetail),
          },
          {
            path: ':proposalId',
            loadComponent: () =>
              import('./proposals/gardening-proposal-detail').then((m) => m.GardeningProposalDetail),
          },
        ],
      },
    ],
  },
];
