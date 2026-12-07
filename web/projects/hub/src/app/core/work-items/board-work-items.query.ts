import { computed, inject, InjectionToken, type Signal } from '@angular/core';
import {
  keepPreviousData,
  QueryClient,
  type QueryObserverResult,
} from '@tanstack/angular-query-experimental';
import { injectQueries } from '@tanstack/angular-query-experimental/inject-queries-experimental';

import { type BoardWorkItems, workItemsReadFailed, workRefsKey } from './board-work-items.domain';
import { fromBoardWorkItems } from './board-work-items.translate';
import { type WorkItem } from 'fleet/chunk-detail';
import { fromWorkItemsView } from 'fleet/chunk-page';
import { errorMessage, FLEET_CLOCK } from 'fleet/core';
import { getBulkWorkItemsApiWorkItemsGet, type ChunkWorkItemsView, type WorkItemsView } from 'fleet/hub-api';
import {
  carryAnswers,
  failureExpiry,
  keepUnchanged,
  mergeWorkItemBatches,
  stillHeld,
  successExpiry,
  withinHold,
  WORK_ITEMS_HOLD_MS,
  WORK_ITEMS_MAX_HOLD_MS,
  WORK_ITEMS_RECHECK_MS,
  workItemBatches,
} from './board-work-items.model';
import { hubBoardChunkWorkItemsKey, hubChunkWorkItemsKey, hubWorkItemsBatchKey } from '../query-keys';
import type { HubCacheLifetime } from '../cache-lifetime';

/** The random source each chunk's hold is jittered from. */
export const BOARD_WORK_ITEMS_RANDOM = new InjectionToken<() => number>('BOARD_WORK_ITEMS_RANDOM', {
  providedIn: 'root',
  factory: () => Math.random,
});

/** A chunk as the board knows it: its id and the work items it points at. */
export interface WorkItemsChunk {
  readonly chunk_id: string;
  readonly work_refs?: readonly { readonly source: string; readonly ref: string }[] | null;
}

/** What the board has for one chunk: its items, or why the whole read of them failed, as read at `readAt`. */
interface WorkItemsAnswer {
  readonly view: WorkItemsView;
  readonly failure: string | null;
  readonly readAt: number;
}

/** An answer as the board holds it under the chunk's own key, until `expiresAt`. */
interface HeldWorkItems extends WorkItemsAnswer {
  readonly expiresAt: number;
  /** The {@link workRefsKey} of the pointers the chunk had when it was read, where the board knew them. */
  readonly refs: string | undefined;
}

/** The clock and random source one read judges and stamps holds by. */
interface HoldSources {
  readonly clock: () => number;
  readonly random: () => number;
}

/** A chunk's held answer: the dock's entry, a superset since it carries comments, else the board's own. Neither holds
 * once the chunk points at other work items (`refs`) than it was read for, as after a grouping. A dock entry with a
 * failed item is passed over, since reusing it would outlast the failure's hold. */
function heldWorkItems(
  queryClient: QueryClient,
  now: number,
  chunkId: string,
  refs: string | undefined,
): WorkItemsAnswer | undefined {
  const dock = queryClient.getQueryState<WorkItemsView>(hubChunkWorkItemsKey(chunkId));
  if (
    dock?.data !== undefined &&
    withinHold(dock.dataUpdatedAt, now, WORK_ITEMS_HOLD_MS) &&
    !workItemsReadFailed(dock.data.items) &&
    (refs === undefined || workRefsKey(dock.data.items) === refs)
  ) {
    return { view: dock.data, failure: null, readAt: dock.dataUpdatedAt };
  }
  const held = queryClient.getQueryData<HeldWorkItems>(hubBoardChunkWorkItemsKey(chunkId));
  if (held === undefined || !stillHeld(held.expiresAt, now)) return undefined;
  return refs === undefined || held.refs === refs ? held : undefined;
}

/** The reads of `chunkIds` the cache still keeps, lapsed or not: the board's own records, and the dock's reads that
 * name no failure. */
function cachedAnswers(
  queryClient: QueryClient,
  chunkIds: readonly string[],
): readonly ReadonlyMap<string, WorkItemsAnswer>[] {
  const records = new Map<string, WorkItemsAnswer>();
  const docks = new Map<string, WorkItemsAnswer>();
  for (const chunkId of chunkIds) {
    const record = queryClient.getQueryData<HeldWorkItems>(hubBoardChunkWorkItemsKey(chunkId));
    if (record !== undefined) records.set(chunkId, record);
    const dock = queryClient.getQueryState<WorkItemsView>(hubChunkWorkItemsKey(chunkId));
    if (dock?.data !== undefined && !workItemsReadFailed(dock.data.items)) {
      docks.set(chunkId, { view: dock.data, failure: null, readAt: dock.dataUpdatedAt });
    }
  }
  return [records, docks];
}

/** The bulk read of `chunkIds`: its answer, or the message of its failure, never empty. */
async function readBulk(
  chunkIds: readonly string[],
  signal: AbortSignal,
): Promise<{ data: ChunkWorkItemsView; failure: null } | { data: null; failure: string }> {
  try {
    const { data, error, response } = await getBulkWorkItemsApiWorkItemsGet({
      query: { chunk_id: [...chunkIds] },
      signal,
      throwOnError: false,
    });
    if (data !== undefined) return { data, failure: null };
    const fallback = response ? `HTTP ${response.status}` : thrownMessage(error);
    return { data: null, failure: errorMessage(error, fallback) || fallback };
  } catch (error) {
    return { data: null, failure: thrownMessage(error) };
  }
}

function thrownMessage(error: unknown): string {
  return error instanceof Error && error.message ? error.message : 'The request failed';
}

/**
 * One batch of chunks' work items, keyed by chunk id. A chunk still within its hold — the board's own, or the chunk
 * dock's recent read — is answered from it without a request. The rest go out in one bulk request, and each is then held under the board's own key: a success for its
 * jittered hold, and a failure — the whole request, or any item carrying an `error` — for the short failure hold,
 * either one replacing what the chunk held before. The dock's entry carries comments a bulk answer does not, so the
 * board never writes it. A chunk the answer omits answers as carrying no items and is not held, so the next read
 * retries it. An aborted read writes nothing.
 */
async function readWorkItemsBatch(
  queryClient: QueryClient,
  sources: HoldSources,
  chunkIds: readonly string[],
  refsByChunk: ReadonlyMap<string, string>,
  signal: AbortSignal,
): Promise<ReadonlyMap<string, WorkItemsAnswer>> {
  const found = new Map<string, WorkItemsAnswer>();
  const unheld: string[] = [];
  const startedAt = sources.clock();
  for (const chunkId of chunkIds) {
    const held = heldWorkItems(queryClient, startedAt, chunkId, refsByChunk.get(chunkId));
    if (held !== undefined) found.set(chunkId, held);
    else unheld.push(chunkId);
  }
  if (unheld.length === 0 || signal.aborted) return found;
  const { data, failure } = await readBulk(unheld, signal);
  if (signal.aborted) return found;
  const now = sources.clock();
  for (const chunkId of unheld) {
    const refs = refsByChunk.get(chunkId);
    let held: HeldWorkItems;
    if (data === null) {
      held = { view: { items: [] }, failure, readAt: now, expiresAt: failureExpiry(now), refs };
    } else {
      const items = data.chunks[chunkId];
      if (items === undefined) {
        // No items, so the board stops waiting on the chunk.
        found.set(chunkId, { view: { items: [] }, failure: null, readAt: now });
        continue;
      }
      const expiresAt = workItemsReadFailed(items) ? failureExpiry(now) : successExpiry(now, sources.random());
      held = { view: { items }, failure: null, readAt: now, expiresAt, refs };
    }
    // The hold is written by a fetch that already has its answer, not by a direct cache write.
    await queryClient.fetchQuery({
      queryKey: hubBoardChunkWorkItemsKey(chunkId),
      queryFn: () => held,
      staleTime: 0,
      gcTime: WORK_ITEMS_MAX_HOLD_MS,
      // A hold answers for its chunk across a reconnect, and is another tenant's after a switch.
      meta: { keepOnReopen: true, removeOnTenantSwitch: true } satisfies HubCacheLifetime,
    });
    found.set(chunkId, held);
  }
  return found;
}

/** The batch queries both projections read, so they share one cache entry per batch. Each re-runs on the recheck
 * interval while observed, sending a request only for the chunks no longer held. */
function workItemBatchQueries(
  chunkIds: readonly string[],
  refsByChunk: ReadonlyMap<string, string>,
  queryClient: QueryClient,
  sources: HoldSources,
) {
  return workItemBatches(chunkIds).map((batch) => ({
    queryKey: hubWorkItemsBatchKey(batch),
    queryFn: ({ signal }: { signal: AbortSignal }) =>
      readWorkItemsBatch(queryClient, sources, batch, refsByChunk, signal),
    staleTime: WORK_ITEMS_RECHECK_MS,
    refetchInterval: WORK_ITEMS_RECHECK_MS,
    refetchOnWindowFocus: false,
    placeholderData: keepPreviousData,
    // Its holds answer a reconnect; a tenant switch refetches it rather than removing it.
    meta: { keepOnReopen: true } satisfies HubCacheLifetime,
  }));
}

/** The merged answers of the batches' results. `combine` is handed the observers' plain
 * results; the experimental typing names them signal proxies, so they are read as what they are. */
function mergeBatchResults(results: unknown): ReadonlyMap<string, WorkItemsAnswer> {
  return mergeWorkItemBatches(
    (
      results as readonly QueryObserverResult<ReadonlyMap<string, WorkItemsAnswer>>[]
    ).map((result) => result.data),
  );
}

/**
 * Every requested chunk's answer over the batch queries: the latest of what a batch answers, what this view last
 * showed, and what the cache keeps for the chunk. A batch yet to answer therefore keeps the chunk's last, and a batch
 * cached from before never brings back an older read, even after the ids passed through empty or the view remounted.
 *
 * `combine` stays pure and the carry lives in the `computed`: the query spec's reshuffle of a board that arrived in
 * steps pins why.
 */
function injectWorkItemAnswers(
  chunkIds: () => readonly string[],
  chunks: () => readonly WorkItemsChunk[],
): Signal<ReadonlyMap<string, WorkItemsAnswer>> {
  const queryClient = inject(QueryClient);
  const sources: HoldSources = { clock: inject(FLEET_CLOCK), random: inject(BOARD_WORK_ITEMS_RANDOM) };
  const merged = injectQueries(() => {
    const refsByChunk = new Map(chunks().map((chunk) => [chunk.chunk_id, workRefsKey(chunk.work_refs ?? [])]));
    return {
      queries: workItemBatchQueries(chunkIds(), refsByChunk, queryClient, sources),
      combine: mergeBatchResults,
    };
  });
  let answers: ReadonlyMap<string, WorkItemsAnswer> = new Map();
  return computed(() => {
    const requested = chunkIds();
    return (answers = carryAnswers(requested, answers, ...cachedAnswers(queryClient, requested), merged()));
  });
}

/**
 * The board's second stage: every chunk's work items, read after the chunk list has answered
 * so the lanes never wait on a work source. The ids go out in batches
 * (`board-work-items.model.ts`), each its own query, so a batch's titles land as soon as it
 * answers. A chunk keeps its previous answer while its batch re-reads or the board reshuffles
 * it into another, and keeps the same object while its work items are unchanged. `chunks` names
 * what each id points at, so a chunk whose pointers change is read again.
 *
 * The holds are a cache with lifetimes of their own, since titles rarely move and each read can reach an external
 * forge: a stream reopen leaves them alone, and only a reload or a tenant change clears them early.
 */
export function injectBoardWorkItemsQuery(
  chunkIds: () => readonly string[],
  chunks: () => readonly WorkItemsChunk[],
): Signal<ReadonlyMap<string, BoardWorkItems>> {
  const answers = injectWorkItemAnswers(chunkIds, chunks);
  let shown: ReadonlyMap<string, BoardWorkItems> = new Map();
  return computed(
    () =>
      (shown = keepUnchanged(
        shown,
        new Map([...answers()].map(([chunkId, { view, failure }]) => [chunkId, fromBoardWorkItems(view, failure)])),
      )),
  );
}

/** {@link injectBoardWorkItemsQuery} over the same batch queries and cache, each merged answer
 * translated to the domain's work items. */
export function injectBoardWorkItemDomainsQuery(
  chunkIds: () => readonly string[],
  chunks: () => readonly WorkItemsChunk[],
): Signal<ReadonlyMap<string, { items: WorkItem[]; failure: string | null }>> {
  const answers = injectWorkItemAnswers(chunkIds, chunks);
  return computed(
    () =>
      new Map(
        [...answers()].map(([chunkId, { view, failure }]) => [chunkId, { ...fromWorkItemsView(view), failure }]),
      ),
  );
}
