import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { provideRouter, Router } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { FLEET_CLOCK } from 'fleet/core';
import { hubClient } from 'fleet/hub-api';
import { EVENT_SOURCE_FACTORY, type EventSourceFactory, type FleetEventSource } from 'fleet/sse';
import { ViewportService } from 'fleet/viewport';
import { provideAuthInterceptor } from '../core/auth/auth.interceptor';
import { LAST_TENANT_KEY, PAGE_RELOAD, TAB_TENANT_KEY, TenantContext } from '../core/auth/tenant-context';
import { provideTenantInterceptor } from '../core/auth/tenant.interceptor';
import { OPERATOR_ME_RESPONSE, flagsResponse, meResponse, meTenant, providerSummary, type RequestClientStub, settle, stubError, stubHubClient } from 'fleet/testing';
import { vi } from 'vitest';

import { App } from './app';
import { IDLE_BOARD } from './app.fixture';
import { routes } from './app.routes';
import { BoardPage } from '../board/board-page';
import { startOfLocalDayIso, startOfPreviousLocalDayIso } from '../core/local-day';
import { APP_SCOPE, provideFlags } from 'fleet/shell';
import { ProjectLens, lensScope } from '../core/project-lens';
import { hubFlagsRead } from '../core/flags.query';
import { HubLiveUpdates } from '../core/live/hub-live-updates';
import { hubMeKey } from '../core/query-keys';

/** A do-nothing EventSource so the live-update spine can open without a real stream. */
class FakeEventSource {
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  addEventListener(): void {
    /* no-op: the test never drives the stream */
  }
  close(): void {
    /* no-op */
  }
}

/** Stubs `/api/me` and `/api/auth/providers` — the two reads the app root's session
 * gate (`authState`) depends on — plus the flags and every read the board makes at
 * rest ({@link IDLE_BOARD}).
 * `me` defaults to the full-permission operator identity (`auth.mode = "none"`'s
 * shape); a spec that cares about auth overrides one or both. */
function stubAuth(
  me: typeof OPERATOR_ME_RESPONSE | null = OPERATOR_ME_RESPONSE,
  providers: readonly ReturnType<typeof providerSummary>[] = [],
  flags = flagsResponse(),
): RequestClientStub {
  return stubHubClient({
    ...IDLE_BOARD,
    'GET /api/me': () => (me === null ? stubError(401, { detail: 'not authenticated' }) : me),
    'GET /api/auth/providers': () => [...providers],
    'GET /api/flags': () => flags,
  });
}

/** Same shape as {@link stubAuth}, but also captures each `/api/spend` request's
 * full URL (query string included) — this spec needs the raw `since`/`until` params to prove the
 * yesterday window reaches the request. Conforms to
 * {@link RequestClientStub} (`requests`/`forRoute` unused, kept trivial) so it can
 * stand in for `authStub` in this file's shared `afterEach`. */
function stubAuthCapturingSpendUrls(): RequestClientStub & { spendUrls: string[] } {
  const spendUrls: string[] = [];
  const previousFetch = globalThis.fetch;
  const fakeFetch = async (input: Request): Promise<Response> => {
    const url = new URL(input.url);
    let body: unknown = {};
    if (url.pathname === '/api/me') body = OPERATOR_ME_RESPONSE;
    else if (url.pathname === '/api/chunks') body = { chunks: [], next_cursor: null };
    else if (url.pathname === '/api/questions' || url.pathname === '/api/graphs') body = [];
    else if (url.pathname === '/api/spend') {
      spendUrls.push(input.url);
      body = { cost_usd: 0, cost_partial: false, input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_create_tokens: 0 };
    }
    return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
  };
  hubClient.setConfig({ baseUrl: 'http://localhost', fetch: fakeFetch as typeof fetch });
  return {
    spendUrls,
    requests: [],
    forRoute: () => [],
    restore: () => hubClient.setConfig({ baseUrl: '', fetch: previousFetch }),
  };
}

const OIDC = [providerSummary({ name: 'oidc-co', display_name: 'Stub SSO', type: 'oidc' })];

/** A signed-in person holding no membership; specs add theirs through `tenants`. */
const MEMBERLESS = meResponse({
  user_id: 'usr_1',
  username: 'newcomer',
  display_name: 'Newcomer',
  role: null,
  permissions: [],
  tenants: [],
  hub_admin: false, public_url: null,
  assignable_roles: [],
});
const ACME_ADMIN = meTenant({
  tenant_id: 'ten_a',
  name: 'Acme',
  role: 'admin',
  permissions: ['fleet:view', 'user:manage'],
});
const BETA_GUEST = meTenant({ tenant_id: 'ten_b', name: 'Beta', role: 'guest', permissions: ['fleet:view'] });

@Component({ template: '<div data-testid="public-page">Public page</div>' })
class DelayedPublicPage {}

describe('hub App', () => {
  let queryClient: QueryClient;
  let authStub: RequestClientStub;

  // The first spec to navigate pays the one-time cost of loading each lazy route's module graph; on a loaded CI
  // runner that cost lands inside the spec's own 5s timer. Loading the routes the specs reach here, under the hook's
  // timeout, keeps the specs measuring behavior rather than cold module loads.
  beforeAll(async () => {
    await Promise.all([import('../board/board-page'), import('../board/glance/glance-board'), import('../graphs/graphs-page')]);
  }, 60_000);

  beforeEach(async () => {
    const factory: EventSourceFactory = () => new FakeEventSource() as unknown as FleetEventSource;
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    authStub = stubAuth();
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(queryClient),
        provideFlags(hubFlagsRead),
        provideRouter(routes),
        provideAuthInterceptor(),
        provideTenantInterceptor(),
        { provide: EVENT_SOURCE_FACTORY, useValue: factory },
      ],
    }).compileComponents();
  });

  afterEach(() => authStub.restore());

  it('renders the header bar and the sidebar, and redirects the empty path to /board', async () => {
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('fleet-board-header [data-testid="board-header"]')).toBeTruthy();
    expect(el.querySelector('app-side-nav[shell-sidebar] [data-testid="side-nav"]')).toBeTruthy();

    expect(router.url).toBe('/board');
    expect(el.querySelector('[data-testid="board-shell"]')).toBeTruthy();
  });

  it('resolves the /graphs route to the graph explorer', async () => {
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/');
    await settle(fixture);

    await router.navigateByUrl('/graphs');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="graph-explorer"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="board-shell"]')).toBeNull();
  });

  it('marks the active route on the sidebar entries', async () => {
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;

    const boardTab = () => el.querySelector('[data-testid="nav-board"]');
    const graphsTab = () => el.querySelector('[data-testid="nav-graphs"]');

    expect(boardTab()?.classList.contains('active')).toBe(true);
    expect(boardTab()?.getAttribute('aria-current')).toBe('page');
    expect(graphsTab()?.classList.contains('active')).toBe(false);
    expect(graphsTab()?.hasAttribute('aria-current')).toBe(false);

    await router.navigateByUrl('/graphs');
    await settle(fixture);

    expect(boardTab()?.classList.contains('active')).toBe(false);
    expect(graphsTab()?.classList.contains('active')).toBe(true);
  });

  it('starts HubLiveUpdates once from the app root and does not restart it on navigation', async () => {
    // Spy before the component is created: App's constructor calls `start()`
    // immediately, so the spy must be attached to the singleton beforehand.
    const live = TestBed.inject(HubLiveUpdates);
    const startSpy = vi.spyOn(live, 'start');

    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/');
    await settle(fixture);

    expect(startSpy).toHaveBeenCalledTimes(1);

    await router.navigateByUrl('/graphs');
    await settle(fixture);
    await router.navigateByUrl('/board');
    await settle(fixture);

    expect(startSpy).toHaveBeenCalledTimes(1);
  });

  it('keeps the same QueryClient instance across navigation (query cache survives tab switches)', async () => {
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/');
    await settle(fixture);

    // Resolve through the routed component's own injector, not TestBed's — a
    // regression where a routed component re-provides QueryClient would still
    // leave TestBed.inject(QueryClient) resolving the root singleton.
    const boardBefore = fixture.debugElement.query(By.directive(BoardPage));
    expect(boardBefore.injector.get(QueryClient)).toBe(queryClient);

    await router.navigateByUrl('/graphs');
    await settle(fixture);
    await router.navigateByUrl('/board');
    await settle(fixture);

    const boardAfter = fixture.debugElement.query(By.directive(BoardPage));
    expect(boardAfter.injector.get(QueryClient)).toBe(queryClient);
  });

  describe('the yesterday spend window (issue #183)', () => {
    it('opens spendYesterday as [yesterday-midnight, today-midnight), both from the local-day boundary helper', async () => {
      authStub.restore();
      const capture = stubAuthCapturingSpendUrls();
      authStub = capture;

      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/');
      await settle(fixture);

      const todayMidnight = startOfLocalDayIso(Date.now());
      const yesterdayMidnight = startOfPreviousLocalDayIso(Date.now());
      const withUntil = capture.spendUrls.filter((u) => u.includes('until='));
      const withoutUntil = capture.spendUrls.filter((u) => !u.includes('until='));

      // spendToday: since alone, the original open-ended tail.
      expect(withoutUntil.some((u) => u.includes(`since=${encodeURIComponent(todayMidnight)}`))).toBe(true);
      // spendYesterday: both bounds, excluding today's own spend by construction.
      expect(
        withUntil.some(
          (u) =>
            u.includes(`since=${encodeURIComponent(yesterdayMidnight)}`) &&
            u.includes(`until=${encodeURIComponent(todayMidnight)}`),
        ),
      ).toBe(true);
    });
  });

  describe('the spend windows across local midnight', () => {
    afterEach(() => vi.useRealTimers());

    it('re-opens spendToday and spendYesterday on the next day once the minute tick crosses midnight', async () => {
      let nowMs = new Date(2026, 6, 16, 23, 59, 30).getTime();
      TestBed.overrideProvider(FLEET_CLOCK, { useValue: () => nowMs });
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
      authStub.restore();
      const capture = stubAuthCapturingSpendUrls();
      authStub = capture;

      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/');
      await settle(fixture);

      const sinceOf = (day: Date): string => `since=${encodeURIComponent(day.toISOString())}`;
      expect(capture.spendUrls.some((u) => u.includes(sinceOf(new Date(2026, 6, 16))))).toBe(true);

      nowMs = new Date(2026, 6, 17, 0, 0, 30).getTime();
      vi.advanceTimersByTime(60_000);
      await settle(fixture);

      const withUntil = capture.spendUrls.filter((u) => u.includes('until='));
      const withoutUntil = capture.spendUrls.filter((u) => !u.includes('until='));
      expect(withoutUntil.some((u) => u.includes(sinceOf(new Date(2026, 6, 17))))).toBe(true);
      expect(
        withUntil.some(
          (u) =>
            u.includes(sinceOf(new Date(2026, 6, 16))) &&
            u.includes(`until=${encodeURIComponent(new Date(2026, 6, 17).toISOString())}`),
        ),
      ).toBe(true);
    });

    it('does not re-request the spend windows when the one-second tick stays within the day', async () => {
      const nowMs = new Date(2026, 6, 16, 12, 0, 0).getTime();
      let elapsedMs = 0;
      TestBed.overrideProvider(FLEET_CLOCK, { useValue: () => nowMs + elapsedMs });
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
      authStub.restore();
      const capture = stubAuthCapturingSpendUrls();
      authStub = capture;

      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/');
      await settle(fixture);
      const before = capture.spendUrls.length;

      elapsedMs = 30_000;
      vi.advanceTimersByTime(30_000);
      await settle(fixture);

      expect(capture.spendUrls.length).toBe(before);
    });
  });

  describe('the overridden-flags marker', () => {
    const marker = (el: HTMLElement) => el.querySelector('[data-testid="conn"] [data-testid="flags-overridden"]');

    it('shows in the Hub cell, naming the flags, when the hub’s answer overrides any', async () => {
      authStub.restore();
      authStub = stubAuth(OPERATOR_ME_RESPONSE, [], { flags: { alpha: true }, overridden: ['alpha'] });
      TestBed.inject(ViewportService).setOverride('desktop');
      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(marker(el)).not.toBeNull();
      expect(marker(el)?.getAttribute('title')).toContain('alpha');
      expect(authStub.forRoute('/api/flags')).toHaveLength(1);
    });

    it('is absent when the hub’s answer overrides none', async () => {
      TestBed.inject(ViewportService).setOverride('desktop');
      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/');
      await settle(fixture);

      expect(marker(fixture.nativeElement as HTMLElement)).toBeNull();
    });
  });

  describe('the mobile shell fork (ViewportService)', () => {
    afterEach(() => localStorage.removeItem('blizzard.viewport.override'));

    it('desktop mode renders the header bar and the sidebar, and no mobile chrome', async () => {
      TestBed.inject(ViewportService).setOverride('desktop');
      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelector('[data-testid="board-header"]')).not.toBeNull();
      expect(el.querySelector('[data-testid="side-nav"]')).not.toBeNull();
      expect(el.querySelector('[data-testid="mobile-titlebar"]')).toBeNull();
      expect(el.querySelector('[data-testid="mobile-tab-bar"]')).toBeNull();
    });

    it('mobile mode renders the mobile titlebar and the persistent tab bar instead', async () => {
      TestBed.inject(ViewportService).setOverride('mobile');
      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelector('[data-testid="mobile-titlebar"]')).not.toBeNull();
      expect(el.querySelector('[data-testid="mobile-tab-bar"]')).not.toBeNull();
      expect(el.querySelector('[data-testid="board-header"]')).toBeNull();
      expect(el.querySelector('[data-testid="side-nav"]')).toBeNull();

      // The titlebar is @defer-loaded, and a @defer block does not carry its root's
      // slot attribute through projection — it must still land in the shell's header
      // slot (first in the column), not fall through to the default content slot.
      const shell = el.querySelector('fleet-app-shell .main');
      expect(shell?.firstElementChild?.tagName.toLowerCase()).toBe('app-mobile-titlebar');
    });
  });

  describe('the project lens selectors', () => {
    afterEach(() => localStorage.removeItem('blizzard.viewport.override'));

    it('feeds the sidebar project switcher from one projects read and switches the lens on a choice', async () => {
      TestBed.inject(ViewportService).setOverride('desktop');
      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/p/blizzard/board');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;
      el.querySelector<HTMLElement>('[data-testid="project-switcher"]')!.click();
      await settle(fixture);
      // The switcher's panel is a CDK overlay on `document.body`.
      const chip = (slug: string) => document.body.querySelector<HTMLElement>(`[data-testid="project-lens-${slug}"]`);

      expect(chip('all')?.getAttribute('aria-selected')).toBe('false');
      expect(chip('blizzard')?.getAttribute('aria-selected')).toBe('true');
      expect(authStub.forRoute('/api/projects', 'GET')).toHaveLength(1);

      chip('zeta')!.click();
      await settle(fixture);
      expect(router.url).toBe('/p/zeta/board');
    });

    it('reflects the lens on a lensed Settings page, and clears it there to the same tab', async () => {
      TestBed.inject(ViewportService).setOverride('desktop');
      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/p/blizzard/settings/members');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;
      el.querySelector<HTMLElement>('[data-testid="project-switcher"]')!.click();
      await settle(fixture);
      const chip = (slug: string) => document.body.querySelector<HTMLElement>(`[data-testid="project-lens-${slug}"]`);

      expect(chip('blizzard')?.getAttribute('aria-selected')).toBe('true');
      expect(chip('all')?.getAttribute('aria-selected')).toBe('false');

      chip('all')!.click();
      await settle(fixture);
      expect(router.url).toBe('/settings/members');
    });

    it('names the lensed project in the mobile titlebar from the same read, and opens the lens picker from it', async () => {
      // The app's own lens-keeping link scope, as `app.config.ts` provides it.
      TestBed.overrideProvider(APP_SCOPE, { useFactory: () => lensScope(TestBed.inject(ProjectLens)) });
      TestBed.inject(ViewportService).setOverride('mobile');
      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/p/blizzard/board');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      const lens = el.querySelector<HTMLAnchorElement>('[data-testid="mobile-titlebar-lens"]');
      expect(lens?.querySelector('.name')?.textContent?.trim()).toBe('Blizzard');
      expect(authStub.forRoute('/api/projects', 'GET')).toHaveLength(1);

      lens!.click();
      await settle(fixture);
      expect(router.url).toBe('/p/blizzard/lens?from=%2Fboard');
    });
  });

  describe('session-aware UI (issue #93)', () => {
    it.each([
      ['/login', OPERATOR_ME_RESPONSE, 'ready'],
      ['/invite/token', { ...MEMBERLESS, tenants: [ACME_ADMIN, BETA_GUEST] }, 'choose'],
      ['/login', MEMBERLESS, 'no-access'],
    ] as const)('withholds chrome on %s while its lazy page loads with %s identity', async (url, identity, state) => {
      sessionStorage.removeItem(TAB_TENANT_KEY);
      localStorage.removeItem(LAST_TENANT_KEY);
      queryClient.setQueryData(hubMeKey, identity);
      let release!: (component: typeof DelayedPublicPage) => void;
      let loadingStarted!: () => void;
      const started = new Promise<void>((resolve) => (loadingStarted = resolve));
      const delayed = new Promise<typeof DelayedPublicPage>((resolve) => (release = resolve));
      const router = TestBed.inject(Router);
      router.resetConfig([{
        path: url === '/login' ? 'login' : 'invite/:token',
        loadComponent: () => {
          loadingStarted();
          return delayed;
        },
      }]);
      const fixture = TestBed.createComponent(App);
      const navigation = router.navigateByUrl(url);
      await started;
      fixture.detectChanges();
      const el = fixture.nativeElement as HTMLElement;
      expect((fixture.componentInstance as unknown as { authState: () => string }).authState()).toBe(state);
      expect(el.querySelector('[data-testid="auth-loading"]')).toBeTruthy();
      expect(el.querySelector('fleet-app-shell, app-tenant-picker, app-no-access, [data-testid="public-page"]')).toBeNull();

      release(DelayedPublicPage);
      await navigation;
      await settle(fixture);
      expect(el.querySelector('[data-testid="public-page"]')).toBeTruthy();
      expect(el.querySelector('fleet-app-shell, app-tenant-picker, app-no-access')).toBeNull();
    });

    it('routes an unauthenticated session to /login, with no board chrome', async () => {
      authStub.restore();
      authStub = stubAuth(null, [{ name: 'oidc-co', display_name: 'Stub SSO', type: 'oidc' }]);

      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(router.url).toBe('/login');
      expect(el.querySelector('[data-testid="login-page"]')).toBeTruthy();
      expect(el.querySelector('[data-testid="board-header"]')).toBeNull();
      expect(el.querySelector('[data-testid="side-nav"]')).toBeNull();
    });

    it('renders only the no-access screen for an identity holding no membership', async () => {
      authStub.restore();
      authStub = stubAuth(MEMBERLESS, OIDC);

      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelector('[data-testid="no-access"]')?.textContent).toContain(
        'Reach out to your administrator for access.',
      );
      expect(el.querySelector('[data-testid="no-access-username"]')?.textContent).toContain('newcomer');
      expect(el.querySelector('[data-testid="board-header"]')).toBeNull();
      expect(el.querySelector('[data-testid="app-nav"]')).toBeNull();
      expect(el.querySelector('[data-testid="tenant-picker"]')).toBeNull();
    });

    it('renders the no-access screen for a hub administrator holding no membership', async () => {
      authStub.restore();
      authStub = stubAuth({ ...MEMBERLESS, hub_admin: true, public_url: null, permissions: ['tenant:admin'] }, OIDC);

      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelector('[data-testid="no-access"]')).toBeTruthy();
      expect(el.querySelector('[data-testid="board-header"]')).toBeNull();
    });

    it('logs out from the no-access screen and lands back on /login', async () => {
      authStub.restore();
      let loggedOut = false;
      // Once logged out, `authState` briefly still shows whatever route was last
      // active while the redirect to /login lands — the idle board's empty shapes
      // keep that transient render from crashing.
      authStub = stubHubClient({
        ...IDLE_BOARD,
        'GET /api/me': () => (loggedOut ? stubError(401, { detail: 'not authenticated' }) : MEMBERLESS),
        'GET /api/auth/providers': () => [],
        'POST /api/auth/logout': () => {
          loggedOut = true;
        },
      });

      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      el.querySelector<HTMLElement>('[data-testid="no-access-logout"]')?.click();
      await settle(fixture);

      expect(router.url).toBe('/login');
    });
  });

  describe('the tenant, settled above the shell', () => {
    afterEach(() => {
      sessionStorage.clear();
      localStorage.clear();
    });

    it('enters the only membership with no choice, names it on every call and in the sidebar switcher, never in a URL', async () => {
      authStub.restore();
      authStub = stubAuth({ ...MEMBERLESS, tenants: [ACME_ADMIN] }, OIDC);

      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/');
      await settle(fixture);
      await router.navigateByUrl('/graphs');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelector('[data-testid="tenant-picker"]')).toBeNull();
      expect(el.querySelector('[data-testid="tenant-switcher-current"]')?.textContent).toContain('Acme');
      expect(sessionStorage.getItem(TAB_TENANT_KEY)).toBe('ten_a');
      expect(localStorage.getItem(LAST_TENANT_KEY)).toBe('ten_a');
      const afterSettle = authStub.requests.filter((r) => r.path === '/api/graphs');
      expect(afterSettle.length).toBeGreaterThan(0);
      expect(afterSettle.every((r) => r.headers['x-blizzard-tenant'] === 'ten_a')).toBe(true);
      expect(router.url).not.toContain('ten_a');
    });

    it('offers the picker, outside the shell, for several memberships with no remembered choice', async () => {
      authStub.restore();
      authStub = stubAuth({ ...MEMBERLESS, tenants: [ACME_ADMIN, BETA_GUEST] }, OIDC);

      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelectorAll('[data-testid="tenant-picker-option"]')).toHaveLength(2);
      expect(el.querySelector('[data-testid="board-header"]')).toBeNull();
      expect(el.querySelector('[data-testid="app-nav"]')).toBeNull();
    });

    it("renders the shell in the chosen tenant, with that membership's permissions, and remembers it", async () => {
      authStub.restore();
      authStub = stubAuth({ ...MEMBERLESS, tenants: [ACME_ADMIN, BETA_GUEST] }, OIDC);

      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      el.querySelectorAll<HTMLElement>('[data-testid="tenant-picker-option"]')[1]?.click();
      await settle(fixture);

      expect(el.querySelector('[data-testid="tenant-picker"]')).toBeNull();
      expect(el.querySelector('[data-testid="tenant-switcher"]')?.getAttribute('aria-label')).toBe('Tenant: Beta');
      // A guest in Beta, though an admin in Acme: no Setup entry.
      expect(el.querySelector('[data-testid="nav-setup"]')).toBeNull();
      expect(sessionStorage.getItem(TAB_TENANT_KEY)).toBe('ten_b');
      expect(localStorage.getItem(LAST_TENANT_KEY)).toBe('ten_b');
      const counts = authStub.requests.filter((r) => r.path === '/api/chunk-counts');
      expect(counts.at(-1)?.headers['x-blizzard-tenant']).toBe('ten_b');
    });

    it("opens straight into the browser's last choice while it is still a membership", async () => {
      localStorage.setItem(LAST_TENANT_KEY, 'ten_a');
      authStub.restore();
      authStub = stubAuth({ ...MEMBERLESS, tenants: [ACME_ADMIN, BETA_GUEST] }, OIDC);

      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelector('[data-testid="tenant-picker"]')).toBeNull();
      expect(el.querySelector('[data-testid="tenant-switcher"]')?.getAttribute('aria-label')).toBe('Tenant: Acme');
      expect(el.querySelector('[data-testid="nav-setup"]')).toBeTruthy();
      expect(authStub.requests.every((r) => r.headers['x-blizzard-tenant'] === 'ten_a')).toBe(true);
    });

    /** The hub-level routes — the only ones the board may call before it has entered a tenant. */
    const HUB_LEVEL = new Set(['/api/me', '/api/auth/providers', '/api/health', '/api/flags']);
    const tenantScoped = () => authStub.requests.filter((r) => !HUB_LEVEL.has(r.path));
    const authCalls = () => authStub.requests.filter((r) => /^\/api\/auth\/(?!providers)/.test(r.path)).length;

    it('sends nothing tenant-scoped while the picker shows, and forgets a remembered tenant that is gone', async () => {
      sessionStorage.setItem(TAB_TENANT_KEY, 'ten_gone');
      localStorage.setItem(LAST_TENANT_KEY, 'ten_gone');
      authStub.restore();
      authStub = stubAuth({ ...MEMBERLESS, tenants: [ACME_ADMIN, BETA_GUEST] }, OIDC);

      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/');
      await settle(fixture);

      expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="tenant-picker"]')).toBeTruthy();
      expect(tenantScoped()).toEqual([]);
      expect(TestBed.inject(TenantContext).current()).toBeNull();
      expect(sessionStorage.getItem(TAB_TENANT_KEY)).toBeNull();
      expect(localStorage.getItem(LAST_TENANT_KEY)).toBeNull();
    });

    it('sends nothing tenant-scoped while the no-access screen shows', async () => {
      localStorage.setItem(LAST_TENANT_KEY, 'ten_gone');
      authStub.restore();
      authStub = stubAuth(MEMBERLESS, OIDC);

      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/events');
      await settle(fixture);

      expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="no-access"]')).toBeTruthy();
      expect(tenantScoped()).toEqual([]);
      expect(localStorage.getItem(LAST_TENANT_KEY)).toBeNull();
    });

    it('sends nothing tenant-scoped on the way to sign-in', async () => {
      authStub.restore();
      authStub = stubAuth(null, OIDC);

      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/');
      await settle(fixture);

      expect(TestBed.inject(Router).url).toBe('/login');
      expect(tenantScoped()).toEqual([]);
    });

    it("names the entered tenant on the header's own reads from the very first", async () => {
      authStub.restore();
      authStub = stubAuth({ ...MEMBERLESS, tenants: [ACME_ADMIN] }, OIDC);

      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/');
      await settle(fixture);

      const headerReads = authStub.requests.filter((r) => r.path === '/api/chunk-counts' || r.path === '/api/spend');
      expect(headerReads.length).toBeGreaterThanOrEqual(3);
      expect(headerReads.every((r) => r.headers['x-blizzard-tenant'] === 'ten_a')).toBe(true);
    });

    /** Opens the board in Acme with Beta also a membership, reloads counted, and opens the sidebar's tenant switcher. */
    async function openTenantSwitcher() {
      TestBed.overrideProvider(PAGE_RELOAD, { useValue: vi.fn() });
      localStorage.setItem(LAST_TENANT_KEY, 'ten_a');
      authStub.restore();
      authStub = stubAuth({ ...MEMBERLESS, tenants: [ACME_ADMIN, BETA_GUEST] }, OIDC);
      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/board');
      await settle(fixture);
      (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="tenant-switcher"]')!.click();
      await settle(fixture);
      return { fixture, reload: vi.mocked(TestBed.inject(PAGE_RELOAD)), before: authCalls() };
    }
    it("switches tenant from the sidebar: tab tenant and last choice set, one reload, no auth call", async () => {
      const { fixture, reload, before } = await openTenantSwitcher();
      document.body.querySelector<HTMLElement>('[data-testid="tenant-option-ten_b"]')!.click();
      await settle(fixture);
      expect(sessionStorage.getItem(TAB_TENANT_KEY)).toBe('ten_b');
      expect(localStorage.getItem(LAST_TENANT_KEY)).toBe('ten_b');
      expect(reload).toHaveBeenCalledTimes(1);
      expect(authCalls()).toBe(before);
    });
    it('does not reload when the sidebar picks the tenant the board is already in', async () => {
      const { fixture, reload } = await openTenantSwitcher();
      document.body.querySelector<HTMLElement>('[data-testid="tenant-option-ten_a"]')!.click();
      await settle(fixture);
      expect(reload).not.toHaveBeenCalled();
    });
    it('offers the picker when the last choice is no longer a membership', async () => {
      localStorage.setItem(LAST_TENANT_KEY, 'ten_gone');
      authStub.restore();
      authStub = stubAuth({ ...MEMBERLESS, tenants: [ACME_ADMIN, BETA_GUEST] }, OIDC);

      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelector('[data-testid="tenant-picker"]')).toBeTruthy();
      expect(el.querySelector('[data-testid="board-header"]')).toBeNull();
    });
  });

  describe('the Setup entry and the Settings subs (navAccess)', () => {
    /** Opens `/settings/account` as `me` with `providers` configured, and reads which nav entries render. */
    async function navFor(me: typeof OPERATOR_ME_RESPONSE, providers: typeof OIDC | []) {
      authStub.restore();
      authStub = stubAuth(me, providers);
      const fixture = TestBed.createComponent(App);
      await TestBed.inject(Router).navigateByUrl('/settings/account');
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;
      return {
        el,
        fixture,
        setup: el.querySelector('[data-testid="nav-setup"]') !== null,
        subs: [...el.querySelectorAll('[data-testid^="nav-settings-"]')].map((sub) => sub.getAttribute('data-testid')),
      };
    }
    const holding = (permissions: typeof OPERATOR_ME_RESPONSE.permissions) => ({
      ...OPERATOR_ME_RESPONSE,
      permissions,
      tenants: OPERATOR_ME_RESPONSE.tenants.map((t) => ({ ...t, permissions })),
    });

    it('shows Setup and Hub settings, not Members, to a settings administrator without user management', async () => {
      const nav = await navFor(holding(['fleet:view', 'settings:admin']), []);
      expect(nav.setup).toBe(true);
      expect(nav.subs).toEqual(['nav-settings-account', 'nav-settings-hub-settings']);
    });

    it('hides Setup, and leaves Settings to the account, without either permission', async () => {
      const nav = await navFor(holding(['fleet:view']), OIDC);
      expect(nav.setup).toBe(false);
      expect(nav.subs).toEqual(['nav-settings-account']);
    });

    it('shows Setup and Members, not Hub settings, with user:manage under a configured login', async () => {
      const nav = await navFor(holding(['fleet:view', 'user:manage']), OIDC);
      expect(nav.setup).toBe(true);
      expect(nav.subs).toEqual(['nav-settings-account', 'nav-settings-members']);
    });

    it('hides Setup and Members under auth.mode=none even though the operator holds user:manage', async () => {
      const nav = await navFor(holding(['fleet:view', 'user:manage']), []);
      const { el, fixture } = nav;
      expect(nav.setup).toBe(false);
      expect(nav.subs).toEqual(['nav-settings-account']);

      // Log out lives inside the header's profile menu — closed by
      // default, so it opens the trigger before the entry is reachable. The
      // menu is a CDK overlay, so it renders on `document.body`
      // rather than inside the fixture.
      el.querySelector<HTMLElement>('[data-testid="app-nav-menu"]')?.click();
      await settle(fixture);
      expect(document.body.querySelector('[data-testid="nav-logout"]')).toBeTruthy();
    });
  });
});
