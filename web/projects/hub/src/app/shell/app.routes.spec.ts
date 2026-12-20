import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter, withRouterConfig } from '@angular/router';
import {
  QueryClient,
  provideTanStackQuery,
} from '@tanstack/angular-query-experimental';
import { EVENT_SOURCE_FACTORY, type EventSourceFactory, type FleetEventSource } from 'fleet/sse';
import { ViewportService, provideViewportRenavigation } from 'fleet/viewport';
import {
  OPERATOR_ME_RESPONSE,
  chunkCountsView,
  meResponse,
  meTenant,
  configChangesPage,
  fleetSpendView,
  projectView,
  type RequestClientStub,
  settle,
  stubError,
  stubHubClient,
} from 'fleet/testing';

import {
  LAST_TENANT_KEY,
  PAGE_RELOAD,
  TAB_TENANT_KEY,
} from '../core/auth/tenant-context';
import { App } from './app';
import { routes } from './app.routes';
import { provideFlags } from 'fleet/shell';
import { hubFlagsRead } from '../core/flags.query';

/** The reads every shell view makes at rest, each answering its empty shape — the board, rail and explorer iterate
 * theirs, and `BoardHeader` calls `.toFixed` on the spend's `cost_usd`. A block adds identity and whatever its view
 * reads with content. */
const IDLE_SHELL: Parameters<typeof stubHubClient>[0] = {
  'GET /api/health': () => ({
    status: 'ok',
    service: 'blizzard-hub',
    version: '0.0.0',
    overridden: [],
  }),
  'GET /api/flags': () => ({ flags: {}, overridden: [] }),
  'GET /api/chunk-counts': () =>
    chunkCountsView({
      not_ready: 0,
      ready: 0,
      running: 0,
      delivering: 0,
      needs_human: 0,
      done: 0,
      terminal: 0,
      total: 0,
    }),
  'GET /api/projects': () => ({ projects: [] }),
  'GET /api/chunks': () => ({ chunks: [], next_cursor: null, board_done_policy: null }),
  'GET /api/queue': () => ({ entries: [], next_cursor: null }),
  'GET /api/backlog': () => ({ entries: [], next_cursor: null }),
  'GET /api/questions': () => [],
  'GET /api/decisions': () => ({ decisions: [] }),
  'GET /api/activity': () => ({ activity: [] }),
  'GET /api/graphs': () => [],
  'GET /api/spend': () =>
    fleetSpendView({
      cost_usd: 0,
      input_tokens: 0,
      output_tokens: 0,
      cache_read_tokens: 0,
      cache_create_tokens: 0,
    }),
  'GET /api/runners': () => ({ runners: [] }),
  'GET /api/hosts': () => ({ hosts: [] }),
  'GET /api/members': () => [],
  'GET /api/work-sources': () => ({ sources: [] }),
  'GET /api/secrets': () => [],
  'GET /api/repositories': () => ({ repositories: [] }),
  'GET /api/forges': () => ({ forges: [] }),
  'GET /api/config/changes': () => configChangesPage(),
  'GET /api/projects/{project}/source-links': () => ({ source_links: [] }),
  'GET /api/projects/{project}/repository-links': () => ({
    repository_links: [],
  }),
};

/** A do-nothing EventSource so the live-update spine can open without a real stream
 * (`App`'s constructor calls `HubLiveUpdates.start()` unconditionally). */
class FakeEventSource {
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  addEventListener(): void {
    /* no-op: no test here drives the stream */
  }
  close(): void {
    /* no-op */
  }
}

/**
 * The route table's same-URL, two-shell fork (`app.routes.ts`): `/board` mounts
 * the mobile glance shell or the desktop `BoardPage` depending on
 * `ViewportService.mode`, decided by `matchesMobileViewport` — never the page
 * component itself. Exercised through the real router (`App`'s `<router-outlet>`),
 * not by rendering either page component directly, so a regression that breaks the
 * guard wiring itself (not just one page's own template) is caught here.
 */
describe('the board route (route-table mobile/desktop fork)', () => {
  let authStub: RequestClientStub;

  beforeEach(async () => {
    // ViewportService's override persists to localStorage — cleared so a prior
    // test's override never bleeds into the next one.
    localStorage.clear();
    // The app root's session gate needs `/api/me` to resolve before it
    // renders `<router-outlet>` at all — stub the full-permission operator identity
    // (`auth.mode = "none"`'s shape).
    authStub = stubHubClient({
      ...IDLE_SHELL,
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/auth/providers': () => [],
    });
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [
        provideZonelessChangeDetection(),
        // `staleTime: Infinity` works around a pending-task leak in
        // `@tanstack/angular-query-experimental` (still present in 5.104.5,
        // `create-base-query.mjs`): an observer's subscriber is wrapped in
        // `notifyManager.batchCalls`, which delivers on a `setTimeout(0)`, so a
        // `fetching` notification queued just before a shell is destroyed runs
        // after the effect's cleanup and `pendingTasks.add()`s a task nothing
        // will release — every later `whenStable()` then hangs. A shell swap
        // queues one whenever the incoming shell's observer refetches a key the
        // outgoing shell still watches, so the flip test below timed out
        // whenever CI's scheduling put that timer after the swap. With nothing
        // ever stale, a remount reads the cache instead of refetching.
        provideTanStackQuery(
          new QueryClient({
            defaultOptions: { queries: { retry: false, staleTime: Infinity } },
          }),
        ),
        provideFlags(hubFlagsRead),
        provideRouter(
          routes,
          withRouterConfig({ onSameUrlNavigation: 'reload' }),
        ),
        provideViewportRenavigation(),
        {
          provide: EVENT_SOURCE_FACTORY,
          useValue: (() =>
            new FakeEventSource() as unknown as FleetEventSource) as EventSourceFactory,
        },
      ],
    }).compileComponents();
  });

  afterEach(() => authStub.restore());

  it('renders the mobile glance shell at /board when forced to mobile', async () => {
    TestBed.inject(ViewportService).setOverride('mobile');
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);

    await router.navigateByUrl('/board');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="glance-board"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="board-shell"]')).toBeNull();
  });

  it('renders the desktop BoardPage at /board when forced to desktop', async () => {
    TestBed.inject(ViewportService).setOverride('desktop');
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);

    await router.navigateByUrl('/board');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="board-shell"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="glance-board"]')).toBeNull();
  });

  it('re-navigates and swaps shells live when the mode flips, with no URL change', async () => {
    const viewport = TestBed.inject(ViewportService);
    viewport.setOverride('desktop');
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);

    await router.navigateByUrl('/board');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="board-shell"]')).toBeTruthy();

    viewport.setOverride('mobile');
    await settle(fixture);

    expect(router.url).toBe('/board');
    expect(el.querySelector('[data-testid="board-shell"]')).toBeNull();
    expect(el.querySelector('[data-testid="glance-board"]')).toBeTruthy();

    viewport.setOverride('desktop');
    await settle(fixture);

    expect(router.url).toBe('/board');
    expect(el.querySelector('[data-testid="glance-board"]')).toBeNull();
    expect(el.querySelector('[data-testid="board-shell"]')).toBeTruthy();
  });
});

/**
 * The route table's `/fleet` entry: **one URL, two shells**, like `/board` — the phone's `RunnersPage` at mobile width,
 * the desktop `FleetPage` otherwise, each also serving `/fleet/<id>`. Exercised through the real router, so a
 * regression in the guard or the child wiring itself is caught here.
 */
describe('the fleet route (mobile RunnersPage, desktop FleetPage)', () => {
  let authStub: RequestClientStub;

  beforeEach(async () => {
    localStorage.clear();
    authStub = stubHubClient({
      ...IDLE_SHELL,
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/auth/providers': () => [],
    });
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(
          new QueryClient({ defaultOptions: { queries: { retry: false } } }),
        ),
        provideFlags(hubFlagsRead),
        provideRouter(
          routes,
          withRouterConfig({ onSameUrlNavigation: 'reload' }),
        ),
        provideViewportRenavigation(),
        {
          provide: EVENT_SOURCE_FACTORY,
          useValue: (() =>
            new FakeEventSource() as unknown as FleetEventSource) as EventSourceFactory,
        },
      ],
    }).compileComponents();
  });

  afterEach(() => authStub.restore());

  it('renders the mobile Fleet screen at /fleet when forced to mobile', async () => {
    TestBed.inject(ViewportService).setOverride('mobile');
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);

    await router.navigateByUrl('/fleet');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="runner-panel"]')).toBeTruthy();
    expect(router.url).toBe('/fleet');
  });

  it('renders the mobile Fleet detail at /fleet/<id> when forced to mobile', async () => {
    TestBed.inject(ViewportService).setOverride('mobile');
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);

    await router.navigateByUrl('/fleet/hs_x');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;

    expect(
      el.querySelector('[data-testid="mobile-fleet-detail"]'),
    ).toBeTruthy();
    expect(el.querySelector('[data-testid="fleet-split"]')).toBeNull();
  });

  for (const url of ['/fleet', '/fleet/hs_x']) {
    it(`mounts the desktop FleetPage at ${url}, without redirecting`, async () => {
      TestBed.inject(ViewportService).setOverride('desktop');
      const fixture = TestBed.createComponent(App);
      const router = TestBed.inject(Router);

      await router.navigateByUrl(url);
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(router.url).toBe(url);
      expect(el.querySelector('[data-testid="fleet-split"]')).toBeTruthy();
      expect(el.querySelector('[data-testid="runner-panel"]')).toBeNull();
      expect(
        el.querySelector('[data-testid="mobile-fleet-detail"]'),
      ).toBeNull();
    });
  }
});

/**
 * The public pages — sign-in with its refusals, and an invitation's landing — render outside the shell whatever the
 * session, and an unauthenticated read never redirects away from them. The hub lands an accepted invitation on
 * `/invite/accepted?tenant=…`, which enters the invited tenant.
 */
describe('the public pages (sign-in refusals and invitations)', () => {
  const GITHUB = [{ name: 'github', display_name: 'GitHub', type: 'github' }];
  const TWO_TENANTS = meResponse({
    ...OPERATOR_ME_RESPONSE,
    role: null,
    tenants: [
      meTenant({ tenant_id: 'ten_acme', name: 'Acme', role: 'admin', permissions: ['fleet:view'] }),
      meTenant({ tenant_id: 'ten_globex', name: 'Globex', role: 'guest', permissions: ['fleet:view'] }),
    ],
  });
  let authStub: RequestClientStub;
  let me: typeof OPERATOR_ME_RESPONSE | null;

  beforeEach(async () => {
    localStorage.clear();
    sessionStorage.clear();
    me = null;
    authStub = stubHubClient({
      ...IDLE_SHELL,
      'GET /api/me': () =>
        me ?? stubError(401, { detail: 'authentication required' }),
      'GET /api/auth/providers': () => GITHUB,
    });
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(
          new QueryClient({ defaultOptions: { queries: { retry: false } } }),
        ),
        provideFlags(hubFlagsRead),
        provideRouter(
          routes,
          withRouterConfig({ onSameUrlNavigation: 'reload' }),
        ),
        provideViewportRenavigation(),
        {
          provide: EVENT_SOURCE_FACTORY,
          useValue: (() =>
            new FakeEventSource() as unknown as FleetEventSource) as EventSourceFactory,
        },
      ],
    }).compileComponents();
    TestBed.inject(ViewportService).setOverride('desktop');
  });

  afterEach(() => authStub.restore());

  async function open(url: string) {
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);
    await router.navigateByUrl(url);
    await settle(fixture);
    return { el: fixture.nativeElement as HTMLElement, router };
  }

  it('lands a signed-out person on an invitation, whose sign-in carries the token', async () => {
    const { el, router } = await open('/invite/tok_1');

    expect(router.url).toBe('/invite/tok_1');
    expect(el.querySelector('[data-testid="invite-page"]')).toBeTruthy();
    expect(
      el
        .querySelector('[data-testid="login-provider-github"]')
        ?.getAttribute('href'),
    ).toBe('/api/auth/github/authorize?return_to=%2F&invite=tok_1');
  });

  it('shows a signed-in person the invitation outside the shell, so their account goes through the same check', async () => {
    me = TWO_TENANTS;
    sessionStorage.setItem(TAB_TENANT_KEY, 'ten_acme');
    const { el, router } = await open('/invite/tok_1');

    expect(router.url).toBe('/invite/tok_1');
    expect(el.querySelector('[data-testid="invite-page"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="board-header"]')).toBeNull();
  });

  it('shows a refused sign-in its reason and keeps the refusal in the URL', async () => {
    const { el, router } = await open(
      '/login?refusal=invitation_email_mismatch',
    );

    expect(router.url).toBe('/login?refusal=invitation_email_mismatch');
    expect(
      el.querySelector('[data-testid="login-refusal"]')?.textContent,
    ).toContain('This invitation is for a different email address.');
  });

  it('lands an accepted invitation in the invited tenant, among several, and leaves the landing URL', async () => {
    me = TWO_TENANTS;
    sessionStorage.setItem(TAB_TENANT_KEY, 'ten_acme');
    localStorage.setItem(LAST_TENANT_KEY, 'ten_acme');
    const { el, router } = await open('/invite/accepted?tenant=ten_globex');

    expect(router.url.startsWith('/invite')).toBe(false);
    expect(sessionStorage.getItem(TAB_TENANT_KEY)).toBe('ten_globex');
    expect(localStorage.getItem(LAST_TENANT_KEY)).toBe('ten_globex');
    expect(
      el.querySelector('[data-testid="tenant-switcher"]')?.getAttribute('aria-label'),
    ).toBe('Tenant: Globex');
  });

  it('settles a landing naming a tenant the person is not in like any stale choice', async () => {
    me = TWO_TENANTS;
    const { el, router } = await open('/invite/accepted?tenant=ten_elsewhere');

    expect(router.url.startsWith('/invite')).toBe(false);
    expect(el.querySelector('[data-testid="tenant-picker"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="board-header"]')).toBeNull();
  });
});

/**
 * The Settings and Setup groups' canonical roots, and the legacy `/admin/**` URLs, which land on their
 * new pages — the former Settings pages under `/settings`, the rest under `/setup` — keeping the rest of the path and
 * the query, so older links still work.
 */
describe('the settings and setup routes, and their legacy redirects', () => {
  let authStub: RequestClientStub;

  beforeEach(async () => {
    localStorage.clear();
    authStub = stubHubClient({
      ...IDLE_SHELL,
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/auth/providers': () => [],
    });
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(
          new QueryClient({ defaultOptions: { queries: { retry: false } } }),
        ),
        provideFlags(hubFlagsRead),
        provideRouter(
          routes,
          withRouterConfig({ onSameUrlNavigation: 'reload' }),
        ),
        provideViewportRenavigation(),
        {
          provide: EVENT_SOURCE_FACTORY,
          useValue: (() =>
            new FakeEventSource() as unknown as FleetEventSource) as EventSourceFactory,
        },
      ],
    }).compileComponents();
    TestBed.inject(ViewportService).setOverride('desktop');
  });

  afterEach(() => authStub.restore());

  async function open(url: string) {
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);
    await router.navigateByUrl(url);
    await settle(fixture);
    return { router, el: fixture.nativeElement as HTMLElement };
  }

  for (const [url, landed] of [
    ['/settings', '/settings/account'],
    ['/admin/members', '/settings/members'],
    ['/admin/users', '/settings/members'],
    ['/admin/hub-settings', '/settings/hub'],
    ['/admin/projects', '/setup/projects'],
    ['/admin/work-sources/github?q=x', '/setup/work-sources/github?q=x'],
  ] as const) {
    it(`lands ${url} on ${landed}`, async () => {
      const { router } = await open(url);

      expect(router.url).toBe(landed);
    });
  }

  it('opens the members page on GET /api/members', async () => {
    await open('/settings/members');

    expect(authStub.forRoute('/api/members', 'GET').length).toBeGreaterThan(0);
  });
});

/**
 * The project lens in the route table: every view is mounted at the root (All) and again under `p/:projectSlug`, so
 * each one — and each of its redirects — is reachable under both, and a lensed URL renders its view only once the shell
 * has entered its tenant and the guard has settled the project.
 */
describe('the views under the project lens', () => {
  const BLIZZARD = projectView({ created_at: '2026-10-01T00:00:00Z' });
  let authStub: RequestClientStub;
  let reloads: number;

  beforeEach(async () => {
    localStorage.clear();
    sessionStorage.clear();
    reloads = 0;
    authStub = stubHubClient({
      ...IDLE_SHELL,
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/auth/providers': () => [],
      'GET /api/projects': () => ({
        projects: [BLIZZARD, { ...BLIZZARD, project_id: 'proj_a', slug: 'admin' }, { ...BLIZZARD, project_id: 'proj_s', slug: 'setup' }],
      }),
      'GET /api/projects/{project}': () =>
        stubError(404, {
          type: 'urn:blizzard:problem:project-not-found',
          detail: 'no such project',
        }),
      'GET /api/routines': () => [],
      'GET /api/runs': () => [],
      'GET /api/scopes': () => [],
    });
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(
          new QueryClient({ defaultOptions: { queries: { retry: false } } }),
        ),
        provideFlags(hubFlagsRead),
        provideRouter(
          routes,
          withRouterConfig({ onSameUrlNavigation: 'reload' }),
        ),
        provideViewportRenavigation(),
        {
          provide: EVENT_SOURCE_FACTORY,
          useValue: (() =>
            new FakeEventSource() as unknown as FleetEventSource) as EventSourceFactory,
        },
        { provide: PAGE_RELOAD, useValue: () => reloads++ },
      ],
    }).compileComponents();
  });

  afterEach(() => authStub.restore());

  async function open(url: string, mode: 'desktop' | 'mobile' = 'desktop') {
    TestBed.inject(ViewportService).setOverride(mode);
    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);
    await router.navigateByUrl(url);
    await settle(fixture);
    return { router, el: fixture.nativeElement as HTMLElement };
  }

  for (const [url, landed] of [
    ['/p/blizzard', '/p/blizzard/board'],
    ['/p/blizzard/board', '/p/blizzard/board'],
    ['/p/blizzard/graphs', '/p/blizzard/graphs'],
    ['/p/blizzard/gardening', '/p/blizzard/gardening/proposals'],
    ['/p/blizzard/admin/users', '/p/blizzard/settings/members'],
    ['/p/blizzard/admin/projects/blizzard', '/p/blizzard/setup/projects/blizzard'],
    ['/p/admin/admin/projects', '/p/admin/setup/projects/proj_a'],
    ['/p/admin/admin', '/p/admin/setup/projects/proj_a'],
    ['/p/setup/admin/users', '/p/setup/settings/members'],
    ['/p/blizzard/settings', '/p/blizzard/settings/account'],
    ['/p/blizzard/fleet', '/p/blizzard/fleet'],
  ] as const) {
    it(`lands ${url} on ${landed}, under the lens`, async () => {
      const { router } = await open(url);

      expect(router.url).toBe(landed);
    });
  }

  it('renders the desktop board under the lens, and the mobile glance there on a phone', async () => {
    const desktop = await open('/p/blizzard/board');
    expect(
      desktop.el.querySelector('[data-testid="board-shell"]'),
    ).toBeTruthy();
    expect(
      desktop.el.querySelector('[data-testid="project-switcher"]')?.getAttribute('aria-label'),
    ).toBe(`Project: ${BLIZZARD.name}`);
    expect(desktop.el.querySelector('app-side-nav-brand img')?.getAttribute('alt'), 'the product, beside a project of the old name').toBe(
      'Winter Fleet hub',
    );
  });

  it('renders the mobile glance under the lens on a phone', async () => {
    const { el, router } = await open('/p/blizzard/board', 'mobile');

    expect(router.url).toBe('/p/blizzard/board');
    expect(el.querySelector('[data-testid="glance-board"]')).toBeTruthy();
  });

  it('opens an unknown project on All with a notice, in the same tenant and without a reload', async () => {
    const { el, router } = await open('/p/gone/graphs');

    expect(router.url).toBe('/graphs');
    expect(
      el.querySelector('[data-testid="lens-notice"]')?.textContent,
    ).toContain('No project “gone” in this tenant.');
    expect(reloads).toBe(0);
    expect(sessionStorage.getItem(TAB_TENANT_KEY)).toBe('ten_operator');
    expect(el.querySelector('[data-testid="board-header"]')).toBeTruthy();
  });
});
