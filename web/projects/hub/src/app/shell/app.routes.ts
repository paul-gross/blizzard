import { inject } from '@angular/core';
import { PRIMARY_OUTLET, Router, type RedirectFunction, type Route, type Routes, type UrlSegment } from '@angular/router';
import { matchesMobileViewport } from 'fleet/shell';
import { enterInvitedTenant } from '../core/auth/invite-accepted';
import { LENSED_ROUTE_PATH, LENS_PICKER_PATH, lensSegmentOf, lensedUrl, unlensedUrl } from '../core/project-lens';
import { projectLensGuard } from './project-lens.guard';

/** Matches `graphs` and `graphs/:graphId` as a single route, with `graphId` as a positional param when present. */
function graphsMatcher(segments: UrlSegment[]): ReturnType<NonNullable<Route['matcher']>> {
  if (segments.length === 0 || segments.length > 2 || segments[0].path !== 'graphs') return null;
  return segments.length === 2 ? { consumed: segments, posParams: { graphId: segments[1] } } : { consumed: segments };
}

/** The Settings views' former paths under `/admin`, by their `/settings` page. */
const LEGACY_SETTINGS: Readonly<Record<string, string>> = { members: 'members', users: 'members', 'hub-settings': 'hub' };

/**
 * Redirects a legacy `/admin/**` URL: the former Settings paths to their `/settings` page, everything else to the same
 * path under `/setup`. The target is built from the URL's segments past the project lens's own, so a lens on a project
 * whose slug is `admin` or `setup` is kept as it is; the lens and the query string carry over.
 */
const fromLegacyAdmin: RedirectFunction = () => {
  const router = inject(Router);
  const url = router.serializeUrl(router.currentNavigation()?.extractedUrl ?? router.parseUrl(router.url));
  const unlensed = router.parseUrl(unlensedUrl(url));
  const [, page, ...rest] = (unlensed.root.children[PRIMARY_OUTLET]?.segments ?? []).map((segment) => segment.path);
  const settings = page === undefined ? undefined : LEGACY_SETTINGS[page];
  const target = settings !== undefined ? ['settings', settings] : ['setup', ...(page === undefined ? [] : [page]), ...rest];
  const tree = router.createUrlTree(['/', ...target], {
    queryParams: unlensed.queryParams,
    fragment: unlensed.fragment ?? undefined,
  });
  return router.parseUrl(lensedUrl(router.serializeUrl(tree), lensSegmentOf(url)));
};

/**
 * The board's views, mounted twice by {@link routes}: at the root, the lens on All, and under `p/:projectSlug`, the
 * lens on one project — so every view and every deep link is reachable with and without a lens. Every path here is
 * relative to its mount, so a redirect (`''` → `board`, a lens's own views) stays under the lens it was hit in.
 *
 * The view table. `''` redirects to `/board` (today's default
 * surface). `/graphs` and `/graphs/:graphId` both render `GraphsPage` — the list
 * stays mounted and the optional `graphId` param drives the detail, so selecting a
 * version is a deep-linkable, refresh-safe master/detail rather than a full
 * route swap that would drop the list.
 *
 * `board` is **one URL, two shells**: design review moved the mobile/desktop fork
 * out of `BoardPage` (a per-page `@if` on `ViewportService.mode`) and into the
 * route table, so a page component stays single-shell and the fork exists exactly
 * once. Two entries share the `board` path — the mobile glance shell first, guarded
 * by `matchesMobileViewport` (`fleet`'s `CanMatchFn`), then the unguarded desktop
 * `BoardPage` as the fallback the router falls through to when the guard declines
 * to match. The path itself never forks: `/board` is the one deep link either mode
 * serves (universal deep links are load-bearing), and `provideViewportRenavigation`
 * (wired in `app.config.ts`) re-navigates in place whenever the effective mode
 * flips, so the guard re-evaluates and the shell swaps without a URL change.
 */
export const VIEW_ROUTES: Routes = [
  { path: '', redirectTo: 'board', pathMatch: 'full' },
  {
    path: 'board',
    canMatch: [matchesMobileViewport],
    loadComponent: () => import('../board/glance/glance-board').then((m) => m.GlanceBoard),
  },
  { path: 'board', loadComponent: () => import('../board/board-page').then((m) => m.BoardPage) },
  // The mobile drill-down: a chunk's detail, and one level deeper, a single
  // artifact. Deliberately **unguarded** — desktop reads a chunk in the board's
  // own dock and never links here, but a shared URL opened on a laptop still
  // resolves to a usable page rather than a no-route-matched dead end.
  {
    path: 'board/chunk/:chunkId/artifact/:artifactKey',
    loadComponent: () => import('../board/chunk/artifact-page').then((m) => m.ArtifactPage),
  },
  // The shared chunk page, with the hub's daemon provided on its own child route.
  {
    path: 'board/chunk/:chunkId',
    loadChildren: () => import('../board/chunk/chunk-page.routes').then((m) => m.CHUNK_PAGE_ROUTES),
  },
  // The Delivery tab is **one URL, two shells**, like `board`: the phone's card list first, guarded by
  // `matchesMobileViewport`, then the desktop list and drawer: every flow's line, open changes, bounces, and recent
  // landings, full width.
  {
    path: 'delivery',
    canMatch: [matchesMobileViewport],
    loadComponent: () => import('../delivery/delivery-glance').then((m) => m.DeliveryGlance),
  },
  { path: 'delivery', loadComponent: () => import('../delivery/delivery-page').then((m) => m.DeliveryPage) },
  // The phone's drill-down from a Delivery card. Unguarded, as the chunk page is, so a shared link still resolves.
  {
    path: 'delivery/chunk/:chunkId',
    loadComponent: () => import('../delivery/delivery-chunk-page').then((m) => m.DeliveryChunkPage),
  },
  // The phone's project lens picker, opened from the titlebar's lens name; `?from=` names the view it returns to.
  { path: LENS_PICKER_PATH, loadComponent: () => import('./lens-picker/lens-picker').then((m) => m.LensPicker) },
  // One route for `/graphs` and `/graphs/:graphId`, so selecting a version keeps the page — and the list's focus — mounted.
  { matcher: graphsMatcher, loadComponent: () => import('../graphs/graphs-page').then((m) => m.GraphsPage) },
  { path: 'events', loadComponent: () => import('../events/events-page').then((m) => m.EventsPage) },
  // A shared event detail link remains available in either viewport.
  { path: 'events/:eventId', loadComponent: () => import('../events/event-detail-page').then((m) => m.EventDetailPage) },
  // The Fleet tab is **one URL, two shells**, like `board`: the phone's `RunnersPage` first, guarded by
  // `matchesMobileViewport`, then the desktop `FleetPage` the router falls through to. Each carries the `:id`
  // child that selects within it — a host or runner id the desktop list keeps mounted across, and which a phone
  // opening a shared `/fleet/<id>` link still resolves to `RunnersPage` rather than the desktop shell.
  {
    path: 'fleet',
    canMatch: [matchesMobileViewport],
    loadComponent: () => import('../runners/runners-page').then((m) => m.RunnersPage),
    children: [{ path: ':id', children: [] }],
  },
  {
    path: 'fleet',
    loadComponent: () => import('../runners/fleet-page').then((m) => m.FleetPage),
    children: [{ path: ':id', children: [] }],
  },
  // The gardening tab — its subtree is its folder's own route file.
  { path: 'gardening', loadChildren: () => import('../garden/gardening.routes').then((m) => m.GARDENING_ROUTES) },
  // The Settings group — account, hub settings, members — under one root.
  { path: 'settings', loadChildren: () => import('../settings/settings.routes').then((m) => m.SETTINGS_ROUTES) },
  // The Setup group — projects and the configured nouns — under `/setup`.
  { path: 'setup', loadChildren: () => import('../setup/setup.routes').then((m) => m.SETUP_ROUTES) },
  // `/admin/**`, the Setup group's former root, lands on `/setup/**` — or `/settings` for its former Settings pages.
  { path: 'admin', children: [{ path: '**', redirectTo: fromLegacyAdmin }] },
];

/**
 * The hub app's top-level route table: the views at the root (All), the views again under the project lens's segment,
 * whose guard settles the segment on the project's current slug, and the public pages, which carry no lens.
 */
export const routes: Routes = [
  { path: LENSED_ROUTE_PATH, canActivate: [projectLensGuard], children: VIEW_ROUTES },
  // The login surface — public, reached directly or via the 401
  // interceptor. Rendered outside the app shell (`App`'s own `authState` branch),
  // so it carries no header/nav chrome of its own.
  { path: 'login', loadComponent: () => import('../login/login-page').then((m) => m.LoginPage) },
  // An invitation's landing — public like `/login`, and rendered outside the shell
  // whatever the session. The hub lands an accepted invitation on `invite/accepted`,
  // which enters the invited tenant and replaces itself with the board's root; it
  // is listed first, so it is never read as a token.
  { path: 'invite/accepted', canActivate: [enterInvitedTenant], children: [] },
  { path: 'invite/:token', loadComponent: () => import('../login/invite-page').then((m) => m.InvitePage) },
  ...VIEW_ROUTES,
];
