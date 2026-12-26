import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { vi } from 'vitest';
import {
  OPERATOR_ME_RESPONSE,
  type RequestClientStub,
  chunkSummary,
  hostRegistryView,
  runnerRegistryView,
  settle,
  stubError,
  stubHubClient,
  meResponse,
} from 'fleet/testing';

import { RunnersPage } from './runners-page';

/** An admin's `/api/me` — `runner:add` and `runner:retire` too, so a host verb would render anywhere it is offered. */
const ADMIN_ME = meResponse({
  ...OPERATOR_ME_RESPONSE,
  permissions: [...OPERATOR_ME_RESPONSE.permissions, 'runner:add' as const, 'runner:retire' as const],
});
/** A `contributor`'s `/api/me` — every day-to-day operating permission, but not
 * the admin-tier `runner:pause`. */
const CONTRIBUTOR_ME = meResponse({
  ...OPERATOR_ME_RESPONSE,
  role: 'contributor',
  permissions: OPERATOR_ME_RESPONSE.permissions.filter((p) => p !== 'runner:pause' && p !== 'graph:edit' && p !== 'user:manage'),
});

const NOW = new Date().toISOString();
const runner = (id: string, over: Partial<Parameters<typeof runnerRegistryView>[0]> = {}) =>
  runnerRegistryView({ runner_id: id, registered_at: NOW, last_seen_at: NOW, ...over });
const RUNNERS = {
  runners: [runner('rn_online', { host_id: 'hs_h1', env_capacity: 4 }), runner('rn_paused', { hub_paused: true })],
};
const HOST = hostRegistryView({ host_id: 'hs_h1', host_name: 'build-box', added_at: NOW, last_seen_at: NOW });
const CHUNKS = [
  chunkSummary({
    chunk_id: 'ch_01claim000000000000000000000',
    graph_id: 'gr_1',
    status: 'running',
    current_node_id: 'nd_build',
    current_node_name: 'build',
    runner_id: 'rn_online',
    environment_count: 2,
  }),
];

/**
 * The mobile Fleet tab's container, driven through the router and the real `/api/runners`,
 * `/api/hosts` and `/api/chunks` reads: a bare `/fleet` is the overview, `/fleet/:id` the opened
 * host's or hostless runner's breakdown.
 */
type Routes = Parameters<typeof stubHubClient>[0];

describe('RunnersPage (mobile Fleet screen)', () => {
  let stub: RequestClientStub;

  async function open(url: string, me: typeof OPERATOR_ME_RESPONSE = OPERATOR_ME_RESPONSE, over: Routes = {}) {
    stub = stubHubClient({
      'GET /api/me': () => me,
      'GET /api/runners': () => RUNNERS,
      'GET /api/hosts': () => ({ hosts: [HOST] }),
      'GET /api/chunks': () => ({ chunks: CHUNKS, next_cursor: null, board_done_policy: null }),
      'GET /api/subscriptions': () => ({ subscriptions: [] }),
      ...over,
    });
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter([{ path: 'fleet', component: RunnersPage, children: [{ path: ':id', children: [] }] }]),
      ],
    });
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(url);
    await settle(harness.fixture);
    return { harness, el: harness.fixture.nativeElement as HTMLElement };
  }

  const toggle = (el: HTMLElement, id: string): HTMLButtonElement | null =>
    el.querySelector<HTMLButtonElement>(`[data-runner="${id}"] [data-testid="runner-toggle"]`);

  afterEach(() => stub.restore());

  it('moves an empty host above a populated host on the phone', async () => {
    const other = hostRegistryView({ host_id: 'hs_h2', host_name: 'other' });
    const { harness, el } = await open('/fleet', ADMIN_ME, {
      'GET /api/hosts': () => ({ hosts: [HOST, other] }),
      'POST /api/hosts/{host_id}/move': () => other,
    });
    el.querySelector<HTMLButtonElement>('[data-testid="host-up-hs_h2"]')!.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/hosts/hs_h2/move', 'POST')[0].body).toEqual({ before: HOST.host_id });
  });

  describe('the overview (/fleet)', () => {
    it("renders the board rail's runner panel, each runner card opening the runner and each host heading its host", async () => {
      const { el } = await open('/fleet');

      expect(el.querySelectorAll('[data-testid="runner"]')).toHaveLength(2);
      expect(el.querySelector('[data-runner="rn_online"] [data-testid="runner-card-link"]')?.getAttribute('href')).toBe('/fleet/rn_online');
      expect(el.querySelector('[data-runner="rn_paused"] [data-testid="runner-card-link"]')?.getAttribute('href')).toBe('/fleet/rn_paused');
      expect(el.querySelector('[data-testid="runner-host-link"]')?.getAttribute('href')).toBe('/fleet/hs_h1');
      expect(el.querySelector('[data-testid="mobile-fleet-detail"]')).toBeNull();
    });

    it('reads the consolidated subscriptions the pace lines fold into', async () => {
      await open('/fleet');

      expect(stub.forRoute('/api/subscriptions', 'GET').length).toBeGreaterThan(0);
    });

    it('labels each toggle by its runner\'s hub brake, and pauses through the client call', async () => {
      const { harness, el } = await open('/fleet', OPERATOR_ME_RESPONSE, {
        'POST /api/runners/{runner_id}/pause': () => RUNNERS.runners[0],
      });

      expect(toggle(el, 'rn_online')?.textContent?.trim()).toBe('Pause');
      expect(toggle(el, 'rn_paused')?.textContent?.trim()).toBe('Resume');

      toggle(el, 'rn_online')?.click();
      await settle(harness.fixture);

      const calls = stub.forRoute('/api/runners/rn_online/pause', 'POST');
      expect(calls).toHaveLength(1);
      expect(calls[0].body).toEqual({});
    });

    it('withholds the toggles for a contributor (no runner:pause) — the runners still render', async () => {
      const { el } = await open('/fleet', CONTRIBUTOR_ME);

      expect(el.querySelectorAll('[data-testid="runner"]')).toHaveLength(2);
      expect(el.querySelectorAll('[data-testid="runner-toggle"]')).toHaveLength(0);
    });

    it("disables only the tapped runner's toggle while its mutation is pending, re-enabling once it settles", async () => {
      const { harness, el } = await open('/fleet', OPERATOR_ME_RESPONSE, {
        'POST /api/runners/{runner_id}/pause': () => RUNNERS.runners[0],
      });
      const queryClient = TestBed.inject(QueryClient);
      let resolveInvalidate!: () => void;
      vi.spyOn(queryClient, 'invalidateQueries').mockReturnValue(new Promise<void>((resolve) => (resolveInvalidate = resolve)));

      toggle(el, 'rn_online')?.click();
      // Held open by the `invalidateQueries` spy above — a bare macrotask tick and a manual
      // `detectChanges()` stand in for `settle()`'s own `whenStable()`, which would hang on it.
      await new Promise((resolve) => setTimeout(resolve, 0));
      harness.fixture.detectChanges();

      expect(toggle(el, 'rn_online')?.disabled).toBe(true);
      expect(toggle(el, 'rn_paused')?.disabled).toBe(false);

      resolveInvalidate();
      await settle(harness.fixture);

      expect(toggle(el, 'rn_online')?.disabled).toBe(false);
    });

    it('reports a pause failure in a visible notice, without disabling a sibling runner', async () => {
      const { harness, el } = await open('/fleet', OPERATOR_ME_RESPONSE, {
        'POST /api/runners/{runner_id}/pause': () => stubError(409, { detail: 'runner already paused' }),
      });

      toggle(el, 'rn_online')?.click();
      await settle(harness.fixture);

      expect(el.querySelector('[data-testid="runner-action-error"]')?.textContent).toBe('runner already paused');
      expect(toggle(el, 'rn_paused')?.disabled).toBe(false);
    });
  });

  describe('the detail (/fleet/:id)', () => {
    it.each(['runners', 'hosts'] as const)('withholds detail while the %s read is pending and restores it on success', async (pending) => {
      let release!: () => void;
      const held = new Promise<void>((resolve) => (release = resolve));
      const routes: Routes = pending === 'runners'
        ? { 'GET /api/runners': async () => { await held; return RUNNERS; } }
        : { 'GET /api/hosts': async () => { await held; return { hosts: [HOST] }; } };
      const { harness, el } = await open('/fleet/hs_h1', OPERATOR_ME_RESPONSE, routes);
      try {
        expect(el.querySelector('[data-testid="mobile-fleet-back"]')?.getAttribute('href')).toBe('/fleet');
        expect(el.querySelector('[data-testid="mobile-fleet-loading"]')?.textContent).toContain('LOADING');
        expect(el.querySelector('[data-testid="fleet-detail-title"]')).toBeNull();
        expect(el.querySelector('[data-testid="fleet-runners-empty"]')).toBeNull();
        expect(el.querySelector('[data-testid="mobile-fleet-not-found"]')).toBeNull();
      } finally {
        release();
        await settle(harness.fixture);
      }
      expect(el.querySelector('[data-testid="fleet-detail-name"]')?.textContent).toContain('build-box');
      expect(el.querySelector('[data-runner="rn_online"]')).not.toBeNull();
    });

    it.each(['runners', 'hosts'] as const)('withholds detail when the %s read fails and restores it after retry', async (failed) => {
      let failing = true;
      const routes: Routes = failed === 'runners'
        ? { 'GET /api/runners': () => failing ? stubError(500, { detail: 'boom' }) : RUNNERS }
        : { 'GET /api/hosts': () => failing ? stubError(500, { detail: 'boom' }) : { hosts: [HOST] } };
      const { harness, el } = await open('/fleet/hs_h1', OPERATOR_ME_RESPONSE, routes);
      expect(el.querySelector('[data-testid="mobile-fleet-back"]')?.getAttribute('href')).toBe('/fleet');
      expect(el.querySelector('[data-testid="mobile-fleet-error"]')?.textContent).toContain('FAILED TO LOAD FLEET');
      expect(el.querySelector('[data-testid="fleet-detail-title"]')).toBeNull();
      expect(el.querySelector('[data-testid="fleet-runners-empty"]')).toBeNull();
      expect(el.querySelector('[data-testid="mobile-fleet-not-found"]')).toBeNull();

      failing = false;
      await TestBed.inject(QueryClient).refetchQueries();
      await settle(harness.fixture);
      expect(el.querySelector('[data-testid="fleet-detail-name"]')?.textContent).toContain('build-box');
      expect(el.querySelector('[data-runner="rn_online"]')).not.toBeNull();
    });

    it('opens a host behind a back bar to the overview, its held chunks each linking to their chunk page', async () => {
      const { el } = await open('/fleet/hs_h1');

      expect(el.querySelector('[data-testid="mobile-fleet-back"]')?.getAttribute('href')).toBe('/fleet');
      expect(el.querySelector('[data-testid="fleet-detail-name"]')?.textContent).toContain('build-box');
      expect(el.querySelector('[data-testid="runner-panel"]')).toBeNull();
      const claim = el.querySelector('[data-runner="rn_online"] [data-testid="fleet-runner-claim-link"]');
      expect(claim?.getAttribute('href')).toBe('/board/chunk/ch_01claim000000000000000000000');
      expect(claim?.textContent).toContain('build');
    });

    it('leaves the host verbs — enroll, revoke, retire — to the desktop Fleet tab, even for an admin', async () => {
      const { el } = await open('/fleet/hs_h1', ADMIN_ME);

      expect(el.querySelector('[data-testid="host-verbs"]')).toBeNull();
    });

    it('opens a hosted runner as its own instance: named in the title, with no connection or workspaces', async () => {
      const { el } = await open('/fleet/rn_online');

      expect(el.querySelector('[data-testid="fleet-detail-name"]')?.textContent).toContain('rn_online');
      expect(el.querySelector('[data-testid="fleet-detail-report"]')?.textContent).toContain('on build-box');
      expect(el.querySelector('[data-testid="fleet-runner-detail"] [data-runner="rn_online"]')).not.toBeNull();
      expect(el.querySelector('[data-testid="fleet-connection"]')).toBeNull();
      expect(el.querySelector('[data-testid="fleet-workspaces"]')).toBeNull();
      expect(el.querySelector('[data-testid="runner-instance-toggle"]')?.textContent?.trim()).toBe('Pause');
    });

    it('opens a hostless runner by its own id', async () => {
      const { el } = await open('/fleet/rn_paused');

      expect(el.querySelector('[data-testid="fleet-detail-name"]')?.textContent).toContain('rn_paused');
    });

    it('names an id that matches no host or runner', async () => {
      const { el } = await open('/fleet/hs_gone');

      expect(el.querySelector('[data-testid="mobile-fleet-not-found"]')?.textContent).toContain('hs_gone');
    });

    it('names an id that matches no host or runner when the fleet is empty', async () => {
      const { el } = await open('/fleet/hs_gone', OPERATOR_ME_RESPONSE, {
        'GET /api/runners': () => ({ runners: [] }),
        'GET /api/hosts': () => ({ hosts: [] }),
      });

      expect(el.querySelector('[data-testid="mobile-fleet-not-found"]')?.textContent).toContain('hs_gone');
    });
  });
});
