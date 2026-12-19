import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { ViewportService } from 'fleet/viewport';
import {
  hostRunnerView,
  type RequestClientStub,
  runnerDashboardView,
  runnerLeaseView,
  settle,
  stubError,
  stubRunnerClient,
  workItemEntry,
} from 'fleet/testing';
import { type MockInstance, vi } from 'vitest';

import { LocalPanel } from './app-panel';

/** Matches `GET /runners/{runner_id}/api/chunks/{chunk_id}/work-items` for any runner and chunk. */
const WORK_ITEMS_ROUTE = /^\/runners\/[^/]+\/api\/chunks\/[^/]+\/work-items$/;

const REF = Date.parse('2026-07-16T12:00:00.000Z');

const CHUNK = 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9';
const OTHER_CHUNK = 'ch_01KXKVVF1J3D6H6VYZ3XYNDDDD';
const R2_CHUNK = 'ch_01KXKVVF1J3D6H6VYZ3XYNR2R2';

/** The wire bodies the stubbed transport answers, shaped by their fixture builders. */
type LeaseBody = ReturnType<typeof runnerLeaseView>;
type HostRunnerBody = ReturnType<typeof hostRunnerView>;
type DashboardBody = ReturnType<typeof runnerDashboardView>;

const LEASE = (overrides: Partial<LeaseBody> = {}): LeaseBody => ({
  host_settings_revision: null,
  runner_settings_revision: null,
  lease_id: 'lease_01KXKVVF1J3D6H6VYZ3XYNZPRR',
  chunk_id: CHUNK,
  graph_id: 'gr_1',
  node_id: 'nd_build',
  node_name: 'build',
  epoch: 2,
  session_id: 'sess-77',
  pid: 4821,
  environment_id: 'beta',
  workdir: '/ws/beta',
  created_at: '2026-07-16T11:00:00.000Z',
  last_heartbeat_at: '2026-07-16T11:59:26.000Z',
  state: 'running',
  liveness: 'live',
  display_status: 'running',
  closure_healthy: false,
  closed_at: null,
  closure_reason: null,
  stale_after_seconds: 3600,
  resolved_model: null,
  resolved_effort: null,
  harness_version: null,
  git_commits: [],
  harness_id: null,
  project_id: null,
  ...overrides,
});

/** A serving runner on the host, binding one project in one workspace. */
function hostRunner(runnerId: string, name: string, project: string): HostRunnerBody {
  return {
    runner_id: runnerId,
    name,
    state: 'serving',
    served: true,
    halted_reasons: [],
    pause: { local: false, hub: false, effective: false, local_reason: null },
    throttle: null,
    bindings: [{ project, workspace_id: 'ws', agents: 4 }],
    agents_in_use: 0,
    max_agents: 4,
    start_failure: null,
  };
}

/** The host's two runners: `r1` serving project `p`, `r2` serving project `q`. */
const RUNNERS = [hostRunner('rn_1', 'r1', 'p'), hostRunner('rn_2', 'r2', 'q')];

/** A minimal-but-complete `DashboardView` — every rail panel reads it per runner, so a test
 * overrides only the section it cares about. */
function dashboardBody(runnerId: string, overrides: Partial<DashboardBody> = {}): DashboardBody {
  return {
    runner: {
      runner_id: runnerId,
      workspace_id: 'ws',
      pause: { local: false, hub: false, effective: false, local_reason: null },
      throttle: null,
      capacities: { used: 0, agents: 4, free: 4, bindings: [] },
      hub: { endpoint: 'http://127.0.0.1:8421', reachable: true, last_contact_at: null, buffer_depth: 0, hub_version: null, window: null },
      last_tick_at: null,
      gates: [],
      unenforceable_gates: null,
      identity: null,
      routing_conflicts: [],
      runner_name: null,
      served_projects: null,
      tenant_id: null,
      tenant_name: null,
      unmatched_bindings: [],
    },
    asks: { items: [] },
    escalations: { items: [] },
    takeovers: { items: [] },
    facts: { items: [] },
    harness_health: { items: [] },
    fleet_summary: null,
    ...overrides,
  };
}

type RunnerRoutes = Parameters<typeof stubRunnerClient>[0];

interface Fixture {
  /** Each runner's leases, by runner id; a runner with no entry holds none. */
  readonly leases?: Record<string, LeaseBody[]>;
  /** Each runner's dashboard sections, by runner id. */
  readonly dashboards?: Record<string, Partial<DashboardBody>>;
  /** Routes answered ahead of the defaults. */
  readonly extra?: RunnerRoutes;
}

/** The panel's whole read surface: the host's runners, then each runner's leases, dashboard and work items under `/runners/{id}`. */
function routes(fixture: Fixture = {}): RunnerRoutes {
  return {
    'GET /api/host/runners': () => ({ items: RUNNERS }),
    'GET /api/host/environments': () => ({ workspaces: [] }),
    'GET /api/host/workspaces': () => ({ items: [] }),
    'GET /api/host/subscriptions': () => ({ items: [] }),
    'GET /runners/{runner_id}/api/leases': (_request, { runner_id }) => ({ items: fixture.leases?.[runner_id] ?? [] }),
    'GET /runners/{runner_id}/api/dashboard': (_request, { runner_id }) => dashboardBody(runner_id, fixture.dashboards?.[runner_id]),
    'GET /runners/{runner_id}/api/chunks/{chunk_id}/work-items': () => ({ items: [] }),
    ...fixture.extra,
  };
}

let navigateSpy: MockInstance<Router['navigate']>;

/**
 * A real router (the dock's chunk name is a `routerLink`, and the filters and selection ride
 * in the URL), seeded with `initialQuery` before the panel mounts so its first render already
 * reflects a deep-linked URL. `LocalPanel` is created directly rather than through an outlet,
 * so only the router's query-param state matters, never the matched path. `navigate` is
 * spied (not replaced) so a write genuinely round-trips through the URL.
 */
async function setUp(initialQuery: Record<string, string> = {}): Promise<void> {
  await TestBed.configureTestingModule({
    imports: [LocalPanel],
    providers: [
      provideZonelessChangeDetection(),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
      provideRouter([{ path: '**', children: [] }]),
    ],
  }).compileComponents();
  const router = TestBed.inject(Router);
  const query = new URLSearchParams(initialQuery).toString();
  await router.navigateByUrl(query ? `/?${query}` : '/');
  navigateSpy = vi.spyOn(router, 'navigate');
}

async function render(initialQuery: Record<string, string> = {}): Promise<HTMLElement> {
  await setUp(initialQuery);
  const fixture = TestBed.createComponent(LocalPanel);
  await settle(fixture);
  // The filters and selection re-render through the router; one more pass settles them.
  await settle(fixture);
  return fixture.nativeElement as HTMLElement;
}

const chunkIds = (root: ParentNode | null, testid = 'chunk-card'): (string | null)[] =>
  Array.from(root?.querySelectorAll(`[data-testid="${testid}"]`) ?? []).map((row) => row.getAttribute('data-chunk'));

const chunkNotices = (root: ParentNode): (string | undefined)[] =>
  Array.from(root.querySelectorAll('[data-testid="chunks-unreachable"]')).map((line) => line.textContent?.trim());

const ESCALATION = {
  chunk_id: CHUNK,
  lease_id: 'lease_01KXKVVF1J3D6H6VYZ3XYNZPRR',
  node_id: 'nd_build',
  epoch: 2,
  closed_at: '2026-07-16T11:45:00.000Z',
  resume_command: 'cd /ws/beta && claude --resume sess-77',
  cause: null,
  effort: null,
  harness_id: null,
  harness_version: null,
  model: null,
  project_id: null,
  session_name: null,
  wrapped_takeover_command: null,
  closure: null,
};

describe('LocalPanel', () => {
  let stub: RequestClientStub;
  let fixtureRef: ReturnType<typeof TestBed.createComponent<LocalPanel>> | undefined;

  beforeEach(() => {
    vi.spyOn(Date, 'now').mockReturnValue(REF);
  });

  afterEach(() => {
    stub.restore();
    fixtureRef = undefined;
    vi.restoreAllMocks();
  });

  /** Mounts the panel and keeps its fixture, so a click can settle the same tree. */
  async function mount(initialQuery: Record<string, string> = {}): Promise<HTMLElement> {
    await setUp(initialQuery);
    fixtureRef = TestBed.createComponent(LocalPanel);
    await settle(fixtureRef);
    await settle(fixtureRef);
    return fixtureRef.nativeElement as HTMLElement;
  }

  async function click(target: HTMLElement | null | undefined): Promise<void> {
    target?.click();
    await settle(fixtureRef!);
    await settle(fixtureRef!);
  }

  describe('reads across the host', () => {
    it("reads the host's runners first, then each serving runner's leases under its own id", async () => {
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE()] } }));
      await render();

      expect(stub.forRoute('/api/host/runners', 'GET').length).toBeGreaterThan(0);
      expect(stub.forRoute('/runners/rn_1/api/leases', 'GET')).toHaveLength(1);
      expect(stub.forRoute('/runners/rn_2/api/leases', 'GET')).toHaveLength(1);
      expect(stub.forRoute('/api/leases', 'GET')).toHaveLength(0);
    });

    it("reads each runner's dashboard exactly once for the whole board, however many panels read it", async () => {
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE()] } }));
      await render();

      expect(stub.forRoute('/runners/rn_1/api/dashboard', 'GET')).toHaveLength(1);
      expect(stub.forRoute('/runners/rn_2/api/dashboard', 'GET')).toHaveLength(1);
    });

    it("merges every runner's chunks into one board, each card naming its runner", async () => {
      stub = stubRunnerClient(
        routes({ leases: { rn_1: [LEASE()], rn_2: [LEASE({ lease_id: 'lease_r2', chunk_id: R2_CHUNK })] } }),
      );
      const el = await render();

      const progress = el.querySelector('[data-testid="lane-progress"]');
      expect(new Set(chunkIds(progress))).toEqual(new Set([CHUNK, R2_CHUNK]));
      const runnerOf = (chunkId: string) =>
        progress?.querySelector(`[data-chunk="${chunkId}"] [data-testid="card-runner"]`)?.textContent?.trim();
      expect(runnerOf(CHUNK)).toBe('r1');
      expect(runnerOf(R2_CHUNK)).toBe('r2');
    });

    it('keeps the other runners on the board when one runner cannot be read', async () => {
      stub = stubRunnerClient(
        routes({
          leases: { rn_1: [LEASE()] },
          extra: {
            'GET /runners/{runner_id}/api/leases': (_request, { runner_id }) =>
              runner_id === 'rn_2' ? stubError(503, { detail: 'down' }) : { items: [LEASE()] },
          },
        }),
      );
      const el = await render();

      expect(chunkIds(el)).toEqual([CHUNK]);
      expect(el.textContent).not.toContain('CHUNKS UNAVAILABLE');
      expect(chunkNotices(el)).toEqual(['runner r2 unreachable — its chunks aren’t shown']);
    });

    it('names the unread runner beside the empty board', async () => {
      stub = stubRunnerClient(
        routes({
          extra: {
            'GET /runners/{runner_id}/api/leases': (_request, { runner_id }) =>
              runner_id === 'rn_2' ? stubError(503, { detail: 'down' }) : { items: [] },
          },
        }),
      );
      const el = await render();

      expect(el.querySelector('[data-testid="chunks-empty"]')).not.toBeNull();
      expect(chunkNotices(el)).toEqual(['runner r2 unreachable — its chunks aren’t shown']);
    });

    it('flags a runner’s earlier chunks as possibly stale once its read fails after answering', async () => {
      let down = false;
      stub = stubRunnerClient(
        routes({
          extra: {
            'GET /runners/{runner_id}/api/leases': (_request, { runner_id }) =>
              runner_id === 'rn_2'
                ? down
                  ? stubError(503, { detail: 'down' })
                  : { items: [LEASE({ lease_id: 'lease_r2', chunk_id: R2_CHUNK })] }
                : { items: [LEASE()] },
          },
        }),
      );
      const el = await mount();
      expect(chunkNotices(el)).toEqual([]);

      down = true;
      await TestBed.inject(QueryClient).refetchQueries();
      await settle(fixtureRef!);

      expect(new Set(chunkIds(el))).toEqual(new Set([CHUNK, R2_CHUNK]));
      expect(chunkNotices(el)).toEqual(['runner r2 unreachable — its chunks may be stale']);
    });
  });

  describe('the filters narrow the board', () => {
    const BOTH = {
      leases: { rn_1: [LEASE({ project_id: 'p' })], rn_2: [LEASE({ lease_id: 'lease_r2', chunk_id: R2_CHUNK, project_id: 'q' })] },
    };

    it("reads only the runner the Runner filter names, and shows only its chunks", async () => {
      stub = stubRunnerClient(routes(BOTH));
      const el = await render({ runner: 'r2' });

      expect(chunkIds(el)).toEqual([R2_CHUNK]);
      expect(stub.forRoute('/runners/rn_1/api/leases', 'GET')).toHaveLength(0);
    });

    it("shows only the chunks of the project the Project filter names", async () => {
      stub = stubRunnerClient(routes(BOTH));
      const el = await render({ project: 'p' });

      expect(chunkIds(el)).toEqual([CHUNK]);
    });
  });

  describe('async states', () => {
    it('shows a loading line before the first read resolves, not the empty state', async () => {
      stub = stubRunnerClient(routes());
      await setUp();
      const fixture = TestBed.createComponent(LocalPanel);
      fixture.detectChanges();
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelector('[data-testid="chunks-pane"]')?.textContent).toContain('LOADING…');
      expect(el.querySelector('[data-testid="chunks-empty"]')).toBeNull();
      await settle(fixture);
    });

    it('shows the empty state only once every read resolves with no chunk', async () => {
      stub = stubRunnerClient(routes());
      const el = await render();

      expect(el.querySelector('[data-testid="chunks-empty"]')?.textContent).toContain('NO CHUNKS ON THESE RUNNERS');
      expect(el.querySelector('[data-testid="board"]')).toBeNull();
    });

    it('shows a degraded line once every runner fails — never the empty state', async () => {
      stub = stubRunnerClient(
        routes({ extra: { 'GET /runners/{runner_id}/api/leases': () => stubError(503, { detail: 'down' }) } }),
      );
      const el = await render();

      expect(el.querySelector('[data-testid="chunks-pane"]')?.textContent).toContain('CHUNKS UNAVAILABLE');
      expect(el.querySelector('[data-testid="chunks-empty"]')).toBeNull();
    });
  });

  describe('the board folds leases into chunks', () => {
    it('renders one card per distinct chunk, its older attempts folded away', async () => {
      const older = LEASE({ lease_id: 'lease_01KXKVVF1J3D6H6VYZ3XYNBBBB', epoch: 1, state: 'closed', liveness: 'ended', closure_reason: 'failed', display_status: 'closed' });
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE(), older] } }));
      const el = await render();

      expect(chunkIds(el)).toEqual([CHUNK]);
    });

    it("carries the chunk's live worker on its card — no separate worker rail", async () => {
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE()] } }));
      const el = await render();

      expect(el.querySelector('[data-testid="chunk-card"] [data-testid="chunk-row-worker"] [data-testid="worker-env"]')?.textContent?.trim()).toBe(
        'beta',
      );
      expect(el.querySelector('[data-testid="agent-row"]')).toBeNull();
    });

    it('keeps a chunk whose session ended on the board, in the Done lane', async () => {
      const done = LEASE({
        lease_id: 'lease_01KXKVVF1J3D6H6VYZ3XYNCCCC',
        chunk_id: OTHER_CHUNK,
        state: 'closed',
        liveness: 'ended',
        display_status: 'closed',
        closure_reason: 'transitioned',
        closure_healthy: true,
        closed_at: '2026-07-16T11:30:00.000Z',
      });
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE(), done] } }));
      const el = await render();

      expect(chunkIds(el.querySelector('[data-testid="lane-progress"]'))).toEqual([CHUNK]);
      expect(chunkIds(el.querySelector('[data-testid="lane-done"]'))).toEqual([OTHER_CHUNK]);
      expect(el.querySelector('[data-testid="lane-done"] [data-testid="chunk-status"]')?.textContent?.trim()).toBe('COMPLETED');
      expect(el.querySelector('[data-testid="chunk-filter-show-all"]')).toBeNull();
    });

    it('puts an escalated chunk in Needs human, outranking its closed lease', async () => {
      stub = stubRunnerClient(
        routes({
          leases: { rn_1: [LEASE({ state: 'closed', liveness: 'ended', closure_reason: 'escalated', display_status: 'needs-human' })] },
          dashboards: { rn_1: { escalations: { items: [ESCALATION] } } },
        }),
      );
      const el = await render();

      expect(chunkIds(el.querySelector('[data-testid="lane-needs"]'))).toEqual([CHUNK]);
      expect(el.querySelector('[data-testid="chunk-status"]')?.textContent?.trim()).toBe('NEEDS HUMAN');
    });
  });

  describe('the Board/List layout rides the URL', () => {
    it('renders the ranked list for ?layout=list', async () => {
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE()] } }));
      const el = await render({ layout: 'list' });

      expect(el.querySelector('[data-testid="board"]')).toBeNull();
      expect(chunkIds(el.querySelector('[data-testid="board-list"]'), 'list-row')).toEqual([CHUNK]);
    });

    it('writes the layout to the URL, keeping every other param, and drops it again for Board', async () => {
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE()] } }));
      const el = await mount({ chunk: CHUNK });

      await click(el.querySelector<HTMLElement>('[data-testid="board-layout-list"]'));
      expect(navigateSpy).toHaveBeenLastCalledWith([], expect.objectContaining({ queryParams: { layout: 'list' }, queryParamsHandling: 'merge' }));
      expect(TestBed.inject(Router).url).toContain(`chunk=${CHUNK}`);
      expect(el.querySelector('[data-testid="board-list"]')).not.toBeNull();

      await click(el.querySelector<HTMLElement>('[data-testid="board-layout-board"]'));
      expect(navigateSpy).toHaveBeenLastCalledWith([], expect.objectContaining({ queryParams: { layout: null } }));
      expect(el.querySelector('[data-testid="board"]')).not.toBeNull();
    });
  });

  describe('selection drives the detail dock', () => {
    it('shows the SELECT A CHUNK placeholder before anything is selected', async () => {
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE()] } }));
      const el = await render();

      expect(el.querySelector('[data-testid="detail-empty"]')?.textContent).toContain('SELECT A CHUNK');
    });

    it('selecting a chunk card writes it to the URL and opens its execution facts', async () => {
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE()] } }));
      const el = await mount();

      await click(el.querySelector<HTMLElement>('[data-testid="chunk-card"]'));

      expect(navigateSpy).toHaveBeenCalledWith([], expect.objectContaining({ queryParams: { chunk: CHUNK, artifact: null, step: null, segment: null, sidechain: null }, queryParamsHandling: 'merge' }));
      expect(el.querySelector('[data-testid="detail-chunk-ref"]')?.textContent).toContain(CHUNK);
      const facts = el.querySelector('[data-testid="detail-facts"]')?.textContent ?? '';
      expect(facts).toContain('4821');
      expect(facts).toContain('/ws/beta');
      expect(facts).toContain('sess-77');
      expect(el.querySelector('[data-testid="chunk-card"]')?.classList).toContain('selected');
    });

    it('shows facts for the newest attempt of a multi-attempt chunk', async () => {
      const older = LEASE({ lease_id: 'lease_01KXKVVF1J3D6H6VYZ3XYNBBBB', epoch: 1, state: 'closed', liveness: 'ended', closure_reason: 'failed', session_id: 'sess-old' });
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE(), older] } }));
      const el = await render({ chunk: CHUNK });

      const facts = el.querySelector('[data-testid="detail-facts"]')?.textContent ?? '';
      expect(facts).toContain('sess-77');
      expect(facts).not.toContain('sess-old');
    });

    it("reads the selected chunk's detail off its own runner", async () => {
      stub = stubRunnerClient(routes({ leases: { rn_2: [LEASE({ lease_id: 'lease_r2', chunk_id: R2_CHUNK })] } }));
      await render({ chunk: R2_CHUNK });

      expect(stub.forRoute(`/runners/rn_2/api/chunks/${R2_CHUNK}`, 'GET').length).toBeGreaterThan(0);
      expect(stub.forRoute(`/runners/rn_1/api/chunks/${R2_CHUNK}`, 'GET')).toHaveLength(0);
    });

    it("shows the resume command of the escalation its own runner holds", async () => {
      stub = stubRunnerClient(
        routes({
          leases: { rn_1: [LEASE({ state: 'closed', liveness: 'ended', closure_reason: 'escalated', display_status: 'needs-human' })] },
          dashboards: {
            rn_1: { escalations: { items: [ESCALATION] } },
            rn_2: { escalations: { items: [{ ...ESCALATION, resume_command: 'another runner’s command' }] } },
          },
        }),
      );
      const el = await render({ chunk: CHUNK });

      const resume = el.querySelector('[data-testid="detail-resume"]')?.textContent;
      expect(resume).toContain('cd /ws/beta && claude --resume sess-77');
      expect(resume).not.toContain('another runner’s command');
    });

    it('hydrates the selection from the URL on load without rewriting it', async () => {
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE()] } }));
      const el = await render({ chunk: CHUNK });

      expect(el.querySelector('[data-testid="detail-chunk-ref"]')?.textContent).toContain(CHUNK);
      expect(el.querySelector('[data-testid="chunk-card"]')?.classList).toContain('selected');
      expect(navigateSpy).not.toHaveBeenCalled();
    });

    it('clears chunk-specific params but retains scope when a different chunk is selected', async () => {
      const other = LEASE({ lease_id: 'lease_01KXKVVF1J3D6H6VYZ3XYNCCCC', chunk_id: OTHER_CHUNK });
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE(), other] } }));
      const el = await mount({ chunk: CHUNK, attempt: 'lease_01KXKVVF1J3D6H6VYZ3XYNBBBB', scope: 'all', artifact: 'art-1', step: 'step-1', segment: 'seg-1', sidechain: 'side-1' });

      await click(el.querySelector<HTMLElement>(`[data-testid="chunk-card"][data-chunk="${OTHER_CHUNK}"]`));

      expect(navigateSpy).toHaveBeenCalledWith([], expect.objectContaining({ queryParams: { chunk: OTHER_CHUNK, artifact: null, step: null, segment: null, sidechain: null }, queryParamsHandling: 'merge' }));
      expect(TestBed.inject(Router).parseUrl(TestBed.inject(Router).url).queryParams).toEqual({
        chunk: OTHER_CHUNK, attempt: 'lease_01KXKVVF1J3D6H6VYZ3XYNBBBB', scope: 'all',
      });
    });

    it('degrades an unknown chunk id to no selection, leaving the URL untouched', async () => {
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE()] } }));
      const el = await render({ chunk: 'ch_GONE00000000000000000000' });

      expect(el.querySelector('[data-testid="detail-empty"]')?.textContent).toContain('SELECT A CHUNK');
      expect(el.querySelector('[data-testid="chunk-card"]')?.classList).not.toContain('selected');
      expect(navigateSpy).not.toHaveBeenCalled();
    });
  });

  describe('the work-item enrichment stays severable', () => {
    it('renders chunk cards on chunk_id alone when every work-items read 502s', async () => {
      stub = stubRunnerClient(
        routes({
          leases: { rn_1: [LEASE()] },
          extra: { 'GET /runners/{runner_id}/api/chunks/{chunk_id}/work-items': () => stubError(502, { detail: 'stubbed route error (502)' }) },
        }),
      );
      const el = await render();

      expect(chunkIds(el)).toEqual([CHUNK]);
      expect(el.querySelector('[data-testid="chunk-card"]')?.textContent).toContain('C-3YJ9');
    });

    it("renders each linked item's label and title on the card", async () => {
      stub = stubRunnerClient(
        routes({
          leases: { rn_1: [LEASE()] },
          extra: {
            'GET /runners/{runner_id}/api/chunks/{chunk_id}/work-items': () => ({
              items: [
                workItemEntry({
                  source: 'blizzard',
                  ref: '61',
                  label: 'blizzard#61',
                  web_url: 'https://github.com/paul-gross/blizzard/issues/61',
                  fetched_at: '2026-07-16T11:00:00.000Z',
                  title: 'runner machine panel',
                }),
              ],
            }),
          },
        }),
      );
      const el = await render();

      const title = el.querySelector('[data-testid="chunk-card"] .items')?.textContent;
      expect(title).toContain('blizzard#61');
      expect(title).toContain('runner machine panel');
    });

    it('issues one work-items request per distinct chunk, on its own runner, even with several leases for it', async () => {
      const older = LEASE({ lease_id: 'lease_01KXKVVF1J3D6H6VYZ3XYNBBBB', epoch: 1, state: 'closed', liveness: 'ended' });
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE(), older] } }));
      await render();

      expect(stub.requests.filter((r) => WORK_ITEMS_ROUTE.test(r.path)).map((r) => r.path)).toEqual([
        `/runners/rn_1/api/chunks/${CHUNK}/work-items`,
      ]);
    });
  });

  describe('the right rail', () => {
    it('renders the hub, host, and open-asks panels beside the board', async () => {
      stub = stubRunnerClient(
        routes({
          dashboards: {
            rn_1: {
              asks: {
                items: [
                  {
                    question_id: 'qn_01KXKVVF1J3D6H6VYZ3XYNQ777',
                    chunk_id: CHUNK,
                    lease_id: 'lease_01KXKVVF1J3D6H6VYZ3XYNZPRR',
                    question: 'which branch?',
                    options: [],
                    session_id: 'sess-77',
                    asked_at: '2026-07-16T11:40:00.000Z',
                    harness_id: null,
                    project_id: null,
                  },
                ],
              },
            },
          },
        }),
      );
      const el = await render();

      expect(el.querySelector('[data-testid="hub-link"]')?.textContent).toContain('CONNECTED');
      expect(Array.from(el.querySelectorAll('[data-testid="host-panel-runner-name"]')).map((name) => name.textContent?.trim())).toEqual([
        'r1',
        'r2',
      ]);
      expect(el.querySelector('[data-testid="rail-asks-pane"]')?.textContent).toContain('1 open');
      const ask = el.querySelector('[data-testid="ask-row"]');
      expect(ask?.textContent).toContain('C-3YJ9');
      expect(ask?.textContent).toContain('which branch?');
    });
  });

  describe('the shell picker (ViewportService)', () => {
    afterEach(() => localStorage.removeItem('blizzard.viewport.override'));

    it('desktop mode renders the board and rail layout', async () => {
      stub = stubRunnerClient(routes());
      await setUp();
      TestBed.inject(ViewportService).setOverride('desktop');
      const fixture = TestBed.createComponent(LocalPanel);
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelector('[data-testid="local-panel"]')).not.toBeNull();
      expect(el.querySelector('[data-testid="local-panel-mobile"]')).toBeNull();
    });

    it('mobile mode renders the deferred mobile stack instead, off the same reads', async () => {
      stub = stubRunnerClient(routes({ leases: { rn_1: [LEASE()] } }));
      await setUp();
      TestBed.inject(ViewportService).setOverride('mobile');
      const fixture = TestBed.createComponent(LocalPanel);
      await settle(fixture);
      await settle(fixture);
      const el = fixture.nativeElement as HTMLElement;

      expect(el.querySelector('[data-testid="local-panel-mobile"]')).not.toBeNull();
      expect(el.querySelector('[data-testid="local-panel"]')).toBeNull();
      expect(chunkIds(el)).toEqual([CHUNK]);
    });
  });
});
