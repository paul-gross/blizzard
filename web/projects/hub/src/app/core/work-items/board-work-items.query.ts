import { computed, inject, InjectionToken, type Signal } from '@angular/core';
import {
  keepPreviousData,
  QueryClient,
  type QueryObserverResult,
} from '@tanstack/angular-query-experimental';
import { injectQueries } from '@tanstack/angular-query-experimental/inject-queries-experimental';

import type { BoardWorkItems } from './board-work-items.domain';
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

/** The random source each chunk's hold is jittered from — `Math.random`, unless a spec pins it. */
export const BOARD_WORK_ITEMS_RANDOM = new InjectionToken<() => number>('BOARD_WORK_ITEMS_RANDOM', {
  providedIn: 'root',
  factory: () => Math.random,
});

/** What the board has for one chunk: its items, or why the whole read of them failed. */
interface WorkItemsAnswer {
  readonly view: WorkItemsView;
  readonly failure: string | null;
}

/** An answer as the board holds it under the chunk's own key, until `expiresAt`. */
interface HeldWorkItems extends WorkItemsAnswer {
  readonly expiresAt: number;
}

/** What a chunk the bulk answer omits answers with: no items, so the board stops waiting on it. */
const NO_ITEMS_READ: WorkItemsAnswer = { view: { items: [] }, failure: null };

/** The clock and random source one read judges and stamps holds by. */
interface HoldSources {
  readonly clock: () => number;
  readonly random: () => number;
}

/** A chunk's held answer: the dock's entry, a superset since it carries comments, else the board's own. A dock entry
 * with a failed item is passed over, since reusing it would outlast the failure's hold. */
function heldWorkItems(
  queryClient: QueryClient,
  now: number,
  chunkId: string,
): WorkItemsAnswer | undefined {
  const dock = queryClient.getQueryState<WorkItemsView>(hubChunkWorkItemsKey(chunkId));
  if (
    dock?.data !== undefined &&
    withinHold(dock.dataUpdatedAt, now, WORK_ITEMS_HOLD_MS) &&
    !dock.data.items.some((item) => item.error)
  ) {
    return { view: dock.data, failure: null };
  }
  const held = queryClient.getQueryData<HeldWorkItems>(hubBoardChunkWorkItemsKey(chunkId));
  return held !== undefined && stillHeld(held.expiresAt, now) ? held : undefined;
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
 * dock's recent read — is answered from it, so neither a recheck, a live update nor a reconnect re-reads it from the
 * forge. The rest go out in one bulk request, and each is then held under the board's own key: a success for its
 * jittered hold, and a failure — the whole request, or any item carrying an `error` — for the short failure hold,
 * either one replacing what the chunk held before. The dock's entry carries comments a bulk answer does not, so the
 * board never writes it. A chunk the answer omits answers as carrying no items and is not held, so the next read
 * retries it. An aborted read writes nothing.
 */
async function readWorkItemsBatch(
  queryClient: QueryClient,
  sources: HoldSources,
  chunkIds: readonly string[],
  signal: AbortSignal,
): Promise<ReadonlyMap<string, WorkItemsAnswer>> {
  const found = new Map<string, WorkItemsAnswer>();
  const unheld: string[] = [];
  const startedAt = sources.clock();
  for (const chunkId of chunkIds) {
    const held = heldWorkItems(queryClient, startedAt, chunkId);
    if (held !== undefined) found.set(chunkId, held);
    else unheld.push(chunkId);
  }
  if (unheld.length === 0 || signal.aborted) return found;
  const { data, failure } = await readBulk(unheld, signal);
  if (signal.aborted) return found;
  const now = sources.clock();
  for (const chunkId of unheld) {
    let held: HeldWorkItems;
    if (data === null) {
      held = { view: { items: [] }, failure, expiresAt: failureExpiry(now) };
    } else {
      const items = data.chunks[chunkId];
      if (items === undefined) {
        found.set(chunkId, NO_ITEMS_READ);
        continue;
      }
      const failed = items.some((item) => item.error);
      held = { view: { items }, failure: null, expiresAt: failed ? failureExpiry(now) : successExpiry(now, sources.random()) };
    }
    // The hold is written by a fetch that already has its answer, not by a direct cache write.
    await queryClient.fetchQuery({
      queryKey: hubBoardChunkWorkItemsKey(chunkId),
      queryFn: () => held,
      staleTime: 0,
      gcTime: WORK_ITEMS_MAX_HOLD_MS,
    });
    found.set(chunkId, held);
  }
  return found;
}

/** The batch queries both projections read, so they share one cache entry per batch. Each re-runs on the recheck
 * interval while observed, sending a request only for the chunks whose hold has run out. */
function workItemBatchQueries(
  chunkIds: readonly string[],
  queryClient: QueryClient,
  sources: HoldSources,
) {
  return workItemBatches(chunkIds).map((batch) => ({
    queryKey: hubWorkItemsBatchKey(batch),
    queryFn: ({ signal }: { signal: AbortSignal }) =>
      readWorkItemsBatch(queryClient, sources, batch, signal),
    staleTime: WORK_ITEMS_RECHECK_MS,
    refetchInterval: WORK_ITEMS_RECHECK_MS,
    refetchOnWindowFocus: false,
    placeholderData: keepPreviousData,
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
 * Every requested chunk's answer over the batch queries, one a batch has yet to answer keeping its last.
 *
 * `combine` only merges the results it is handed. `injectQueries` subscribes anew on each options change and keeps the
 * earlier subscriptions, so an earlier `combine` runs again later: one that captured the ids or kept state of its own
 * would then drop answers. What depends on either lives in the `computed`.
 */
function injectWorkItemAnswers(chunkIds: () => readonly string[]): Signal<ReadonlyMap<string, WorkItemsAnswer>> {
  const queryClient = inject(QueryClient);
  const sources: HoldSources = { clock: inject(FLEET_CLOCK), random: inject(BOARD_WORK_ITEMS_RANDOM) };
  const merged = injectQueries(() => ({
    queries: workItemBatchQueries(chunkIds(), queryClient, sources),
    combine: mergeBatchResults,
  }));
  let answers: ReadonlyMap<string, WorkItemsAnswer> = new Map();
  return computed(() => (answers = carryAnswers(answers, merged(), chunkIds())));
}

/**
 * The board's second stage: every chunk's work items, read after the chunk list has answered
 * so the lanes never wait on a work source. The ids go out in batches
 * (`board-work-items.model.ts`), each its own query, so a batch's titles land as soon as it
 * answers. A chunk keeps its previous answer while its batch re-reads or the board reshuffles
 * it into another, and keeps the same object while its work items are unchanged.
 */
export function injectBoardWorkItemsQuery(
  chunkIds: () => readonly string[],
): Signal<ReadonlyMap<string, BoardWorkItems>> {
  const answers = injectWorkItemAnswers(chunkIds);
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
): Signal<ReadonlyMap<string, { items: WorkItem[]; failure: string | null }>> {
  const answers = injectWorkItemAnswers(chunkIds);
  return computed(
    () =>
      new Map(
        [...answers()].map(([chunkId, { view, failure }]) => [chunkId, { ...fromWorkItemsView(view), failure }]),
      ),
  );
}
