import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { provideFlags } from 'fleet/shell';
import { SseService, type SseStatus } from 'fleet/sse';
import { OPERATOR_ME_RESPONSE, type RequestClientStub, settle, stubError, stubHubClient } from 'fleet/testing';
import { ViewportService } from 'fleet/viewport';
import { NEVER } from 'rxjs';

import { provideAuthInterceptor } from '../core/auth/auth.interceptor';
import { provideTenantInterceptor } from '../core/auth/tenant.interceptor';
import { hubFlagsRead } from '../core/flags.query';
import { hubHealthKey } from '../core/query-keys';
import { App } from './app';
import { IDLE_BOARD } from './app.fixture';
import { routes } from './app.routes';

/** A stand-in live stream the specs drive through its signals, so no reconnect waits on a real backoff. */
function fakeStream() {
  const status = signal<SseStatus>('idle');
  const authFailed = signal(false);
  const handle = {
    status,
    authFailed,
    reopens: signal(0),
    messages: NEVER,
    events: NEVER,
    close: () => undefined,
  };
  return { status, authFailed, handle };
}

/** The shell's two connection indicators — the desktop "Hub" cell and the mobile live dot — off one verdict. */
describe('hub App — the browser connection indicators', () => {
  let queryClient: QueryClient;
  let authStub: RequestClientStub;
  let stream: ReturnType<typeof fakeStream>;
  let health: 'up' | 'down' | 'held';

  beforeAll(async () => {
    await Promise.all([import('../board/board-page'), import('../board/glance/glance-board')]);
  }, 60_000);

  beforeEach(async () => {
    stream = fakeStream();
    health = 'up';
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    authStub = stubHubClient({
      ...IDLE_BOARD,
      'GET /api/health': () => {
        if (health === 'held') return new Promise<never>(() => undefined);
        if (health === 'down') return stubError(503, { detail: 'down' });
        return { status: 'ok', service: 'blizzard-hub', version: '0.0.0', overridden: [] };
      },
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/auth/providers': () => [],
    });
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(queryClient),
        provideFlags(hubFlagsRead),
        provideRouter(routes),
        provideAuthInterceptor(),
        provideTenantInterceptor(),
        { provide: SseService, useValue: { connect: () => stream.handle } },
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
    health = 'down';
    const { read } = await boot();
    stream.status.set('open');

    let shown = await read();
    expect(shown.cell).toContain('offline');
    expect(shown.lit).toBe(false);

    health = 'up';
    await queryClient.refetchQueries({ queryKey: hubHealthKey });
    shown = await read();
    expect(shown.cell).toContain('ok');
    expect(shown.lit).toBe(true);
  });

  it('stays offline while a health read that never succeeded refetches', async () => {
    health = 'down';
    const { fixture } = await boot();
    stream.status.set('open');
    health = 'held';

    void queryClient.refetchQueries({ queryKey: hubHealthKey });
    await new Promise((resolve) => setTimeout(resolve, 0));
    fixture.detectChanges();

    expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="conn"]')?.textContent).toContain('offline');
  });

  it('returns to ok and re-lights the dot once a dropped stream reopens', async () => {
    const { read } = await boot();
    stream.status.set('open');
    expect((await read()).lit).toBe(true);

    stream.status.set('reconnecting');
    let shown = await read();
    expect(shown.cell).toContain('reconnecting…');
    expect(shown.lit).toBe(false);

    stream.status.set('open');
    shown = await read();
    expect(shown.cell).toContain('ok');
    expect(shown.lit).toBe(true);
  });

  it('routes a refused stream to /login', async () => {
    const { fixture } = await boot();
    stream.status.set('closed');
    stream.authFailed.set(true);
    await settle(fixture);

    expect(TestBed.inject(Router).url).toBe('/login');
  });
});
