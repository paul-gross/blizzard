import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { vi } from 'vitest';

import { EVENT_SOURCE_FACTORY, INVALIDATION_COALESCE_WINDOW_MS, type EventSourceFactory, type FleetEventSource } from 'fleet/sse';
import {
  hubCadenceErrandsKey,
  hubCadenceErrandsPrefixKey,
  hubCadencesKey,
  hubFindingClassesKey,
  hubFindingKey,
  hubFindingPrefixKey,
  hubFindingsBucketKey,
  hubFindingsBucketPrefixKey,
  hubFindingsKey,
  hubFindingsPrefixKey,
  hubGardenProposalKey,
  hubGardenProposalsKey,
  hubRoutineProposalCountsKey,
  hubRoutineBaselinesKey,
  hubRoutineProposalCountsPrefixKey,
  hubRoutineScopesKey,
  hubRoutineScopesPrefixKey,
  hubRoutineSweepsKey,
  hubRoutineSweepsPrefixKey,
  hubRoutineTrendKey,
  hubRoutineTrendPrefixKey,
  hubRoutinesKey,
  hubRunDeltaKey,
  hubRunsKey,
  hubRunsPrefixKey,
  hubScopeRoutinesKey,
  hubScopeRoutinesPrefixKey,
  hubScopesKey,
  lensedKey,
} from '../query-keys';
import { HubLiveUpdates } from './hub-live-updates';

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

  emitNamed(type: string, data: string): void {
    this.listeners.get(type)?.({ data, lastEventId: '' } as MessageEvent);
  }

  close(): void {
    this.readyState = 2;
  }
}

/** The Gardening pages' live reads: what a garden run's chunk frame and a gardening write's frame stale. */
describe('HubLiveUpdates on gardening frames', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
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

  it.each([
    ['starts', { chunk_id: 'ch_run', status: 'running', cause: 'claimed' }],
    ['ends', { chunk_id: 'ch_run', status: 'done', terminal: true, cause: 'completed' }],
  ])('re-reads the gardening reads a run moves when its chunk %s', (_moment, frame) => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('chunk-changed', JSON.stringify(frame));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
    expect(keys).toEqual(expect.arrayContaining([
      hubRunsPrefixKey,
      hubRunDeltaKey('ch_run'),
      hubCadencesKey,
      hubCadenceErrandsPrefixKey,
      hubGardenProposalsKey,
      hubRoutineProposalCountsPrefixKey,
      hubFindingsBucketPrefixKey,
      hubFindingPrefixKey,
      hubFindingsPrefixKey,
      hubScopesKey,
      hubRoutineTrendPrefixKey,
      hubRoutineSweepsPrefixKey,
      hubRoutinesKey,
    ]));
  });

  it('prefix-matches every lensed gardening read a run moves, the tab counts\' and the Findings page\'s reads included', () => {
    const cached = [
      lensedKey(hubRunsKey('2026-12-01T00:00:00Z'), 'prj_a'),
      hubRunDeltaKey('ch_run'),
      lensedKey(hubCadencesKey, null),
      hubCadenceErrandsKey('cad_a'),
      lensedKey(hubGardenProposalsKey, 'prj_a'),
      hubRoutineProposalCountsKey('sweep', 'a'),
      lensedKey(hubFindingsBucketKey('sweep', null, null, 'live'), 'prj_a'),
      lensedKey(hubFindingClassesKey(null, null), null),
      hubFindingKey('fnd_a'),
      hubFindingsKey(['fnd_a', 'fnd_b']),
      lensedKey(hubScopesKey, 'prj_a'),
      lensedKey(hubRoutineTrendKey('sweep', 'a', 'a', 7), 'prj_a'),
      hubRoutineSweepsKey('rtn_a', 'a'),
      hubRoutineBaselinesKey('rtn_a'),
    ];
    for (const key of cached) queryClient.setQueryData(key, []);
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('chunk-changed', JSON.stringify({ chunk_id: 'ch_run', status: 'done', terminal: true, cause: 'completed' }));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    for (const key of cached) expect(queryClient.getQueryState(key)?.isInvalidated).toBe(true);
  });

  it.each(['cadence-created', 'cadence-edited', 'cadence-retired', 'scope-edited', 'routine-retired'])(
    're-reads the cadences, their errands, the scopes and the routines on a %s garden-changed frame, keeping it out of the ring',
    (kind) => {
      const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
      TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());
      const live = TestBed.inject(HubLiveUpdates);

      const source = FakeEventSource.instances[0];
      source.open();
      source.emitNamed('garden-changed', JSON.stringify({ kind, subject_id: 'rec_a', project_id: 'prj_a', by: 'alice' }));
      vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

      expect(live.log()).toHaveLength(0);
      const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
      expect(keys).toEqual(expect.arrayContaining([
        hubCadencesKey, hubCadenceErrandsPrefixKey, hubScopesKey, hubRoutinesKey, hubRoutineScopesPrefixKey, hubScopeRoutinesPrefixKey,
      ]));
      expect(keys).toHaveLength(6);
    },
  );

  it('reaches a routine\'s and a scope\'s linked sets, lensed or not, on a routine-edited frame', () => {
    const cached = [hubRoutineScopesKey('rtn_a'), lensedKey(hubScopeRoutinesKey('docs'), 'prj_a')];
    for (const key of cached) queryClient.setQueryData(key, []);
    TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

    const source = FakeEventSource.instances[0];
    source.open();
    source.emitNamed('garden-changed', JSON.stringify({ kind: 'routine-edited', subject_id: 'rtn_a', project_id: 'prj_a' }));
    vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

    for (const key of cached) expect(queryClient.getQueryState(key)?.isInvalidated).toBe(true);
  });

  it.each(['proposal-filed', 'proposal-passed', 'proposal-accepted', 'proposal-edited'])(
    're-reads the docket, the named proposal and the routine proposal counts on a %s garden-changed frame',
    (kind) => {
      const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
      TestBed.runInInjectionContext(() => TestBed.inject(HubLiveUpdates).start());

      const source = FakeEventSource.instances[0];
      source.open();
      source.emitNamed('garden-changed', JSON.stringify({ kind, subject_id: 'gp_a', project_id: 'prj_a' }));
      vi.advanceTimersByTime(INVALIDATION_COALESCE_WINDOW_MS);

      const keys = invalidate.mock.calls.map((call) => call[0]?.queryKey);
      expect(keys).toEqual(expect.arrayContaining([
        hubGardenProposalsKey, hubGardenProposalKey('gp_a'), hubRoutineProposalCountsPrefixKey,
      ]));
      expect(keys).toHaveLength(3);
    },
  );
});
