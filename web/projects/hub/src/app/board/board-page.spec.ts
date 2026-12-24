import { Location } from '@angular/common';
import { provideLocationMocks } from '@angular/common/testing';
import { EnvironmentInjector, provideZonelessChangeDetection, runInInjectionContext, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { Router, provideRouter, withRouterConfig } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { BoardShell } from './board-shell/board-shell';
import { compactRef } from 'fleet/core';
import { injectDeleteChunkMutation } from './chunks/delete.mutations';
import {
  backlogPeekEntry,
  chunkCountsView,
  chunkDetail,
  chunkSummary,
  decisionView,
  fleetSpendView,
  OPERATOR_ME_RESPONSE,
  questionView,
  queuePeekEntry,
  type RequestClientStub,
  settle,
  stubError,
  stubHubClient,
  transitionView,
} from 'fleet/testing';
import { vi } from 'vitest';

import { BoardPage } from './board-page';
import { hubQueueKey, lensedKey } from '../core/query-keys';
import { HUB_PROJECT_FILTER } from '../core/project-filter';

/**
 * The desktop board, driven through a **real** router (`RouterTestingHarness`)
 * rather than a stubbed `ActivatedRoute`: the URL owns the chunk selection,
 * so a navigation's full round trip — write the param, re-read it,
 * push a history entry — is part of what is under test. The router is configured
 * exactly as `app.config.ts` configures it (`onSameUrlNavigation: 'reload'`), so
 * the spec exercises the app's own navigation semantics.
 *
 * The hub client's transport is stubbed, so this asserts what the page composes
 * off a known fleet list, not the queries themselves (those have their own specs).
 */
const RUNNING = 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9';
const ASKED = 'ch_01KXKVVF1J3D6H6VYZ3XYNBBBB';
const READY = 'ch_01KXKVVF1J3D6H6VYZ3XYNRDY1';
const READY_NEXT = 'ch_01KXKVVF1J3D6H6VYZ3XYNRDY2';
const GATED = 'ch_01KXKVVF1J3D6H6VYZ3XYNGATE';
const GONE = 'ch_01KXKVVF1J3D6H6VYZ3XYNGONE';
const BACKLOG = 'ch_01KXKVVF1J3D6H6VYZ3XYNBLG1';
const BACKLOG_NEXT = 'ch_01KXKVVF1J3D6H6VYZ3XYNBLG2';

function deferred<T>(): { readonly promise: Promise<T>; readonly resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  return { promise: new Promise<T>((done) => (resolve = done)), resolve: (value) => resolve(value) };
}

const CHUNK = (chunkId: string, status: Parameters<typeof chunkSummary>[0]['status']) =>
  chunkSummary({
    chunk_id: chunkId,
    graph_id: 'gr_1',
    status,
    terminal: status === 'done' || status === 'stopped',
    promotable: status === 'not_ready',
    current_node_id: 'nd_build',
    current_node_name: 'build',
    work_refs: [],
    runner_id: 'runner-local',
    environment_count: 1,
    graph_name: 'default',
    graph_progress: [],
  });

/** All-time counts — `done` far above the board list's card count, since the list is windowed. */
const COUNTS = chunkCountsView({
  total: 46,
  not_ready: 2,
  ready: 2,
  running: 1,
  delivering: 0,
  waiting_on_human: 1,
  needs_human: 0,
  paused: 0,
  stopped: 0,
  done: 40,
  terminal: 40,
});

const DETAIL = (chunkId: string) =>
  chunkDetail({
    ...CHUNK(chunkId, 'running'),
    graph_name: 'default',
    latest_epoch: 1,
    history: [
      transitionView({ to_node_id: 'nd_build', to_node_name: 'build', epoch: 1, recorded_at: '2026-07-16T11:00:00.000Z', graph_id: 'gr_1', graph_name: 'default' }),
    ],
    artifacts: [],
    open_prs: [],
    closed_prs: [],
    landed_repos: [],
  });

type HubRoutes = Parameters<typeof stubHubClient>[0];

/**
 * The reads the board's panels and its dock issue, answered off the chunks
 * above, plus the lane writes the board fires — each a typed route; the
 * runner and event envelopes answer empty, so the rail renders as an idle
 * fleet rather than an error.
 *
 * `me` is a parameter (defaulting to the full-permission fixture) rather than
 * baked in, so a spec asserting a withheld-permission case can answer
 * `/api/me` with a narrower identity without duplicating every other route.
 */
function hubRoutes(me: typeof OPERATOR_ME_RESPONSE = OPERATOR_ME_RESPONSE): HubRoutes {
  return {
    'GET /api/me': () => me,
    'GET /api/queue': () => ({
      entries: [
        queuePeekEntry({ chunk_id: READY, graph_id: 'gr_1', position: 0 }),
        queuePeekEntry({ chunk_id: READY_NEXT, graph_id: 'gr_1', position: 1 }),
      ],
      next_cursor: null,
    }),
    'GET /api/backlog': () => ({
      entries: [
        backlogPeekEntry({ chunk_id: BACKLOG, graph_id: 'gr_1', position: 0 }),
        backlogPeekEntry({ chunk_id: BACKLOG_NEXT, graph_id: 'gr_1', position: 1 }),
      ],
      next_cursor: null,
    }),
    'GET /api/chunks': () => ({
      chunks: [
        CHUNK(RUNNING, 'running'),
        CHUNK(ASKED, 'waiting_on_human'),
        CHUNK(GATED, 'waiting_on_human'),
        CHUNK(READY, 'ready'),
        CHUNK(READY_NEXT, 'ready'),
        CHUNK(BACKLOG, 'not_ready'),
        CHUNK(BACKLOG_NEXT, 'not_ready'),
      ],
      next_cursor: null, board_done_policy: null,
    }),
    'GET /api/chunk-counts': () => COUNTS,
    'GET /api/questions': () => [
      questionView({
        chunk_id: ASKED,
        runner_id: 'runner-local',
        question: 'Which branch?',
        options: [],
        asked_at: '2026-07-16T11:30:00.000Z',
      }),
    ],
    'GET /api/decisions': () => ({
      decisions: [
        decisionView({
          decision_id: 'dc_01',
          chunk_id: GATED,
          node_id: 'nd_gate',
          node_name: 'approve-gate',
          epoch: 1,
          submitted_at: '2026-07-16T11:30:00.000Z',
          choices: [{ name: 'approve', description: '', requires_checks: false, would_override_red_checks: false }],
          check_results: [],
        }),
      ],
    }),
    'GET /api/spend': () => fleetSpendView(),
    'GET /api/work-items': () => ({ chunks: {} }),
    'GET /api/runners': () => ({ runners: [] }),
    'GET /api/hosts': () => ({ hosts: [] }),
    'GET /api/projects': () => ({ projects: [] }),
    'GET /api/chunks/{chunk_id}/work-items': () => ({ items: [] }),
    'GET /api/events': () => ({ events: [], next_cursor: null }),
    'GET /api/activity': () => ({ activity: [] }),
    'GET /api/chunks/{chunk_id}': (_request, { chunk_id }) =>
      chunk_id === GONE ? stubError(404, { detail: 'not found' }) : DETAIL(chunk_id),
    'POST /api/chunks/{chunk_id}/demote': (_request, { chunk_id }) => CHUNK(chunk_id, 'not_ready'),
    'POST /api/chunks/{chunk_id}/promote': (_request, { chunk_id }) => CHUNK(chunk_id, 'ready'),
    'DELETE /api/chunks/{chunk_id}': (_request, { chunk_id }) => ({ chunk_id }),
    'POST /api/queue/placement': () => ({ entries: [] }),
    'POST /api/backlog/placement': () => ({ entries: [] }),
  };
}

describe('BoardPage', () => {
  let stub: RequestClientStub;

  beforeEach(() => {
    stub = stubHubClient(hubRoutes());
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter([{ path: 'board', component: BoardPage }], withRouterConfig({ onSameUrlNavigation: 'reload' })),
        provideLocationMocks(),
      ],
    });
  });

  afterEach(() => stub.restore());

  /**
   * Open the board at `url` and let every read settle. The location-change
   * listener the browser bootstrap wires up is opted into explicitly here — the
   * harness does not — so a `popstate` (the back/forward spec below) reaches the
   * router the way it does in the app.
   */
  async function open(url = '/board'): Promise<{ el: HTMLElement; harness: RouterTestingHarness }> {
    const harness = await RouterTestingHarness.create();
    TestBed.inject(Router).setUpLocationChangeListener();
    await harness.navigateByUrl(url);
    await settle(harness.fixture);
    return { el: harness.fixture.nativeElement as HTMLElement, harness };
  }

  /** The board card for `chunkId`, found by the compact ref the shell renders on it. */
  function card(el: HTMLElement, chunkId: string): HTMLElement {
    const cards = Array.from(el.querySelectorAll<HTMLElement>('[data-testid="chunk-card"]'));
    const match = cards.find(
      (node) => node.querySelector('[data-testid="chunk-id"]')?.textContent?.trim() === compactRef(chunkId),
    );
    if (match === undefined) throw new Error(`no board card for ${chunkId}`);
    return match;
  }

  /** Click a chunk's card the way an operator does — the card's own open button. */
  async function openCard(harness: RouterTestingHarness, chunkId: string): Promise<void> {
    const el = harness.fixture.nativeElement as HTMLElement;
    card(el, chunkId).querySelector<HTMLElement>('.card-open')?.click();
    await settle(harness.fixture);
  }

  it('shows the board loading state before the chunks read resolves, then the populated board', async () => {
    const harness = await RouterTestingHarness.create();
    TestBed.inject(Router).setUpLocationChangeListener();
    await harness.navigateByUrl('/board');
    harness.fixture.detectChanges();
    const el = harness.fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="board-loading"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="empty-state"]')).toBeNull();

    await settle(harness.fixture);

    expect(el.querySelector('[data-testid="board-loading"]')).toBeNull();
    expect(el.querySelectorAll('[data-testid="chunk-card"]').length).toBeGreaterThan(0);
  });

  it('renders the shared fleet board shell and the operator controls', async () => {
    const { el } = await open();

    expect(el.querySelector('app-board-shell')).toBeTruthy();
    expect(el.querySelector('[data-testid="board-shell"]')).toBeTruthy();
    // The one rail composes beside the board: runners, asks, gates, activity feed.
    expect(el.querySelector('[data-testid="runner-panel"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="questions-panel"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gates-panel"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="activity-panel"]')).toBeTruthy();
  });

  it('lays the board out as two columns, the ready queue among the board lanes', async () => {
    const { el } = await open();

    // The centre and the one rail are the columns of the main grid.
    const columns = el.querySelectorAll('.main > .col');
    expect(columns.length).toBe(2);
    expect(el.querySelector('app-board-shell')?.closest('.col')).toBe(columns[0]);
    expect(el.querySelector('[data-testid="runner-panel"]')?.closest('.col')).toBe(columns[1]);
    expect(el.querySelector('fleet-queue-panel')).toBeNull();
    expect(el.querySelector('[data-testid="queue-panel"]')).toBeNull();
  });

  it('stacks the activity feed under the asks in the right rail', async () => {
    const { el } = await open();

    const rail = el.querySelector('[data-testid="runner-panel"]')?.closest('.col');
    const activity = el.querySelector('app-activity-panel')!;
    const questions = el.querySelector('app-questions-panel')!;
    expect(activity.closest('.col')).toBe(rail);
    // Below the asks, not above them: runners → asks → activity.
    expect(questions.compareDocumentPosition(activity) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('flags only the chunks with an open decision with the gate marker, and lists them in the rail', async () => {
    const { el } = await open();

    expect(card(el, GATED).querySelector('[data-testid="chunk-gate"]')).not.toBeNull();
    // A parked chunk with an ask but no decision is not a gate.
    expect(card(el, ASKED).querySelector('[data-testid="chunk-gate"]')).toBeNull();
    expect(card(el, RUNNING).querySelector('[data-testid="chunk-gate"]')).toBeNull();
    expect(el.querySelectorAll('[data-testid="chunk-gate"]')).toHaveLength(1);
    expect(el.querySelector(`[data-testid="rail-gate"][data-chunk="${GATED}"]`)).not.toBeNull();
  });

  it('renders a ready chunk exactly once across the whole page', async () => {
    const { el } = await open();

    // One chunk, one place on the board, wherever its status puts it.
    expect(el.querySelectorAll(`[data-chunk="${READY}"]`)).toHaveLength(1);
    expect(card(el, READY).closest('[data-col]')?.getAttribute('data-col')).toBe('ready');
  });

  it('asks the queue for the strict gap a ready drop landed in at the top edge, with no lens', async () => {
    const { harness } = await open();

    const shell = harness.fixture.debugElement.query(By.css('app-board-shell')).componentInstance as BoardShell;
    shell.reposition.emit({ chunkId: READY_NEXT, afterChunkId: null, beforeChunkId: READY, list: 'ready' });
    await settle(harness.fixture);

    const calls = stub.forRoute('/api/queue/placement', 'POST');
    expect(calls).toHaveLength(1);
    const gap = { kind: 'gap', after_chunk_id: null, before_chunk_id: READY };
    expect(calls[0].body).toEqual({ chunk_id: READY_NEXT, placement: gap });
  });

  describe('under a project lens', () => {
    beforeEach(() => TestBed.overrideProvider(HUB_PROJECT_FILTER, { useValue: signal('alpha').asReadonly() }));

    it('asks each lane to land a drop between its visible neighbours, or beside the one at an edge', async () => {
      const { harness } = await open();
      const shell = harness.fixture.debugElement.query(By.css('app-board-shell')).componentInstance as BoardShell;

      shell.reposition.emit({ chunkId: RUNNING, afterChunkId: READY, beforeChunkId: READY_NEXT, list: 'ready' });
      shell.reposition.emit({ chunkId: READY_NEXT, afterChunkId: null, beforeChunkId: READY, list: 'ready' });
      shell.reposition.emit({ chunkId: READY, afterChunkId: READY_NEXT, beforeChunkId: null, list: 'ready' });
      shell.reposition.emit({ chunkId: BACKLOG_NEXT, afterChunkId: null, beforeChunkId: BACKLOG, list: 'notready' });
      await settle(harness.fixture);

      expect(stub.forRoute('/api/queue/placement', 'POST').map((call) => call.body)).toEqual([
        { chunk_id: RUNNING, placement: { kind: 'between', after_chunk_id: READY, before_chunk_id: READY_NEXT } },
        { chunk_id: READY_NEXT, placement: { kind: 'before', anchor_chunk_id: READY } },
        { chunk_id: READY, placement: { kind: 'after', anchor_chunk_id: READY_NEXT } },
      ]);
      expect(stub.forRoute('/api/backlog/placement', 'POST').map((call) => call.body)).toEqual([
        { chunk_id: BACKLOG_NEXT, placement: { kind: 'before', anchor_chunk_id: BACKLOG } },
      ]);
    });
  });

  describe('a cross-lane drop', () => {
    const laneIds = (el: HTMLElement, column: string): string[] =>
      [...el.querySelectorAll(`[data-col="${column}"] [data-testid="chunk-id"]`)].map((n) => n.textContent?.trim());
    const shellOf = (harness: RouterTestingHarness) =>
      harness.fixture.debugElement.query(By.css('app-board-shell')).componentInstance as BoardShell;

    it('demotes a READY card with the drop anchor and shows it in BACKLOG while pending', async () => {
      const pendingPost = deferred<ReturnType<typeof chunkSummary>>();
      stub.restore();
      stub = stubHubClient({
        ...hubRoutes(),
        'POST /api/chunks/{chunk_id}/demote': (_request, { chunk_id }) =>
          chunk_id === READY ? pendingPost.promise : CHUNK(chunk_id, 'not_ready'),
      });
      const { el, harness } = await open();

      shellOf(harness).laneMove.emit({ chunkId: READY, afterChunkId: BACKLOG, from: 'ready', to: 'notready' });
      await new Promise((resolve) => setTimeout(resolve, 0));
      harness.fixture.detectChanges();

      expect(stub.forRoute(`/api/chunks/${READY}/demote`, 'POST')[0].body).toEqual({ after_chunk_id: BACKLOG });
      expect(laneIds(el, 'notready')).toEqual([compactRef(BACKLOG), compactRef(READY), compactRef(BACKLOG_NEXT)]);
      expect(laneIds(el, 'ready')).toEqual([compactRef(READY_NEXT)]);
      pendingPost.resolve(CHUNK(READY, 'not_ready'));
      await settle(harness.fixture);
    });

    it('promotes a BACKLOG card to the head of READY with the top placement', async () => {
      const { harness } = await open();

      shellOf(harness).laneMove.emit({ chunkId: BACKLOG, afterChunkId: null, from: 'notready', to: 'ready' });
      await settle(harness.fixture);

      expect(stub.forRoute(`/api/chunks/${BACKLOG}/promote`, 'POST').map((call) => call.body)).toEqual([{ to_top: true }]);
    });

    it('reverts the card and reports the refusal inline when the demote fails', async () => {
      stub.restore();
      stub = stubHubClient({
        ...hubRoutes(),
        'POST /api/chunks/{chunk_id}/demote': (_request, { chunk_id }) =>
          chunk_id === READY ? stubError(409, { detail: 'chunk is running, not demotable' }) : CHUNK(chunk_id, 'not_ready'),
      });
      const { el, harness } = await open();

      shellOf(harness).laneMove.emit({ chunkId: READY, afterChunkId: null, from: 'ready', to: 'notready' });
      await settle(harness.fixture);

      expect(el.querySelector('[data-testid="board-action-error"]')?.textContent).toBe('chunk is running, not demotable');
      expect(card(el, READY).closest('[data-col]')?.getAttribute('data-col')).toBe('ready');
    });
  });

  /*
   * The BACKLOG lane's reorder wiring, reading `GET /api/backlog` and writing
   * `POST /api/backlog/placement` instead of the queue's own routes
   * (`bzh:ranking-is-per-list`) — the read gated on `fleet:view`, the reorder on `queue:reorder`.
   */
  describe('the BACKLOG lane', () => {
    it('renders the backlog in its own hub order, in the notready column', async () => {
      const { el } = await open();

      expect(el.querySelectorAll(`[data-chunk="${BACKLOG}"]`)).toHaveLength(1);
      expect(card(el, BACKLOG).closest('[data-col]')?.getAttribute('data-col')).toBe('notready');
      const ids = [...el.querySelectorAll('[data-col="notready"] [data-testid="chunk-id"]')].map((n) =>
        n.textContent?.trim(),
      );
      expect(ids).toEqual([compactRef(BACKLOG), compactRef(BACKLOG_NEXT)]);
    });

    it("routes a backlog reposition to its own endpoint, not the queue's", async () => {
      const { harness } = await open();

      const shell = harness.fixture.debugElement.query(By.css('app-board-shell')).componentInstance as BoardShell;
      shell.reposition.emit({ chunkId: BACKLOG_NEXT, afterChunkId: BACKLOG, beforeChunkId: null, list: 'notready' });
      await settle(harness.fixture);

      const backlogCalls = stub.forRoute('/api/backlog/placement', 'POST');
      expect(backlogCalls).toHaveLength(1);
      const gap = { kind: 'gap', after_chunk_id: BACKLOG, before_chunk_id: null };
      expect(backlogCalls[0].body).toEqual({ chunk_id: BACKLOG_NEXT, placement: gap });
      // Never the ready queue's route.
      expect(stub.forRoute('/api/queue/placement', 'POST')).toHaveLength(0);
    });

    it('reads the backlog, but withholds its drag list and grip, for a guest with only fleet:view', async () => {
      stub.restore();
      stub = stubHubClient(hubRoutes({ ...OPERATOR_ME_RESPONSE, permissions: ['fleet:view'] }));
      const { el } = await open();
      expect(stub.forRoute('/api/backlog', 'GET')).toHaveLength(1);
      expect(el.querySelector('[data-testid="board-reorder-grip"]')).toBeNull();
    });

    it('never reads the backlog without fleet:view', async () => {
      // Everything but fleet:view, so queue:reorder alone does not arm the read.
      const restrictedMe = { ...OPERATOR_ME_RESPONSE, permissions: OPERATOR_ME_RESPONSE.permissions.filter((p) => p !== 'fleet:view') };
      stub.restore();
      stub = stubHubClient(hubRoutes(restrictedMe));
      const { el } = await open();

      // The read itself never fires — not a fired-then-discarded 403.
      expect(stub.forRoute('/api/backlog', 'GET')).toHaveLength(0);
      // A withheld read withholds only the order, not the chunk's card.
      expect(el.querySelectorAll(`[data-chunk="${BACKLOG}"]`)).toHaveLength(1);
      // No error surfaces anywhere on the board from the withheld read.
      expect(el.querySelector('[data-testid="board-error"]')).toBeNull();
    });
  });

  describe('a chunk with a pending delete is hidden from the board', () => {
    /** `ChunkDetail`'s dock owns and fires the delete mutation, not `BoardPage` — a
     * `mutationKey`-scoped read is exactly what lets this list surface see another
     * component's in-flight mutation without owning it, so this fires it from the same
     * root injector rather than through `BoardPage` itself. */
    function fireDeleteFrom(harness: RouterTestingHarness, chunkId: string): { resolve: () => void } {
      const injector = TestBed.inject(EnvironmentInjector);
      const mutation = runInInjectionContext(injector, () => injectDeleteChunkMutation());
      const queryClient = TestBed.inject(QueryClient);
      let resolveInvalidate!: () => void;
      vi.spyOn(queryClient, 'invalidateQueries').mockReturnValue(
        new Promise<void>((resolve) => (resolveInvalidate = resolve)),
      );
      mutation.mutate({ chunkId });
      return { resolve: resolveInvalidate };
    }

    it('drops the row while its delete is pending, and restores it once the delete settles', async () => {
      const { el, harness } = await open();
      expect(card(el, BACKLOG)).toBeTruthy();

      const { resolve } = fireDeleteFrom(harness, BACKLOG);
      await new Promise((r) => setTimeout(r, 0));
      harness.fixture.detectChanges();

      expect(() => card(el, BACKLOG)).toThrow();

      resolve();
      await settle(harness.fixture);
      expect(card(el, BACKLOG)).toBeTruthy();
    });

    it('restores the row when the delete is rejected', async () => {
      stub.restore();
      stub = stubHubClient({
        ...hubRoutes(),
        'DELETE /api/chunks/{chunk_id}': (_request, { chunk_id }) =>
          chunk_id === BACKLOG ? stubError(409, { detail: 'chunk has dependents' }) : { chunk_id },
      });
      const { el, harness } = await open();

      const injector = TestBed.inject(EnvironmentInjector);
      const mutation = runInInjectionContext(injector, () => injectDeleteChunkMutation());
      mutation.mutate({ chunkId: BACKLOG });
      await settle(harness.fixture);

      expect(card(el, BACKLOG)).toBeTruthy();
    });
  });

  describe('drag reorder renders the requested position while pending', () => {
    /** The chunk ids rendered in a lane, top to bottom. */
    const laneIds = (el: HTMLElement, column: string): string[] =>
      [...el.querySelectorAll(`[data-col="${column}"] [data-testid="chunk-id"]`)].map((n) => n.textContent?.trim());

    it('renders the requested position before the POST returns', async () => {
      const pendingPost = deferred<{ entries: ReturnType<typeof queuePeekEntry>[] }>();
      stub.restore();
      stub = stubHubClient({ ...hubRoutes(), 'POST /api/queue/placement': () => pendingPost.promise });
      const { el, harness } = await open();
      const shell = harness.fixture.debugElement.query(By.css('app-board-shell')).componentInstance as BoardShell;

      shell.reposition.emit({ chunkId: READY_NEXT, afterChunkId: null, beforeChunkId: READY, list: 'ready' });
      await new Promise((resolve) => setTimeout(resolve, 0));
      harness.fixture.detectChanges();

      expect(stub.forRoute('/api/queue/placement', 'POST')).toHaveLength(1);
      expect(laneIds(el, 'ready')).toEqual([compactRef(READY_NEXT), compactRef(READY)]);

      pendingPost.resolve({ entries: [] });
      await settle(harness.fixture);
    });

    it('renders the READY lane in its requested order while the reposition is pending, reverting once it settles', async () => {
      const { el, harness } = await open();
      const queryClient = TestBed.inject(QueryClient);
      let resolveInvalidate!: () => void;
      vi.spyOn(queryClient, 'invalidateQueries').mockReturnValue(
        new Promise<void>((resolve) => (resolveInvalidate = resolve)),
      );

      const shell = harness.fixture.debugElement.query(By.css('app-board-shell')).componentInstance as BoardShell;
      shell.reposition.emit({ chunkId: READY_NEXT, afterChunkId: null, beforeChunkId: READY, list: 'ready' });
      await new Promise((resolve) => setTimeout(resolve, 0));
      harness.fixture.detectChanges();

      // READY_NEXT requested the very top, ahead of the real queue order (READY first).
      expect(laneIds(el, 'ready')).toEqual([compactRef(READY_NEXT), compactRef(READY)]);

      resolveInvalidate();
      await settle(harness.fixture);

      // Settled with the fixture's queue read unchanged (a static stub, no real reorder):
      // the override is gone and the lane renders its last real order again.
      expect(laneIds(el, 'ready')).toEqual([compactRef(READY), compactRef(READY_NEXT)]);
    });

    it("keeps the second drag in place while the first drag's refresh lands", async () => {
      const { el, harness } = await open();
      const queryClient = TestBed.inject(QueryClient);
      const refreshResolvers: (() => void)[] = [];
      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries').mockImplementation(
        () => new Promise<void>((resolve) => refreshResolvers.push(resolve)),
      );
      const shell = harness.fixture.debugElement.query(By.css('app-board-shell')).componentInstance as BoardShell;

      shell.reposition.emit({ chunkId: READY_NEXT, afterChunkId: null, beforeChunkId: READY, list: 'ready' });
      await new Promise((resolve) => setTimeout(resolve, 0));
      shell.reposition.emit({ chunkId: READY, afterChunkId: null, beforeChunkId: READY_NEXT, list: 'ready' });
      await new Promise((resolve) => setTimeout(resolve, 0));
      harness.fixture.detectChanges();

      expect(laneIds(el, 'ready')).toEqual([compactRef(READY), compactRef(READY_NEXT)]);
      expect(invalidateSpy).toHaveBeenCalledTimes(2);

      // A's response carries A's order and predates B's write. B's later override
      // must continue to win while B waits to start its own refresh.
      queryClient.setQueryData(lensedKey(hubQueueKey, null), [
        { chunk_id: READY_NEXT, graph_id: 'gr_1', position: 0, work_refs: [] },
        { chunk_id: READY, graph_id: 'gr_1', position: 1, work_refs: [] },
      ]);
      refreshResolvers.splice(0).forEach((resolve) => resolve());
      await new Promise((resolve) => setTimeout(resolve, 0));
      harness.fixture.detectChanges();

      expect(invalidateSpy).toHaveBeenCalledTimes(4);
      expect(laneIds(el, 'ready')).toEqual([compactRef(READY), compactRef(READY_NEXT)]);

      // B's own response now confirms B's order and retires its override.
      queryClient.setQueryData(lensedKey(hubQueueKey, null), [
        { chunk_id: READY, graph_id: 'gr_1', position: 0, work_refs: [] },
        { chunk_id: READY_NEXT, graph_id: 'gr_1', position: 1, work_refs: [] },
      ]);
      refreshResolvers.splice(0).forEach((resolve) => resolve());
      await settle(harness.fixture);

      expect(laneIds(el, 'ready')).toEqual([compactRef(READY), compactRef(READY_NEXT)]);
    });

    it('explains a placement conflict, refetches the lane and sends no second request', async () => {
      stub.restore();
      stub = stubHubClient({
        ...hubRoutes(),
        'POST /api/queue/placement': () =>
          stubError(409, { type: 'urn:blizzard:problem:placement-gap-not-adjacent', detail: 'no longer adjacent' }),
      });
      const { el, harness } = await open();
      const queueReads = stub.forRoute('/api/queue', 'GET').length;

      const shell = harness.fixture.debugElement.query(By.css('app-board-shell')).componentInstance as BoardShell;
      shell.reposition.emit({ chunkId: READY_NEXT, afterChunkId: null, beforeChunkId: READY, list: 'ready' });
      await settle(harness.fixture);

      expect(stub.forRoute('/api/queue/placement', 'POST')).toHaveLength(1);
      expect(stub.forRoute('/api/queue', 'GET').length).toBeGreaterThan(queueReads);
      expect(el.querySelector('[data-testid="board-action-error"]')?.textContent).toBe('no longer adjacent');
      expect(laneIds(el, 'ready')).toEqual([compactRef(READY), compactRef(READY_NEXT)]);
    });

    it('reverts the BACKLOG lane to its prior order when the reposition is rejected', async () => {
      stub.restore();
      stub = stubHubClient({ ...hubRoutes(), 'POST /api/backlog/placement': () => stubError(409, { detail: 'stale anchor' }) });
      const { el, harness } = await open();

      const shell = harness.fixture.debugElement.query(By.css('app-board-shell')).componentInstance as BoardShell;
      shell.reposition.emit({ chunkId: BACKLOG_NEXT, afterChunkId: null, beforeChunkId: BACKLOG, list: 'notready' });
      await settle(harness.fixture);

      expect(laneIds(el, 'notready')).toEqual([compactRef(BACKLOG), compactRef(BACKLOG_NEXT)]);
      expect(el.querySelector('[data-testid="board-action-error"]')?.textContent).toBe('stale anchor');
    });
  });

  it('keeps chunk detail mounted under the board, closed until a chunk is selected', async () => {
    const { el, harness } = await open();

    // Nothing selected: the dock is already mounted, stacked under the board inside the
    // centre column, but closed — it takes no room, so the board runs the column's height.
    const dockBefore = el.querySelector('app-chunk-detail.dock');
    expect(dockBefore).toBeTruthy();
    expect(dockBefore?.closest('.col')).toBe(el.querySelector('app-board-shell')?.closest('.col'));
    expect(dockBefore?.classList).toContain('closed');
    expect(el.querySelector('app-chunk-detail-panel')).toBeNull();

    // Selecting a card opens and fills the SAME dock element — the layout gains no node.
    await openCard(harness, RUNNING);

    expect(el.querySelector('app-chunk-detail.dock')).toBe(dockBefore);
    expect(dockBefore?.classList).not.toContain('closed');
    expect(el.querySelector('app-chunk-detail-panel')).toBeTruthy();
  });

  it('opens a chunk from an ask in the right rail', async () => {
    const { el, harness } = await open();

    // An ask names a chunk nobody has selected; activating it fills the same dock the
    // board cards fill, which is where the answer is given.
    expect(el.querySelector('app-chunk-detail-panel')).toBeNull();
    harness.fixture.debugElement.query(By.css('app-questions-panel')).componentInstance.selectChunk.emit(ASKED);
    await settle(harness.fixture);

    expect(el.querySelector('app-chunk-detail-panel')).toBeTruthy();
  });

  describe('the URL drives selection', () => {
    it('hydrates the selection from the URL on load, no click — a shareable, refresh-safe link', async () => {
      const { el } = await open(`/board?chunk=${RUNNING}`);

      // The dock is open on the URL's chunk straight away, and its card reads as selected…
      expect(el.querySelector('app-chunk-detail-panel')).toBeTruthy();
      expect(card(el, RUNNING).classList.contains('selected')).toBe(true);
      expect(card(el, ASKED).classList.contains('selected')).toBe(false);
      // …and hydration is a pure read: nothing rewrote the URL.
      expect(TestBed.inject(Router).url).toBe(`/board?chunk=${RUNNING}`);
    });

    it('writes the selection into the URL when a card is clicked — a param merge, no reload', async () => {
      const { el, harness } = await open();

      await openCard(harness, RUNNING);

      expect(TestBed.inject(Router).url).toBe(`/board?chunk=${RUNNING}`);
      // A query-param navigation, not a route swap: the same page is still mounted.
      expect(el.querySelector('app-board-shell')).toBeTruthy();
      expect(card(el, RUNNING).classList.contains('selected')).toBe(true);
    });

    it('drops ?step= when a different chunk is selected', async () => {
      const { harness } = await open(`/board?chunk=${RUNNING}&step=lease_1`);

      await openCard(harness, ASKED);

      expect(TestBed.inject(Router).url).toBe(`/board?chunk=${ASKED}`);
    });

    it('does not navigate when the current chunk is selected again, keeping its ?step=', async () => {
      const { harness } = await open(`/board?chunk=${RUNNING}&step=lease_1`);

      await openCard(harness, RUNNING);

      expect(TestBed.inject(Router).url).toBe(`/board?chunk=${RUNNING}&step=lease_1`);
    });

    it('writes the same param when an ask in the right rail opens its chunk', async () => {
      const { el, harness } = await open();

      harness.fixture.debugElement.query(By.css('app-questions-panel')).componentInstance.selectChunk.emit(ASKED);
      await settle(harness.fixture);

      expect(TestBed.inject(Router).url).toBe(`/board?chunk=${ASKED}`);
      expect(card(el, ASKED).classList.contains('selected')).toBe(true);
    });

    it('clears the param when the dock is dismissed', async () => {
      const { el, harness } = await open(`/board?chunk=${RUNNING}`);

      harness.fixture.debugElement.query(By.css('app-chunk-detail')).componentInstance.dismiss.emit();
      await settle(harness.fixture);

      expect(TestBed.inject(Router).url).toBe('/board');
      expect(el.querySelector('[data-testid="chunk-detail-empty"]')?.textContent).toContain('SELECT');
    });

    it('closes the dock on Escape, as its close button does', async () => {
      const { el, harness } = await open(`/board?chunk=${RUNNING}`);

      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      await settle(harness.fixture);

      expect(TestBed.inject(Router).url).toBe('/board');
      expect(el.querySelector('[data-testid="chunk-detail-empty"]')?.textContent).toContain('SELECT');
    });

    it('leaves the dock open on an Escape something else owns — a field being typed in, or a handler that took it', async () => {
      const { harness } = await open(`/board?chunk=${RUNNING}`);
      const field = document.createElement('input');
      document.body.append(field);
      try {
        field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
        const taken = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
        taken.preventDefault();
        document.dispatchEvent(taken);
        await settle(harness.fixture);
      } finally {
        field.remove();
      }

      expect(TestBed.inject(Router).url).toBe(`/board?chunk=${RUNNING}`);
    });

    it('merges into the URL, leaving query params it does not own alone', async () => {
      const { harness } = await open('/board?lane=running');

      await openCard(harness, RUNNING);

      expect(TestBed.inject(Router).url).toBe(`/board?lane=running&chunk=${RUNNING}`);
    });

    it('degrades a chunk id that no longer exists to no-selection, leaving the URL untouched', async () => {
      const { el } = await open(`/board?chunk=${GONE}`);

      // The board renders its normal no-selection state rather than erroring…
      expect(el.querySelector('[data-testid="chunk-detail-empty"]')?.textContent).toContain('SELECT A CHUNK');
      expect(el.querySelectorAll('[data-testid="chunk-card"].selected').length).toBe(0);
      // …the link's own detail read 404s, so nothing admits the chunk…
      expect(stub.forRoute(`/api/chunks/${GONE}`, 'GET').length).toBeGreaterThan(0);
      // …and the board never rewrote the URL to "correct" it.
      expect(TestBed.inject(Router).url).toBe(`/board?chunk=${GONE}`);
    });

    it('opens a linked chunk the windowed list does not carry once its detail read resolves', async () => {
      const OLD_DONE = 'ch_01KXKVVF1J3D6H6VYZ3XYNOLD1';
      const { el } = await open(`/board?chunk=${OLD_DONE}`);

      expect(el.querySelector('[data-testid="chunk-detail-empty"]')).toBeNull();
      expect(stub.forRoute(`/api/chunks/${OLD_DONE}`, 'GET').length).toBeGreaterThan(0);
    });

    it('sends board_window=true on every list page and counts DONE by its window, its all-time total in the head\'s title', async () => {
      const { el } = await open();

      const listReads = stub.forRoute('/api/chunks', 'GET');
      expect(listReads.length).toBeGreaterThan(0);
      expect(JSON.stringify(listReads)).toContain('board_window');
      expect(el.querySelector('[data-col="done"] .n')?.textContent?.trim()).toBe(String(el.querySelectorAll('[data-col="done"] [data-testid="chunk-card"]').length));
      expect(el.querySelector('[data-col="done"] .b-col-head')?.getAttribute('title')).toContain('40 all time');
    });

    it('back and forward walk the selection history', async () => {
      const { el, harness } = await open();

      await openCard(harness, RUNNING);
      await openCard(harness, ASKED);
      expect(TestBed.inject(Router).url).toBe(`/board?chunk=${ASKED}`);

      // Back returns to the previously selected chunk, and the dock follows the URL.
      TestBed.inject(Location).back();
      await settle(harness.fixture);
      expect(TestBed.inject(Router).url).toBe(`/board?chunk=${RUNNING}`);
      expect(card(el, RUNNING).classList.contains('selected')).toBe(true);
      expect(card(el, ASKED).classList.contains('selected')).toBe(false);

      // Forward walks it again.
      TestBed.inject(Location).forward();
      await settle(harness.fixture);
      expect(TestBed.inject(Router).url).toBe(`/board?chunk=${ASKED}`);
      expect(card(el, ASKED).classList.contains('selected')).toBe(true);
    });
  });
});
