import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { provideFlags } from 'fleet/core';
import { runnerApi, runnerClient } from 'fleet/runner-api';
import { EVENT_SOURCE_FACTORY, type EventSourceFactory, type FleetEventSource } from 'fleet/sse';
import { settle, stubError, stubRunnerClient } from 'fleet/testing';
import { SessionRecovery } from '../core/identity/session-recovery';
import { vi } from 'vitest';

import { App } from './app';
import { routes } from './app.routes';
import { runnerFlagsRead } from '../core/flags.query';

/** A do-nothing EventSource so `RunnerLiveUpdates` can open
 * without a real stream — mirrors `app.spec.ts`'s own `FakeEventSource`. */
class FakeEventSource {
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  addEventListener(): void {
    /* no-op: no case here drives the stream */
  }
  close(): void {
    /* no-op */
  }
}

type RunnerRoutes = Parameters<typeof stubRunnerClient>[0];

/** The reads mounting `App` on `/board` fires (and the leases read these cases fire by hand), each refused with a 401. */
function refusedReads(detail: string): RunnerRoutes {
  const refuse = () => stubError(401, { detail });
  return {
    'GET /api/host/runners': refuse,
    'GET /api/host/environments': refuse,
    'GET /api/host/registration': refuse,
    'GET /api/host/workspaces': refuse,
    'GET /api/host/subscriptions': refuse,
    'GET /runners/{runner_id}/api/dashboard': refuse,
    'GET /runners/{runner_id}/api/leases': refuse,
  };
}

/** A host with no session: the session probe answers, the flags read is exempt (it is not what these cases count), and
 * every other read is a no-session 401. */
const NO_SESSION: RunnerRoutes = {
  ...refusedReads('no session'),
  'GET /api/auth/session': () => ({ auth_enabled: true, username: null, superuser: false }),
  'GET /api/flags': () => ({ flags: {}, overridden: [] }),
};

/** Registers a fresh `SessionRecovery`'s interceptor, spying its navigation so no
 * case actually leaves jsdom — see `core/identity/session-recovery.spec.ts`
 * for why each case owns (and ejects) its own registration. */
async function setUp(stubRoutes: RunnerRoutes) {
  const factory: EventSourceFactory = () => new FakeEventSource() as unknown as FleetEventSource;
  await TestBed.configureTestingModule({
    imports: [App],
    providers: [
      provideZonelessChangeDetection(),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
      provideFlags(runnerFlagsRead),
      provideRouter(routes),
      { provide: EVENT_SOURCE_FACTORY, useValue: factory },
    ],
  }).compileComponents();
  const recovery = TestBed.inject(SessionRecovery);
  const navigateSpy = vi
    .spyOn(recovery as unknown as { navigate(url: string): void }, 'navigate')
    .mockImplementation(() => undefined);
  const interceptorId = runnerClient.interceptors.response.use((response, request) => recovery.handle(response, request));
  const stub = stubRunnerClient(stubRoutes);
  return {
    recovery,
    navigateSpy,
    // `async`, not because this teardown itself awaits anything,
    // but so `await`-ing it (below, and in `afterEach`) always gives the event
    // loop a turn before `sessionStorage.clear()` runs — the turn a 401 this
    // test never explicitly awaited (a concurrent query's own interceptor
    // call, the shape `App` mounting fires several of) needs to land its
    // `setMark()` here, against this test's own state, rather than after,
    // against the *next* test's clean slate instead.
    restore: async () => {
      runnerClient.interceptors.response.eject(interceptorId);
      stub.restore();
    },
  };
}

describe('runner App session-recovery fork', () => {
  let restore: (() => Promise<void>) | undefined;

  afterEach(async () => {
    await restore?.();
    restore = undefined;
    sessionStorage.clear();
  });

  it('renders app-panel through an upstream 401 whose session resolves a username', async () => {
    const { restore: r } = await setUp({
      ...refusedReads('upstream'),
      'GET /api/auth/session': () => ({ auth_enabled: true, username: 'alice', superuser: false }),
    });
    restore = r;

    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/board');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('app-panel')).toBeTruthy();
    expect(el.querySelector('[data-testid="session-recovery"]')).toBeNull();
  });

  it('lays the unconfirmed notice over the panel, keeping the panel, while the hub cannot confirm the sign-in', async () => {
    const { recovery, restore: r } = await setUp({
      ...refusedReads('upstream'),
      'GET /api/auth/session': () => ({ auth_enabled: true, username: 'alice', superuser: false }),
    });
    restore = r;

    const fixture = TestBed.createComponent(App);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/board');
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="sign-in-unconfirmed"]')).toBeNull();

    await recovery.handle(
      new Response('{}', { status: 503, headers: { 'X-Blizzard-Sign-In': 'unconfirmed' } }),
      new Request('http://runner.test/api/host/environments'),
    );
    await settle(fixture);
    expect(el.querySelector('[data-testid="sign-in-unconfirmed"]')?.textContent).toContain('hub cannot be reached');
    expect(el.querySelector('app-panel')).toBeTruthy();
  });

  it('renders the recovery view instead of app-panel once the seam sets recovering', async () => {
    const { recovery, restore: r } = await setUp(NO_SESSION);
    restore = r;

    // First no-session 401: mark set, the (mocked) bounce is "attempted".
    await runnerApi.listLeasesRunnersRunnerIdApiLeasesGet({ path: { runner_id: 'rn_1' }, throwOnError: false });
    expect(recovery.recovering()).toBe(false);
    // A further no-session 401 while the mark still stands: sets `recovering`.
    await runnerApi.listLeasesRunnersRunnerIdApiLeasesGet({ path: { runner_id: 'rn_1' }, throwOnError: false });
    expect(recovery.recovering()).toBe(true);

    const fixture = TestBed.createComponent(App);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="session-recovery"]')).toBeTruthy();
    expect(el.querySelector('app-panel')).toBeNull();
  });

  it('re-attempts the bounce when the recovery view is retried', async () => {
    const { recovery, navigateSpy, restore: r } = await setUp(NO_SESSION);
    restore = r;

    await runnerApi.listLeasesRunnersRunnerIdApiLeasesGet({ path: { runner_id: 'rn_1' }, throwOnError: false });
    await runnerApi.listLeasesRunnersRunnerIdApiLeasesGet({ path: { runner_id: 'rn_1' }, throwOnError: false });
    expect(recovery.recovering()).toBe(true);
    expect(navigateSpy).toHaveBeenCalledTimes(1);

    const fixture = TestBed.createComponent(App);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    el.querySelector<HTMLButtonElement>('[data-testid="session-recovery-retry"]')?.click();
    await fixture.whenStable();

    expect(navigateSpy).toHaveBeenCalledTimes(2);
  });

  it('drains a recovery genuinely still in flight when teardown runs, before sessionStorage clears', async () => {
    // A session read under this test's own control — pending until this test
    // resolves it, so the recovery it drives is provably still in flight, not
    // just probably fast enough to have finished already.
    let resolveSession!: () => void;
    const pendingSession = new Promise<Response>((resolve) => {
      resolveSession = () =>
        resolve(
          new Response(JSON.stringify({ auth_enabled: true, username: null, superuser: false }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
    });

    const factory: EventSourceFactory = () => new FakeEventSource() as unknown as FleetEventSource;
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideFlags(runnerFlagsRead),
        provideRouter(routes),
        { provide: EVENT_SOURCE_FACTORY, useValue: factory },
      ],
    }).compileComponents();
    const recovery = TestBed.inject(SessionRecovery);
    vi.spyOn(recovery as unknown as { navigate(url: string): void }, 'navigate').mockImplementation(() => undefined);
    const interceptorId = runnerClient.interceptors.response.use((response, request) => recovery.handle(response, request));
    const previousConfig = runnerClient.getConfig();
    runnerClient.setConfig({
      baseUrl: 'http://localhost',
      fetch: (async (input: Request) => {
        const path = new URL(input.url).pathname;
        if (path === '/api/auth/session') return pendingSession;
        if (path === '/api/flags') return new Response(JSON.stringify({ flags: {}, overridden: [] }), { status: 200 });
        return new Response(JSON.stringify({ detail: 'not authenticated' }), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        });
      }) as typeof fetch,
    });
    restore = async () => {
      runnerClient.interceptors.response.eject(interceptorId);
      runnerClient.setConfig(previousConfig);
    };

    // Fire-and-forget — the shape a concurrent query's own interceptor call
    // takes, never awaited by the test body itself.
    void runnerApi.listLeasesRunnersRunnerIdApiLeasesGet({ path: { runner_id: 'rn_1' }, throwOnError: false });

    resolveSession();
    // Exercised directly (not just via `afterEach`), mirroring exactly what
    // teardown does. False if this is called without `await` (or `afterEach`
    // reverts to the same): a synchronous teardown gives the now-unblocked
    // recovery no turn to run before this assertion, the same gap that lets a
    // still-settling `setMark()` leak into a sibling spec's clean `sessionStorage`.
    await restore();
    restore = undefined;

    expect(sessionStorage.getItem('blizzard.runner.session-renewal-attempted')).not.toBeNull();
  });
});
