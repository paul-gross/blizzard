import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { vi } from 'vitest';

import { type PlacementRequest, type QueuePeekResponse } from 'fleet/hub-api';
import {
  type RequestClientStub,
  type StubDetailBody,
  type StubHttpError,
  stubError,
  stubHubClient,
} from 'fleet/testing';
import {
  type RepositionVars,
  injectRepositionBacklogMutation,
  injectRepositionQueueMutation,
} from './queue.mutations';
import { type BoardPlacement } from './queue.domain';
import { hubQueueKey } from '../../core/query-keys';

function deferred<T>(): { readonly promise: Promise<T>; readonly resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  return { promise: new Promise<T>((done) => (resolve = done)), resolve: (value) => resolve(value) };
}

/** A strict-gap reorder of `chunkId` into the gap just below `afterChunkId`. */
function gapVars(chunkId: string, afterChunkId: string | null): RepositionVars {
  return { chunkId, afterChunkId, placement: { kind: 'gap', afterChunkId, beforeChunkId: null } };
}

describe('injectRepositionQueueMutation', () => {
  let stub: RequestClientStub;
  let queryClient: QueryClient;

  beforeEach(() => {
    stub = stubHubClient({
      'POST /api/queue/placement': () => ({ entries: [] }),
      'POST /api/backlog/placement': () => ({ entries: [] }),
    });
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    TestBed.configureTestingModule({
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(queryClient)],
    });
  });

  afterEach(() => stub.restore());

  it('posts only the single placement, never an order composed from the cached queue', async () => {
    queryClient.setQueryData(hubQueueKey, {
      entries: [{ chunk_id: 'ch_a' }, { chunk_id: 'ch_b' }, { chunk_id: 'ch_c' }],
    });
    const mutation = TestBed.runInInjectionContext(() => injectRepositionQueueMutation());

    await mutation.mutateAsync({
      chunkId: 'ch_c',
      afterChunkId: 'ch_a',
      placement: { kind: 'gap', afterChunkId: 'ch_a', beforeChunkId: 'ch_b' },
    });

    const posts = stub.forRoute('/api/queue/placement', 'POST');
    expect(posts).toHaveLength(1);
    expect(posts[0].body).toEqual({
      chunk_id: 'ch_c',
      placement: { kind: 'gap', after_chunk_id: 'ch_a', before_chunk_id: 'ch_b' },
    });
  });

  it('posts a backlog placement to the backlog route as given', async () => {
    const mutation = TestBed.runInInjectionContext(() => injectRepositionBacklogMutation());

    await mutation.mutateAsync({
      chunkId: 'ch_c',
      afterChunkId: 'ch_a',
      placement: { kind: 'between', afterChunkId: 'ch_a', beforeChunkId: 'ch_b' },
    });

    const posts = stub.forRoute('/api/backlog/placement', 'POST');
    expect(posts).toHaveLength(1);
    expect(posts[0].body).toEqual({
      chunk_id: 'ch_c',
      placement: { kind: 'between', after_chunk_id: 'ch_a', before_chunk_id: 'ch_b' },
    });
    expect(stub.forRoute('/api/queue/placement', 'POST')).toHaveLength(0);
  });

  it.each([
    [{ kind: 'front' }, { kind: 'front' }],
    [{ kind: 'after', anchorChunkId: 'ch_a' }, { kind: 'after', anchor_chunk_id: 'ch_a' }],
    [{ kind: 'before', anchorChunkId: 'ch_b' }, { kind: 'before', anchor_chunk_id: 'ch_b' }],
    [{ kind: 'between', afterChunkId: 'ch_a', beforeChunkId: 'ch_b' }, { kind: 'between', after_chunk_id: 'ch_a', before_chunk_id: 'ch_b' }],
    [{ kind: 'gap', afterChunkId: null, beforeChunkId: 'ch_b' }, { kind: 'gap', after_chunk_id: null, before_chunk_id: 'ch_b' }],
  ] satisfies [BoardPlacement, PlacementRequest['placement']][])('sends a %o placement as the wire body %o', async (placement, wire) => {
    const mutation = TestBed.runInInjectionContext(() => injectRepositionQueueMutation());

    await mutation.mutateAsync({ chunkId: 'ch_c', afterChunkId: null, placement });

    expect(stub.forRoute('/api/queue/placement', 'POST')[0].body).toEqual({ chunk_id: 'ch_c', placement: wire });
  });

  it('refetches a refused placement and sends no second request', async () => {
    stub.restore();
    stub = stubHubClient({
      'POST /api/queue/placement': () =>
        stubError(409, { type: 'urn:blizzard:problem:placement-gap-not-adjacent', detail: 'chunk ch_a and chunk ch_b are no longer adjacent' }),
    });
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    const errors: Error[] = [];
    const mutation = TestBed.runInInjectionContext(() => injectRepositionQueueMutation((error) => errors.push(error)));

    await mutation.mutateAsync(gapVars('ch_c', 'ch_a')).catch(() => undefined);

    expect(stub.forRoute('/api/queue/placement', 'POST')).toHaveLength(1);
    expect(errors).toHaveLength(1);
    expect(invalidateSpy.mock.calls.map((call) => call[0]?.queryKey)).toEqual([
      ['hub', 'queue'],
      ['hub', 'chunks'],
    ]);
  });

  it('preserves submission order across hook instances when the first POST is slow', async () => {
    const firstPost = deferred<QueuePeekResponse>();
    const secondPost = deferred<QueuePeekResponse>();
    let postCount = 0;
    stub.restore();
    stub = stubHubClient({
      'POST /api/queue/placement': () => (postCount++ === 0 ? firstPost.promise : secondPost.promise),
    });
    const refreshResolvers: (() => void)[] = [];
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries').mockImplementation(
      () => new Promise<void>((resolve) => refreshResolvers.push(resolve)),
    );
    const firstMutation = TestBed.runInInjectionContext(() => injectRepositionQueueMutation());
    const secondMutation = TestBed.runInInjectionContext(() => injectRepositionQueueMutation());

    const first = firstMutation.mutateAsync(gapVars('ch_a', 'ch_c'));
    await new Promise((resolve) => setTimeout(resolve, 0));
    let secondSettled = false;
    const second = secondMutation.mutateAsync(gapVars('ch_b', 'ch_a')).then(() => {
      secondSettled = true;
    });
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(stub.forRoute('/api/queue/placement', 'POST')).toHaveLength(1);
    expect(invalidateSpy).not.toHaveBeenCalled();

    firstPost.resolve({ entries: [] });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(stub.forRoute('/api/queue/placement', 'POST')).toHaveLength(1);
    expect(invalidateSpy).toHaveBeenCalledTimes(2);

    refreshResolvers.splice(0).forEach((resolve) => resolve());
    await first;
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(secondSettled).toBe(false);
    expect(invalidateSpy).toHaveBeenCalledTimes(2);
    expect(stub.forRoute('/api/queue/placement', 'POST')).toHaveLength(2);

    secondPost.resolve({ entries: [] });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(invalidateSpy).toHaveBeenCalledTimes(4);
    refreshResolvers.splice(0).forEach((resolve) => resolve());
    await second;
    expect(secondSettled).toBe(true);
  });

  it('serializes backlog refreshes independently of the ready queue', async () => {
    const refreshResolvers: (() => void)[] = [];
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries').mockImplementation(
      () => new Promise<void>((resolve) => refreshResolvers.push(resolve)),
    );
    const firstMutation = TestBed.runInInjectionContext(() => injectRepositionBacklogMutation());
    const secondMutation = TestBed.runInInjectionContext(() => injectRepositionBacklogMutation());

    const first = firstMutation.mutateAsync(gapVars('ch_a', 'ch_c'));
    await new Promise((resolve) => setTimeout(resolve, 0));
    const second = secondMutation.mutateAsync(gapVars('ch_b', 'ch_a'));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(stub.forRoute('/api/backlog/placement', 'POST')).toHaveLength(1);
    expect(invalidateSpy).toHaveBeenCalledTimes(2);
    expect(invalidateSpy.mock.calls.map((call) => call[0]?.queryKey)).toEqual([
      ['hub', 'backlog'],
      ['hub', 'chunks'],
    ]);

    refreshResolvers.splice(0).forEach((resolve) => resolve());
    await first;
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(stub.forRoute('/api/backlog/placement', 'POST')).toHaveLength(2);
    expect(invalidateSpy).toHaveBeenCalledTimes(4);

    refreshResolvers.splice(0).forEach((resolve) => resolve());
    await second;
  });

  it('serializes the ready queue and backlog repositions behind one another, since a lane move may anchor on either', async () => {
    const refreshResolvers: (() => void)[] = [];
    vi.spyOn(queryClient, 'invalidateQueries').mockImplementation(
      () => new Promise<void>((resolve) => refreshResolvers.push(resolve)),
    );
    const queueMutation = TestBed.runInInjectionContext(() => injectRepositionQueueMutation());
    const backlogMutation = TestBed.runInInjectionContext(() => injectRepositionBacklogMutation());

    const queue = queueMutation.mutateAsync(gapVars('ch_queue', null));
    await new Promise((resolve) => setTimeout(resolve, 0));
    const backlog = backlogMutation.mutateAsync(gapVars('ch_backlog', null));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(stub.forRoute('/api/queue/placement', 'POST')).toHaveLength(1);
    expect(stub.forRoute('/api/backlog/placement', 'POST')).toHaveLength(0);

    refreshResolvers.splice(0).forEach((resolve) => resolve());
    await queue;
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(stub.forRoute('/api/backlog/placement', 'POST')).toHaveLength(1);

    refreshResolvers.splice(0).forEach((resolve) => resolve());
    await backlog;
  });

  it('runs the next reposition after an earlier POST is rejected and refreshed', async () => {
    const firstPost = deferred<StubHttpError<number, StubDetailBody>>();
    let postCount = 0;
    stub.restore();
    stub = stubHubClient({
      'POST /api/queue/placement': () => (postCount++ === 0 ? firstPost.promise : { entries: [] }),
    });
    const refreshResolvers: (() => void)[] = [];
    vi.spyOn(queryClient, 'invalidateQueries').mockImplementation(
      () => new Promise<void>((resolve) => refreshResolvers.push(resolve)),
    );
    const errors: Error[] = [];
    const mutation = TestBed.runInInjectionContext(() => injectRepositionQueueMutation((error) => errors.push(error)));

    const first = mutation.mutateAsync(gapVars('ch_a', null)).catch((error: unknown) => error);
    await new Promise((resolve) => setTimeout(resolve, 0));
    const second = mutation.mutateAsync(gapVars('ch_b', null));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(stub.forRoute('/api/queue/placement', 'POST')).toHaveLength(1);

    firstPost.resolve(stubError(409, { detail: 'stale anchor' }));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(errors).toHaveLength(1);

    refreshResolvers.splice(0).forEach((resolve) => resolve());
    await first;
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(stub.forRoute('/api/queue/placement', 'POST')).toHaveLength(2);

    refreshResolvers.splice(0).forEach((resolve) => resolve());
    await second;
  });
});
