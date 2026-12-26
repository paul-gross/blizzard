import { ChangeDetectionStrategy, Component, afterRenderEffect, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, QueryObserver, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { vi } from 'vitest';

import { chunkTranscriptSegmentKey, chunkTranscriptsKey } from 'fleet/core';
import {
  EVENT_SOURCE_FACTORY,
  HUB_EVENT_STREAM_URL,
  INVALIDATION_COALESCE_WINDOW_MS,
  type EventSourceFactory,
  type FleetEventSource,
  hubEventStreamUrl,
} from 'fleet/sse';
import { settle, stubHubClient } from 'fleet/testing';
import { HUB_PROJECT_FILTER } from '../project-filter';
import { hubBoardChunkWorkItemsKey, hubChunksKey, hubDecisionsKey, hubWorkItemsBatchKey } from '../query-keys';
import { injectBoardWorkItemsQuery } from '../work-items/board-work-items.query';
import { HubLiveUpdates } from './hub-live-updates';

/** A board reading one chunk's work items through the real query, so its cache entries carry the query's own `meta`. */
@Component({ selector: 'app-test-work-items-board', changeDetection: ChangeDetectionStrategy.OnPush, template: '' })
class WorkItemsBoard {
  readonly workItems = injectBoardWorkItemsQuery(() => ['ch_a'], () => []);
}

/** EventSource stand-in with named-listener support — jsdom ships none. */
class FakeEventSource {
  static readonly instances: FakeEventSource[] = [];
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  private readonly listeners = new Map<string, (event: MessageEvent) => void>();

  constructor(readonly url: string) {
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, handler: (event: MessageEvent) => void): void {
    this.listeners.set(type, handler);
  }

  open(): void {
    this.readyState = 1;
    this.onopen?.();
  }

  emitNamed(type: string, data: string, lastEventId = ''): void {
    this.listeners.get(type)?.({ data, lastEventId } as MessageEvent);
  }

  hardError(): void {
    this.readyState = 2;
    this.onerror?.();
  }

  close(): void {
    this.readyState = 2;
  }
}

describe('HubLiveUpdates', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    // Fake timers throughout: dispatch's coalescing window is a real
    // setTimeout, so every test that emits a frame and checks invalidateQueries needs
    // to advance past it.
    vi.useFakeTimers();
    FakeEventSource.instances.length = 0;
    queryClient = new QueryClient();
    const factory: EventSourceFactory = (url) => new FakeEventSource(url) as unknown as FleetEventSource;
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(queryClient),
        { provide: EVENT_SOURCE_FACTORY, useValue: factory },
      ],
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('does not record or invalidate for a malformed raw payload', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const live = TestBed.inject(HubLiveUpdates);
    FakeEventSource.instances[0].emitNamed('chunk-changed', 'not json');
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);
    expect(live.log()).toEqual([]);
    expect(invalidate).not.toHaveBeenCalled();
  });

  it('invalidates the fleet list, the chunk detail, the queue, the fleet spend read, the events feed, and the env timeline\'s live reads on a chunk-changed event', () => {
    // Rationale: chunkChangedKeys in hub-live-updates.ts.
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_live', status: 'running' }), '1');
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toContainEqual(['hub', 'chunks']);
    expect(keys).toContainEqual(['hub', 'queue']);
    expect(keys).toContainEqual(['hub', 'config', 'urgencies']);
    expect(keys).toContainEqual(['hub', 'chunk', 'ch_live']);
    expect(keys).toContainEqual(['hub', 'fleet-spend']);
    expect(keys).toContainEqual(['hub', 'events']);
    expect(keys).toContainEqual(['hub', 'env-timeline', 'live']);
  });

  it('invalidates the questions and decisions rails when a chunk-changed frame is flagged terminal', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    // The status is deliberately live: the rails follow the hub's `terminal` judgment, not the status value.
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_live', status: 'running', terminal: true }), '1');
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toContainEqual(['hub', 'questions']);
    expect(keys).toContainEqual(['hub', 'decisions']);
  });

  it.each(['stopped', 'done'])('leaves the questions and decisions rails alone on an unflagged chunk-changed frame (%s)', (status) => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_live', status, terminal: false }), '1');
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).not.toContainEqual(['hub', 'questions']);
    expect(keys).not.toContainEqual(['hub', 'decisions']);
  });

  it.each([
    ['deleted', true],
    ['node-completed', false],
  ])('invalidates the activity backfill only on a chunk-changed frame that deletes the chunk (%s)', (cause, stales) => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_live', status: 'stopped', cause }), '1');
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    if (stales) expect(keys).toContainEqual(['hub', 'activity']);
    else expect(keys).not.toContainEqual(['hub', 'activity']);
  });

  it('collapses duplicate keys from multiple frames in one window into a single invalidation (issue #310)', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    // Two runner-changed frames in the same window both stale ['hub', 'runners'].
    source.emitNamed('runner-changed', JSON.stringify({ runner_id: 'rn_1', kind: 'paused' }));
    source.emitNamed('runner-changed', JSON.stringify({ runner_id: 'rn_2', kind: 'resumed' }));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const registryHits = invalidate.mock.calls.filter((call) => call[0]?.queryKey?.[1] === 'runners');
    expect(registryHits).toHaveLength(1);
  });

  it('collapses 100 frames within one second into one invalidation per key', () => {
    expect(INVALIDATION_COALESCE_WINDOW_MS).toBe(1000);
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const source = FakeEventSource.instances[0];
    source.open();

    for (let i = 0; i < 100; i++) {
      source.emitNamed('queue-changed', JSON.stringify({}));
      vi.advanceTimersByTime(9);
    }
    expect(invalidate).not.toHaveBeenCalled();
    vi.advanceTimersByTime(100);
    expect(invalidate.mock.calls.filter((call) => call[0]?.queryKey?.[1] === 'queue')).toHaveLength(1);
  });

  it('flushes a continuous stream once per elapsed second without extending the first window', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const source = FakeEventSource.instances[0];
    source.open();

    for (let second = 1; second <= 3; second++) {
      for (let tenth = 0; tenth < 10; tenth++) {
        source.emitNamed('queue-changed', JSON.stringify({}));
        vi.advanceTimersByTime(100);
      }
      expect(invalidate.mock.calls.filter((call) => call[0]?.queryKey?.[1] === 'queue')).toHaveLength(second);
    }
  });

  it('does not abort an active query refetch when a frame flushes', async () => {
    queryClient.setQueryData(['hub', 'queue'], 'cached');
    let resolveRead!: (value: string) => void;
      const queryFn = vi.fn(({ signal }: { signal: AbortSignal }) => {
      signal.addEventListener('abort', aborted);
      return new Promise<string>((resolve) => { resolveRead = resolve; });
    });
    const aborted = vi.fn();
    const observer = new QueryObserver(queryClient, { queryKey: ['hub', 'queue'], queryFn });
    const unsubscribe = observer.subscribe(vi.fn());
    try {
      expect(queryFn).toHaveBeenCalledTimes(1);
      expect(observer.getCurrentResult().isFetching).toBe(true);
      expect(observer.getCurrentResult().data).toBe('cached');
      const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
      TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
      const source = FakeEventSource.instances[0];
      source.open();
      source.emitNamed('queue-changed', JSON.stringify({}));
      vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

      expect(aborted).not.toHaveBeenCalled();
      expect(queryFn).toHaveBeenCalledTimes(1);
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['hub', 'queue'] }, { cancelRefetch: false });
      resolveRead('stale');
      await vi.waitFor(() => expect(queryFn).toHaveBeenCalledTimes(2));
      resolveRead('ready');
      await vi.waitFor(() => expect(observer.getCurrentResult().data).toBe('ready'));
      expect(aborted).not.toHaveBeenCalled();
    } finally {
      unsubscribe();
    }
  });

  it('refreshes an initial events read that overlaps a newly logged event', async () => {
    let resolveRead!: (value: string[]) => void;
    const queryFn = vi.fn(() => new Promise<string[]>((resolve) => { resolveRead = resolve; }));
    const observer = new QueryObserver(queryClient, { queryKey: ['hub', 'events', null], queryFn });
    const unsubscribe = observer.subscribe(vi.fn());
    try {
      TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
      const source = FakeEventSource.instances[0];
      source.open();
      source.emitNamed('event-logged', JSON.stringify({ kind: 'worker-lost' }));
      vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);
      expect(queryFn).toHaveBeenCalledTimes(1);
      resolveRead(['old']);
      await vi.waitFor(() => expect(queryFn).toHaveBeenCalledTimes(2));
      resolveRead(['old', 'new']);
      await vi.waitFor(() => expect(observer.getCurrentResult().data).toEqual(['old', 'new']));
    } finally { unsubscribe(); }
  });

  it('preserves distinct keys from different frames in the same window (issue #310)', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('queue-changed', JSON.stringify({}));
    source.emitNamed('runner-changed', JSON.stringify({ runner_id: 'rn_1', kind: 'paused' }));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toContainEqual(['hub', 'queue']);
    expect(keys).toContainEqual(['hub', 'config', 'urgencies']);
    expect(keys).toContainEqual(['hub', 'backlog']);
    expect(keys).toContainEqual(['hub', 'runners']);
    expect(keys).toContainEqual(['hub', 'hosts']);
    expect(keys).toContainEqual(['hub', 'env-timeline', 'live']);
    expect(keys).toHaveLength(6);
  });

  it('flushes a lone event within the coalesce window bound on an otherwise quiet stream (issue #310)', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('queue-changed', JSON.stringify({}));

    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS - 1);
    expect(invalidate).not.toHaveBeenCalled();

    vi.advanceTimersByTime(1);
    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toContainEqual(['hub', 'queue']);
    expect(keys).toContainEqual(['hub', 'backlog']);
  });

  it('refetches the transcript-segment index but not an already-fetched final segment’s content on chunk-changed (review:F6)', () => {
    // The index genuinely changes as a chunk's steps progress, so it stays under the
    // `hub/chunk/<id>` prefix a chunk-changed event invalidates. A `final` segment's own
    // content is immutable, and the (chunkId, segmentId) pair already identifies it
    // uniquely — nesting it under the same prefix meant every SSE event on the chunk
    // re-decompressed an already-rendered segment for no reason, defeating this query's
    // own `refetchInterval: false`. Populate the cache with real entries at both keys and
    // assert on TanStack's actual prefix-match invalidation, not just call arguments.
    queryClient.setQueryData(chunkTranscriptsKey('hub', 'ch_live'), { chunk_id: 'ch_live', segments: [] });
    queryClient.setQueryData(chunkTranscriptSegmentKey('hub', 'ch_live', 'sg_1', true), { segment_id: 'sg_1' });
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_live', status: 'running' }), '1');
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    expect(queryClient.getQueryState(chunkTranscriptsKey('hub', 'ch_live'))?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(chunkTranscriptSegmentKey('hub', 'ch_live', 'sg_1', true))?.isInvalidated).toBe(false);
  });

  it('also refetches an open (non-final) segment’s content on chunk-changed (review:F2)', () => {
    // An operator watching a live step needs its content to keep refreshing — a segment
    // the caller hasn't resolved as `final` yet (or has resolved as still open) stays
    // under the `hub/chunk/<id>` prefix so the same signal that refetches the index also
    // refetches it, rather than freezing until an SSE reconnect's blanket invalidation.
    queryClient.setQueryData(chunkTranscriptSegmentKey('hub', 'ch_live', 'sg_2', false), { segment_id: 'sg_2' });
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_live', status: 'running' }), '1');
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    expect(queryClient.getQueryState(chunkTranscriptSegmentKey('hub', 'ch_live', 'sg_2', false))?.isInvalidated).toBe(true);
  });

  it('invalidates the events feed, and that chunk when named, on an event-logged frame', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed(
      'event-logged',
      JSON.stringify({ severity: 'critical', kind: 'escalation-opened', chunk_id: 'ch_live', runner_id: 'rn_1' }),
      '1',
    );
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toContainEqual(['hub', 'events']);
    expect(keys).toContainEqual(['hub', 'chunk', 'ch_live']);
  });

  it.each(['decision-opened', 'decision-resolved'])(
    'invalidates the fleet-wide open-decision list, the fleet list, and that chunk on %s',
    (type) => {
      const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
      TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

      const source = FakeEventSource.instances[0];
      source.open();
      source.emitNamed(type, JSON.stringify({ chunk_id: 'ch_gate', decision_id: 'dc_1' }), '1');
      vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

      const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
      expect(keys).toContainEqual(hubDecisionsKey);
      expect(keys).toContainEqual(['hub', 'chunks']);
      expect(keys).toContainEqual(['hub', 'chunk', 'ch_gate']);
    },
  );

  it('re-reads a chunk on a chunk-changed frame whose status did not move (issue #165)', () => {
    // The client half of the delivery trail's live refresh. `answer.delivered` moves no
    // derived status, so its `chunk-changed` frame repeats the status the board already
    // shows — and this is exactly why the trail needs no event type of its own: dispatch
    // keys off the frame *arriving*, never off the status value differing from the last
    // one, so the chunk read is staled and the dock re-reads the delivered question.
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_live', status: 'running' }), '1');
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);
    invalidate.mockClear();
    // The same status a second time — what a delivery on a running chunk actually sends.
    // A separate window from the first flush, so this frame's keys are not swallowed
    // by the earlier flush's dedup.
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_live', status: 'running' }), '2');
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toContainEqual(['hub', 'chunk', 'ch_live']);
  });

  it('re-reads the registry on a runner-changed event and both order reads on queue-changed', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('runner-changed', JSON.stringify({ runner_id: 'rn_1', kind: 'paused', by: 'alice' }));
    // A backlog reorder fires the same event as a ready-queue one — no distinct
    // payload key (bzh:ranking-is-per-list) — so both cached orders invalidate.
    source.emitNamed('queue-changed', JSON.stringify({}));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toContainEqual(['hub', 'runners']);
    expect(keys).toContainEqual(['hub', 'queue']);
    expect(keys).toContainEqual(['hub', 'backlog']);
  });

  it.each([
    ['queue-changed', [['hub', 'queue'], ['hub', 'backlog'], ['hub', 'config', 'urgencies']]],
    ['runner-changed', [['hub', 'runners'], ['hub', 'hosts'], ['hub', 'env-timeline', 'live']]],
  ])('invalidates exactly its own reads on %s', (event, expected) => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed(event, JSON.stringify({ runner_id: 'rn_1', kind: 'heartbeat' }));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);
    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(new Set(keys.map((k) => JSON.stringify(k)))).toEqual(new Set(expected.map((k) => JSON.stringify(k))));
  });

  it('re-reads the registry on every runner-changed kind, including the muted ones', () => {
    // Muting is the *feed's* concern only. The liveness column refreshes off
    // the heartbeat flood, so a mute that reached dispatch would freeze it. Each kind is
    // emitted in its own coalesce window (coalescing collapses same-window duplicates),
    // so a per-kind flush still shows up as its own invalidation here.
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('runner-changed', JSON.stringify({ runner_id: 'rn_1', kind: 'registered' }));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);
    source.emitNamed('runner-changed', JSON.stringify({ runner_id: 'rn_1', kind: 'heartbeat' }));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const registryHits = invalidate.mock.calls.filter((call) => call[0]?.queryKey?.[1] === 'runners');
    expect(registryHits).toHaveLength(2);
  });

  it('admits exactly the activity runner kinds into the event feed', () => {
    // Only the kinds the hub's activity read backfills belong in the ring: anything else
    // vanishes on reload, and heartbeat-rate frames would evict events an operator wants.
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const live = TestBed.inject(HubLiveUpdates);

    const source = FakeEventSource.instances[0];
    source.open();
    const admitted = ['paused', 'resumed', 'locally-paused', 'locally-resumed'];
    const muted = ['added', 'registered', 'heartbeat', 'external-usage', 'retired', 'reinstated', 'token-revoked'];
    for (const kind of [...admitted, ...muted]) {
      source.emitNamed('runner-changed', JSON.stringify({ runner_id: 'rn_1', kind }));
    }
    source.emitNamed('runner-changed', JSON.stringify({ runner_id: 'rn_1' }));

    expect(live.log().map((e) => e.data.runner_kind)).toEqual(admitted);
  });

  it('keeps an added runner out of the event feed but still invalidates the registry', () => {
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const live = TestBed.inject(HubLiveUpdates);

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('runner-changed', JSON.stringify({ runner_id: 'rn_1', runner_name: 'r-claude', kind: 'added', by: 'alice' }));

    expect(live.log()).toEqual([]);
  });

  it('accumulates the event feed into the log, oldest first, without touching dispatch', () => {
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const live = TestBed.inject(HubLiveUpdates);

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_a', status: 'running', cause: 'node-completed' }), '1');
    // queue-changed has no row of its own type and is dropped from the ring entirely — see
    // 'drops queue-changed from the ring, but still invalidates on it' below.
    source.emitNamed('event-logged', JSON.stringify({ kind: 'worker-lost', chunk_id: 'ch_a' }), '2');

    const log = live.log();
    expect(log).toHaveLength(2);
    expect(log[0].type).toBe('chunk-changed');
    expect(log[0].data.chunk_id).toBe('ch_a');
    expect(log[1].type).toBe('event-logged');
    // Monotonic client keys for a stable render track.
    expect(log[1].seq).toBeGreaterThan(log[0].seq);
  });

  it('keeps a decision-opened frame out of the ring and a chunk-changed one in', () => {
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const live = TestBed.inject(HubLiveUpdates);
    const source = FakeEventSource.instances[0];
    source.open();

    source.emitNamed('decision-opened', JSON.stringify({ chunk_id: 'ch_a', decision_id: 'dc_1' }));
    expect(live.log()).toEqual([]);

    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_a', status: 'waiting_on_human', cause: 'decision-submitted' }));
    expect(live.log().map((event) => event.type)).toEqual(['chunk-changed']);
  });

  it('drops queue-changed from the ring, but still invalidates on it', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const live = TestBed.inject(HubLiveUpdates);

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('queue-changed', JSON.stringify({}));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    expect(live.log()).toHaveLength(0);
    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toContainEqual(['hub', 'queue']);
    expect(keys).toContainEqual(['hub', 'backlog']);
  });

  it.each(['reported', 'moved'])('re-reads hosts and runners on host-changed (%s), keeping it out of the ring', (kind) => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const live = TestBed.inject(HubLiveUpdates);

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('host-changed', JSON.stringify({ host_id: 'hs_a', host_name: 'box', kind }));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    expect(live.log()).toHaveLength(0);
    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toEqual(expect.arrayContaining([['hub', 'hosts'], ['hub', 'runners']]));
    expect(keys).toHaveLength(2);
  });

  it('re-reads the flows, the chunk list, and the named chunk on a flow-changed frame, keeping it out of the ring', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const live = TestBed.inject(HubLiveUpdates);

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed(
      'flow-changed',
      JSON.stringify({ flow_id: 'flw_a', kind: 'turn-ended', submission_id: 'fsub_a', chunk_id: 'ch_a', outcome: 'landed' }),
    );
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    expect(live.log()).toHaveLength(0);
    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toEqual(expect.arrayContaining([['hub', 'flows'], ['hub', 'chunks'], ['hub', 'chunk', 'ch_a']]));
    expect(keys).toHaveLength(3);
  });

  it('re-reads the hosts on a runner-changed frame, since host usage samples arrive as spender frames', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('runner-changed', JSON.stringify({ runner_id: 'rn_1', kind: 'external-usage' }));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toContainEqual(['hub', 'hosts']);
    expect(keys).toContainEqual(['hub', 'runners']);
  });

  it('keeps one transition through lease and usage refreshes while invalidating every chunk fact', () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const live = TestBed.inject(HubLiveUpdates);
    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_a', status: 'running', cause: 'node-completed', key: 'transitions:1' }));
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_a', status: 'running', cause: 'claimed', key: 'route_created:1' }));
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_a', status: 'running', key: 'usage:1' }));
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_a', status: 'running' }));
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_a', status: 'running', cause: 'edited', key: 'edits:1' }));
    expect(live.log().map((event) => event.key)).toEqual(['transitions:1', 'route_created:1']);
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);
    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toContainEqual(['hub', 'chunk', 'ch_a']);
    expect(keys).toContainEqual(['hub', 'fleet-spend']);
    expect(keys).toContainEqual(['hub', 'events']);
  });

  it('dedupes keyed replay and cross-type notifications in the live ring, retaining distinct keyless rows', () => {
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
    const live = TestBed.inject(HubLiveUpdates);
    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('question-asked', JSON.stringify({ chunk_id: 'ch_a', key: 'questions:1' }));
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_a', cause: 'question-asked', status: 'waiting_on_human', key: 'questions:1' }));
    source.emitNamed('question-asked', JSON.stringify({ chunk_id: 'ch_a', key: 'questions:1' }));
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_a', cause: 'question-asked', status: 'waiting_on_human', key: 'questions:1' }));
    source.emitNamed('event-logged', JSON.stringify({ kind: 'worker-lost' }));
    source.emitNamed('event-logged', JSON.stringify({ kind: 'attempt-failed' }));
    expect(live.log().map((event) => event.type)).toEqual(['chunk-changed', 'event-logged', 'event-logged']);
    expect(live.log()[0].seq).toBe(1);
  });

  it('re-GETs on the confirmed reopen, not on drop detection (D1)', () => {
    vi.useFakeTimers();
    try {
      queryClient.setQueryData(hubChunksKey, {});
      const invalidated = () => queryClient.getQueryState(hubChunksKey)?.isInvalidated;
      TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

      const source = FakeEventSource.instances[0];
      source.open();
      source.hardError();
      vi.advanceTimersByTime(2000);
      TestBed.flushEffects();

      // Still down: the second source exists but has not confirmed open yet, so
      // no blanket invalidation has fired — moving the re-GET back to drop
      // detection would fail this assertion.
      expect(FakeEventSource.instances).toHaveLength(2);
      expect(invalidated()).toBe(false);

      FakeEventSource.instances[1].open();
      TestBed.flushEffects();

      // The invalidation fires once the reconnect is confirmed.
      expect(invalidated()).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  describe('under a project filter', () => {
    const filter = signal<string | null>(null);

    beforeEach(() => {
      filter.set(null);
      TestBed.overrideProvider(HUB_PROJECT_FILTER, { useValue: filter.asReadonly() });
    });

    it('names the project on the stream URL, and reads the whole tenant without one', () => {
      expect(hubEventStreamUrl(null)).toBe(HUB_EVENT_STREAM_URL);
      expect(hubEventStreamUrl('a b')).toBe(`${HUB_EVENT_STREAM_URL}?project=a%20b`);
    });

    it('opens the stream narrowed to the project the filter holds', () => {
      filter.set('alpha');
      TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

      expect(FakeEventSource.instances.map((source) => source.url)).toEqual([hubEventStreamUrl('alpha')]);
    });

    it('reopens one stream on the new project when the filter changes, emptying the feed for its replay', () => {
      const live = TestBed.inject(HubLiveUpdates);
      TestBed.runInInjectionContext(() => live.start());
      const first = FakeEventSource.instances[0];
      first.open();
      first.emitNamed('runner-changed', JSON.stringify({ runner_id: 'r1', runner_name: 'one', kind: 'paused' }));
      TestBed.flushEffects();
      expect(live.log()).toHaveLength(1);
      expect(live.status()).toBe('open');

      filter.set('alpha');
      TestBed.flushEffects();

      expect(FakeEventSource.instances.map((source) => source.url)).toEqual([
        HUB_EVENT_STREAM_URL,
        hubEventStreamUrl('alpha'),
      ]);
      expect(first.readyState).toBe(2);
      expect(live.log()).toEqual([]);

      // The status signal callers hold follows the fresh stream.
      FakeEventSource.instances[1].open();
      TestBed.flushEffects();
      expect(live.status()).toBe('open');

      filter.set(null);
      TestBed.flushEffects();
      expect(FakeEventSource.instances.map((source) => source.url)).toEqual([
        HUB_EVENT_STREAM_URL,
        hubEventStreamUrl('alpha'),
        HUB_EVENT_STREAM_URL,
      ]);
    });

    it('keeps start() idempotent: a second call opens no second stream, before or after a reopen', () => {
      const live = TestBed.inject(HubLiveUpdates);
      TestBed.runInInjectionContext(() => live.start());
      TestBed.runInInjectionContext(() => live.start());
      expect(FakeEventSource.instances).toHaveLength(1);

      filter.set('alpha');
      TestBed.flushEffects();
      TestBed.runInInjectionContext(() => live.start());
      expect(FakeEventSource.instances).toHaveLength(2);
    });

    it('never reopens while the filter holds its value', () => {
      filter.set('alpha');
      TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
      filter.set('alpha');
      TestBed.flushEffects();

      expect(FakeEventSource.instances).toHaveLength(1);
    });
  });

  describe('started from within a reactive context (the app root wiring)', () => {
    // The app root calls `start()` from inside `afterRenderEffect` (`app.ts`), which
    // — like `effect` — tracks signals while its callback runs. `start()` must not
    // throw NG0602 there, and its `handle.reopens()` watcher must still get installed:
    // a hand-built repro (`effect(() => effect(() => {}))`) would catch the NG0602
    // shape but says nothing about whether this app's actual wiring trips it.
    @Component({ selector: 'app-test-host', template: '' })
    class Host {
      readonly live = TestBed.inject(HubLiveUpdates);
      constructor() {
        afterRenderEffect(() => this.live.start());
      }
    }

    it('does not throw NG0602 on render, and the reopens watcher still invalidates all but the board work-items cache', async () => {
      // The board's entries are written by the real query, then the board goes: an observed batch would refetch out of
      // its holds on the reopen and read as not invalidated again.
      vi.useRealTimers();
      const stub = stubHubClient({ 'GET /api/work-items': () => ({ chunks: { ch_a: [] } }) });
      try {
        const board = TestBed.createComponent(WorkItemsBoard);
        await settle(board);
        board.destroy();
      } finally {
        stub.restore();
      }
      vi.useFakeTimers();
      try {
        const untouched = [hubWorkItemsBatchKey(['ch_a']), hubBoardChunkWorkItemsKey('ch_a')];
        expect(untouched.map((key) => queryClient.getQueryState(key)?.status)).toEqual(['success', 'success']);
        queryClient.setQueryData(hubChunksKey, {});
        const fixture = TestBed.createComponent(Host);

        expect(() => fixture.detectChanges()).not.toThrow();
        await fixture.whenStable();

        const source = FakeEventSource.instances[0];
        source.open();
        source.hardError();
        vi.advanceTimersByTime(2000);
        TestBed.flushEffects();
        FakeEventSource.instances[1].open();
        TestBed.flushEffects();

        const invalidated = (key: readonly unknown[]) => queryClient.getQueryState(key)?.isInvalidated;
        expect(invalidated(hubChunksKey)).toBe(true);
        expect(untouched.map(invalidated)).toEqual([false, false]);
      } finally {
        vi.useRealTimers();
      }
    });
  });
});
