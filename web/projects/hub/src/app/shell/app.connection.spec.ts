import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { provideFlags } from 'fleet/shell';
import { backoffDelay, EVENT_SOURCE_FACTORY, type EventSourceFactory, type FleetEventSource } from 'fleet/sse';
import { chunkCountsView, fleetSpendView, OPERATOR_ME_RESPONSE, type RequestClientStub, settle, stubError, stubHubClient } from 'fleet/testing';
import { ViewportService } from 'fleet/viewport';
import { vi } from 'vitest';

import { provideAuthInterceptor } from '../core/auth/auth.interceptor';
import { provideTenantInterceptor } from '../core/auth/tenant.interceptor';
import { hubFlagsRead } from '../core/flags.query';
import { hubHealthKey } from '../core/query-keys';
import { App } from './app';
import { routes } from './app.routes';

/** An EventSource the specs drive by calling its handlers. */
class FakeEventSource {
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  onautherror: (() => void) | null = null;
  /** Reads as closed, so `onerror` is a hard drop the transport reconnects from. */
  readonly readyState = 2;
  addEventListener(): void {
    /* no-op: no spec sends a frame */
  }
  close(): void {
    /* no-op */
  }
}

/** The reads the shell and its board make at rest, each answering its empty shape. */
const IDLE_BOARD: Parameters<typeof stubHubClient>[0] = {
  'GET /api/flags': () => ({ flags: {}, overridden: [] }),
  'GET /api/projects': () => ({ projects: [] }),
  'GET /api/chunk-counts': () =>
    chunkCountsView({ not_ready: 0, ready: 0, running: 0, delivering: 0, needs_human: 0, done: 0, terminal: 0, total: 0 }),
  'GET /api/chunks': () => ({ chunks: [], next_cursor: null, board_done_policy: null }),
  'GET /api/queue': () => ({ entries: [], next_cursor: null }),
  'GET /api/backlog': () => ({ entries: [], next_cursor: null }),
  'GET /api/questions': () => [],
  'GET /api/decisions': () => ({ decisions: [] }),
  'GET /api/activity': () => ({ activity: [] }),
  'GET /api/graphs': () => [],
  'GET /api/runners': () => ({ runners: [] }),
  'GET /api/hosts': () => ({ hosts: [] }),
  'GET /api/spend': () =>
    fleetSpendView({ cost_usd: 0, input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_create_tokens: 0 }),
};

/** The shell's two connection indicators — the desktop "Hub" cell and the mobile live dot — off one verdict. */
describe('hub App — the browser connection indicators', () => {
  let queryClient: QueryClient;
  let authStub: RequestClientStub;
  let sources: FakeEventSource[];
  let healthDown: boolean;

  beforeAll(async () => {
    await Promise.all([import('../board/board-page'), import('../board/glance/glance-board')]);
  }, 60_000);

  beforeEach(async () => {
    sources = [];
    healthDown = false;
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    authStub = stubHubClient({
      ...IDLE_BOARD,
      'GET /api/health': () =>
        healthDown ? stubError(503, { detail: 'down' }) : { status: 'ok', service: 'blizzard-hub', version: '0.0.0', overridden: [] },
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/auth/providers': () => [],
    });
    const factory: EventSourceFactory = () => {
      const source = new FakeEventSource();
      sources.push(source);
      return source as unknown as FleetEventSource;
    };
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

  afterEach(() => {
    authStub.restore();
    localStorage.removeItem('blizzard.viewport.override');
  });

  async function boot() {
    TestBed.inject(ViewportService).setOverride('desktop');
    const fixture = TestBed.createComponent(App);
    await TestBed.inject(Router).navigateByUrl('/');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;
    /** The desktop "Hub" cell's text, then the mobile live dot's lit state, each read in its own shell. */
    const read = async () => {
      TestBed.inject(ViewportService).setOverride('desktop');
      await settle(fixture);
      const cell = el.querySelector('[data-testid="conn"]')?.textContent;
      TestBed.inject(ViewportService).setOverride('mobile');
      await settle(fixture);
      const lit = el
        .querySelector('[data-testid="mobile-titlebar-livedot"] .beacon')
        ?.classList.contains('active');
      return { cell, lit };
    };
    return { fixture, read };
  }

  it('shows offline and a dim dot over an open stream while the health read fails, and recovers', async () => {
    healthDown = true;
    const { read } = await boot();
    sources.at(-1)!.onopen!();

    let shown = await read();
    expect(shown.cell).toContain('offline');
    expect(shown.lit).toBe(false);

    healthDown = false;
    await queryClient.refetchQueries({ queryKey: hubHealthKey });
    shown = await read();
    expect(shown.cell).toContain('ok');
    expect(shown.lit).toBe(true);
  });

  it('returns to ok and re-lights the dot once a dropped stream reopens', async () => {
    const { fixture, read } = await boot();
    sources.at(-1)!.onopen!();
    expect((await read()).lit).toBe(true);

    sources.at(-1)!.onerror!();
    const shown = await read();
    expect(shown.cell).toContain('reconnecting…');
    expect(shown.lit).toBe(false);

    // The transport's own first backoff, on the real clock: the zoneless scheduler shares the timer globals.
    await vi.waitFor(() => expect(sources).toHaveLength(2), { timeout: backoffDelay(1) * 3 });
    sources.at(-1)!.onopen!();
    // Change detection alone, not `settle`: the reopen re-GETs every live read, and the status needs none of them.
    const el = fixture.nativeElement as HTMLElement;
    fixture.detectChanges();
    expect(el.querySelector('[data-testid="mobile-titlebar-livedot"] .beacon')?.classList.contains('active')).toBe(true);
    TestBed.inject(ViewportService).setOverride('desktop');
    fixture.detectChanges();
    expect(el.querySelector('[data-testid="conn"]')?.textContent).toContain('ok');
  });

  it('routes a refused stream to /login', async () => {
    const { fixture } = await boot();
    sources.at(-1)!.onautherror!();
    await settle(fixture);

    expect(TestBed.inject(Router).url).toBe('/login');
  });
});
